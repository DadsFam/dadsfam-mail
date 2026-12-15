"""Local SQLite cache so mail shows instantly, even before the network answers."""
import sqlite3
import threading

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
"""

MSG_COLS = ("id", "account", "folder", "uid", "msgid", "subject", "from_name", "from_addr",
            "to_addrs", "cc_addrs", "date", "seen", "flagged", "answered", "attach", "snippet", "size", "thread", "sig", "spam")
SCHEMA_VERSION = 3


class Store:
    def __init__(self, path=None):
        self.path = path or (DATA_DIR / "mail.sqlite3")
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self._pre_migrate()
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.execute("CREATE INDEX IF NOT EXISTS msg_by_thread ON messages(account, thread)")
        self.db.execute("PRAGMA busy_timeout=5000")
        # Reads get a connection of their own per thread. With WAL they never wait for a mail sync
        # that is busy writing, so the window stays smooth while big mailboxes download.
        self._local = threading.local()
        self._readers = []
        self._memory = str(self.path) == ":memory:"

    def _reader(self):
        if self._memory:
            return None
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=5000")
            c.execute("PRAGMA query_only=1")
            c.execute("PRAGMA cache_size=-8000")
            self._local.conn = c
            self._readers.append(c)
        return c

    def close(self):
        for c in self._readers:
            try:
                c.close()
            except Exception:
                pass
        self._readers = []
        try:
            self.db.close()
        except Exception:
            pass

    def _pre_migrate(self):
        """Columns that indexes in SCHEMA rely on must exist before SCHEMA runs."""
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(messages)")}
        if cols:
            for c in ("sig", "spam"):
                if c not in cols:
                    self.db.execute(f"ALTER TABLE messages ADD COLUMN {c} TEXT")

    def _migrate(self):
        ver = self.db.execute("PRAGMA user_version").fetchone()[0]
        if ver >= SCHEMA_VERSION:
            return
        if ver == 2:
            # 1.2: previews of HTML-only mail showed raw links and cut-off tags; tidy the saved ones.
            from .mime import preview_clean
            rows = self.db.execute("SELECT id, snippet FROM messages WHERE snippet LIKE '%<%' "
                                   "OR snippet LIKE '%http%' OR snippet LIKE '%&%'").fetchall()
            self.db.execute("BEGIN")
            for r in rows:
                self.db.execute("UPDATE messages SET snippet=? WHERE id=?", (preview_clean(r[1] or "")[:220], r[0]))
            self.db.execute("COMMIT")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(messages)")}
        if "thread" not in cols:
            self.db.execute("ALTER TABLE messages ADD COLUMN thread TEXT")
            # Older caches have no conversation keys: drop the header cache so it refills with them.
            # Downloaded bodies are kept.
            self.db.execute("DELETE FROM messages")
            self.db.execute("UPDATE folders SET uidvalidity=NULL")
        self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")

    def _q(self, sql, args=()):
        c = self._reader()
        if c is None:
            with self._lock:
                return self.db.execute(sql, args).fetchall()
        return c.execute(sql, args).fetchall()

    def _x(self, sql, args=()):
        with self._lock:
            self.db.execute(sql, args)

    def _many(self, sql, rows):
        with self._lock:
            self.db.execute("BEGIN")
            try:
                self.db.executemany(sql, rows)
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    # folders
    def set_folders(self, account, folders):
        """folders: list of dict(path, name, special, delim, selectable)."""
        with self._lock:
            old = {r["path"]: r for r in self._q("SELECT * FROM folders WHERE account=?", (account,))}
            keep = {f["path"] for f in folders}
            self.db.execute("BEGIN")
            try:
                for f in folders:
                    o = old.get(f["path"])
                    self.db.execute(
                        "INSERT OR REPLACE INTO folders(account,path,name,special,delim,uidvalidity,unread,total,selectable)"
                        " VALUES(?,?,?,?,?,?,?,?,?)",
                        (account, f["path"], f["name"], f["special"], f["delim"],
                         o["uidvalidity"] if o else None, o["unread"] if o else 0,
                         o["total"] if o else 0, 1 if f["selectable"] else 0))
                for path in set(old) - keep:
                    self.db.execute("DELETE FROM folders WHERE account=? AND path=?", (account, path))
                    self.db.execute("DELETE FROM messages WHERE account=? AND folder=?", (account, path))
                    self.db.execute("DELETE FROM bodies WHERE account=? AND folder=?", (account, path))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

    def folders(self, account):
        return [dict(r) for r in self._q("SELECT * FROM folders WHERE account=?", (account,))]

    def folder(self, account, path):
        r = self._q("SELECT * FROM folders WHERE account=? AND path=?", (account, path))
        return dict(r[0]) if r else None

    def special_folder(self, account, special):
        r = self._q("SELECT path FROM folders WHERE account=? AND special=?", (account, special))
        return r[0]["path"] if r else None

    def set_uidvalidity(self, account, path, value):
        self._x("UPDATE folders SET uidvalidity=? WHERE account=? AND path=?", (value, account, path))

    def set_counts(self, account, path, unread, total):
        self._x("UPDATE folders SET unread=?, total=? WHERE account=? AND path=?",
                (unread, total, account, path))

    def adjust_unread(self, account, path, delta):
        self._x("UPDATE folders SET unread=MAX(0, unread+?) WHERE account=? AND path=?", (delta, account, path))

    def clear_folder(self, account, path):
        self._x("DELETE FROM messages WHERE account=? AND folder=?", (account, path))
        self._x("DELETE FROM bodies WHERE account=? AND folder=?", (account, path))

    def forget_account(self, account):
        for t in ("folders", "messages", "bodies"):
            self._x(f"DELETE FROM {t} WHERE account=?", (account,))

    # messages
    def uids(self, account, path):
        return [r["uid"] for r in self._q("SELECT uid FROM messages WHERE account=? AND folder=? ORDER BY uid",
                                          (account, path))]

    def max_uid(self, account, path):
        r = self._q("SELECT MAX(uid) m FROM messages WHERE account=? AND folder=?", (account, path))
        return r[0]["m"] or 0

    def min_uid(self, account, path):
        r = self._q("SELECT MIN(uid) m FROM messages WHERE account=? AND folder=?", (account, path))
        return r[0]["m"] or 0

    def upsert_messages(self, rows):
        cols = MSG_COLS[1:]
        sql = (f"INSERT INTO messages({','.join(cols)}) VALUES({','.join('?' * len(cols))}) "
               "ON CONFLICT(account,folder,uid) DO UPDATE SET seen=excluded.seen, "
               "flagged=excluded.flagged, answered=excluded.answered, sig=COALESCE(excluded.sig, sig)")
        self._many(sql, [tuple(r.get(c) for c in cols) for r in rows])

    def update_flags(self, account, path, flag_rows):
        """flag_rows: list of (seen, flagged, answered, uid)."""
        self._many("UPDATE messages SET seen=?, flagged=?, answered=? WHERE account=? AND folder=? AND uid=?",
                   [(s, f, a, account, path, u) for s, f, a, u in flag_rows])

    def delete_uids(self, account, path, uids):
        self._many("DELETE FROM messages WHERE account=? AND folder=? AND uid=?",
                   [(account, path, u) for u in uids])
        self._many("DELETE FROM bodies WHERE account=? AND folder=? AND uid=?",
                   [(account, path, u) for u in uids])

    def set_flag(self, account, path, uid, column, value):
        assert column in ("seen", "flagged", "answered")
        self._x(f"UPDATE messages SET {column}=? WHERE account=? AND folder=? AND uid=?",
                (1 if value else 0, account, path, uid))

    def message(self, account, path, uid):
        r = self._q("SELECT * FROM messages WHERE account=? AND folder=? AND uid=?", (account, path, uid))
        return dict(r[0]) if r else None

    def list_messages(self, account, path, limit=5000):
        return [dict(r) for r in self._q(
            "SELECT * FROM messages WHERE account=? AND folder=? ORDER BY date DESC, uid DESC LIMIT ?",
            (account, path, limit))]

    def list_unified(self, folder_pairs, limit=5000):
        if not folder_pairs:
            return []
        cond = " OR ".join("(account=? AND folder=?)" for _ in folder_pairs)
        args = [x for p in folder_pairs for x in p]
        return [dict(r) for r in self._q(
            f"SELECT * FROM messages WHERE {cond} ORDER BY date DESC, uid DESC LIMIT ?", args + [limit])]

    def search(self, text, folder_pairs=None, limit=1000):
        like = f"%{text}%"
        cond = "(subject LIKE ? OR from_name LIKE ? OR from_addr LIKE ? OR to_addrs LIKE ? OR snippet LIKE ?)"
        args = [like] * 5
        if folder_pairs:
            cond += " AND (" + " OR ".join("(account=? AND folder=?)" for _ in folder_pairs) + ")"
            args += [x for p in folder_pairs for x in p]
        return [dict(r) for r in self._q(
            f"SELECT * FROM messages WHERE {cond} ORDER BY date DESC LIMIT ?", args + [limit])]

    def thread_messages(self, account, thread, skip_folders=()):
        """Every cached message of one conversation in one account, oldest first."""
        if not thread:
            return []
        rows = self._q("SELECT * FROM messages WHERE account=? AND thread=? ORDER BY date ASC, uid ASC",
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
        total = 0
        for a, p in folder_pairs:
            f = self.folder(a, p)
            if f:
                total += f["unread"] or 0
        return total

    # bodies
    def body(self, account, path, uid):
        r = self._q("SELECT raw FROM bodies WHERE account=? AND folder=? AND uid=?", (account, path, uid))
        return bytes(r[0]["raw"]) if r else None

    def save_body(self, account, path, uid, raw):
        self._x("INSERT OR REPLACE INTO bodies(account,folder,uid,raw) VALUES(?,?,?,?)", (account, path, uid, raw))

    def known_addresses(self, limit=2000):
        rows = self._q("SELECT from_name, from_addr, COUNT(*) n FROM messages WHERE from_addr != '' "
                       "GROUP BY lower(from_addr) ORDER BY n DESC LIMIT ?", (limit,))
        return [(r["from_name"], r["from_addr"]) for r in rows]

    def sent_people(self):
        """Addresses you have written to (To/Cc of mail in any Sent folder)."""
        rows = self._q("SELECT m.to_addrs, m.cc_addrs FROM messages m JOIN folders f "
                       "ON f.account=m.account AND f.path=m.folder WHERE f.special='sent' LIMIT 20000")
        out = set()
        import re as _re
        for r in rows:
            for a in _re.findall(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+", f"{r['to_addrs'] or ''} {r['cc_addrs'] or ''}"):
                out.add(a.lower())
        return out

    # spam
    def set_spam(self, account, path, uid, value):
        self._x("UPDATE messages SET spam=? WHERE account=? AND folder=? AND uid=?", (value, account, path, uid))

    def spam_learn(self, tokens, kind, delta=1):
        col = "s" if kind == "spam" else "h"
        with self._lock:
            self.db.execute("BEGIN")
            try:
                for t in set(tokens):
                    self.db.execute(f"INSERT INTO spam_words(token,{col}) VALUES(?,MAX(0,?)) "
                                    f"ON CONFLICT(token) DO UPDATE SET {col}=MAX(0,{col}+?)", (t, delta, delta))
                self.db.execute("INSERT INTO spam_meta(k,v) VALUES(?,MAX(0,?)) "
                                "ON CONFLICT(k) DO UPDATE SET v=MAX(0,v+?)", (col, delta, delta))
                self.db.execute("COMMIT")
            except Exception:
                self.db.execute("ROLLBACK")
                raise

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
