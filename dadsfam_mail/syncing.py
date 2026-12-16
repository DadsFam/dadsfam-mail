"""Getting mail from the server: folders, counts, new messages, changes, rules and spam checks.

A check asks the server as little as possible. Servers that number their changes (CONDSTORE) answer
"nothing new" in a single step; others are asked for the marks of the messages we hold.

What you did a moment ago always wins over what a check brings back: a message you just read can't
jump back to unread because the server's answer was already on its way.
"""
import json
import threading
import time
import traceback

from . import imapproto as ip
from . import mime
from .errors import MailError
from .imapconn import Refused, chunks

FIRST_SYNC = 300
OLDER_BATCH = 200
AHEAD = 30                # newest messages of the Inbox that are downloaded before you open them
AHEAD_SIZE = 600_000      # ...unless they are bigger than this
FULL_EVERY = 6 * 3600     # now and then compare everything, whatever the change numbers say
FOLDERS_EVERY = 3600      # seconds between looks at the list of folders
SETTINGS_EVERY = 5 * 60   # seconds between checks for rules changed on other computers
SETTINGS_DELAY = 3        # seconds after a change here before it is shared


class Syncing:
    def __init__(self):
        self._guard = threading.RLock()
        self._mine = {}                # (account, folder) -> {uid: when you last changed its marks}
        self._left = {}                # (account, folder) -> numbers of messages that left for good
        self._settings_timer = None
        self._settings_lock = threading.Lock()

    # ------------------------------------------------------------ asking for a check
    def refresh_all(self):
        for aid in list(self.boxes):
            self.check_account(aid)

    def check_account(self, account_id, first=False):
        b = self.boxes.get(account_id)
        if b:
            b.routine(2, self._job_check, account_id, first, key="check")

    def sync_folder(self, account_id, path, deep=False):
        b = self.boxes.get(account_id)
        if b:
            b.back.submit(1, self._job_sync, account_id, path, deep, key=f"sync:{path}", routine=True)

    def open_this(self, account_id, path):
        """A folder came on screen: look at it now, and again with every check."""
        self.open_folder = (account_id, path)
        self.sync_folder(account_id, path)

    def load_older(self, account_id, path, callback=None):
        b = self.boxes.get(account_id)
        if b:
            b.submit(2, self._job_older, account_id, path, key=f"older:{path}", callback=callback)
        elif callback:
            self.dispatch(callback, 0, MailError("This mailbox is switched off."))

    def has_older(self, account_id, path):
        """Does the server hold messages from before the ones we have?"""
        f = self.store.folder(account_id, path)
        if not f or f["on_server"] is None:
            return False
        held = len(self.store.uids(account_id, path))
        return (f["on_server"] or 0) > held and (f["floor"] or 0) > 1

    # ------------------------------------------------------------ the regular check
    def _job_check(self, conn, account_id, first=False):
        b = self.boxes.get(account_id)
        if b is None:
            return
        b.working += 1
        self.emit("status", account_id)
        try:
            counts = None
            if first or not self.store.folders(account_id) or time.time() - b.folders_at > FOLDERS_EVERY:
                counts = self._job_folders(conn, account_id)
            self._job_sync(conn, account_id, "INBOX")
            b.checked_at = time.time()
            self.emit("status", account_id)
            if self.store.op_count(account_id):
                self.flush_ops(account_id)             # left over from a time without internet
            if first:
                self.push_drafts(account_id)
            op = self.open_folder
            if op and op[0] == account_id and op[1] and op[1] != "INBOX":
                self._quietly(self._job_sync, conn, account_id, op[1])
            # your own replies, so conversations show both sides
            sent = self.store.special_folder(account_id, "sent")
            if sent and sent != "INBOX" and (not op or op[1] != sent):
                self._quietly(self._job_sync, conn, account_id, sent)
            self._quietly(self._job_counts, conn, account_id, counts)
            b.checked_at = time.time()
        finally:
            b.working -= 1
            self.emit("status", account_id)
        if self.config.get("sync_rules") and (first or time.time() - b.settings_ran > SETTINGS_EVERY):
            b.routine(5, self._job_settings, account_id, key="settings")
        self._plan_ahead(account_id)

    @staticmethod
    def _quietly(fn, *args):
        """One folder the server won't open doesn't spoil the check of the rest."""
        try:
            return fn(*args)
        except Refused as e:
            print("skipped:", e)

    def _job_folders(self, conn, account_id):
        """The list of folders. Returns their counts too when the server gives them along."""
        counts = None
        if "LIST-STATUS" in conn.caps and "SPECIAL-USE" in conn.caps and "LIST-EXTENDED" in conn.caps:
            try:
                folders, counts = conn.list_with_counts()
                if not folders:
                    folders = conn.list_folders()
            except Refused:
                folders = conn.list_folders()
        else:
            folders = conn.list_folders()
        self.store.set_folders(account_id, folders)
        b = self.boxes.get(account_id)
        if b:
            b.folders_at = time.time()
        self.emit("folders", account_id)
        return counts

    def _job_counts(self, conn, account_id, counts=None):
        folders = [f for f in self.store.folders(account_id) if f["selectable"]]
        if counts is None:
            counts = conn.statuses([f["path"] for f in folders if f["path"] != conn.selected])
        busy = {op["folder"] for op in self.store.ops(account_id)} | \
               {op["dest"] for op in self.store.ops(account_id) if op["dest"]}
        changed = False
        for f in folders:
            if f["path"] not in counts or f["path"] in busy or f["path"] == "INBOX":
                continue
            unread, total = counts[f["path"]]
            if f["synced_at"] and (total != f["on_server"] or unread != f["unread"]):
                # a folder you use, and another program or a rule on the server put something in it
                self.sync_folder(account_id, f["path"])
            if (unread, total) != (f["unread"], f["total"]):
                self.store.set_counts(account_id, f["path"], unread, total)
                changed = True
        if changed:
            self.emit("folders", account_id)

    # ------------------------------------------------------------ what you did versus what the server says
    def touched(self, account_id, path, uids):
        now = time.monotonic()
        with self._guard:
            mine = self._mine.setdefault((account_id, path), {})
            for u in uids:
                mine[u] = now
            if len(mine) > 20000:
                for u in sorted(mine, key=mine.get)[:10000]:
                    del mine[u]

    def left_for_good(self, account_id, path, uids):
        with self._guard:
            self._left.setdefault((account_id, path), set()).update(uids)

    def _yours(self, account_id, path, since):
        """(messages whose marks must stay as they are here, messages that must not come back)"""
        waiting = set()
        for op in self.store.ops(account_id):
            if op["folder"] == path and op["kind"] in ("seen", "flagged", "answered", "all-seen"):
                waiting.update(op["uids"])
        with self._guard:
            mine = {u for u, t in self._mine.get((account_id, path), {}).items() if t >= since}
            return waiting | mine, set(self._left.get((account_id, path), ()))

    def _add_rows(self, account_id, path, rows):
        _, left = self._yours(account_id, path, time.monotonic())
        rows = [r for r in rows if r["uid"] not in left]
        for r in rows:
            r["account"], r["folder"] = account_id, path
        f = self.store.folder(account_id, path) or {}
        self.store.upsert_messages(rows, sent=f.get("special") == "sent")
        return rows

    # ------------------------------------------------------------ one folder
    def _job_sync(self, conn, account_id, path, deep=False):
        st = self.store.folder(account_id, path)
        if not st:
            if not self.store.folders(account_id):
                self._job_folders(conn, account_id)
                st = self.store.folder(account_id, path)
            if not st:
                return False
        started = time.monotonic()
        sel = conn.select(path, force=True)
        if st["uidvalidity"] and sel.uidvalidity and st["uidvalidity"] != sel.uidvalidity:
            # the server numbered everything afresh: what we hold no longer matches
            self.store.clear_folder(account_id, path)
            with self._guard:
                self._mine.pop((account_id, path), None)
                self._left.pop((account_id, path), None)
            st = self.store.folder(account_id, path)
        first = st["uidnext"] is None
        held = self.store.flags(account_id, path)
        if first and held and st["uidvalidity"]:      # a mailbox brought along from before 2.0
            st["uidnext"] = max(held) + 1
            st["floor"] = st["floor"] or min(held)
            first, deep = False, True
        full = deep or time.time() - (st["full_at"] or 0) > FULL_EVERY
        if not first and not full and sel.modseq and sel.modseq == st["modseq"] \
                and sel.uidnext == st["uidnext"] and sel.exists == st["on_server"]:
            return False                        # nothing happened since the last look
        new_rows, changed = [], False

        # 1. new messages
        if sel.exists == 0:
            want = []
        elif first:
            low = max(1, sel.exists - FIRST_SYNC + 1)
            want = sorted(conn.fetch_flags_by_place(low))
        elif sel.uidnext and sel.uidnext <= st["uidnext"]:
            want = []
        else:
            want = [u for u in conn.uid_search("UID", f"{st['uidnext']}:*") if u >= st["uidnext"]]
        fetch = [u for u in want if u not in held]
        if fetch:
            def show(part):
                rows = self._add_rows(account_id, path, part)
                if first:
                    self.emit("messages", account_id, path)      # fill the list as it comes in
                new_rows.extend(rows)
            conn.fetch_headers(fetch, on_part=show)
            changed = True

        # 2. what changed or went away among the messages we had
        floor = st["floor"] if not first else (min(want) if want else 1)
        if held and not first:
            changed |= self._catch_up(conn, account_id, path, st, sel, held, len(want), full, started)

        # 3. the numbers
        unread = total = 0
        if sel.exists:
            mine, left = self._yours(account_id, path, started)
            now_held = self.store.flags(account_id, path)
            elsewhere = [u for u in conn.uid_search("UNSEEN") if u not in now_held and u not in left]
            unread = self.store.visible_counts(account_id, path)[0] + len(elsewhere)
            total = max(0, sel.exists - sum(1 for f in now_held.values() if f[3]))
        if (unread, total) != (st["unread"], st["total"]):
            self.emit("folders", account_id)
        nxt = sel.uidnext or (max([0, *want, *held]) + 1)
        self.store.update_folder(account_id, path, uidvalidity=sel.uidvalidity, uidnext=nxt, modseq=sel.modseq,
                                 on_server=sel.exists, floor=floor, unread=unread, total=total,
                                 synced_at=int(time.time()),
                                 **({"full_at": int(time.time())} if full or first else {}))
        if changed or first:
            self.emit("messages", account_id, path)

        # 4. rules, the spam check and the notification
        if new_rows and path == "INBOX":
            self._new_inbox_mail(conn, account_id, path, new_rows, first)
        return changed

    def _catch_up(self, conn, account_id, path, st, sel, held, n_new, full, started):
        """Marks set elsewhere, and messages that were moved or deleted elsewhere."""
        changed = False
        by_number = bool(sel.modseq and st["modseq"] and not full)
        floor = st["floor"] or min(held)
        stray = [u for u in held if u < floor]       # older messages that a search brought in
        if by_number:
            flags = conn.fetch_flags("1:*", since=st["modseq"]) if sel.modseq != st["modseq"] else {}
            gone = set()
            if sel.exists != (st["on_server"] or 0) + n_new:
                there = set(conn.uid_search("UID", f"{floor}:*"))
                for part in chunks(stray, 400):
                    from .imapconn import uidset
                    there.update(conn.uid_search("UID", uidset(part)))
                gone = set(held) - there
        else:
            flags = conn.fetch_flags(f"{floor}:*")
            for part in chunks(stray, 400):
                from .imapconn import uidset
                flags.update(conn.fetch_flags(uidset(part)))
            gone = set(held) - set(flags)
        keep, _ = self._yours(account_id, path, started)
        if gone:
            self.store.delete_uids(account_id, path, gone)
            changed = any(not held[u][3] for u in gone)
        rows = []
        for u, f in flags.items():
            old = held.get(u)
            if old is None or u in gone or u in keep:
                continue
            new = (int("\\Seen" in f), int("\\Flagged" in f), int("\\Answered" in f))
            if new != tuple(old[:3]):
                rows.append((*new, u))
        if rows:
            self.store.update_flags(account_id, path, rows)
            changed = True
        return changed

    def _new_inbox_mail(self, conn, account_id, path, rows, first):
        had_mail_before = not first
        if had_mail_before or self._has_rules():
            rows = self._apply_rules(conn, account_id, path, rows)
        if not rows:
            return
        if first:
            if self.spam.enabled():
                # first look at this Inbox: mark spam that's already there, move nothing
                self.spam.submit(account_id, path, sorted(rows, key=lambda r: -(r.get("date") or 0))[:100],
                                 initial=True)
            return
        fresh = [r for r in rows if not r["seen"]]

        def notify(left, aid=account_id):
            left = [r for r in left if not r["seen"]]
            if left:
                self.emit("new-mail", aid, left)
        if self.spam.enabled():
            self.spam.submit(account_id, path, rows, notify=notify if fresh else None)
        elif fresh:
            self.emit("new-mail", account_id, fresh)

    def _plan_ahead(self, account_id):
        """Have the newest Inbox messages ready before you open them."""
        if not self.config.get("download_ahead"):
            return
        have = self.store.has_bodies(account_id, "INBOX")
        for r in self.store.list_messages(account_id, "INBOX", limit=AHEAD):
            if r["uid"] > 0 and r["uid"] not in have and (r["size"] or 0) < AHEAD_SIZE:
                b = self.boxes.get(account_id)
                if b:
                    key = (account_id, "INBOX", r["uid"])
                    b.back.submit(7, self._job_ahead, key, key=("ahead", key), routine=True)

    def _job_older(self, conn, account_id, path):
        conn.select(path, force=True)
        st = self.store.folder(account_id, path)
        floor = (st or {}).get("floor")
        if not floor or floor <= 1:
            return 0
        sel_exists = st["on_server"] or 0
        newer = len([u for u in conn.uid_search("UID", f"{floor}:*") if u >= floor])
        older = max(0, conn.exists_now(sel_exists) - newer)
        if not older:
            self.store.update_folder(account_id, path, floor=1)
            return 0
        low = max(1, older - OLDER_BATCH + 1)
        uids = sorted(u for u in conn.fetch_flags_by_place(low, older) if u < floor)
        if not uids:
            return 0
        have = set(self.store.uids(account_id, path))
        rows = conn.fetch_headers([u for u in uids if u not in have])
        self._add_rows(account_id, path, rows)
        self.store.update_folder(account_id, path, floor=1 if low == 1 else uids[0])
        self.emit("messages", account_id, path)
        return len(uids)

    # ------------------------------------------------------------ rules shared between computers
    def _local_rules_changed(self, _key):
        """Rules or blocked senders were changed on this computer: share them soon
        (a few seconds later, so a burst of clicks is written once)."""
        if not self.config.get("sync_rules"):
            return
        with self._settings_lock:
            if self._settings_timer:
                self._settings_timer.cancel()
            self._settings_timer = threading.Timer(SETTINGS_DELAY, self.share_rules_now)
            self._settings_timer.daemon = True
            self._settings_timer.start()

    def share_rules_now(self, except_account=None, callback=None):
        for aid, b in list(self.boxes.items()):
            if aid != except_account:
                b.back.submit(4, self._job_settings, aid, key="settings", callback=callback)

    def _on_main(self, fn, timeout=20):
        """Run fn on the main thread (where the windows change settings) and wait for it."""
        box, done = [], threading.Event()

        def run():
            try:
                box.append(fn())
            finally:
                done.set()
        self.dispatch(run)
        if not done.wait(timeout) or not box:
            return None
        return box[0]

    def _merge_shared(self, account_id, parsed):
        """Main thread: take in what the mailbox holds, then say what it should hold."""
        from . import settingssync as S
        if not self.config.account(account_id):
            return None
        ids = {a.id for a in self.config.accounts}
        changes = S.merge(self.config.settings, account_id, parsed, ids)
        if changes:
            seen_before = S.visible(self.config.settings)
            self.config.set_many(changes)
            if S.visible(self.config.settings) == seen_before:
                changes = None          # only bookkeeping changed; nothing to tell anyone
        if changes:
            for fn in list(self.listeners.get("rules-synced", [])):
                self._guarded(fn, (account_id,))
            # other mailboxes on this computer may need the news too
            self.share_rules_now(except_account=account_id)
        return S.payload_for(self.config.settings, account_id, parsed)

    def _new_path(self, account_id, name):
        """Where a new top folder goes on this server (cPanel keeps everything under INBOX)."""
        inbox = next((f for f in self.store.folders(account_id) if f["special"] == "inbox"), None)
        delim = (inbox or {}).get("delim") or "/"
        return f"INBOX{delim}{name}" if delim == "." else name

    def _settings_folder(self, conn, account_id):
        from .settingssync import FOLDER_NAME
        if conn.settings_path is None:
            self._job_folders(conn, account_id)
        if conn.settings_path:
            return conn.settings_path
        dest = self._new_path(account_id, FOLDER_NAME)
        try:
            conn.create(dest)
        except Refused:
            pass
        try:
            conn.imap.unsubscribe(ip.quote_mailbox(dest))   # keep it out of other mail apps' lists
        except Exception:
            pass
        conn.settings_path = dest
        return dest

    def _job_settings(self, conn, account_id):
        from . import settingssync as S
        b = self.boxes.get(account_id)
        if b:
            b.settings_ran = time.time()
        acc = self.config.account(account_id)
        if not acc or not self.config.get("sync_rules"):
            return None
        path = self._settings_folder(conn, account_id)
        try:
            sel = conn.select(path, force=True)
        except Refused:
            return None
        uids = conn.uid_search("ALL")[-20:] if sel.exists else []
        parsed, ours = [], []
        for uid in uids:
            try:
                p = S.parse_payload(conn.fetch_body(uid))
            except Refused:
                p = None
            if p is not None:
                parsed.append(p)
                ours.append(uid)
        payload = self._on_main(lambda: self._merge_shared(account_id, parsed))
        if payload is None:
            return None
        if len(ours) == 1 and S.same(payload, parsed[0]):
            return "same"
        conn.append(path, S.build_message(payload, acc.email), flags=r"(\Seen)")
        if ours:
            conn.select(path, force=True)
            trash = self.store.special_folder(account_id, "trash")
            if "gmail" in (acc.imap_host or "").lower() and trash:
                conn.move(ours, trash)     # Gmail keeps "deleted" mail in All Mail otherwise
            else:
                conn.expunge(ours)
        return "written"

    # ------------------------------------------------------------ rules and blocked senders
    def _has_rules(self):
        return bool(self.config.get("rules")) or bool(self.config.get("blocked_senders"))

    def _special_path(self, conn, account_id, special):
        """Path of the Junk, Archive, Trash or Drafts folder, creating one if the server has none."""
        found = self.store.special_folder(account_id, special)
        if special == "archive" and not found:
            found = self.store.special_folder(account_id, "all")
        if found:
            return found
        name = {"junk": "Junk", "archive": "Archive", "trash": "Trash", "drafts": "Drafts", "sent": "Sent"}[special]
        dest = self._new_path(account_id, name)
        try:
            conn.create(dest)
        except Refused:
            pass
        self._job_folders(conn, account_id)
        return self.store.special_folder(account_id, special) or dest

    def _rule_folder(self, conn, account_id, want):
        """A rule's folder in this mailbox: the exact path, or a folder with that name,
        or a new folder with that name (so one rule works in every mailbox)."""
        if self.store.folder(account_id, want):
            return want
        folders = self.store.folders(account_id)
        # a path written with "/" (as Evolution does) in a mailbox that uses "." between folders
        delims = {f["delim"] for f in folders if f["delim"]}
        if "/" in want:
            for d in delims - {"/"}:
                alt = want.replace("/", d)
                if self.store.folder(account_id, alt):
                    return alt
                if not alt.upper().startswith("INBOX" + d) and self.store.folder(account_id, f"INBOX{d}{alt}"):
                    return f"INBOX{d}{alt}"
        name = want
        for d in delims | {"/"}:
            if d in name:
                name = name.split(d)[-1]
        low = name.strip().lower()
        for f in folders:
            leaf = f["path"].split(f["delim"])[-1] if f["delim"] else f["path"]
            if f["selectable"] and leaf.lower() == low:
                return f["path"]
        inbox = next((f for f in folders if f["special"] == "inbox"), None)
        delim = (inbox or {}).get("delim") or "/"
        parts = [p for p in want.split("/") if p.strip()] if "/" in want else []
        if len(parts) > 1:
            # a whole path, as Evolution writes it: make the same folders here
            if delim == "." and parts[0].upper() != "INBOX":
                parts = ["INBOX"] + parts
            dest = delim.join(parts)
        else:
            dest = f"INBOX{delim}{name}" if delim == "." else name
        try:
            conn.create(dest)
        except Refused:
            pass
        self._job_folders(conn, account_id)
        return dest

    def _read_for_rules(self, conn, account_id, path, rows, rules):
        """Give the rows the text and header lines that the rules ask about."""
        from . import rules as R
        conn.select(path, uids=[r["uid"] for r in rows])
        if R.needs_body(rules):
            for r in rows:
                if r.get("_body") is not None and r.get("_headers") is not None:
                    continue
                raw = self.store.body(account_id, path, r["uid"])
                if raw is None and (r.get("size") or 0) < 3_000_000:
                    try:
                        raw = conn.fetch_body(r["uid"])
                        if raw:
                            self.store.save_body(account_id, path, r["uid"], raw)
                    except Refused:
                        raw = None
                if raw:
                    try:
                        pm = mime.ParsedMessage(raw)
                        r["_body"] = pm.plain_text() or ""
                        r["_headers"] = [(str(k), mime.decode_str(str(v))) for k, v in pm.msg.raw_items()]
                    except Exception:
                        traceback.print_exc()
        if R.needs_headers(rules):
            todo = {r["uid"]: r for r in rows if r.get("_headers") is None}
            for uid, heads in conn.fetch_all_headers(todo).items():
                if uid in todo:
                    todo[uid]["_headers"] = heads

    def _apply_rules(self, conn, account_id, path, rows):
        """Run blocked senders and rules on rows that are already in the cache.
        Returns the rows that stayed in the folder."""
        from . import rules as R
        rules = R.upgrade_all(self.config.get("rules") or [])
        rules = [r for r in rules if not r.get("account") or r["account"] == account_id]
        blocked = self.config.get("blocked_senders") or []
        if not rules and not blocked:
            return rows
        acc = self.config.account(account_id)
        self._read_for_rules(conn, account_id, path, rows, rules)
        decided = R.plan(rows, account_id, rules, blocked, me=acc.email if acc else "")
        if not decided:
            return rows
        marks, copies, moves = {}, {}, {}
        for uid, acts in decided.items():
            for act in acts:
                if act[0] in ("read", "star"):
                    marks.setdefault(act[0], []).append(uid)
                elif act[0] == "copy":
                    copies.setdefault(act[1], []).append(uid)
                elif act[0] == "move":
                    moves.setdefault(("folder", act[1]), []).append(uid)
                else:
                    moves.setdefault((act[0], ""), []).append(uid)

        def doing(what, fn, *args):
            try:
                return fn(*args)
            except Refused as e:
                self.emit("error", account_id, f"A rule couldn't {what}: {e}")
        for kind, uids in marks.items():
            flag, col = (r"\Seen", "seen") if kind == "read" else (r"\Flagged", "flagged")
            conn.select(path, uids=uids)
            doing("mark mail", conn.store_flag, uids, flag, True)
            self.store.set_flag(account_id, path, uids, col, True)
            self.touched(account_id, path, uids)
        for want, uids in copies.items():
            dest = doing(f"copy mail to {want}", self._rule_folder, conn, account_id, want)
            if dest and dest != path:
                conn.select(path, uids=uids)
                doing(f"copy mail to {dest}", conn.copy, uids, dest)
                self.sync_folder(account_id, dest)
        moved = set()
        for (kind, want), uids in moves.items():
            dest = doing(f"move mail to {want or kind}", self._rule_folder, conn, account_id, want) \
                if kind == "folder" else \
                doing(f"move mail to {kind}", self._special_path, conn, account_id,
                      "trash" if kind == "delete" else kind)
            if not dest or dest == path:
                continue
            conn.select(path, uids=uids)
            went = doing(f"move mail to {dest}", conn.move, uids, dest)
            if went is None:
                continue
            self._rows_went(account_id, path, uids, dest, went)
            moved.update(uids)
        self._recount(account_id, path)
        self.emit("messages", account_id, path)
        self.emit("folders", account_id)
        self.emit("rules-ran", account_id, len(decided))
        out = []
        for r in rows:
            if r["uid"] in moved:
                continue
            if r["uid"] in decided:
                fresh = self.store.message(account_id, path, r["uid"])
                if fresh:
                    r = dict(r, seen=fresh["seen"], flagged=fresh["flagged"])
            out.append(r)
        return out

    def _recount(self, account_id, path):
        """Unread and total after a change, from what we hold (the next check puts it exactly right)."""
        f = self.store.folder(account_id, path)
        if not f:
            return
        unread, held = self.store.visible_counts(account_id, path)
        if not self.has_older(account_id, path):
            self.store.set_counts(account_id, path, unread, held)

    def run_rules(self, account_id, callback=None, only=None):
        """Run your rules on what's in this Inbox now. only: the numbers of the rules to use (blocked senders too when
        it's None). callback((how many messages, [tickets for undo]), error)"""
        from . import rules as R
        b = self.boxes.get(account_id)
        if not b:
            if callback:
                self.dispatch(callback, None, MailError("This mailbox is switched off."))
            return

        def job(conn):
            rules = [r for r in R.upgrade_all(self.config.get("rules") or [])
                     if (not r.get("account") or r["account"] == account_id) and (only is None or r["id"] in only)]
            blocked = (self.config.get("blocked_senders") or []) if only is None else []
            rows = [r for r in self.store.list_messages(account_id, "INBOX") if r["uid"] > 0]
            if not rows or not (rules or blocked):
                return 0, []
            acc = self.config.account(account_id)
            self._read_for_rules(conn, account_id, "INBOX", rows, rules)
            decided = R.plan(rows, account_id, rules, blocked, me=acc.email if acc else "")
            marks, places = {}, {}
            for uid, acts in decided.items():
                for act in acts:
                    if act[0] in ("read", "star"):
                        marks.setdefault("seen" if act[0] == "read" else "flagged", []).append((account_id, "INBOX", uid))
                    elif act[0] == "copy":
                        places.setdefault(("copy", self._rule_folder(conn, account_id, act[1])), []).append(uid)
                    elif act[0] == "move":
                        places.setdefault(("move", self._rule_folder(conn, account_id, act[1])), []).append(uid)
                    else:
                        places.setdefault((act[0], ""), []).append(uid)
            for (kind, dest), uids in places.items():
                if kind == "copy" and dest != "INBOX":
                    conn.select("INBOX", uids=uids)
                    conn.copy(uids, dest)
                    self.sync_folder(account_id, dest)

            def do():
                """The rest goes the same way as your own clicks, so it can be taken back."""
                tickets = []
                for column, keys in marks.items():
                    self.mark(keys, column, True)
                for (kind, dest), uids in places.items():
                    keys = [(account_id, "INBOX", u) for u in uids]
                    if kind != "copy" and dest != "INBOX":
                        tickets.append(self.move(keys, dest or {"junk": "\\junk", "archive": "\\archive", "delete": "\\trash"}[kind],
                                                 {"delete": "trash"}.get(kind, kind)))
                return len(decided), [t for t in tickets if t]
            return self._on_main(do) or (0, [])
        b.submit(3, job, callback=callback)

    # ------------------------------------------------------------ spam checks (results arrive on the main thread)
    def spam_result(self, account_id, path, uid, verdict):
        row = self.store.message(account_id, path, uid)
        if not row or row["hidden"]:
            return
        self.store.set_spam(account_id, path, uid, json.dumps(verdict))
        if verdict.get("auto") and not verdict.get("initial") and self.config.get("spam_move") and path == "INBOX":
            ticket = self.report_spam([(account_id, path, uid)], learn=False)
            self.emit("spam-moved", account_id, row, ticket)
        else:
            self.emit("messages", account_id, path)

    def _text_for(self, account_id, path, uid, row):
        raw = self.store.body(account_id, path, uid)
        if raw:
            try:
                pm = mime.ParsedMessage(raw)
                return (pm.plain_text() or "")[:4000]
            except Exception:
                pass
        return row.get("snippet") or ""

    def learn_spam(self, account_id, path, uid, kind, row=None):
        """Teach your own filter (and your website's Brain, when linked) that this is spam or real."""
        row = row or self.store.message(account_id, path, uid)
        if not row:
            return None
        text = self._text_for(account_id, path, uid, row)
        res = self.spam.learn(row, text, kind)
        old = {}
        try:
            old = json.loads(row.get("spam") or "{}")
        except ValueError:
            pass
        old["taught"] = kind
        if kind == "ham":
            old.update({"label": "clean", "auto": False, "why": ["You said this one is fine."]})
        self.store.set_spam(account_id, path, uid, json.dumps(old))
        return res

    def mark_safe(self, account_id, path, uid):
        """“It's fine”: a message the checks flagged, kept where it is."""
        self.learn_spam(account_id, path, uid, "ham")
        self.emit("messages", account_id, path)

    def check_spam_now(self, account_id, limit=60, callback=None, initial=False):
        """Check recent Inbox mail that hasn't been checked yet."""
        rows = [r for r in self.store.list_messages(account_id, "INBOX", limit=limit) if not r.get("spam")]
        if not self.spam.enabled():
            return 0
        self.spam.submit(account_id, "INBOX", rows, initial=initial,
                         notify=(lambda keep, n=len(rows): callback(n, n - len(keep))) if callback else None)
        return len(rows)

    def seed_spam_filter(self, account_id, callback=None):
        """Teach your own filter from mail already in Junk (spam) and mail from people you write to (real)."""
        b = self.boxes.get(account_id)
        if not b:
            return

        def job(conn):
            junk = self.store.special_folder(account_id, "junk")
            sent = self.store.special_folder(account_id, "sent")
            for p in (junk, sent):
                if p:
                    self._quietly(self._job_sync, conn, account_id, p)
            self.spam.forget_people()
            from .spam import tokens
            n_s = n_h = 0
            for r in (self.store.list_messages(account_id, junk, limit=400) if junk else []):
                self.spam.own.learn(tokens(r["subject"], r["snippet"], r["from_addr"]), "spam")
                n_s += 1
            for r in self.store.list_messages(account_id, "INBOX", limit=1500):
                if n_h >= max(30, n_s * 2):
                    break
                if self.spam.is_friend(r["from_addr"]):
                    self.spam.own.learn(tokens(r["subject"], r["snippet"], r["from_addr"]), "ham")
                    n_h += 1
            return n_s, n_h
        b.back.submit(3, job, callback=callback)
