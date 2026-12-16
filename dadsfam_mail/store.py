"""The local store (SQLite): mail you can read at once and offline, and everything that still has to
reach the server.

Besides the mail itself it holds three things that must survive a crash or a switched-off computer:
    ops      what you did (read, star, move, delete) until the mail server has done it too
    outbox   messages on their way out
    drafts   the message you're busy writing
"""
import json
import re
import sqlite3
import threading
import time

from .paths import DATA_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS folders(
  account TEXT, path TEXT, name TEXT, special TEXT, delim TEXT,
  uidvalidity INTEGER, unread INTEGER DEFAULT 0, total INTEGER DEFAULT 0,
  selectable INTEGER DEFAULT 1, PRIMARY KEY(account, path));
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, account TEXT, folder TEXT, uid INTEGER,
  msgid TEXT, subject TEXT, from_name TEXT, from_addr TEXT, to_addrs TEXT,
  cc_addrs TEXT, date INTEGER, seen INTEGER, flagged INTEGER, answered INTEGER,
  attach INTEGER, snippet TEXT, size INTEGER, thread TEXT, sig TEXT, spam TEXT,
  UNIQUE(account, folder, uid));
CREATE INDEX IF NOT EXISTS msg_by_folder ON messages(account, folder, date DESC);
CREATE INDEX IF NOT EXISTS msg_by_date ON messages(date DESC);
CREATE TABLE IF NOT EXISTS bodies(
  account TEXT, folder TEXT, uid INTEGER, raw BLOB, PRIMARY KEY(account, folder, uid));
CREATE TABLE IF NOT EXISTS spam_words(token TEXT PRIMARY KEY, s INTEGER DEFAULT 0, h INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS spam_meta(k TEXT PRIMARY KEY, v INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS ops(
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, folder TEXT, uidvalidity INTEGER, kind TEXT,
  uids TEXT, dest TEXT, value INTEGER, stage INTEGER DEFAULT 0, tries INTEGER DEFAULT 0,
  created INTEGER, error TEXT);
CREATE INDEX IF NOT EXISTS ops_by_account ON ops(account, id);
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT, msgid TEXT, subject TEXT, rcpts TEXT, raw BLOB,
  created INTEGER, send_at INTEGER, state TEXT, tries INTEGER DEFAULT 0, next_try INTEGER DEFAULT 0,
  error TEXT, kind TEXT, meta TEXT);
CREATE TABLE IF NOT EXISTS drafts(
  id TEXT PRIMARY KEY, account TEXT, raw BLOB, updated INTEGER, meta TEXT);
CREATE TABLE IF NOT EXISTS reminders(
  account TEXT, folder TEXT, uid INTEGER, msgid TEXT, remind_at INTEGER, created INTEGER,
  PRIMARY KEY(account, folder, uid));
CREATE TABLE IF NOT EXISTS people(
  addr TEXT PRIMARY KEY, name TEXT, sent INTEGER DEFAULT 0, got INTEGER DEFAULT 0, last INTEGER DEFAULT 0,
  hidden INTEGER DEFAULT 0);
"""

# columns added since 1.0, so an older cache can be opened by any later version
FOLDER_EXTRA = {"uidnext": "INTEGER", "modseq": "INTEGER", "floor": "INTEGER", "on_server": "INTEGER",
                "synced_at": "INTEGER", "full_at": "INTEGER"}
MESSAGE_EXTRA = {"sig": "TEXT", "spam": "TEXT", "thread": "TEXT", "hidden": "INTEGER DEFAULT 0",
                 "woke": "INTEGER", "indexed": "INTEGER DEFAULT 0"}
BODY_EXTRA = {"size": "INTEGER", "used": "INTEGER"}

MSG_COLS = ("id", "account", "folder", "uid", "msgid", "subject", "from_name", "from_addr",
            "to_addrs", "cc_addrs", "date", "seen", "flagged", "answered", "attach", "snippet", "size", "thread",
            "sig", "spam")
SCHEMA_VERSION = 4
WORDS_PER_MAIL = 120_000           # characters of one message that search looks at
SORT = "COALESCE(woke, date)"      # a message that came back from a reminder counts as new

_ADDR = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")


def _pairs_sql(pairs, prefix=""):
    cond = " OR ".join(f"({prefix}account=? AND {prefix}folder=?)" for _ in pairs)
    return f"({cond})", [x for p in pairs for x in p]


class StoreClosed(Exception):
    """The app is closing; whoever still wants something can stop."""


class Store:
    def __init__(self, path=None):
        self.path = path or (DATA_DIR / "mail.sqlite3")
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=8000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        old = self.db.execute("PRAGMA user_version").fetchone()[0]
        fresh = not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone()
        self._add_columns()
        self.db.executescript(SCHEMA)
        self._add_columns()
        self.fts = self._make_search()
        self._migrate(SCHEMA_VERSION if fresh else old)
        self.db.execute("CREATE INDEX IF NOT EXISTS msg_by_thread ON messages(account, thread)")
        self.db.execute(f"CREATE INDEX IF NOT EXISTS msg_sorted ON messages(account, folder, {SORT} DESC)")
        self.db.execute("CREATE INDEX IF NOT EXISTS msg_by_msgid ON messages(account, msgid)")
        # Reads get a connection of their own per thread. With WAL they never wait for a mail sync
        # that is busy writing, so the window stays smooth while big mailboxes download.
        self._local = threading.local()
        self._readers = []
        self._memory = str(self.path) == ":memory:"
        self._closed = False

    # ------------------------------------------------------------ opening an older cache
    def _add_columns(self):
        for table, extra in (("folders", FOLDER_EXTRA), ("messages", MESSAGE_EXTRA), ("bodies", BODY_EXTRA)):
            have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
            if not have:
                continue
            for col, kind in extra.items():
                if col not in have:
                    if col == "thread":
                        self._no_threads = True
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {kind}")

    def _make_search(self):
        """The full-text index. False when this SQLite was built without it: search then uses the slow way."""
        try:
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE name='words'").fetchone():
                self.db.execute("SELECT rowid FROM words LIMIT 1").fetchone()
            else:
                slim = ", content='', contentless_delete=1" if sqlite3.sqlite_version_info >= (3, 43) else ""
                self.db.execute("CREATE VIRTUAL TABLE words USING fts5(subject, people, body, files, "
                                f"tokenize=\"unicode61 remove_diacritics 2\", prefix='2 3'{slim})")
            self.db.execute("CREATE TRIGGER IF NOT EXISTS words_gone AFTER DELETE ON messages BEGIN "
                            "DELETE FROM words WHERE rowid=old.id; END")
            return True
        except sqlite3.Error as e:
            print("full-text search isn't available:", e)
            return False

    def _migrate(self, ver):
        if ver >= SCHEMA_VERSION:
            self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            return
        db = self.db
        db.execute("BEGIN")
        try:
            if ver == 2:
                # 1.2: previews of HTML-only mail showed raw links and cut-off tags; tidy the saved ones.
                from .mime import preview_clean
                for r in db.execute("SELECT id, snippet FROM messages WHERE snippet LIKE '%<%' "
                                    "OR snippet LIKE '%http%' OR snippet LIKE '%&%'").fetchall():
                    db.execute("UPDATE messages SET snippet=? WHERE id=?", (preview_clean(r[1] or "")[:220], r[0]))
            if getattr(self, "_no_threads", False):
                # Caches from before conversations: refill the headers (downloaded messages are kept).
                db.execute("DELETE FROM messages")
                db.execute("UPDATE folders SET uidvalidity=NULL")
            # 2.0: search, the address book and where each folder's unbroken part begins
            if self.fts:
                db.execute("DELETE FROM words")
                db.execute("INSERT INTO words(rowid, subject, people, body, files) SELECT id, subject, "
                           "COALESCE(from_name,'')||' '||COALESCE(from_addr,'')||' '||COALESCE(to_addrs,'')||' '||"
                           "COALESCE(cc_addrs,''), snippet, '' FROM messages")
            db.execute("UPDATE folders SET floor=(SELECT MIN(uid) FROM messages m WHERE m.account=folders.account "
                       "AND m.folder=folders.path)")
            db.execute("UPDATE bodies SET size=length(raw) WHERE size IS NULL")
            db.execute("DELETE FROM people")
            db.execute("INSERT OR IGNORE INTO people(addr, name, got, last) SELECT lower(from_addr), from_name, "
                       "COUNT(*), MAX(date) FROM messages WHERE from_addr LIKE '%@%' GROUP BY lower(from_addr)")
            for r in db.execute("SELECT m.to_addrs, m.cc_addrs, m.date FROM messages m JOIN folders f ON "
                                "f.account=m.account AND f.path=m.folder WHERE f.special='sent'").fetchall():
                self._count_people(r[0], r[1], r[2], sent=1)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------ plumbing
    def _reader(self):
        if self._memory:
            return None
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=8000")
            c.execute("PRAGMA query_only=1")
            c.execute("PRAGMA cache_size=-8000")
            self._local.conn = c
            self._readers.append(c)
        return c

    def close(self):
        self._closed = True
        for c in self._readers:
            try:
                c.close()
            except Exception:
                pass
        self._readers = []
        with self._lock:
            try:
                self.db.execute("PRAGMA optimize")
                self.db.close()
            except Exception:
                pass

    def _q(self, sql, args=()):
        if self._closed:
            raise StoreClosed
        try:
            c = self._reader()
            if c is None:
                with self._lock:
                    return self.db.execute(sql, args).fetchall()
            return c.execute(sql, args).fetchall()
        except sqlite3.ProgrammingError:
            if self._closed:
                raise StoreClosed from None
            raise

    def _x(self, sql, args=()):
        with self._lock:
            if self._closed:
                raise StoreClosed
            return self.db.execute(sql, args)

    class _Write:
        """with store.write() as db: several changes that count as one."""
        def __init__(self, store):
            self.s = store

        def __enter__(self):
            self.s._lock.acquire()
            if self.s._closed:
                self.s._lock.release()
                raise StoreClosed
            self.outer = self.s.db.in_transaction
            if not self.outer:
                self.s.db.execute("BEGIN IMMEDIATE")
            return self.s.db

        def __exit__(self, kind, *_):
            try:
                if not self.outer:
                    self.s.db.execute("ROLLBACK" if kind else "COMMIT")
            finally:
                self.s._lock.release()
            return False

    def write(self):
        return Store._Write(self)

    def _many(self, sql, rows):
        with self.write() as db:
            db.executemany(sql, rows)

    # ------------------------------------------------------------ folders
    def set_folders(self, account, folders):
        """folders: list of dict(path, name, special, delim, selectable)."""
        with self.write() as db:
            have = {r["path"] for r in db.execute("SELECT path FROM folders WHERE account=?", (account,))}
            for f in folders:
                db.execute("INSERT INTO folders(account,path,name,special,delim,selectable) VALUES(?,?,?,?,?,?) "
                           "ON CONFLICT(account,path) DO UPDATE SET name=excluded.name, special=excluded.special, "
                           "delim=excluded.delim, selectable=excluded.selectable",
                           (account, f["path"], f["name"], f["special"], f["delim"], 1 if f["selectable"] else 0))
            for path in have - {f["path"] for f in folders}:
                for t, c in (("folders", "path"), ("messages", "folder"), ("bodies", "folder"),
                             ("ops", "folder"), ("reminders", "folder")):
                    db.execute(f"DELETE FROM {t} WHERE account=? AND {c}=?", (account, path))

    def rename_folder(self, account, old, new, delim):
        """A folder (and everything in it) got another name on the server: keep the mail we have."""
        with self.write() as db:
            for r in db.execute("SELECT path FROM folders WHERE account=?", (account,)).fetchall():
                p = r["path"]
                if p != old and not (delim and p.startswith(old + delim)):
                    continue
                q = new + p[len(old):]
                name = q.split(delim)[-1] if delim else q
                db.execute("DELETE FROM folders WHERE account=? AND path=?", (account, q))
                db.execute("UPDATE folders SET path=?, name=? WHERE account=? AND path=?", (q, name, account, p))
                for t in ("messages", "bodies", "ops", "reminders"):
                    db.execute(f"UPDATE {t} SET folder=? WHERE account=? AND folder=?", (q, account, p))

    def folders(self, account):
        return [dict(r) for r in self._q("SELECT * FROM folders WHERE account=?", (account,))]

    def folder(self, account, path):
        r = self._q("SELECT * FROM folders WHERE account=? AND path=?", (account, path))
        return dict(r[0]) if r else None

    def special_folder(self, account, special):
        r = self._q("SELECT path FROM folders WHERE account=? AND special=? ORDER BY length(path) LIMIT 1",
                    (account, special))
        return r[0]["path"] if r else None

    def special_pairs(self, special, accounts):
        """[(account, path)] of one kind of folder in the given mailboxes."""
        out = []
        for a in accounts:
            p = self.special_folder(a, special)
            if p:
                out.append((a, p))
        return out

    def update_folder(self, account, path, **values):
        cols = [c for c in values if c in FOLDER_EXTRA or c in ("uidvalidity", "unread", "total")]
        if cols:
            self._x(f"UPDATE folders SET {','.join(c + '=?' for c in cols)} WHERE account=? AND path=?",
                    [values[c] for c in cols] + [account, path])

    def set_counts(self, account, path, unread, total):
        self.update_folder(account, path, unread=max(0, unread), total=max(0, total))

    def adjust_counts(self, account, path, unread=0, total=0):
        self._x("UPDATE folders SET unread=MAX(0, COALESCE(unread,0)+?), total=MAX(0, COALESCE(total,0)+?) "
                "WHERE account=? AND path=?", (unread, total, account, path))

    def clear_folder(self, account, path):
        with self.write() as db:
            for t in ("messages", "bodies", "ops", "reminders"):
                db.execute(f"DELETE FROM {t} WHERE account=? AND folder=?", (account, path))
            db.execute("UPDATE folders SET uidvalidity=NULL, uidnext=NULL, modseq=NULL, floor=NULL, on_server=NULL, "
                       "synced_at=NULL, full_at=NULL WHERE account=? AND path=?", (account, path))

    def forget_account(self, account):
        with self.write() as db:
            for t in ("folders", "messages", "bodies", "ops", "outbox", "drafts", "reminders"):
                db.execute(f"DELETE FROM {t} WHERE account=?", (account,))

    # ------------------------------------------------------------ messages
    def uids(self, account, path, hidden=True):
        """The message numbers we hold. hidden: also those on their way out of the folder."""
        extra = "" if hidden else " AND hidden=0"
        return [r["uid"] for r in self._q(f"SELECT uid FROM messages WHERE account=? AND folder=? AND uid>0{extra} "
                                          "ORDER BY uid", (account, path))]

    def flags(self, account, path):
        """{uid: (seen, flagged, answered, hidden)}"""
        return {r["uid"]: (r["seen"], r["flagged"], r["answered"], r["hidden"]) for r in self._q(
            "SELECT uid, seen, flagged, answered, hidden FROM messages WHERE account=? AND folder=? AND uid>0",
            (account, path))}

    def upsert_messages(self, rows, sent=False):
        """Add messages. Known ones only get their flags updated. Returns how many rows were given."""
        if not rows:
            return 0
        cols = MSG_COLS[1:]
        sql = (f"INSERT INTO messages({','.join(cols)}) VALUES({','.join('?' * len(cols))}) "
               "ON CONFLICT(account,folder,uid) DO UPDATE SET seen=excluded.seen, "
               "flagged=excluded.flagged, answered=excluded.answered, sig=COALESCE(excluded.sig, sig)")
        with self.write() as db:
            for r in rows:
                known = db.execute("SELECT id FROM messages WHERE account=? AND folder=? AND uid=?",
                                   (r["account"], r["folder"], r["uid"])).fetchone()
                db.execute(sql, tuple(r.get(c) for c in cols))
                if known:
                    continue
                mid = db.execute("SELECT id FROM messages WHERE account=? AND folder=? AND uid=?",
                                 (r["account"], r["folder"], r["uid"])).fetchone()[0]
                if self.fts:
                    db.execute("INSERT OR REPLACE INTO words(rowid, subject, people, body, files) VALUES(?,?,?,?,'')",
                               (mid, r.get("subject") or "", self._who(r), r.get("_text") or r.get("snippet") or ""))
                if sent:
                    self._count_people(r.get("to_addrs"), r.get("cc_addrs"), r.get("date"), sent=1)
                elif "@" in (r.get("from_addr") or ""):
                    db.execute("INSERT INTO people(addr,name,got,last) VALUES(?,?,1,?) ON CONFLICT(addr) DO UPDATE "
                               "SET got=got+1, last=MAX(last, excluded.last), "
                               "name=CASE WHEN excluded.name!='' THEN excluded.name ELSE name END",
                               (r["from_addr"].lower(), r.get("from_name") or "", r.get("date") or 0))
        return len(rows)

    @staticmethod
    def _who(r):
        return " ".join(str(r.get(k) or "") for k in ("from_name", "from_addr", "to_addrs", "cc_addrs"))

    def update_flags(self, account, path, flag_rows):
        """flag_rows: list of (seen, flagged, answered, uid)."""
        if flag_rows:
            self._many("UPDATE messages SET seen=?, flagged=?, answered=? WHERE account=? AND folder=? AND uid=?",
                       [(s, f, a, account, path, u) for s, f, a, u in flag_rows])

    def delete_uids(self, account, path, uids):
        uids = list(uids)
        if not uids:
            return
        with self.write() as db:
            for t in ("messages", "bodies", "reminders"):
                db.executemany(f"DELETE FROM {t} WHERE account=? AND folder=? AND uid=?",
                               [(account, path, u) for u in uids])

    def move_rows(self, account, path, mapping, dest):
        """Messages got a new number in another folder: {old uid: new uid}. Text and search go along."""
        with self.write() as db:
            for old, new in mapping.items():
                for t in ("messages", "bodies"):
                    db.execute(f"DELETE FROM {t} WHERE account=? AND folder=? AND uid=?", (account, dest, new))
                    db.execute(f"UPDATE {t} SET folder=?, uid=? WHERE account=? AND folder=? AND uid=?",
                               (dest, new, account, path, old))
                db.execute("UPDATE messages SET hidden=0, woke=NULL WHERE account=? AND folder=? AND uid=?",
                           (account, dest, new))
                db.execute("DELETE FROM reminders WHERE account=? AND folder=? AND uid=?", (account, path, old))

    def visible_counts(self, account, path):
        """(unread, all) of the messages we hold and show."""
        r = self._q(f"SELECT SUM(seen=0) u, COUNT(*) n FROM messages WHERE account=? AND folder=? AND {self._VISIBLE}",
                    (account, path))
        return r[0]["u"] or 0, r[0]["n"] or 0

    def add_local(self, account, path, row, raw):
        """A message that only exists on this computer so far (a draft written without internet).
        It gets a number below zero, so it can't be mistaken for one of the server's."""
        with self.write() as db:
            low = db.execute("SELECT MIN(uid) FROM messages WHERE account=? AND folder=?", (account, path)).fetchone()[0]
            uid = min(low or 0, 0) - 1
            self.upsert_messages([dict(row, account=account, folder=path, uid=uid)])
            db.execute("INSERT OR REPLACE INTO bodies(account,folder,uid,raw,size,used) VALUES(?,?,?,?,?,?)",
                       (account, path, uid, raw, len(raw), int(time.time())))
        return uid

    def hide(self, account, path, uids, on=True):
        """Take messages out of sight while the server still has to move or delete them (or bring them back)."""
        self._many("UPDATE messages SET hidden=? WHERE account=? AND folder=? AND uid=?",
                   [(1 if on else 0, account, path, u) for u in uids])

    def set_flag(self, account, path, uids, column, value):
        assert column in ("seen", "flagged", "answered")
        if isinstance(uids, int):
            uids = [uids]
        self._many(f"UPDATE messages SET {column}=? WHERE account=? AND folder=? AND uid=?",
                   [(1 if value else 0, account, path, u) for u in uids])

    def message(self, account, path, uid):
        r = self._q("SELECT * FROM messages WHERE account=? AND folder=? AND uid=?", (account, path, uid))
        return dict(r[0]) if r else None

    _VISIBLE = ("hidden=0 AND NOT EXISTS (SELECT 1 FROM reminders r WHERE r.account=messages.account AND "
                "r.folder=messages.folder AND r.uid=messages.uid)")

    ONLY = {"unread": "seen=0", "starred": "flagged=1", "attach": "attach=1"}

    def list_messages(self, account, path, limit=5000, only="", whole=False):
        return self.list_unified([(account, path)], limit, only, whole)

    def list_unified(self, folder_pairs, limit=5000, only="", whole=False):
        """Newest first. only: unread | starred | attach; whole: with the rest of each conversation in these folders."""
        if not folder_pairs:
            return []
        cond, args = _pairs_sql(folder_pairs)
        test = self.ONLY.get(only, "")
        if test and whole:
            test = (f"({test} OR (thread!='' AND (account,thread) IN (SELECT account, thread FROM messages WHERE {cond} "
                    f"AND hidden=0 AND {test})))")
            args = args + args
        return [dict(r) for r in self._q(
            f"SELECT * FROM messages WHERE {cond} AND {self._VISIBLE} {'AND ' + test if test else ''} "
            f"ORDER BY {SORT} DESC, uid DESC LIMIT ?", args + [limit])]

    def find_msgid(self, account, msgid, folder=None):
        """Messages with this Message-ID in one mailbox."""
        sql, args = "SELECT * FROM messages WHERE account=? AND msgid=?", [account, msgid]
        if folder:
            sql, args = sql + " AND folder=?", args + [folder]
        return [dict(r) for r in self._q(sql, args)]

    def thread_messages(self, account, thread, skip_folders=()):
        """Every message we hold of one conversation in one mailbox, oldest first."""
        if not thread:
            return []
        rows = self._q("SELECT * FROM messages WHERE account=? AND thread=? AND hidden=0 ORDER BY date ASC, uid ASC",
                       (account, thread))
        out, seen_ids = [], set()
        for r in rows:
            r = dict(r)
            if r["folder"] in skip_folders:
                continue
            mid = (r["msgid"] or "").lower()
            if mid and mid in seen_ids:      # same mail in two folders (e.g. INBOX and All Mail)
                continue
            seen_ids.add(mid)
            out.append(r)
        return out

    def unread_count(self, folder_pairs):
        if not folder_pairs:
            return 0
        cond = " OR ".join("(account=? AND path=?)" for _ in folder_pairs)
        r = self._q(f"SELECT SUM(unread) n FROM folders WHERE {cond}", [x for p in folder_pairs for x in p])
        return r[0]["n"] or 0

    # ------------------------------------------------------------ search
    def find(self, query, folder_pairs=None, limit=1000):
        """query: a search.Query. Newest first."""
        where, args = ["hidden=0"], []
        if query.words:
            ways = []
            if self.fts and query.fts():
                ways.append("id IN (SELECT rowid FROM words WHERE words MATCH ?)")
                args.append(query.fts())
            # also inside words and addresses ("crane" finds bluecrane@…), which an index of whole words misses
            part, vals = [], []
            for w in query.words:
                like = "%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                part.append("(subject LIKE ? ESCAPE '\\' OR from_name LIKE ? ESCAPE '\\' OR from_addr LIKE ? "
                            "ESCAPE '\\' OR to_addrs LIKE ? ESCAPE '\\' OR snippet LIKE ? ESCAPE '\\')")
                vals += [like] * 5
            ways.append("(" + " AND ".join(part) + ")")
            args += vals
            where.append("(" + " OR ".join(ways) + ")")
        for col, values in (("from_name||' '||from_addr", query.sender),
                            ("to_addrs||' '||cc_addrs", query.to), ("subject", query.subject)):
            for v in values:
                where.append(f"({col}) LIKE ? ESCAPE '\\'")
                args.append("%" + v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        for flag, sql in (("files", "attach=1"), ("unread", "seen=0"), ("read", "seen=1"), ("starred", "flagged=1")):
            if getattr(query, flag):
                where.append(sql)
        if query.after:
            where.append("date>=?")
            args.append(query.after)
        if query.before:
            where.append("date<?")
            args.append(query.before)
        if folder_pairs is not None:
            if not folder_pairs:
                return []
            cond, more = _pairs_sql(folder_pairs)
            where.append(cond)
            args += more
        return [dict(r) for r in self._q(
            f"SELECT * FROM messages WHERE {' AND '.join(where)} ORDER BY date DESC LIMIT ?", args + [limit])]

    def index_body(self, account, path, uid, text, files=""):
        """Make the whole text of a downloaded message searchable."""
        if not self.fts:
            return
        with self.write() as db:
            r = db.execute("SELECT * FROM messages WHERE account=? AND folder=? AND uid=?",
                           (account, path, uid)).fetchone()
            if r is None:
                return
            r = dict(r)
            db.execute("INSERT OR REPLACE INTO words(rowid, subject, people, body, files) VALUES(?,?,?,?,?)",
                       (r["id"], r["subject"] or "", self._who(r), (text or r["snippet"] or "")[:WORDS_PER_MAIL],
                        files or ""))
            db.execute("UPDATE messages SET indexed=1 WHERE id=?", (r["id"],))

    def not_indexed(self, limit=50):
        """Downloaded messages whose text can't be searched yet."""
        if not self.fts:
            return []
        return [(r["account"], r["folder"], r["uid"]) for r in self._q(
            "SELECT m.account, m.folder, m.uid FROM messages m JOIN bodies b ON b.account=m.account AND "
            "b.folder=m.folder AND b.uid=m.uid WHERE m.indexed=0 LIMIT ?", (limit,))]

    # ------------------------------------------------------------ whole messages
    def body(self, account, path, uid, touch=False):
        r = self._q("SELECT raw FROM bodies WHERE account=? AND folder=? AND uid=?", (account, path, uid))
        if r and touch:
            self._x("UPDATE bodies SET used=? WHERE account=? AND folder=? AND uid=?",
                    (int(time.time()), account, path, uid))
        return bytes(r[0]["raw"]) if r else None

    def has_bodies(self, account, path):
        return {r["uid"] for r in self._q("SELECT uid FROM bodies WHERE account=? AND folder=?", (account, path))}

    def save_body(self, account, path, uid, raw):
        self._x("INSERT OR REPLACE INTO bodies(account,folder,uid,raw,size,used) VALUES(?,?,?,?,?,?)",
                (account, path, uid, raw, len(raw), int(time.time())))

    def recent_checks(self, account, limit=60):
        """[(what the sender check found, the message's first part or None)] for the newest Inbox mail."""
        return [(r["sig"], r["head"]) for r in self._q(
            "SELECT m.sig AS sig, substr(b.raw,1,16000) AS head FROM messages m LEFT JOIN bodies b ON b.account=m.account "
            "AND b.folder=m.folder AND b.uid=m.uid WHERE m.account=? AND m.folder='INBOX' ORDER BY m.date DESC LIMIT ?",
            (account, limit))]

    def bodies_size(self):
        r = self._q("SELECT SUM(size) s, COUNT(*) n FROM bodies")
        return r[0]["s"] or 0, r[0]["n"] or 0

    def trim_bodies(self, keep_bytes):
        """Forget the messages that weren't opened for longest until the rest fits. They can be downloaded again."""
        total, _ = self.bodies_size()
        if total <= keep_bytes:
            return 0
        gone = []
        for r in self._q("SELECT account, folder, uid, size FROM bodies ORDER BY COALESCE(used,0), size DESC"):
            if total <= keep_bytes * 0.9:
                break
            gone.append((r["account"], r["folder"], r["uid"]))
            total -= r["size"] or 0
        self._many("DELETE FROM bodies WHERE account=? AND folder=? AND uid=?", gone)
        return len(gone)

    def drop_bodies(self):
        self._x("DELETE FROM bodies")
        with self._lock:
            self.db.execute("VACUUM")

    # ------------------------------------------------------------ what still has to reach the server
    def add_op(self, account, folder, kind, uids, dest=None, value=None):
        f = self.folder(account, folder) or {}
        with self.write() as db:
            return db.execute("INSERT INTO ops(account,folder,uidvalidity,kind,uids,dest,value,created) "
                              "VALUES(?,?,?,?,?,?,?,?)",
                              (account, folder, f.get("uidvalidity"), kind, json.dumps(sorted(uids)), dest, value,
                               int(time.time()))).lastrowid

    def ops(self, account=None):
        sql = "SELECT * FROM ops" + (" WHERE account=?" if account else "") + " ORDER BY id"
        out = []
        for r in self._q(sql, (account,) if account else ()):
            d = dict(r)
            d["uids"] = json.loads(d["uids"])
            out.append(d)
        return out

    def op_count(self, account):
        return self._q("SELECT COUNT(*) n FROM ops WHERE account=?", (account,))[0]["n"]

    def update_op(self, op_id, **values):
        cols = [c for c in values if c in ("stage", "tries", "error", "uids", "dest")]
        self._x(f"UPDATE ops SET {','.join(c + '=?' for c in cols)} WHERE id=?",
                [json.dumps(values[c]) if c == "uids" else values[c] for c in cols] + [op_id])

    def drop_op(self, op_id):
        """True when it was still there (so it had not been carried out)."""
        return self._x("DELETE FROM ops WHERE id=?", (op_id,)).rowcount > 0

    # ------------------------------------------------------------ outbox
    def add_out(self, account, msgid, subject, rcpts, raw, send_at, meta=None):
        with self.write() as db:
            return db.execute("INSERT INTO outbox(account,msgid,subject,rcpts,raw,created,send_at,state,meta) "
                              "VALUES(?,?,?,?,?,?,?,'waiting',?)",
                              (account, msgid, subject, json.dumps(rcpts), raw, int(time.time()), float(send_at),
                               json.dumps(meta or {}))).lastrowid

    @staticmethod
    def _out(r):
        d = dict(r)
        d["rcpts"], d["meta"] = json.loads(d["rcpts"] or "[]"), json.loads(d["meta"] or "{}")
        return d

    def outbox(self, states=None):
        """Messages on their way out, without their contents (see out())."""
        rows = [self._out(r) for r in self._q(
            "SELECT id, account, msgid, subject, rcpts, created, send_at, state, tries, next_try, error, kind, meta "
            "FROM outbox ORDER BY send_at, id")]
        return [r for r in rows if states is None or r["state"] in states]

    def out(self, out_id):
        r = self._q("SELECT * FROM outbox WHERE id=?", (out_id,))
        return self._out(r[0]) if r else None

    def update_out(self, out_id, only_state=None, **values):
        """Change a row; with only_state it happens only when the row is still in that state. True if it did."""
        cols = [c for c in values if c in ("state", "tries", "next_try", "error", "kind", "send_at", "meta", "raw",
                                           "rcpts", "subject")]
        vals = [json.dumps(values[c]) if c in ("meta", "rcpts") else values[c] for c in cols]
        sql, args = f"UPDATE outbox SET {','.join(c + '=?' for c in cols)} WHERE id=?", vals + [out_id]
        if only_state:
            sql, args = sql + " AND state=?", args + [only_state]
        return self._x(sql, args).rowcount > 0

    def drop_out(self, out_id, only_states=None):
        sql, args = "DELETE FROM outbox WHERE id=?", [out_id]
        if only_states:
            sql += f" AND state IN ({','.join('?' * len(only_states))})"
            args += list(only_states)
        return self._x(sql, args).rowcount > 0

    # ------------------------------------------------------------ the message you're writing
    def save_local_draft(self, draft_id, account, raw, meta=None):
        self._x("INSERT OR REPLACE INTO drafts(id,account,raw,updated,meta) VALUES(?,?,?,?,?)",
                (draft_id, account, raw, int(time.time()), json.dumps(meta or {})))

    def local_drafts(self):
        out = []
        for r in self._q("SELECT * FROM drafts ORDER BY updated DESC"):
            d = dict(r)
            d["meta"] = json.loads(d["meta"] or "{}")
            out.append(d)
        return out

    def drop_local_draft(self, draft_id):
        self._x("DELETE FROM drafts WHERE id=?", (draft_id,))

    # ------------------------------------------------------------ reminders
    def remind(self, account, path, uid, msgid, when):
        self._x("INSERT OR REPLACE INTO reminders(account,folder,uid,msgid,remind_at,created) VALUES(?,?,?,?,?,?)",
                (account, path, uid, msgid, int(when), int(time.time())))

    def unremind(self, account, path, uid, woke=None):
        with self.write() as db:
            n = db.execute("DELETE FROM reminders WHERE account=? AND folder=? AND uid=?",
                           (account, path, uid)).rowcount
            if woke:
                db.execute("UPDATE messages SET woke=? WHERE account=? AND folder=? AND uid=?",
                           (int(woke), account, path, uid))
        return n > 0

    def reminders(self, due_before=None):
        """[(remind_at, message row)], soonest first."""
        sql = ("SELECT r.remind_at AS remind_at, m.* FROM reminders r JOIN messages m ON m.account=r.account AND "
               "m.folder=r.folder AND m.uid=r.uid WHERE m.hidden=0")
        args = []
        if due_before:
            sql, args = sql + " AND r.remind_at<=?", [int(due_before)]
        out = []
        for r in self._q(sql + " ORDER BY r.remind_at", args):
            d = dict(r)
            out.append((d.pop("remind_at"), d))
        return out

    # ------------------------------------------------------------ people
    def _count_people(self, to_addrs, cc_addrs, date, sent=0):
        from .mime import addresses
        for name, addr in addresses(f"{to_addrs or ''}, {cc_addrs or ''}".strip(", ")):
            if "@" not in addr:
                continue
            self.db.execute("INSERT INTO people(addr,name,sent,last) VALUES(?,?,?,?) ON CONFLICT(addr) DO UPDATE SET "
                            "sent=sent+excluded.sent, last=MAX(last, excluded.last), "
                            "name=CASE WHEN name='' OR name IS NULL THEN excluded.name ELSE name END",
                            (addr.lower(), name or "", sent, date or 0))

    def wrote_to(self, pairs):
        """You just sent mail to these (name, address) pairs."""
        with self.write() as db:
            for name, addr in pairs:
                if "@" in (addr or ""):
                    db.execute("INSERT INTO people(addr,name,sent,last) VALUES(?,?,1,?) ON CONFLICT(addr) DO UPDATE "
                               "SET sent=sent+1, last=excluded.last, hidden=0, "
                               "name=CASE WHEN excluded.name!='' THEN excluded.name ELSE name END",
                               (addr.lower(), name or "", int(time.time())))

    def find_people(self, text, limit=8):
        """Suggestions while you type an address: people you write to first, then whoever writes to you."""
        t = (text or "").strip().lower()
        if not t:
            return []
        esc = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rows = self._q("SELECT name, addr, sent, got, last FROM people WHERE hidden=0 AND (addr LIKE ? ESCAPE '\\' OR "
                       "name LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\') LIMIT 400",
                       (f"%{esc}%", f"{esc}%", f"% {esc}%"))
        now = time.time()

        def score(r):
            start = r["addr"].startswith(t) or any(w.startswith(t) for w in (r["name"] or "").lower().split())
            fresh = max(0.0, 1 - (now - (r["last"] or 0)) / (400 * 86400))
            robot = re.match(r"(no-?reply|do-?not-?reply|mailer|bounce|notif)", r["addr"]) is not None
            return (3 * min(r["sent"], 20) + min(r["got"], 10)) + 12 * start + 6 * fresh - 40 * robot
        rows.sort(key=score, reverse=True)
        return [(r["name"] or "", r["addr"]) for r in rows[:limit]]

    def hide_person(self, addr):
        self._x("UPDATE people SET hidden=1 WHERE addr=?", ((addr or "").lower(),))

    def person_name(self, addr):
        r = self._q("SELECT name FROM people WHERE addr=?", ((addr or "").lower(),))
        return (r[0]["name"] or "") if r else ""

    def sent_people(self):
        """Addresses you have written to."""
        return {r["addr"] for r in self._q("SELECT addr FROM people WHERE sent>0")}

    # ------------------------------------------------------------ spam
    def set_spam(self, account, path, uid, value):
        self._x("UPDATE messages SET spam=? WHERE account=? AND folder=? AND uid=?", (value, account, path, uid))

    def spam_learn(self, tokens, kind, delta=1):
        col = "s" if kind == "spam" else "h"
        with self.write() as db:
            for t in set(tokens):
                db.execute(f"INSERT INTO spam_words(token,{col}) VALUES(?,MAX(0,?)) "
                           f"ON CONFLICT(token) DO UPDATE SET {col}=MAX(0,{col}+?)", (t, delta, delta))
            db.execute("INSERT INTO spam_meta(k,v) VALUES(?,MAX(0,?)) "
                       "ON CONFLICT(k) DO UPDATE SET v=MAX(0,v+?)", (col, delta, delta))

    def spam_counts(self, tokens):
        tokens = list(set(tokens))
        out = {}
        for i in range(0, len(tokens), 400):
            part = tokens[i:i + 400]
            for r in self._q(f"SELECT token,s,h FROM spam_words WHERE token IN ({','.join('?' * len(part))})", part):
                out[r["token"]] = (r["s"], r["h"])
        return out

    def spam_totals(self):
        d = {r["k"]: r["v"] for r in self._q("SELECT k,v FROM spam_meta")}
        return d.get("s", 0), d.get("h", 0)

    def spam_reset(self):
        self._x("DELETE FROM spam_words")
        self._x("DELETE FROM spam_meta")
