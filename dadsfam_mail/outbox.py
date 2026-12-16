"""Mail on its way out, and the messages you're still writing.

A message you send goes into the Outbox first and leaves from there. So closing the window, losing the
internet or switching off the computer can't lose it, and Undo works for a few seconds. Each message is in
exactly one state:

    waiting    for its time, or for the internet
    sending    the line to the server is open
    sent       gone; only the copy for your Sent folder still has to be saved
    failed     the server refused it, and said why
    unsure     the line broke at the last moment: it may have gone (see smtp.py)
"""
import re
import threading
import time
import traceback
from email.utils import formatdate

from . import mime, smtp
from .errors import MailError, friendly, temporary
from .imapconn import Refused

WAITS = [20, 60, 120, 300, 600, 900, 1800]        # seconds between tries without internet
GIVE_UP = 3 * 86400
# mail servers that put sent mail in the Sent folder by themselves
FILES_ITSELF = ("gmail.com", "googlemail.com", "office365.com", "outlook.com", "hotmail.com")


def with_date(raw, when=None):
    """The same message with a new Date line."""
    head, gap, body = raw.partition(b"\n\n") if b"\r\n\r\n" not in raw[:200_000] else raw.partition(b"\r\n\r\n")
    line = b"Date: " + formatdate(when, localtime=True).encode()
    new, n = re.subn(rb"(?im)^Date:[^\r\n]*(\r?\n[ \t][^\r\n]*)*", lambda _m: line, head, count=1)
    return (new if n else line + (b"\r\n" if gap == b"\r\n\r\n" else b"\n") + head) + gap + body


def _whole_key(account_id, where):
    """(folder, uid) or (account, folder, uid) as a whole key"""
    return tuple(where) if len(where) == 3 else (account_id, *where)


class Outbox:
    def __init__(self):
        self._sending = {}                 # account -> number of the message being sent
        self._out_lock = threading.RLock()
        self._busy_drafts = set()

    # ------------------------------------------------------------ putting mail in
    def queue_send(self, account, msg, recipients, at=None, answered=None, forwarded=None, draft=None, draft_id=None,
                   people=()):
        """Returns the Outbox number. at: when to send (None: after the moment you get for Undo)."""
        now = time.time()
        if at is None:
            try:
                at = now + max(0, int(self.config.get("undo_send") or 0))
            except (TypeError, ValueError):
                at = now
            later = False
        else:
            later = True
        meta = {"answered": answered, "draft": draft, "later": later, "people": [list(p) for p in people]}
        n = self.store.add_out(account.id, str(msg["Message-ID"] or ""), str(msg["Subject"] or ""), recipients,
                               msg.as_bytes(), at, meta)
        if draft_id:
            self.store.drop_local_draft(draft_id)
        self.emit("outbox")
        self.clock.ring()
        return n

    def cancel_send(self, out_id):
        """Undo: take it out of the Outbox again. Returns the row with the message, or None when it's too late."""
        row = self.store.out(out_id)
        if row and self.store.drop_out(out_id, only_states=("waiting", "failed", "unsure")):
            self.emit("outbox")
            return row
        return None

    def send_now(self, out_id):
        """“Send now” or “Try again”."""
        for state in ("waiting", "failed", "unsure"):
            if self.store.update_out(out_id, only_state=state, state="waiting", send_at=int(time.time()), next_try=0,
                                     tries=0, error="", kind=""):
                break
        self.emit("outbox")
        self.clock.ring()

    def outbox_rows(self):
        """What belongs in the Outbox on screen (a sent message only waits for its copy)."""
        return self.store.outbox(("waiting", "sending", "failed", "unsure"))

    # ------------------------------------------------------------ the clock's side
    def recover_outbox(self):
        """After a crash or power cut: what was being sent?"""
        for r in self.store.outbox(("sending",)):
            if r["kind"] == "handing over":
                self.store.update_out(r["id"], state="unsure", kind="unsure", error=(
                    "DadsFam Mail stopped while this was being sent, so it can't tell whether it went out. "
                    "Look in your Sent folder, or ask the person, before you send it again."))
            else:
                self.store.update_out(r["id"], state="waiting", kind="")

    def outbox_due(self):
        """When the clock must wake for the Outbox."""
        times = [max(r["send_at"] or 0, r["next_try"] or 0) for r in self.store.outbox(("waiting",))
                 if r["account"] not in self._sending]
        return min(times) if times else None

    def outbox_tick(self, now):
        for r in self.store.outbox(("waiting",)):
            if max(r["send_at"] or 0, r["next_try"] or 0) > now:
                continue
            with self._out_lock:
                if r["account"] in self._sending:
                    continue
                account = self.config.account(r["account"])
                if account is None:
                    self.store.update_out(r["id"], state="failed", kind="other",
                                          error="The mailbox this was sent from isn't here any more.")
                    self.emit("outbox")
                    continue
                self._sending[r["account"]] = r["id"]
            threading.Thread(target=self._send_one, args=(account, r["id"]), daemon=True, name="sending").start()
        for r in self.store.outbox(("sent",)):
            b = self.boxes.get(r["account"])
            if b and b.state == "ok" and (r["next_try"] or 0) <= now:
                b.submit(3, self._job_keep_copy, r["id"], key=f"copy:{r['id']}", routine=True)
        for r in self.store.outbox(("unsure",)):
            b = self.boxes.get(r["account"])
            if b and b.state == "ok" and r["tries"] < 3 and (r["next_try"] or 0) <= now:
                self.store.update_out(r["id"], tries=r["tries"] + 1, next_try=int(now + 40))
                b.submit(3, self._job_look_in_sent, r["id"], key=f"unsure:{r['id']}", routine=True)

    def outbox_retry_network(self):
        """The internet is back: don't wait for the next planned try."""
        for r in self.store.outbox(("waiting",)):
            if r["kind"] == "network":
                self.store.update_out(r["id"], only_state="waiting", next_try=0)
        self.clock.ring()

    def _send_one(self, account, out_id):
        try:
            if not self.store.update_out(out_id, only_state="waiting", state="sending", kind="", error=""):
                return
            self.emit("outbox")
            row = self.store.out(out_id)
            if time.time() - (row["created"] or 0) > 900:        # it waited: people must see when it really left
                row["raw"] = with_date(bytes(row["raw"]))
                self.store.update_out(out_id, raw=row["raw"])
            noted, began = [], time.time()

            def progress(done, total):
                if not noted:
                    noted.append(1)
                    self.store.update_out(out_id, kind="handing over")
                self.emit("sending", out_id, done, total)
            try:
                result = smtp.send(account, self.config, bytes(row["raw"]), row["rcpts"], progress=progress)
            except MailError as e:
                self._not_sent(row, e, began)
                return
            except Exception as e:
                traceback.print_exc()
                self._not_sent(row, friendly(e, account.smtp_host), began)
                return
            self._sent(account, row, result)
        finally:
            with self._out_lock:
                self._sending.pop(account.id, None)
            self.emit("outbox")
            self.clock.ring()

    def _not_sent(self, row, error, began):
        out_id, now = row["id"], time.time()
        wait = error.kind in ("network", "busy", "keyring") or temporary(getattr(error, "cause", None))
        if wait and now - (row["created"] or now) < GIVE_UP:
            tries = (row["tries"] or 0) + 1
            pause = WAITS[min(tries, len(WAITS)) - 1] if began >= self.woke_at else 0     # (0: the internet came back in the meantime)
            self.store.update_out(out_id, state="waiting", kind="network" if error.kind == "network" else "later",
                                  error=str(error), tries=tries, next_try=int(now + pause))
            if tries == 1 and pause:
                self.emit("send-waits", self.store.out(out_id), error)
            return
        if error.kind == "unsure":
            self.store.update_out(out_id, state="unsure", kind="unsure", error=str(error), tries=0, next_try=int(now + 5))
        else:
            self.store.update_out(out_id, state="failed", kind=error.kind, error=str(error))
        self.emit("send-failed", self.store.out(out_id), error)

    def _sent(self, account, row, result):
        notes = []
        if result.get("refused"):
            notes.append(smtp.refused_note(result["refused"], account.email))
        if result.get("fixed"):
            try:
                self.config.update_account(account)
            except Exception:
                traceback.print_exc()
            notes.append(f"I fixed your outgoing settings: now {result['fixed'][0]}, port {result['fixed'][1]}")
        self._gone_out(account, row, notes)

    def _gone_out(self, account, row, notes=()):
        """It went: file the copy, tick "answered", clear the draft."""
        meta = row["meta"]
        keeps = account.save_sent and account.enabled
        if keeps:
            self.store.update_out(row["id"], state="sent", kind="", error="", tries=0, next_try=0)
        else:
            self.store.drop_out(row["id"])
        try:
            self.store.wrote_to(meta.get("people") or [("", a) for a in row["rcpts"]])
            self.spam.forget_people()
            if meta.get("answered"):
                self.mark([_whole_key(account.id, meta["answered"])], "answered", True)
            if meta.get("draft"):
                self._drop_draft(*_whole_key(account.id, meta["draft"]))
        except Exception:
            traceback.print_exc()
        sent = self.store.special_folder(account.id, "sent")
        b = self.boxes.get(account.id)
        if keeps and b:
            b.submit(3, self._job_keep_copy, row["id"], key=f"copy:{row['id']}", routine=True)
        elif sent and b:
            self.sync_folder(account.id, sent)
        self.emit("sent", row, list(notes))

    def _job_keep_copy(self, conn, out_id):
        """Put the copy in Sent. A copy that's there already (from a try that broke off) isn't made twice."""
        row = self.store.out(out_id)
        if not row or row["state"] != "sent":
            return
        path = self._special_path(conn, row["account"], "sent")
        tries = row["tries"] or 0
        self.store.update_out(out_id, tries=tries + 1, next_try=int(time.time() + 30))
        try:
            conn.select(path, force=True)
            if not (tries and conn.find_msgid(row["msgid"])):
                conn.append(path, bytes(row["raw"]))
        except Refused as e:
            if tries >= 2:
                self.store.drop_out(out_id)
                self.emit("error", row["account"], f"“{row['subject']}” was sent, but the server wouldn't keep a "
                                                   f"copy in Sent. {e}")
            return
        self.store.drop_out(out_id)
        self._job_sync(conn, row["account"], path)

    def _job_look_in_sent(self, conn, out_id):
        """Not sure whether a message went? Servers like Gmail file what they send, so look there."""
        row = self.store.out(out_id)
        account = self.config.account(row["account"]) if row else None
        path = self.store.special_folder(row["account"], "sent") if row else None
        if not row or row["state"] != "unsure" or not path or not account:
            return
        conn.select(path, force=True)
        if conn.find_msgid(row["msgid"]):
            if self.store.update_out(out_id, only_state="unsure", state="sending"):
                self.store.drop_out(out_id)
                self._gone_out_unsure(account, row)
            return
        if (account.smtp_host or "").lower().endswith(FILES_ITSELF) and row["tries"] >= 2:
            self.store.update_out(out_id, only_state="unsure", error=(
                "The connection broke at the very last moment. Your message isn't in your Sent folder, so it most "
                "likely didn't go out. You can safely try again."))
            self.emit("outbox")

    def _gone_out_unsure(self, account, row):
        copy = dict(row)
        keeps, account.save_sent = account.save_sent, False        # it is in Sent already
        try:
            self._gone_out(account, copy)
        finally:
            account.save_sent = keeps
        self.emit("outbox")

    # ------------------------------------------------------------ drafts
    def autosave(self, draft_id, account_id, raw, meta=None):
        """While you type: kept on this computer, so a crash or power cut loses nothing."""
        self.helper.submit(lambda: self.store.save_local_draft(draft_id, account_id, raw, meta), key=f"draft:{draft_id}")

    def forget_draft(self, draft_id):
        self.helper.forget(f"draft:{draft_id}")
        self.store.drop_local_draft(draft_id)

    def keep_draft(self, draft_id, account_id, raw, replace=None, callback=None):
        """You closed a message without sending it: it goes to the Drafts folder, now or when there's internet.
        replace: (folder, uid) of the draft it was opened from. callback(error or None)."""
        self.helper.forget(f"draft:{draft_id}")
        folder = self.store.special_folder(account_id, "drafts")
        row = None
        if folder:
            try:
                pm = mime.ParsedMessage(raw)
                text = pm.plain_text()
                row = [folder, self.store.add_local(account_id, folder, {
                    "msgid": pm.message_id, "subject": "" if pm.subject == "(no subject)" else pm.subject,
                    "from_name": pm.from_name, "from_addr": pm.from_addr, "to_addrs": mime.fmt_addresses(pm.to),
                    "cc_addrs": mime.fmt_addresses(pm.cc), "date": int(time.time()), "seen": 1, "flagged": 0,
                    "answered": 0, "attach": int(bool(pm.attachments)),
                    "snippet": mime.preview_clean(text)[:220], "size": len(raw),
                    "thread": mime.thread_key(pm.message_id, None, None, pm.subject)}, raw)]
            except Exception:
                traceback.print_exc()
            if replace and replace[1]:
                self.store.hide(account_id, replace[0], [replace[1]])
            self.emit("messages", account_id, folder)
        self.store.save_local_draft(draft_id, account_id, raw, {"push": True, "replace": replace, "row": row})
        b = self.boxes.get(account_id)
        if b:
            b.submit(2, self._job_push_draft, draft_id, callback=(lambda _r, e: callback(e)) if callback else None)
        elif callback:
            self.dispatch(callback, MailError("This mailbox is switched off. The draft is kept on this computer."))

    def push_drafts(self, account_id):
        b = self.boxes.get(account_id)
        for d in self.store.local_drafts():
            if b and d["account"] == account_id and d["meta"].get("push"):
                b.submit(3, self._job_push_draft, d["id"], key=f"push:{d['id']}", routine=True)

    def _job_push_draft(self, conn, draft_id):
        with self._out_lock:
            if draft_id in self._busy_drafts:
                return
            self._busy_drafts.add(draft_id)
        try:
            d = next((x for x in self.store.local_drafts() if x["id"] == draft_id), None)
            if not d or not d["meta"].get("push"):
                return
            aid, meta, raw = d["account"], d["meta"], bytes(d["raw"])
            path = self._special_path(conn, aid, "drafts")
            conn.select(path, force=True)
            msgid = mime.ParsedMessage(raw).message_id
            if not (meta.get("tried") and conn.find_msgid(msgid)):
                meta["tried"] = True
                self.store.save_local_draft(draft_id, aid, raw, meta)
                conn.append(path, raw, r"(\Draft \Seen)")
            if meta.get("row"):
                self.store.delete_uids(aid, meta["row"][0], [meta["row"][1]])
            self.store.drop_local_draft(draft_id)
            if meta.get("replace") and meta["replace"][1]:
                self._drop_draft(aid, *meta["replace"])
            self._job_sync(conn, aid, path)
            self.emit("messages", aid, path)
        finally:
            with self._out_lock:
                self._busy_drafts.discard(draft_id)

    def _drop_draft(self, account_id, folder, uid):
        """An older version of a draft, or one that was sent: gone for good."""
        if uid < 0:
            self.store.delete_uids(account_id, folder, [uid])
            for d in self.store.local_drafts():
                row = d["meta"].get("row")
                if d["account"] == account_id and row and row[0] == folder and row[1] == uid:
                    self.store.drop_local_draft(d["id"])
        else:
            self.store.hide(account_id, folder, [uid])
            self.store.add_op(account_id, folder, "delete", [uid])
            self.flush_ops(account_id)
        self.emit("messages", account_id, folder)

    def unfinished(self):
        """Messages that were still open when the app stopped without saying goodbye."""
        return [d for d in self.store.local_drafts() if not d["meta"].get("push")]
