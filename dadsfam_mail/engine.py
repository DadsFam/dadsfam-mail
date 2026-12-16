"""The mail engine. The window never waits for the network.

Each mailbox gets up to three lines to its server:
    front   what you are waiting for: opening a message, moving, deleting, searching
    back    the routine work: checking for mail, counting, downloading ahead
    watch   does nothing but listen, so new mail shows up the moment it arrives (IMAP IDLE)
Servers that don't allow that many lines get one, and everything takes turns on it.

What you do is shown at once and written down in the store. The server follows when it can: a second
later, or tomorrow when the internet is back. Results come back to the window's thread through
`dispatch` (GLib.idle_add in the app)."""
import collections
import imaplib
import itertools
import queue
import random
import socket
import ssl
import threading
import time
import traceback

from . import mime
from .actions import Actions
from .errors import MailError, explain_refused, friendly          # noqa: F401  (used by other modules)
from .imapconn import Connection, uidset                          # noqa: F401
from .outbox import Outbox
from .smtp import send as smtp_send
from .store import StoreClosed
from .syncing import Syncing

SPECIAL_ORDER = ["inbox", "drafts", "sent", "archive", "all", "starred", "junk", "trash", ""]

HANG_UP_AFTER = 240           # seconds without work before the front line is hung up
LISTEN = 24 * 60              # seconds of listening before asking again (servers hang up at 30 minutes)
AUTH_WAIT = 30 * 60           # after a refused password: servers lock people out who keep trying
OPEN_CACHE = 24               # messages kept ready after you opened them


def test_account(account, config, password=None):
    """Log in to IMAP and SMTP once. Raises MailError with a plain message."""
    conn = Connection(account, config, password)
    conn.connect()
    try:
        folders = conn.list_folders()
    finally:
        conn.close()
    smtp_send(account, config, b"", [], password=password, test_only=True)
    return folders


class Lane(threading.Thread):
    """One line to the server with a queue of jobs, the most urgent first."""

    def __init__(self, box, name):
        super().__init__(daemon=True, name=f"{name}-{box.account.email}")
        self.box = box
        self.role = name
        self.conn = Connection(box.account, box.service.config)
        self.q = queue.PriorityQueue()
        self.counter = itertools.count()
        self.keys = set()
        self.lock = threading.Lock()
        self.stopped = False
        self.busy_since = None

    def submit(self, prio, fn, *args, key=None, callback=None, routine=False):
        """routine: may be skipped without telling anyone when the server can't be reached."""
        if key:
            with self.lock:
                if key in self.keys:
                    return
                self.keys.add(key)
        self.q.put((prio, next(self.counter), fn, args, key, callback, routine))

    def urgent(self, prio):
        """Is something more important than `prio` waiting? Long jobs ask this between steps."""
        with self.q.mutex:
            return bool(self.q.queue) and self.q.queue[0][0] < prio

    def stop(self):
        self.stopped = True
        self.q.put((-1, next(self.counter), None, (), None, None, False))

    def run(self):
        box = self.box
        while not self.stopped:
            try:
                prio, _, fn, args, key, callback, routine = self.q.get(timeout=HANG_UP_AFTER)
            except queue.Empty:
                if self.role == "front":
                    self.conn.close()
                continue
            if key:
                with self.lock:
                    self.keys.discard(key)
            if fn is None:
                break
            if routine and not box.may_try():
                continue
            result, error = None, box.blocked()
            if error is None:
                began = self.busy_since = time.time()
                result, error, passed_on = self._do(prio, fn, args, key, callback, routine)
                self.busy_since = None
                if passed_on:
                    continue
                box.report(error, began)
            if callback:
                box.service.dispatch(callback, result, error)
        self.conn.close()

    def _do(self, prio, fn, args, key, callback, routine):
        box, host = self.box, self.box.account.imap_host
        for last_try in (False, True):
            try:
                self.conn.ensure()           # (this already reconnects a line that went stale)
            except Exception as e:
                error = friendly(e, host)
                self.conn.close(politely=False)
                if self.role == "front" and not box.single and error.kind not in ("auth", "cert", "keyring", "insecure") \
                        and box.back.conn.imap is not None and (error.kind == "busy" or box.state == "ok"):
                    # the server has one line for us and that's taken: share it
                    box.go_single()
                    box.back.submit(prio - 10, fn, *args, key=key, callback=callback, routine=routine)
                    return None, None, True
                return None, error, False
            try:
                return fn(self.conn, *args), None, False
            except (imaplib.IMAP4.abort, OSError, EOFError, ssl.SSLError) as e:
                error = friendly(e, host)
                if error.kind not in ("busy", "cert"):
                    error.kind = "network"
                self.conn.close(politely=False)
            except MailError as e:
                error = e
                if e.kind != "network":
                    return None, e, False
                self.conn.close(politely=False)
            except StoreClosed:
                return None, MailError("DadsFam Mail is closing."), False
            except Exception as e:
                traceback.print_exc()
                return None, friendly(e, host), False
            if last_try or self.stopped:
                return None, error, False
        return None, error, False


class Watcher(threading.Thread):
    """Listens to the Inbox."""

    def __init__(self, box):
        super().__init__(daemon=True, name=f"watch-{box.account.email}")
        self.box = box
        self.conn = Connection(box.account, box.service.config)
        self.stopped = False
        self.wait = threading.Event()

    def stop(self):
        self.stopped = True
        self.wait.set()
        self.conn.cut()

    def again(self):
        """The network changed or the computer woke up: start over now."""
        self.conn.cut()
        self.wait.set()

    def _pause(self, seconds):
        self.wait.wait(seconds)
        self.wait.clear()

    def run(self):
        box, fails = self.box, 0
        while not self.stopped:
            if box.blocked() or box.state not in ("ok",) or box.single:
                self._pause(5 if box.state == "new" else 20)
                continue
            try:
                self.conn.connect()
                if "IDLE" not in self.conn.caps or not hasattr(self.conn.imap, "idle"):
                    self.conn.close()
                    return
                for opt, val in (("SO_KEEPALIVE", 1), ("TCP_KEEPIDLE", 90), ("TCP_KEEPINTVL", 30), ("TCP_KEEPCNT", 4)):
                    level = socket.SOL_SOCKET if opt.startswith("SO_") else socket.IPPROTO_TCP
                    if hasattr(socket, opt):
                        try:
                            self.conn.imap.sock.setsockopt(level, getattr(socket, opt), val)
                        except OSError:
                            pass
                self.conn.select("INBOX")
                fails = 0
                box.set_live(True)
                box.poke()                        # something may have arrived while connecting
                while not self.stopped:
                    with self.conn.imap.idle(duration=LISTEN) as news:
                        for kind, _data in news:
                            if kind in ("EXISTS", "EXPUNGE", "FETCH"):
                                box.poke()
            except Exception as e:
                box.set_live(False)
                err = friendly(e, box.account.imap_host)
                self.conn.close(politely=False)
                if self.stopped:
                    return
                if err.kind == "busy":
                    return                        # no line to spare: the regular check does the job
                fails += 1
                self._pause(min(3 * 2 ** min(fails, 7), 300))
        self.conn.close(politely=False)


class Mailbox:
    """One account: its lines and how it's doing."""

    def __init__(self, service, account):
        self.service, self.account = service, account
        self.state = "new"            # new | ok | offline | error
        self.error = None
        self.checked_at = 0
        self.live = False             # new mail is announced by the server itself
        self.single = False
        self.working = 0
        self._tries = 0
        self._retry_at = 0
        self.woke_at = 0              # when the internet came back (or the computer woke up)
        self._blocked_until = 0
        self._block_for = AUTH_WAIT
        self._lock = threading.RLock()
        self.front, self.back = Lane(self, "front"), Lane(self, "back")
        self.watch = Watcher(self)
        self.want_open = None         # the message you're waiting for; older wishes are dropped
        self._poked = False
        self.settings_ran = 0
        self.folders_at = 0

    def start(self):
        self.front.start()
        self.back.start()
        self.watch.start()

    def stop(self):
        self.watch.stop()
        self.front.stop()
        self.back.stop()

    # ------------------------------------------------------------ work
    def submit(self, prio, fn, *args, **kw):
        """For what a person is waiting for."""
        if self.single:
            self.back.submit(prio - 10, fn, *args, **kw)
        else:
            self.front.submit(prio, fn, *args, **kw)

    def routine(self, prio, fn, *args, **kw):
        self.back.submit(prio, fn, *args, routine=True, **kw)

    def go_single(self):
        self.single = True
        if self.live:
            self.watch.again()

    def poke(self):
        """The server said something about the Inbox. Several at once count as one."""
        with self._lock:
            if self._poked:
                return
            self._poked = True

        def look(conn):
            time.sleep(0.15)
            with self._lock:
                self._poked = False
            self.service._job_sync(conn, self.account.id, "INBOX")
        self.back.submit(0, look, routine=True)

    # ------------------------------------------------------------ how it's going
    def blocked(self):
        """The error that makes trying pointless (or harmful) for now."""
        if self.state == "error" and self.error and time.time() < self._blocked_until:
            return self.error
        return None

    def may_try(self):
        return not self.blocked() and time.time() >= self._retry_at

    def retry_due(self):
        if self.state == "offline":
            return time.time() >= self._retry_at
        return self.state == "error" and time.time() >= self._blocked_until

    def unblock(self):
        with self._lock:
            self._retry_at = self._blocked_until = 0
            self._tries = 0

    def set_live(self, on):
        if on != self.live:
            self.live = on
            self.service.emit("status", self.account.id)

    def report(self, error, began=None):
        """After every job: did the server answer? began: when it started."""
        svc, came_back = self.service, False
        with self._lock:
            before = (self.state, str(self.error or ""))
            if error is None or error.kind not in ("network", "busy", "auth", "cert", "keyring", "insecure"):
                came_back = self.state in ("offline", "error")
                self.state, self.error, self._tries, self._block_for = "ok", None, 0, AUTH_WAIT
                self._retry_at = self._blocked_until = 0
            elif error.kind in ("network", "busy"):
                self.state, self.error = "offline", error
                if began and began < self.woke_at:
                    self._retry_at = 0          # it began before the internet came back, so it says nothing about now: try again at once
                    svc.clock.ring()
                else:
                    self._tries += 1
                    self._retry_at = time.time() + min(10 * 2 ** min(self._tries, 5), 300) * random.uniform(0.8, 1.1)
            else:
                first = self.state != "error"
                self.state, self.error = "error", error
                wait = 20 if error.kind == "keyring" else self._block_for
                self._blocked_until = time.time() + wait
                if not first and error.kind == "auth":
                    self._block_for = min(self._block_for * 2, 4 * 3600)
            after = (self.state, str(self.error or ""))
        if after != before:
            svc.emit("status", self.account.id)
        if came_back:
            svc.came_back(self)


class Clock(threading.Thread):
    """Everything that happens at a time: checks, retries, sending later, reminders."""

    def __init__(self, service):
        super().__init__(daemon=True, name="mail-clock")
        self.service = service
        self.bell = threading.Event()
        self.stopped = False

    def ring(self):
        self.bell.set()

    def stop(self):
        self.stopped = True
        self.bell.set()

    def run(self):
        before = time.time()
        while not self.stopped:
            wait = self.service.until_next()
            rang = self.bell.wait(wait)
            self.bell.clear()
            if self.stopped:
                return
            now = time.time()
            if not rang and now - before > wait + 45:
                self.service.wake("the computer was asleep")
            before = now
            try:
                self.service.tick(now)
            except Exception:
                traceback.print_exc()


class Helper(threading.Thread):
    """Reads, parses and searches on this computer, so the window doesn't have to."""

    def __init__(self, service):
        super().__init__(daemon=True, name="mail-helper")
        self.service = service
        self.q = queue.PriorityQueue()
        self.counter = itertools.count()
        self.latest = {}

    def submit(self, fn, callback=None, key=None, prio=1):
        """key: only the newest job with this key still matters."""
        n = next(self.counter)
        if key:
            self.latest[key] = n
        self.q.put((prio, n, fn, callback, key))

    def forget(self, key):
        self.latest[key] = next(self.counter)

    def run(self):
        while True:
            prio, n, fn, callback, key = self.q.get()
            if fn is None:
                return
            if key and self.latest.get(key) != n:
                continue
            result, error = None, None
            try:
                result = fn()
            except Exception as e:
                traceback.print_exc()
                error = friendly(e)
            if callback:
                self.service.dispatch(self._deliver, callback, result, error, key, n)

    def _deliver(self, callback, result, error, key, n):
        if not key or self.latest.get(key) == n:
            callback(result, error)


# several of these in a row count as one
_MERGE = {"messages", "folders", "status", "outbox", "reminders"}


class MailService(Syncing, Actions, Outbox):
    def __init__(self, config, store, dispatch):
        self.config = config
        self.store = store
        self._dispatch = dispatch
        self.boxes = {}
        self.listeners = {}
        self._waiting_events = set()
        self._event_lock = threading.Lock()
        self._opened = collections.OrderedDict()      # (account, folder, uid) -> ParsedMessage
        self._open_lock = threading.Lock()
        self.online = True
        self.woke_at = 0
        self._next_check = 0
        self._started = False
        self.open_folder = None                       # (account, folder) on screen, checked along with the Inbox
        Syncing.__init__(self)
        Actions.__init__(self)
        Outbox.__init__(self)
        from .spam import SpamChecker
        self.spam = SpamChecker(self)
        self.helper = Helper(self)
        self.helper.start()
        self.clock = Clock(self)
        config.watchers.append(self._local_rules_changed)

    # ------------------------------------------------------------ events
    def dispatch(self, fn, *args):
        self._dispatch(self._guarded, fn, args)

    @staticmethod
    def _guarded(fn, args):
        try:
            fn(*args)
        except Exception:
            traceback.print_exc()

    def on(self, event, fn):
        self.listeners.setdefault(event, []).append(fn)

    def off(self, event, fn):
        if fn in self.listeners.get(event, []):
            self.listeners[event].remove(fn)

    def emit(self, event, *args):
        if event in _MERGE:
            with self._event_lock:
                if (event, args) in self._waiting_events:
                    return
                self._waiting_events.add((event, args))
        self._dispatch(self._deliver, event, args)

    def _deliver(self, event, args):
        with self._event_lock:
            self._waiting_events.discard((event, args) if event in _MERGE else None)
        for fn in list(self.listeners.get(event, [])):
            self._guarded(fn, args)

    # ------------------------------------------------------------ starting and stopping
    def start(self):
        self._started = True
        self.recover_outbox()
        for a in self.config.accounts:
            self.start_account(a)
        self._next_check = time.time() + self.check_every()
        self.clock.start()
        self.helper.submit(self._tidy, prio=9)

    def _tidy(self):
        """Once per start: forget old downloads, and make what's left searchable."""
        limit = self.config.get("keep_mail_mb")
        if limit:
            self.store.trim_bodies(int(limit) * 1024 * 1024)
        for key in self.store.not_indexed(40):
            self._index(*key)
        if self.store.not_indexed(1):
            self.helper.submit(self._tidy_more, prio=9)

    def _tidy_more(self):
        todo = self.store.not_indexed(40)
        for key in todo:
            self._index(*key)
        if len(todo) == 40:
            time.sleep(0.2)
            self.helper.submit(self._tidy_more, prio=9)

    def start_account(self, account):
        self.stop_account(account.id)
        if not account.enabled:
            self.emit("status", account.id)
            return
        box = Mailbox(self, account)
        self.boxes[account.id] = box
        box.start()
        self.check_account(account.id, first=True)
        self.emit("status", account.id)

    def stop_account(self, account_id):
        box = self.boxes.pop(account_id, None)
        if box:
            box.stop()

    def stop(self):
        """Say goodbye: give the last clicks a moment to reach the server, then stop."""
        if self._started:
            self.clock.stop()
            end = time.time() + 3
            while time.time() < end and any(
                    b.state == "ok" and self.store.op_count(aid) for aid, b in self.boxes.items()):
                time.sleep(0.05)
        boxes = list(self.boxes.values())
        for aid in list(self.boxes):
            self.stop_account(aid)
        end = time.time() + 1.5
        for b in boxes:
            for lane in (b.front, b.back):
                if lane.busy_since:
                    lane.conn.cut()
        for b in boxes:
            for t in (b.front, b.back, b.watch):
                t.join(max(0.01, end - time.time()))

    def box(self, account_id):
        return self.boxes.get(account_id)

    # ------------------------------------------------------------ how it's going, for the window
    def state(self, account_id):
        """(state, error text, kind) with state: off | new | ok | offline | error"""
        b = self.boxes.get(account_id)
        if b is None:
            return "off", "", ""
        return b.state, str(b.error or ""), getattr(b.error, "kind", "") or ""

    def working(self, account_id=None):
        boxes = [self.boxes[account_id]] if account_id in self.boxes else \
            (list(self.boxes.values()) if account_id is None else [])
        return any(b.working for b in boxes)

    def checked_at(self):
        """When every working mailbox was last looked at (0: not yet)."""
        times = [b.checked_at for b in self.boxes.values() if b.state in ("ok", "offline")]
        return min(times) if times else 0

    # ------------------------------------------------------------ time
    def check_every(self):
        try:
            minutes = float(self.config.get("check_minutes") or 2)
        except (TypeError, ValueError):
            minutes = 2
        return max(1.0, minutes) * 60

    def until_next(self):
        now = time.time()
        times = [now + 15, self._next_check]
        due = self.outbox_due()
        if due is not None:
            times.append(due)
        return max(0.2, min(times) - now)

    def tick(self, now):
        self.outbox_tick(now)
        self.reminder_tick(now)
        for aid, b in list(self.boxes.items()):
            if b.retry_due():
                b.back.submit(0, self._job_hello, aid, key="hello")
            elif b.state == "ok" and self.store.op_count(aid):
                self.flush_ops(aid)
        if now >= self._next_check:
            self._next_check = now + self.check_every()
            self.refresh_all()

    def _job_hello(self, conn, account_id):
        """A mailbox that couldn't be reached: is it back? (Getting here means yes.)"""
        self._job_sync(conn, account_id, "INBOX")

    def came_back(self, box):
        self.flush_ops(box.account.id)
        self.push_drafts(box.account.id)
        self.check_account(box.account.id)
        self.outbox_retry_network()
        box.watch.wait.set()

    def wake(self, why=""):
        """The computer woke up or changed network: the old lines are dead, whatever they say."""
        self.woke_at = time.time()
        for b in self.boxes.values():
            b.woke_at = self.woke_at
            b.unblock() if b.state == "offline" else None
            for lane in (b.front, b.back):
                lane.conn.suspect = True
                if lane.busy_since:
                    lane.conn.cut()
            b.watch.again()
        self.outbox_retry_network()
        self._next_check = time.time() + 2
        self.clock.ring()

    def set_online(self, online):
        """From the system's own network watcher."""
        was, self.online = self.online, online
        if online:
            self.wake("the network is back" if not was else "the network changed")

    def try_again(self, account_id):
        """“Try again” on a mailbox with a problem."""
        b = self.boxes.get(account_id)
        if b:
            b.unblock()
            self.check_account(account_id)

    # ------------------------------------------------------------ reading
    def parsed(self, key):
        with self._open_lock:
            pm = self._opened.get(key)
            if pm is not None:
                self._opened.move_to_end(key)
            return pm

    def _keep_open(self, key, pm):
        if len(pm.raw) > 12 * 1024 * 1024:
            return
        with self._open_lock:
            self._opened[key] = pm
            self._opened.move_to_end(key)
            while len(self._opened) > OPEN_CACHE:
                self._opened.popitem(last=False)

    def forget_open(self, key):
        with self._open_lock:
            self._opened.pop(key, None)

    def _index(self, account_id, path, uid, pm=None):
        if pm is None:
            raw = self.store.body(account_id, path, uid)
            if not raw:
                return
            try:
                pm = mime.ParsedMessage(raw)
            except Exception:
                self.store.index_body(account_id, path, uid, "")
                return
        files = " ".join(a.filename or "" for a in pm.attachments)
        self.store.index_body(account_id, path, uid, pm.plain_text(), files)

    def open_message(self, account_id, path, uid, callback, progress=None, wait_for_it=True):
        """callback(ParsedMessage or None, error). wait_for_it: this is the message on screen, so a
        wish for another one that's still waiting is dropped. progress(bytes so far, bytes in all)."""
        key = (account_id, path, uid)
        pm = self.parsed(key)
        if pm is not None:
            self.dispatch(callback, pm, None)
            return
        b = self.boxes.get(account_id)
        if b and wait_for_it:
            b.want_open = key

        def local():
            raw = self.store.body(account_id, path, uid, touch=True)
            if not raw:
                return None
            pm = mime.ParsedMessage(raw)
            self._keep_open(key, pm)
            return pm

        def have(pm, err):
            if pm is not None:
                callback(pm, None)
            elif err is not None:
                callback(None, err)
            elif b is None:
                callback(None, MailError("This mailbox is switched off."))
            else:
                b.submit(0, self._job_open, key, wait_for_it, progress, callback=done)

        def done(pm, err):
            if pm is not False:             # False: you went on to another message
                callback(pm, err)
        self.helper.submit(local, have, prio=0)

    def _job_open(self, conn, key, wait_for_it, progress):
        account_id, path, uid = key
        b = self.boxes.get(account_id)
        if wait_for_it and b and b.want_open != key:
            return False
        raw = self.store.body(account_id, path, uid)
        if raw is None:
            raw = self._download(conn, key, progress)
            if raw is None:
                self.store.delete_uids(account_id, path, [uid])
                self.emit("messages", account_id, path)
                raise MailError("This message isn't on the server any more.", "gone")
        pm = mime.ParsedMessage(raw)
        self._keep_open(key, pm)
        try:
            self._index(*key, pm=pm)
        except Exception:
            traceback.print_exc()
        return pm

    def _download(self, conn, key, progress=None):
        account_id, path, uid = key
        conn.select(path, uids=[uid])
        row = self.store.message(account_id, path, uid) or {}
        size = row.get("size") or conn.fetch_size(uid)
        shown = [0.0]

        def step(done, total, _buf):
            if progress and time.monotonic() - shown[0] > 0.15:
                shown[0] = time.monotonic()
                self.dispatch(progress, done, total)
        raw = conn.fetch_body(uid, size, progress=step)
        if raw is None and conn.select(path, force=True):       # look again before saying that it's gone
            raw = conn.fetch_body(uid, size, progress=step)
        if raw is not None:
            self.store.save_body(account_id, path, uid, raw)
        return raw

    def raw_message(self, account_id, path, uid, callback):
        """callback(bytes or None, error): the message exactly as it was sent."""
        def done(pm, err):
            callback(pm.raw if pm is not None else None, err)
        self.open_message(account_id, path, uid, done, wait_for_it=False)

    def fetch_ahead(self, keys):
        """Messages you may open next."""
        for key in keys:
            b = self.boxes.get(key[0])
            if b and b.state == "ok" and key[2] > 0 and self.parsed(key) is None:
                b.back.submit(6, self._job_ahead, key, key=("ahead", key), routine=True)

    def _job_ahead(self, conn, key):
        account_id, path, uid = key
        row = self.store.message(account_id, path, uid)
        if row and (row["size"] or 0) < 600_000 and self.store.body(account_id, path, uid) is None:
            if self._download(conn, key):
                self._index(*key)

    # ------------------------------------------------------------ searching
    def search(self, query, pairs, callback, servers=True):
        """Look on this computer first, then ask the mail servers.
        callback(rows, still looking?) is called more than once. Returns a function that cancels."""
        live = {"on": True, "left": 0, "extra": set()}

        def rows():
            found = self.store.find(query, pairs)
            have = {(r["account"], r["folder"], r["uid"]) for r in found}
            for key in live["extra"] - have:
                r = self.store.message(*key)
                if r and not r["hidden"]:
                    found.append(r)
            found.sort(key=lambda r: r["date"] or 0, reverse=True)
            return found

        def show(found, _err):
            if live["on"] and found is not None:
                callback(found, live["left"] > 0)

        def local():
            self.helper.submit(rows, show, key="search")

        def answer(keys, _err):
            if not live["on"]:
                return
            live["left"] -= 1
            live["extra"].update(keys or ())
            local()

        targets = [(a, p) for a, p in (pairs or []) if self.boxes.get(a) and self.boxes[a].may_try()]
        if servers and targets and not query.empty:
            live["left"] = len(targets)
            for a, p in targets:
                self.boxes[a].submit(4, self._job_search, live, a, p, query, callback=answer)
        local()

        def cancel():
            live["on"] = False
        return cancel

    def _job_search(self, conn, live, account_id, path, query):
        if not live["on"]:
            return []
        conn.select(path)
        uids = conn.find_text(query.imap())[-200:]
        have = set(self.store.uids(account_id, path))
        # brand-new mail is left for the regular check, which also runs the rules and tells you about it
        newest = (self.store.folder(account_id, path) or {}).get("uidnext") or 0
        missing = [u for u in uids if u not in have and (not newest or u < newest)]
        if missing and live["on"]:
            rows = conn.fetch_headers(missing)
            self._add_rows(account_id, path, rows)
        return [(account_id, path, u) for u in uids]
