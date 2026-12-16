"""The mail engine against a pretend server that misbehaves on command.

    python3 -m unittest tests.test_engine -v
"""
import os
import queue
import sys
import tempfile
import threading
import time
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rig                                                        # noqa: E402

rig.prepare()
rig.fake_keyring()
from fakemail import MailServer, make_mail                        # noqa: E402
from dadsfam_mail import config as C, engine, imapconn, keyring, smtp, store as ST     # noqa: E402
from dadsfam_mail.search import Query                             # noqa: E402

ALL = ("IDLE", "MOVE", "UIDPLUS", "CONDSTORE")
NEW = ALL + ("LIST-STATUS", "LIST-EXTENDED")
OLD = ()                     # a plain server: no push, no MOVE, no change numbers


class World:
    """One mailbox on one pretend server, with the engine running."""

    def __init__(self, extensions=ALL, mail=0, start=True, settings=None, path=None, server=None, account=None, **kw):
        self.srv = server or MailServer(extensions=extensions, **kw)
        for i in range(mail):
            self.srv.box("INBOX").add(make_mail(f"Mail {i}", f"Text of message {i}",
                                                date=time.time() - 86400 + i * 60))
        self.cfg = C.Config()
        self.cfg.accounts = []
        self.cfg.settings.update({"spam_check": False, "sync_rules": False, "rules": [], "blocked_senders": [],
                                  "undo_send": 0, "download_ahead": False, "check_minutes": 60})
        self.cfg.settings.update(settings or {})
        self.a = account or rig.account(self.srv, "you@example.test")
        keyring.store(self.a.id, "password", "secret")
        self.cfg.accounts.append(self.a)
        self.path = path or Path(tempfile.mkdtemp()) / "mail.sqlite3"
        self.st = ST.Store(self.path)
        self.q = queue.Queue()
        self.events = []
        self.svc = engine.MailService(self.cfg, self.st, lambda fn, *args: self.q.put((fn, args)))
        for name in ("messages", "folders", "status", "error", "new-mail", "sent", "send-failed", "send-waits",
                     "outbox", "reminder", "spam-moved", "rules-ran"):
            self.svc.on(name, lambda *args, n=name: self.events.append((n, *args)))
        self.running = True
        threading.Thread(target=self._pump, daemon=True).start()
        if start:
            self.start()

    def _pump(self):
        while self.running:
            fn, args = self.q.get()
            if fn:
                fn(*args)

    def start(self):
        self.svc.start()
        self.until(lambda: (self.st.folder(self.id, "INBOX") or {}).get("synced_at"), "the first check")
        self.until(lambda: self.svc.box(self.id).working == 0, "the first check to finish")

    def close(self):
        self.svc.stop()
        self.running = False
        self.q.put((None, ()))
        self.st.close()
        self.srv.stop()

    @property
    def id(self):
        return self.a.id

    def until(self, fn, what="", timeout=12):
        end = time.time() + timeout
        while time.time() < end:
            if fn():
                return True
            time.sleep(0.01)
        raise AssertionError(f"waited too long for {what or fn}")

    def settle(self):
        """Until every queue is empty."""
        b = self.svc.box(self.id)

        def quiet():
            return b.front.q.empty() and b.back.q.empty() and not b.front.busy_since and not b.back.busy_since \
                and self.q.empty()
        end = time.time() + 10
        calm = 0
        while time.time() < end and calm < 8:
            calm = calm + 1 if quiet() else 0
            time.sleep(0.015)

    def check(self):
        self.svc.check_account(self.id)
        self.settle()

    def subjects(self, folder="INBOX"):
        return [r["subject"] for r in self.st.list_messages(self.id, folder)]

    def key(self, subject, folder="INBOX"):
        r = next(r for r in self.st.list_messages(self.id, folder) if r["subject"] == subject)
        return (self.id, folder, r["uid"])

    def row(self, subject, folder="INBOX"):
        return self.st.message(*self.key(subject, folder))

    def server_flags(self, subject, folder="INBOX"):
        return self.srv.box(folder).by_subject(subject)[0].flags

    def open(self, key, timeout=10, **kw):
        got = []
        self.svc.open_message(*key, lambda pm, e: got.append((pm, e)), **kw)
        self.until(lambda: got, "the message to open", timeout)
        return got[0]

    def mail(self, subject="Invoice", to="friend@example.org"):
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = self.a.email, to, subject
        m["Message-ID"] = f"<{time.time_ns()}@example.test>"
        m.set_content("Once only, please.\n.a line that starts with a dot\n")
        return m

    def got(self, name):
        return [e for e in self.events if e[0] == name]


class Case(unittest.TestCase):
    def world(self, *args, **kw):
        w = World(*args, **kw)
        self.addCleanup(w.close)
        return w


class Receiving(Case):
    def test_first_look(self):
        for ext in (NEW, ALL, OLD):
            w = self.world(ext, mail=12)
            self.assertEqual(w.subjects()[0], "Mail 11")
            self.assertEqual(len(w.subjects()), 12)
            f = w.st.folder(w.id, "INBOX")
            self.assertEqual((f["unread"], f["total"]), (12, 12))
            self.assertEqual({f["special"] for f in w.st.folders(w.id)},
                             {"inbox", "drafts", "sent", "archive", "junk", "trash"})

    def test_new_mail_is_pushed(self):
        w = self.world(mail=2)
        w.until(lambda: w.srv.idlers == 1, "the line that listens")
        t = time.time()
        w.srv.box("INBOX").add(make_mail("Just now", "Hi"))
        w.until(lambda: "Just now" in w.subjects(), "new mail", 3)
        self.assertLess(time.time() - t, 2)
        w.until(lambda: w.got("new-mail"), "the notification")

    def test_changes_from_elsewhere(self):
        for ext in (NEW, ALL, OLD):
            w = self.world(ext, mail=5)
            box = w.srv.box("INBOX")
            box.set_flag(box.by_subject("Mail 1")[0].uid, "\\Seen")
            box.set_flag(box.by_subject("Mail 2")[0].uid, "\\Flagged")
            box.remove([box.by_subject("Mail 3")[0].uid])
            box.add(make_mail("Mail 5", "x"))
            w.check()
            self.assertEqual(sorted(w.subjects()), ["Mail 0", "Mail 1", "Mail 2", "Mail 4", "Mail 5"])
            self.assertTrue(w.row("Mail 1")["seen"] and w.row("Mail 2")["flagged"])
            f = w.st.folder(w.id, "INBOX")
            self.assertEqual((f["unread"], f["total"]), (4, 5))

    def test_quiet_check_is_cheap(self):
        for ext, most in ((NEW, 6), (ALL, 72), (OLD, 78)):
            w = self.world(ext, mail=3)
            for i in range(60):
                w.srv.add_box(f"Folder {i}")
            w.svc.box(w.id).folders_at = 0
            w.check()
            base, t = len(w.srv.log), len(w.srv.log)
            w.svc.box(w.id).folders_at = 0 if "LIST-STATUS" in ext else time.time()
            w.check()
            used = w.srv.log[base:]
            self.assertLessEqual(len(used), most, [n for n, _ in used][:12])

    def test_renumbered_folder(self):
        w = self.world(mail=4)
        box = w.srv.box("INBOX")
        with w.srv.lock:
            box.uidvalidity += 7
            for m in box.msgs:
                m.uid += 1000
            box.uidnext += 1000
            box.bump()
        w.check()
        self.assertEqual(len(w.subjects()), 4)
        self.assertTrue(all(u > 1000 for u in w.st.uids(w.id, "INBOX")))

    def test_older_mail(self):
        from dadsfam_mail import syncing
        for ext in (NEW, ALL, OLD):
            old = syncing.FIRST_SYNC, syncing.OLDER_BATCH
            syncing.FIRST_SYNC, syncing.OLDER_BATCH = 10, 8
            try:
                w = self.world(ext, mail=30)
                self.assertEqual(len(w.subjects()), 10)
                self.assertTrue(w.svc.has_older(w.id, "INBOX"))
                self.assertEqual(w.st.folder(w.id, "INBOX")["unread"], 30)
                got = []
                for n in (18, 26, 30):
                    got.clear()
                    w.svc.load_older(w.id, "INBOX", lambda r, e: got.append((r, e)))
                    w.until(lambda: got, "older mail")
                    self.assertEqual(len(w.subjects()), n)
                self.assertFalse(w.svc.has_older(w.id, "INBOX"))
                w.check()
                self.assertEqual(len(w.subjects()), 30)
            finally:
                syncing.FIRST_SYNC, syncing.OLDER_BATCH = old

    def test_one_line_only(self):
        """A server that allows a single connection: everything still works."""
        srv = MailServer(extensions=ALL)
        srv.max_lines = 1
        for i in range(3):
            srv.box("INBOX").add(make_mail(f"Mail {i}", "x"))
        w = self.world(server=srv)
        pm, err = w.open(w.key("Mail 1"))
        self.assertIsNone(err)
        self.assertEqual(pm.subject, "Mail 1")
        w.svc.delete([w.key("Mail 2")])
        w.until(lambda: len(srv.box("Trash").msgs) == 1, "the delete")
        self.assertEqual(w.svc.state(w.id)[0], "ok")

    def test_lost_line(self):
        w = self.world(mail=3)
        w.until(lambda: w.srv.idlers == 1, "the line that listens")
        w.srv.drop_everyone()
        pm, err = w.open(w.key("Mail 1"))
        self.assertIsNone(err)
        w.srv.box("INBOX").add(make_mail("After the drop", "x"))
        w.until(lambda: "After the drop" in w.subjects(), "mail after the line dropped", 12)

    def test_wrong_password_stops_trying(self):
        """Hosts lock out people who keep trying a wrong password."""
        srv = MailServer(password="changed")
        w = World(server=srv, start=False)
        self.addCleanup(w.close)
        w.svc.start()
        w.until(lambda: w.svc.state(w.id)[0] == "error", "the error")
        for _ in range(5):
            w.svc.refresh_all()
            time.sleep(0.05)
        w.settle()
        self.assertLessEqual(srv.count("LOGIN"), 2)
        self.assertEqual(w.svc.state(w.id)[2], "auth")
        srv.password = "secret"
        w.svc.try_again(w.id)
        w.until(lambda: w.svc.state(w.id)[0] == "ok", "the mailbox to come back")

    def test_older_version_cache(self):
        """The mail a 1.7.0 user has on disk is kept."""
        w = self.world(mail=6)
        w.svc.stop()
        time.sleep(0.1)
        db = w.st.db
        db.execute("UPDATE folders SET uidnext=NULL, modseq=NULL, floor=NULL, on_server=NULL, synced_at=NULL, full_at=NULL")
        w.srv.box("INBOX").add(make_mail("While away", "x"))
        w2 = World(server=w.srv, path=w.path, account=w.a, start=False)
        self.addCleanup(w2.close)
        before = w.srv.count("UID FETCH")
        w2.start()
        self.assertEqual(len(w2.subjects()), 7)
        fetched = [a for n, a in w.srv.log if n == "UID FETCH" and b"HEADER" in a][1:]
        self.assertEqual(len(fetched), 1, "only the new message's header is fetched")
        self.assertGreater(w.srv.count("UID FETCH"), before)


class Doing(Case):
    def test_marks_survive_a_check(self):
        """1.7.0: a message read while a check was running jumped back to unread."""
        for ext in (ALL, OLD):
            with self.subTest(ext=ext):
                w = self.world(ext, mail=6)
                w.srv.box("INBOX").add(make_mail("One more", "x"))
                w.srv.break_next("UID FETCH", "slow:0.6", times=3)
                w.svc.sync_folder(w.id, "INBOX", deep=True)
                time.sleep(0.2)
                w.svc.mark([w.key("Mail 3")], "seen", True)
                w.settle()
                self.assertTrue(w.row("Mail 3")["seen"])
                self.assertIn("\\Seen", w.server_flags("Mail 3"))
                w.check()
                self.assertTrue(w.row("Mail 3")["seen"])

    def test_opening_during_a_check(self):
        """1.7.0: opening a message waited until the check was done."""
        w = self.world(mail=4)
        w.srv.break_next("UID SEARCH", "slow:2")
        w.srv.box("INBOX").add(make_mail("New one", "x"))
        time.sleep(0.4)
        t = time.time()
        pm, err = w.open(w.key("Mail 1"))
        self.assertIsNone(err)
        self.assertLess(time.time() - t, 0.8)

    def test_many_at_once(self):
        """1.7.0: one command per message."""
        w = self.world(mail=40)
        base = w.srv.count("UID STORE")
        w.svc.mark([(w.id, "INBOX", u) for u in w.st.uids(w.id, "INBOX")], "seen", True)
        self.assertEqual(w.st.folder(w.id, "INBOX")["unread"], 0)
        w.settle()
        self.assertEqual(w.srv.count("UID STORE") - base, 1)
        self.assertTrue(all("\\Seen" in m.flags for m in w.srv.box("INBOX").msgs))

    def test_all_read_reaches_old_mail_too(self):
        from dadsfam_mail import syncing
        old, syncing.FIRST_SYNC = syncing.FIRST_SYNC, 10
        try:
            w = self.world(mail=25)
            self.assertEqual(w.svc.mark_all_read(w.id, "INBOX"), 25)
            w.settle()
            self.assertTrue(all("\\Seen" in m.flags for m in w.srv.box("INBOX").msgs))
            w.check()
            self.assertEqual(w.st.folder(w.id, "INBOX")["unread"], 0)
        finally:
            syncing.FIRST_SYNC = old

    def test_delete_and_undo(self):
        for ext in (ALL, OLD, ("UIDPLUS",)):
            with self.subTest(ext=ext):
                w = self.world(ext, mail=5)
                t = w.svc.delete([w.key("Mail 1"), w.key("Mail 2")])
                self.assertEqual(sorted(w.subjects()), ["Mail 0", "Mail 3", "Mail 4"])
                w.until(lambda: len(w.srv.box("Trash").msgs) == 2, "the server to follow")
                w.settle()
                self.assertEqual(sorted(w.srv.box("INBOX").subjects()), ["Mail 0", "Mail 3", "Mail 4"])
                self.assertEqual(sorted(w.subjects("Trash")), ["Mail 1", "Mail 2"])
                self.assertEqual(w.st.folder(w.id, "INBOX")["unread"], 3)
                done = []
                w.svc.undo(t, lambda r, e: done.append(e))
                w.until(lambda: done, "undo")
                self.assertIsNone(done[0])
                w.settle()
                self.assertEqual(len(w.subjects()), 5)
                self.assertEqual(len(w.srv.box("INBOX").msgs), 5)
                self.assertEqual(len(w.srv.box("Trash").msgs), 0)
                w.check()
                self.assertEqual(len(w.subjects()), 5)
                self.assertEqual(w.subjects("Trash"), [])

    def test_undo_before_the_server_heard(self):
        w = self.world(mail=3)
        w.srv.break_next("connect", "drop", times=99)
        w.srv.drop_everyone()
        time.sleep(0.1)
        t = w.svc.archive([w.key("Mail 1")])
        self.assertEqual(len(w.subjects()), 2)
        w.settle()
        w.svc.undo(t)
        self.assertEqual(len(w.subjects()), 3)
        self.assertEqual(w.st.op_count(w.id), 0)

    def test_offline_then_restart(self):
        """What you do without internet reaches the server later, also after closing the app."""
        w = self.world(mail=6)
        w.srv.break_next("connect", "drop", times=10 ** 6)
        w.srv.drop_everyone()
        time.sleep(0.2)
        w.svc.mark([w.key("Mail 0")], "flagged", True)
        w.svc.delete([w.key("Mail 1")])
        w.svc.archive([w.key("Mail 2"), w.key("Mail 3")])
        w.until(lambda: w.svc.state(w.id)[0] == "offline", "to notice")
        self.assertEqual(sorted(w.subjects()), ["Mail 0", "Mail 4", "Mail 5"])
        self.assertEqual(w.st.op_count(w.id), 3)
        w.svc.stop()
        time.sleep(0.2)
        w.srv._faults.clear()
        w2 = World(server=w.srv, path=w.path, account=w.a)
        self.addCleanup(w2.close)
        w2.until(lambda: w2.st.op_count(w2.id) == 0, "the notes to be carried out")
        w2.settle()
        self.assertIn("\\Flagged", w2.server_flags("Mail 0"))
        self.assertEqual(w.srv.box("Trash").subjects(), ["Mail 1"])
        self.assertEqual(sorted(w.srv.box("Archive").subjects()), ["Mail 2", "Mail 3"])
        self.assertEqual(sorted(w2.subjects()), ["Mail 0", "Mail 4", "Mail 5"])

    def test_move_breaks_off_half_way(self):
        """Never two copies and never none, wherever the line breaks."""
        for ext in (OLD, ("UIDPLUS",), ALL):
            for cmd in ("UID COPY", "UID MOVE", "UID STORE", "UID EXPUNGE", "EXPUNGE"):
                for how in ("drop", "drop-after"):
                    if (cmd == "UID MOVE") != ("MOVE" in ext) and cmd in ("UID COPY", "UID MOVE"):
                        continue
                    with self.subTest(ext=ext, cmd=cmd, how=how):
                        w = self.world(ext, mail=3)
                        w.srv.break_next(cmd, how)
                        w.svc.delete([w.key("Mail 1")])
                        w.until(lambda: w.st.op_count(w.id) == 0, "the delete", 15)
                        w.settle()
                        self.assertEqual(w.srv.box("Trash").subjects(), ["Mail 1"])
                        self.assertEqual(sorted(w.srv.box("INBOX").subjects()), ["Mail 0", "Mail 2"])

    def test_server_refuses(self):
        w = self.world(mail=3)
        w.srv.break_next("UID MOVE", "no")
        w.svc.delete([w.key("Mail 1")])
        w.until(lambda: w.got("error"), "to be told")
        w.settle()
        self.assertEqual(len(w.subjects()), 3)
        self.assertEqual(w.st.op_count(w.id), 0)

    def test_no_trash_folder_yet(self):
        srv = MailServer(folders=[("INBOX", "")], delim=".", need_prefix=True, special_use=False)
        for i in range(3):
            srv.box("INBOX").add(make_mail(f"Mail {i}", "x"))
        w = self.world(server=srv)
        t = w.svc.delete([w.key("Mail 1")])
        w.until(lambda: srv.find("INBOX.Trash") and len(srv.find("INBOX.Trash").msgs) == 1, "a Trash folder")
        w.settle()
        done = []
        w.svc.undo(t, lambda r, e: done.append(e))
        w.until(lambda: done, "undo")
        self.assertIsNone(done[0])
        w.settle()
        self.assertEqual(len(w.subjects()), 3)

    def test_expunge_spares_other_peoples_marks(self):
        """A plain server: deleting one message for good must not clear what another program marked."""
        w = self.world(OLD, mail=3)
        box = w.srv.box("INBOX")
        box.set_flag(box.by_subject("Mail 0")[0].uid, "\\Deleted")
        w.svc.delete_for_good([w.key("Mail 2")])
        w.until(lambda: w.st.op_count(w.id) == 0, "the delete")
        self.assertEqual(sorted(box.subjects()), ["Mail 0", "Mail 1"])
        self.assertIn("\\Deleted", box.by_subject("Mail 0")[0].flags)

    def test_empty_trash(self):
        w = self.world(mail=1)
        for i in range(4):
            w.srv.box("Trash").add(make_mail(f"Old {i}", "x"))
        w.svc.sync_folder(w.id, "Trash")
        w.until(lambda: len(w.subjects("Trash")) == 4, "Trash")
        w.svc.empty_folder(w.id, "Trash")
        self.assertEqual(w.subjects("Trash"), [])
        w.until(lambda: not w.srv.box("Trash").msgs, "the server")
        w.settle()
        self.assertEqual(w.st.folder(w.id, "Trash")["total"], 0)

    def test_folders(self):
        w = self.world(delim=".", need_prefix=True, special_use=False,
                       folders=[("INBOX", ""), ("INBOX.Trash", ""), ("INBOX.Sent", "")], mail=2)
        done = []

        def cb(r, e):
            done.append((r, e))
        w.svc.make_folder(w.id, "School & sport", callback=cb)
        w.until(lambda: done, "the folder")
        path = done.pop()[0]
        self.assertEqual(path, "INBOX.School & sport")
        w.svc.move([w.key("Mail 1")], path)
        w.until(lambda: w.subjects(path) == ["Mail 1"], "the move")
        w.settle()
        w.svc.rename_folder(w.id, path, "Skool é", cb)
        w.until(lambda: done, "the new name")
        new, err = done.pop()
        self.assertIsNone(err)
        self.assertEqual(w.subjects(new), ["Mail 1"])
        w.svc.delete_folder(w.id, new, cb)
        w.until(lambda: done, "the folder to go")
        self.assertIsNone(done.pop()[1])
        self.assertEqual(w.srv.box("INBOX.Trash").subjects(), ["Mail 1"])
        self.assertIsNone(w.st.folder(w.id, new))

    def test_remind_me_later(self):
        w = self.world(mail=3)
        w.svc.remind([w.key("Mail 0")], time.time() + 1.2)
        self.assertEqual(w.subjects(), ["Mail 2", "Mail 1"])
        w.check()
        self.assertEqual(w.subjects(), ["Mail 2", "Mail 1"])
        w.svc.clock.ring()
        w.until(lambda: (w.svc.clock.ring() or True) and w.got("reminder"), "the reminder")
        self.assertEqual(w.subjects()[0], "Mail 0")


class Sending(Case):
    def send(self, w, **kw):
        return w.svc.queue_send(w.a, w.mail(), ["friend@example.org"], **kw)

    def test_send(self):
        w = self.world(mail=2)
        self.send(w, answered=["INBOX", w.key("Mail 1")[2]])
        w.until(lambda: w.got("sent"), "sending")
        w.until(lambda: w.srv.box("Sent").subjects() == ["Invoice"], "the copy in Sent")
        w.settle()
        self.assertEqual(len(w.srv.sent), 1)
        self.assertIn(b"\r\n.a line that starts with a dot\r\n", w.srv.sent[0]["raw"])
        self.assertIn("\\Answered", w.server_flags("Mail 1"))
        self.assertEqual(w.st.outbox(), [])
        self.assertEqual(w.st.find_people("frie"), [("", "friend@example.org")])

    def test_undo_send(self):
        w = self.world(settings={"undo_send": 30})
        n = self.send(w)
        time.sleep(0.4)
        self.assertEqual(w.srv.sent, [])
        self.assertIsNotNone(w.svc.cancel_send(n))
        self.assertEqual(w.st.outbox(), [])

    def test_send_later(self):
        w = self.world()
        self.send(w, at=time.time() + 1.5)
        time.sleep(0.8)
        self.assertEqual(w.srv.sent, [])
        w.until(lambda: len(w.srv.sent) == 1, "the moment")

    def test_line_breaks_after_the_message(self):
        """1.7.0 sent twice, or said it didn't go when it did."""
        for how in ("drop", "drop-after"):
            w = self.world()
            w.srv.break_next("SMTP data-end", how)
            n = self.send(w)
            w.until(lambda: w.got("send-failed"), "to be told")
            time.sleep(0.5)
            self.assertEqual(len(w.srv.sent), 1)
            self.assertEqual(w.st.out(n)["state"], "unsure")
            self.assertIn("can't tell", w.st.out(n)["error"])

    def test_gmail_files_it_itself(self):
        """Not sure whether it went, but it shows up in Sent: then it went."""
        w = self.world()
        w.a.save_sent = False
        w.srv.break_next("SMTP data-end", "drop")
        m = w.mail()
        w.svc.queue_send(w.a, m, ["friend@example.org"])
        w.until(lambda: w.got("send-failed"), "to be told")
        w.srv.box("Sent").add(m.as_bytes())
        for r in w.st.outbox():
            w.st.update_out(r["id"], next_try=0)
        w.until(lambda: (w.svc.clock.ring() or True) and w.got("sent"), "to find it in Sent")
        self.assertEqual(w.st.outbox(), [])
        self.assertEqual(len(w.srv.box("Sent").msgs), 1)

    def test_no_internet(self):
        w = self.world()
        w.srv.break_next("connect", "drop", times=10 ** 6)
        n = self.send(w)
        w.until(lambda: w.got("send-waits"), "to be told")
        self.assertEqual(w.st.out(n)["state"], "waiting")
        w.srv._faults.clear()
        w.svc.set_online(True)
        w.until(lambda: len(w.srv.sent) == 1, "sending once there's internet")

    def test_only_the_incoming_server_is_down(self):
        """1.7.0 didn't send at all."""
        w = self.world()
        w.a.imap_port = 9
        w.srv.drop_everyone()
        for lane in (w.svc.box(w.id).front, w.svc.box(w.id).back):
            lane.conn.close(politely=False)
        self.send(w)
        w.until(lambda: len(w.srv.sent) == 1, "sending")
        w.a.imap_port = w.srv.imap_port
        w.svc.try_again(w.id)
        w.until(lambda: (w.svc.clock.ring() or True) and w.srv.box("Sent").subjects() == ["Invoice"],
                "the copy, later")

    def test_copy_is_made_once(self):
        w = self.world()
        w.srv.break_next("APPEND", "drop-after")
        self.send(w)
        w.until(lambda: w.got("sent"), "sending")
        w.until(lambda: not w.st.outbox() or any(w.st.update_out(r["id"], next_try=0) and w.svc.clock.ring()
                                                 for r in w.st.outbox()), "the copy")
        w.settle()
        self.assertEqual(w.srv.box("Sent").subjects(), ["Invoice"])

    def test_wrong_address(self):
        w = self.world()
        w.srv.unknown_people.add("friend@example.org")
        n = self.send(w)
        w.until(lambda: w.got("send-failed"), "to be told")
        self.assertIn("doesn't exist", w.st.out(n)["error"])
        w.srv.unknown_people.clear()
        w.svc.send_now(n)
        w.until(lambda: len(w.srv.sent) == 1, "the second try")

    def test_power_cut_while_sending(self):
        w = self.world()
        a, b = self.send(w, at=time.time() + 900), self.send(w, at=time.time() + 900)
        w.st.update_out(a, state="sending")
        w.st.update_out(b, state="sending", kind="handing over")
        w.svc.stop()
        w2 = World(server=w.srv, path=w.path, account=w.a)
        self.addCleanup(w2.close)
        self.assertEqual(w2.st.out(a)["state"], "waiting")       # never left
        self.assertEqual(w2.st.out(b)["state"], "unsure")        # may have left

    def test_drafts(self):
        for online in (True, False):
            with self.subTest(online=online):
                w = self.world()
                w.svc.autosave("d1", w.id, w.mail("Half a letter").as_bytes())
                w.until(lambda: w.st.local_drafts(), "the draft on this computer")
                self.assertEqual(len(w.svc.unfinished()), 1)
                if not online:
                    w.srv.break_next("connect", "drop", times=10 ** 6)
                    w.srv.drop_everyone()
                    time.sleep(0.1)
                w.svc.keep_draft("d1", w.id, w.mail("Half a letter").as_bytes())
                w.until(lambda: w.subjects("Drafts") == ["Half a letter"], "the draft in the list")
                if not online:
                    key = w.key("Half a letter", "Drafts")
                    self.assertLess(key[2], 0)
                    self.assertEqual(w.open(key)[0].subject, "Half a letter")
                    w.srv._faults.clear()
                    w.svc.wake()
                w.until(lambda: w.srv.box("Drafts").subjects() == ["Half a letter"], "the draft on the server", 30)
                w.until(lambda: not w.st.local_drafts(), "the local copy to go")
                w.settle()
                self.assertEqual(w.subjects("Drafts"), ["Half a letter"])
                self.assertGreater(w.key("Half a letter", "Drafts")[2], 0)
                # opened again, changed and closed: one draft, the new one
                uid = w.key("Half a letter", "Drafts")[2]
                w.svc.keep_draft("d2", w.id, w.mail("A whole letter").as_bytes(), replace=("Drafts", uid))
                w.until(lambda: w.srv.box("Drafts").subjects() == ["A whole letter"], "the new draft")
                w.settle()
                self.assertEqual(w.subjects("Drafts"), ["A whole letter"])


class ComingBack(Case):
    """The internet returns just while the last tries without it are still failing. Those used to make everything wait up to 44 seconds."""

    def slow_to_fail(self, w, real):
        """Without internet, finding out that there is none takes a while."""
        def ask(*args, **kw):
            none = bool(w.srv._faults)
            time.sleep(1.2)
            if none:
                raise OSError("no way to get there")
            return real(*args, **kw)
        return ask

    def no_internet(self, w):
        w.srv.break_next("connect", "drop", times=10 ** 6)
        w.srv.drop_everyone()
        time.sleep(0.1)

    def internet(self, w):
        w.srv._faults.clear()
        w.svc.set_online(True)

    def test_draft(self):
        w = self.world()
        self.no_internet(w)
        with mock.patch.object(imapconn.Connection, "connect", self.slow_to_fail(w, imapconn.Connection.connect)):
            w.svc.keep_draft("d1", w.id, w.mail("Half a letter").as_bytes())
            w.svc.check_account(w.id)                               # both lines are trying
            time.sleep(0.5)
            self.internet(w)
            w.until(lambda: w.srv.box("Drafts").subjects() == ["Half a letter"], "the draft on the server", 8)

    def test_sending(self):
        w = self.world()
        self.no_internet(w)
        with mock.patch.object(smtp, "send", self.slow_to_fail(w, smtp.send)):
            w.svc.queue_send(w.a, w.mail("Off it goes"), ["friend@example.org"])
            time.sleep(0.5)
            self.internet(w)
            w.until(lambda: w.srv.sent, "the message", 8)
        w.settle()
        self.assertEqual(len(w.srv.sent), 1)



class JustArrived(Case):
    """Mail that came in after a line opened the Inbox. A server may act as if it isn't there yet on that line: it says
    OK and does nothing (RFC 3501, 6.4.8)."""

    def fresh(self, **kw):
        w = self.world(mail=3, **kw)
        w.open(w.key("Mail 1"))                          # the line for what you do has the Inbox open from now on
        w.settle()
        w.srv.box("INBOX").add(make_mail("Fresh", "Just in"))
        if kw.get("extensions") == OLD:
            w.svc.check_account(w.id)
        w.until(lambda: "Fresh" in w.subjects(), "the new message")
        w.settle()
        return w

    def each(self):
        return [self.fresh(extensions=ext) for ext in (ALL, OLD)]

    def test_open(self):
        for w in self.each():
            pm, err = w.open(w.key("Fresh"))
            self.assertIsNone(err)
            self.assertIn("Just in", pm.text)

    def test_read_and_star(self):
        for w in self.each():
            key = w.key("Fresh")
            w.svc.mark([key], "seen", True)
            w.svc.mark([key], "flagged", True)
            w.until(lambda: {"\\Seen", "\\Flagged"} <= w.server_flags("Fresh"), "the marks on the server", 4)

    def test_put_away_and_back(self):
        for w in self.each():
            for do, box in ((w.svc.archive, "Archive"), (w.svc.delete, "Trash"), (w.svc.report_spam, "Junk")):
                t = do([w.key("Fresh")])
                w.until(lambda: w.srv.box(box).by_subject("Fresh") and not w.srv.box("INBOX").by_subject("Fresh"), f"it to go to {box}", 4)
                w.settle()
                w.svc.undo(t)
                w.until(lambda: w.srv.box("INBOX").by_subject("Fresh") and "Fresh" in w.subjects(), "it to come back", 4)
                w.settle()

    def test_gone_for_good(self):
        for w in self.each():
            w.svc.delete_for_good([w.key("Fresh")])
            w.until(lambda: not w.srv.box("INBOX").by_subject("Fresh"), "it to go for good", 4)


class Finding(Case):
    def test_search(self):
        w = self.world(mail=3)
        box = w.srv.box("INBOX")
        box.add(make_mail("Holiday", "We stay at the Blue Crane lodge in Café Street.",
                          files=[("price-list.pdf", "application/pdf", b"%PDF")]))
        box.add(make_mail("50% off", "Sale"))
        w.check()
        pairs = [(w.id, "INBOX")]

        def find(text):
            return sorted(r["subject"] for r in w.st.find(Query(text), pairs))
        self.assertEqual(find("crane"), ["Holiday"])
        self.assertEqual(find("cafe street"), ["Holiday"])
        self.assertEqual(find("50%"), ["50% off"])
        self.assertEqual(find("%"), ["50% off"])
        self.assertEqual(find("subject:mail"), ["Mail 0", "Mail 1", "Mail 2"])
        self.assertEqual(find("has:file"), ["Holiday"])
        self.assertEqual(find("from:thandi is:unread mail"), ["Mail 0", "Mail 1", "Mail 2"])
        self.assertEqual(find('"blue crane"'), ["Holiday"])
        self.assertEqual(find("crane blue"), ["Holiday"])
        self.assertEqual(find("nothing like this"), [])
        w.open(w.key("Holiday"))
        self.assertEqual(find("price-list"), ["Holiday"])

    def test_server_finds_what_isnt_here(self):
        from dadsfam_mail import syncing
        old, syncing.FIRST_SYNC = syncing.FIRST_SYNC, 5
        try:
            w = self.world(mail=20)
            for word in ("message 2", "Mail 3"):
                got = []
                w.svc.search(Query(word), [(w.id, "INBOX")], lambda rows, more: got.append((rows, more)))
                w.until(lambda: got and not got[-1][1], "the server's answer")
                self.assertTrue(got[-1][0], word)
            w.check()
            w.svc.sync_folder(w.id, "INBOX", deep=True)
            w.settle()
            self.assertIn("Mail 3", w.subjects())
            box = w.srv.box("INBOX")
            box.remove([box.by_subject("Mail 3")[0].uid])
            w.check()
            self.assertNotIn("Mail 3", w.subjects())
        finally:
            syncing.FIRST_SYNC = old

    def test_accents(self):
        w = self.world()
        w.srv.box("INBOX").add(make_mail("Brief", "Môre is 'n lekker dag"))
        got = []
        w.svc.search(Query("môre lekker"), [(w.id, "INBOX")], lambda rows, more: got.append((rows, more)))
        w.until(lambda: got and not got[-1][1], "the answer")
        self.assertEqual([r["subject"] for r in got[-1][0]], [])
        w.check()
        w.svc.search(Query("more lekker"), [(w.id, "INBOX")], lambda rows, more: got.append((rows, more)))
        w.until(lambda: any(rows for rows, _ in got), "the answer")


class Ruling(Case):
    def rule(self, conditions, actions, **kw):
        return dict({"id": "r1", "name": "", "enabled": True, "account": "", "match": "all", "conditions": conditions,
                     "actions": actions, "stop": True}, **kw)

    def test_rules(self):
        rules = [self.rule([{"field": "subject", "op": "contains", "value": "invoice"}],
                           [{"do": "read"}, {"do": "move", "folder": "Invoices"}]),
                 self.rule([{"field": "body", "op": "contains", "value": "secret word"}], [{"do": "star"}], id="r2"),
                 self.rule([{"field": "header", "header": "List-Id", "op": "contains", "value": "news"}],
                           [{"do": "archive"}], id="r3")]
        for ext in (ALL, OLD):
            w = self.world(ext, mail=1, settings={"rules": rules, "blocked_senders": ["pest@example.org"]})
            box = w.srv.box("INBOX")
            box.add(make_mail("Invoice 12", "x"))
            box.add(make_mail("Party", "x" * 3000 + " the secret word is braai"))
            box.add(make_mail("Weekly", "x", headers=[("List-Id", "<news.example>")]))
            box.add(make_mail("Buy now", "x", sender="pest@example.org"))
            w.check()
            w.settle()
            self.assertEqual(sorted(w.subjects()), ["Mail 0", "Party"])
            self.assertTrue(w.row("Party")["flagged"])
            inv = w.srv.box("Invoices")
            self.assertEqual(inv.subjects(), ["Invoice 12"])
            self.assertIn("\\Seen", inv.msgs[0].flags)
            self.assertEqual(w.srv.box("Archive").subjects(), ["Weekly"])
            self.assertEqual(w.srv.box("Junk").subjects(), ["Buy now"])

    def test_never_act_on_what_couldnt_be_read(self):
        rule = self.rule([{"field": "header", "header": "List-Id", "op": "not_contains", "value": "family"}],
                         [{"do": "delete"}])
        w = self.world(settings={"rules": [rule]}, mail=1)
        w.srv.break_next("UID FETCH", "no", times=1, after=1)
        w.srv.box("INBOX").add(make_mail("Keep me", "x", headers=[("List-Id", "family.example")]))
        w.until(lambda: "Keep me" in w.subjects(), "the mail")
        w.settle()
        self.assertIn("Keep me", w.srv.box("INBOX").subjects())


if __name__ == "__main__":
    unittest.main(verbosity=1)
