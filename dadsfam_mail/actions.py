"""What you do to mail: read, star, move, delete, undo.

Every action happens here at once and is written down in the store (the `ops` table). The front line
then does the same on the server, many messages in one command. If the server can't be reached the
note stays and is carried out later, also after a restart. If the server refuses, the messages come
back into view and you're told why.
"""
import threading
import time

from .errors import MailError
from .imapconn import Refused

FLAGS = {"seen": r"\Seen", "flagged": r"\Flagged", "answered": r"\Answered"}


class Part:
    """One step that can be taken back: some messages of one folder."""
    __slots__ = ("op", "account", "folder", "uids", "dest", "rows")

    def __init__(self, op, account, folder, uids, dest, rows):
        self.op, self.account, self.folder, self.uids, self.dest, self.rows = op, account, folder, uids, dest, rows


class Ticket:
    """What undo() needs to know."""
    def __init__(self, what):
        self.what = what            # move | trash | archive | junk | inbox | gone
        self.parts = []
        self.used = False

    @property
    def count(self):
        return sum(len(p.uids) for p in self.parts)

    def __bool__(self):
        return bool(self.parts)


def by_folder(keys):
    out = {}
    for account, folder, uid in keys:
        out.setdefault((account, folder), []).append(uid)
    return out


class Actions:
    def __init__(self):
        self._op_lock = threading.RLock()
        self._running = set()          # numbers of the ops the front line is busy with
        self._went = {}                # op number -> (folder, {old uid: new uid})

    # ------------------------------------------------------------ read, star, answered
    def mark(self, keys, column, value):
        """column: seen | flagged | answered"""
        for (aid, path), uids in by_folder(keys).items():
            rows = [self.store.message(aid, path, u) for u in uids]
            uids = [r["uid"] for r in rows if r and bool(r[column]) != bool(value)]
            if not uids:
                continue
            self.store.set_flag(aid, path, uids, column, value)
            self.touched(aid, path, uids)
            if column == "seen":
                self.store.adjust_counts(aid, path, unread=-len(uids) if value else len(uids))
                self.emit("folders", aid)
            self.emit("messages", aid, path)
            there = [u for u in uids if u > 0]
            if there:
                self.store.add_op(aid, path, column, there, value=1 if value else 0)
                self.flush_ops(aid)

    def mark_all_read(self, account_id, path):
        """The whole folder, also the older messages that aren't on this computer."""
        f = self.store.folder(account_id, path)
        if not f:
            return 0
        uids = [u for u, marks in self.store.flags(account_id, path).items() if not marks[0]]
        n = max(len(uids), f["unread"] or 0)
        if not n:
            return 0
        self.store.set_flag(account_id, path, uids, "seen", True)
        self.touched(account_id, path, uids)
        self.store.update_folder(account_id, path, unread=0)
        self.store.add_op(account_id, path, "all-seen", uids, value=f["uidnext"] or 0)
        self.emit("messages", account_id, path)
        self.emit("folders", account_id)
        self.flush_ops(account_id)
        return n

    # ------------------------------------------------------------ moving and deleting
    def _special_dest(self, account_id, special):
        """The folder's path, or a note for the front line to make one: "\\trash"."""
        found = self.store.special_folder(account_id, special)
        if not found and special == "archive":
            found = self.store.special_folder(account_id, "all")
        return found or "\\" + special

    def _send_off(self, ticket, aid, path, uids, kind, dest):
        rows = [r for r in (self.store.message(aid, path, u) for u in uids) if r and not r["hidden"]]
        if not rows:
            return
        uids = [r["uid"] for r in rows]
        unread = sum(1 for r in rows if not r["seen"])
        local = [u for u in uids if u < 0]
        if local:                                  # a draft the server never saw
            self.store.delete_uids(aid, path, local)
            for d in self.store.local_drafts():
                row = d["meta"].get("row")
                if d["account"] == aid and row and row[0] == path and row[1] in local:
                    self.store.drop_local_draft(d["id"])
            uids = [u for u in uids if u > 0]
        if uids:
            self.store.hide(aid, path, uids)
            op = self.store.add_op(aid, path, kind, uids, dest=dest)
            ticket.parts.append(Part(op, aid, path, uids, dest, rows))
        self.store.adjust_counts(aid, path, unread=-unread, total=-len(rows))
        if dest and not dest.startswith("\\"):
            self.store.adjust_counts(aid, dest, unread=unread, total=len(uids))
        self.emit("messages", aid, path)
        self.emit("folders", aid)
        self.flush_ops(aid)

    def move(self, keys, dest, what="move"):
        """To a folder of the same mailbox. Returns a Ticket for undo()."""
        t = Ticket(what)
        for (aid, path), uids in by_folder(keys).items():
            to = self._special_dest(aid, dest[1:]) if dest.startswith("\\") else dest
            if to != path:
                self._send_off(t, aid, path, uids, "move", to)
        return t

    def archive(self, keys):
        return self.move(keys, "\\archive", "archive")

    def delete(self, keys):
        """To Trash. Messages that are in Trash already are deleted for good."""
        t = Ticket("trash")
        for (aid, path), uids in by_folder(keys).items():
            trash = self._special_dest(aid, "trash")
            if trash == path:
                self._send_off(t, aid, path, uids, "delete", None)
                t.what = "gone"
            else:
                self._send_off(t, aid, path, uids, "move", trash)
        return t

    def delete_for_good(self, keys):
        t = Ticket("gone")
        for (aid, path), uids in by_folder(keys).items():
            self._send_off(t, aid, path, uids, "delete", None)
        return t

    def empty_folder(self, account_id, path):
        """Everything in Trash or Junk, for good. Mail that arrives after this click stays."""
        f = self.store.folder(account_id, path)
        if not f:
            return
        uids = list(self.store.flags(account_id, path))
        self.store.hide(account_id, path, uids)
        self.store.add_op(account_id, path, "empty", uids, value=f["uidnext"] or 0)
        self.store.set_counts(account_id, path, 0, 0)
        self.emit("messages", account_id, path)
        self.emit("folders", account_id)
        self.flush_ops(account_id)

    def report_spam(self, keys, learn=True):
        if learn:
            for aid, path, uid in keys:
                try:
                    self.learn_spam(aid, path, uid, "spam")
                except Exception as e:
                    print("spam lesson:", e)
        return self.move(keys, "\\junk", "junk")

    def not_spam(self, keys):
        """Not junk: learn it's real, trust the sender and move it back to the Inbox."""
        for aid, path, uid in keys:
            self.learn_spam(aid, path, uid, "ham")
        return self.move(keys, "INBOX", "inbox")

    # ------------------------------------------------------------ undo
    def undo(self, ticket, callback=None):
        """Bring messages back, whether the server has moved them already or not."""
        if ticket.used:
            return
        ticket.used = True
        for part in ticket.parts:
            if ticket.what == "junk":
                for r in part.rows:
                    fresh = self.store.message(part.account, part.folder, r["uid"]) or r
                    if self.spam.unlearn(fresh, fresh.get("snippet") or ""):
                        self.store.set_spam(part.account, part.folder, r["uid"], None)
            with self._op_lock:
                waiting = part.op not in self._running and self.store.drop_op(part.op)
            unread = sum(1 for r in part.rows if not r["seen"])
            if waiting:
                self.store.hide(part.account, part.folder, part.uids, on=False)
                self.store.adjust_counts(part.account, part.folder, unread=unread, total=len(part.uids))
                if part.dest and not part.dest.startswith("\\"):
                    self.store.adjust_counts(part.account, part.dest, unread=-unread, total=-len(part.uids))
                self.emit("messages", part.account, part.folder)
                self.emit("folders", part.account)
                if callback:
                    self.dispatch(callback, None, None)
                continue
            b = self.boxes.get(part.account)
            if b:
                b.submit(1, self._job_undo, part, callback=callback)
            elif callback:
                self.dispatch(callback, None, MailError("This mailbox is switched off."))

    def _job_undo(self, conn, part):
        if part.dest is None:
            raise MailError("These messages were deleted for good, so they can't come back.")
        dest, went = self._went.get(part.op, (part.dest, {}))
        if dest.startswith("\\"):
            dest = self._special_path(conn, part.account, dest[1:])
        there = [went[u] for u in part.uids if u in went]
        conn.select(dest, force=True)
        if len(there) < len(part.uids):
            # the server didn't say where they went: look for them by their own number, the Message-ID
            for r in part.rows:
                if r["uid"] in went:
                    continue
                found = conn.find_msgid(r["msgid"])
                if found:
                    there.append(found[-1])
        there = sorted(set(there))
        if not there:
            raise MailError("Couldn't find the message to bring it back. Look in "
                            f"{(self.store.folder(part.account, dest) or {}).get('name') or dest}.")
        back = conn.move(there, part.folder)
        self._rows_went(part.account, dest, there, part.folder, back)
        self._job_sync(conn, part.account, part.folder)
        self.emit("messages", part.account, part.folder)
        self.emit("folders", part.account)

    # ------------------------------------------------------------ carrying it out on the server
    def flush_ops(self, account_id):
        b = self.boxes.get(account_id)
        if b:
            b.submit(1, self._job_ops, account_id, key="ops", routine=True)

    def _rows_went(self, account_id, path, uids, dest, mapping):
        """The server has moved these. Where it told us their new numbers, our copies move along."""
        self.left_for_good(account_id, path, uids)
        known = {u: mapping[u] for u in uids if u in (mapping or {})}
        with self._guard:
            gone = self._left.get((account_id, dest))
            if gone:
                gone.difference_update(known.values())
        for u in uids:
            self.forget_open((account_id, path, u))
        if known:
            self.store.move_rows(account_id, path, known, dest)
        self.store.delete_uids(account_id, path, [u for u in uids if u not in known])
        self.emit("messages", account_id, dest)
        if self.store.folder(account_id, dest):
            self.sync_folder(account_id, dest)

    def _job_ops(self, conn, account_id):
        while True:
            with self._op_lock:
                todo = self.store.ops(account_id)
                if not todo:
                    return
                group = [todo[0]]
                for op in todo[1:]:
                    a, b = group[0], op
                    if a["kind"] in ("all-seen", "empty") or a["stage"] or b["stage"] or \
                            any(a[k] != b[k] for k in ("folder", "uidvalidity", "kind", "dest", "value")):
                        break
                    group.append(op)
                self._running = {op["id"] for op in group}
            try:
                self._carry_out(conn, account_id, group)
            except Refused as e:
                self._op_refused(account_id, group, e)
            except Exception:
                for op in group:
                    self.store.update_op(op["id"], tries=(op["tries"] or 0) + 1)
                with self._op_lock:
                    self._running = set()
                raise
            for op in group:
                self.store.drop_op(op["id"])
            with self._op_lock:
                self._running = set()

    def _carry_out(self, conn, account_id, group):
        op = group[0]
        path, kind, dest = op["folder"], op["kind"], op["dest"]
        uids = sorted({u for o in group for u in o["uids"] if u > 0})
        sel = conn.select(path, force=kind in ("all-seen", "empty"), uids=uids)
        valid = sel.uidvalidity if sel else (self.store.folder(account_id, path) or {}).get("uidvalidity")
        if op["uidvalidity"] and valid and op["uidvalidity"] != valid:
            return                             # the server numbered everything afresh: these numbers mean nothing now
        if kind in FLAGS:
            conn.store_flag(uids, FLAGS[kind], bool(op["value"]))
            self.touched(account_id, path, uids)
        elif kind == "all-seen":
            unseen = [u for u in conn.uid_search("UNSEEN") if not op["value"] or u < op["value"]]
            if unseen:
                conn.store_flag(unseen, FLAGS["seen"], True)
            self.touched(account_id, path, uids)
        elif kind == "delete":
            conn.expunge(uids)
            self.left_for_good(account_id, path, uids)
            self.store.delete_uids(account_id, path, uids)
        elif kind == "empty":
            there = [u for u in conn.uid_search("ALL") if not op["value"] or u < op["value"]]
            if there:
                conn.expunge(there)
            self.left_for_good(account_id, path, there)
            self.store.delete_uids(account_id, path, set(there) | set(uids))
            self.sync_folder(account_id, path)
        elif kind == "move":
            if dest.startswith("\\"):
                dest = self._special_path(conn, account_id, dest[1:])
                for o in group:
                    self.store.update_op(o["id"], dest=dest)
                conn.select(path, uids=uids)
            if dest == path:
                self.store.hide(account_id, path, uids, on=False)
                return
            went = self._move(conn, account_id, group, path, uids, dest)
            for o in group:
                self._went[o["id"]] = (dest, {u: went[u] for u in o["uids"] if u in went})
            while len(self._went) > 200:
                self._went.pop(next(iter(self._went)))
            self._rows_went(account_id, path, uids, dest, went)

    def _move(self, conn, account_id, group, path, uids, dest):
        """Move, also when an earlier try broke off half-way: never two copies, never none."""
        stage = max(o["stage"] or 0 for o in group)

        def note(n):
            for o in group:
                self.store.update_op(o["id"], stage=n)

        def attempt(fn):
            try:
                return fn()
            except Refused as e:
                if e.code != "TRYCREATE" and "exist" not in str(e).lower():
                    raise
                conn.create(dest)
                self._job_folders(conn, account_id)
                conn.select(path, force=True)
                return fn()
        if "MOVE" in conn.caps:
            return attempt(lambda: conn.move(uids, dest))
        went = {}
        if stage < 2:
            left = uids
            if stage == 1:
                # the line broke while copying: see what made it across
                conn.select(dest, force=True)
                there = {u for u in uids
                         if conn.find_msgid((self.store.message(account_id, path, u) or {}).get("msgid"))}
                left = [u for u in uids if u not in there]
                conn.select(path, force=True)
            note(1)
            if left:
                went = attempt(lambda: conn.copy(left, dest))
            note(2)
        conn.expunge(uids)
        return went

    def _op_refused(self, account_id, group, error):
        op = group[0]
        path = op["folder"]
        uids = sorted({u for o in group for u in o["uids"]})
        if op["kind"] in ("move", "delete", "empty"):
            self.store.hide(account_id, path, uids, on=False)
            what = {"move": "move the mail", "delete": "delete the mail", "empty": "empty the folder"}[op["kind"]]
        else:
            what = "mark the mail"
            with self._guard:
                for u in uids:
                    self._mine.get((account_id, path), {}).pop(u, None)
        self.sync_folder(account_id, path, deep=True)
        self.emit("messages", account_id, path)
        self.emit("error", account_id, f"The server wouldn't {what}. {error}")

    # ------------------------------------------------------------ remind me later
    def remind(self, keys, when):
        """Out of the Inbox until `when`, then back at the top. Only on this computer."""
        for aid, path, uid in keys:
            r = self.store.message(aid, path, uid)
            if r:
                self.store.remind(aid, path, uid, r["msgid"], when)
                self.emit("messages", aid, path)
                self._recount(aid, path)
                self.emit("folders", aid)
        self.emit("reminders")

    def stop_reminder(self, keys, back_on_top=False):
        for aid, path, uid in keys:
            if self.store.unremind(aid, path, uid, woke=time.time() if back_on_top else None):
                self._recount(aid, path)
                self.emit("messages", aid, path)
                self.emit("folders", aid)
        self.emit("reminders")

    def reminder_tick(self, now):
        due = self.store.reminders(due_before=now)
        for _when, r in due:
            self.stop_reminder([(r["account"], r["folder"], r["uid"])], back_on_top=True)
        if due:
            self.emit("reminder", [r for _, r in due])

    # ------------------------------------------------------------ folders
    def _folder_job(self, account_id, job, callback):
        b = self.boxes.get(account_id)
        if b:
            b.submit(1, job, callback=callback)
        elif callback:
            self.dispatch(callback, None, MailError("This mailbox is switched off."))

    @staticmethod
    def check_folder_name(name, delim):
        """None when fine, otherwise what's wrong with it."""
        n = (name or "").strip()
        if not n:
            return "Type a name first."
        if delim and delim in n:
            return f"A folder name can't have “{delim}” in it on this mail server."
        if any(ord(c) < 32 for c in n) or any(c in n for c in "*%\\\""):
            return "Please use letters, numbers and spaces."
        if len(n) > 60:
            return "That's a bit long. Use 60 letters or less."
        return None

    def make_folder(self, account_id, name, parent=None, callback=None):
        """callback(path, error)"""
        folders = self.store.folders(account_id)
        delim = next((f["delim"] for f in folders if f["delim"]), "/")
        dest = f"{parent}{delim}{name.strip()}" if parent else self._new_path(account_id, name.strip())

        def job(conn):
            conn.create(dest)
            self._job_folders(conn, account_id)
            return dest
        self._folder_job(account_id, job, callback)

    def rename_folder(self, account_id, path, name, callback=None):
        delim = (self.store.folder(account_id, path) or {}).get("delim") or ""
        head = path.rpartition(delim)[0] if delim and delim in path else ""
        dest = f"{head}{delim}{name.strip()}" if head else name.strip()

        def job(conn):
            if conn.selected == path:
                conn.select("INBOX")
            conn.rename(path, dest)
            self.store.rename_folder(account_id, path, dest, delim)
            self._job_folders(conn, account_id)
            self.emit("folder-renamed", account_id, path, dest)
            return dest
        self._folder_job(account_id, job, callback)

    def delete_folder(self, account_id, path, callback=None):
        """The folder goes; what's in it goes to Trash first."""
        def job(conn):
            sel = conn.select(path, force=True)
            if sel.exists:
                trash = self._special_path(conn, account_id, "trash")
                conn.select(path, force=True)
                uids = conn.uid_search("ALL")
                self._rows_went(account_id, path, uids, trash, conn.move(uids, trash))
                if conn.select(path, force=True).exists:
                    raise MailError("New mail just arrived in this folder, so DadsFam Mail left it alone.")
            conn.select("INBOX")
            conn.remove_folder(path)
            self._job_folders(conn, account_id)
            return path
        self._folder_job(account_id, job, callback)
