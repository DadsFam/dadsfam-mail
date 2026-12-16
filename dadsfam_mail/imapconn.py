"""One IMAP connection to one mailbox, and the commands the app uses on it."""
import email
import imaplib
import json
import re
import ssl
import threading
import time
import traceback

from . import SECRET_STORE, certpins, imapproto as ip, keyring, mime, oauth, utf7
from .errors import INSECURE, MailError, friendly

HEADER_FIELDS = ("FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES CONTENT-TYPE "
                 "CONTENT-TRANSFER-ENCODING AUTHENTICATION-RESULTS REPLY-TO LIST-UNSUBSCRIBE LIST-ID")
FETCH_SPEC = (f"(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})] "
              f"BODY.PEEK[TEXT]<0.2500>)")
CHUNK = 100               # messages per request
PIECE = 512 * 1024        # a big message is downloaded in pieces, so you can see how far it is
STATUS_AT_ONCE = 25
TIMEOUT = 40

SPECIAL_FLAGS = {"\\sent": "sent", "\\drafts": "drafts", "\\trash": "trash", "\\junk": "junk",
                 "\\archive": "archive", "\\all": "all", "\\flagged": "starred"}
SPECIAL_NAMES = {
    "sent": ["sent", "sent items", "sent messages", "sent mail", "gesendet", "verzonden"],
    "drafts": ["drafts", "draft", "concepts", "entwürfe"],
    "trash": ["trash", "deleted items", "deleted messages", "bin", "deleted", "papierkorb"],
    "junk": ["junk", "spam", "junk email", "junk e-mail", "bulk mail"],
    "archive": ["archive", "archives"],
}


def pin_check(account, host, port, sslsock):
    """With "Accept my server's certificate" on, insist on the certificate seen the first time."""
    if not account.allow_untrusted:
        return
    try:
        certpins.check(account.id, host, port, sslsock)
    except certpins.CertChanged:
        raise MailError(f"The security certificate of {host} has changed since you accepted it. This can "
                        "mean someone is trying to listen in, so DadsFam Mail stopped. If your host just "
                        "renewed it, open Mailbox settings, turn “Accept my server's certificate” off, "
                        "save, then turn it on again.", "cert")


def ssl_context(account):
    ctx = ssl.create_default_context()
    if account.allow_untrusted:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def get_secret(account, config):
    if account.auth.startswith("oauth"):
        return None
    pw = keyring.lookup(account.id, "password")
    if pw is None:
        raise MailError(f"The password for this mailbox isn't in the {SECRET_STORE}. "
                        "Open the mailbox settings and type it again.", "auth")
    return pw


def uidset(uids):
    """Compact '1:5,7,9:12' form."""
    uids = sorted(set(int(u) for u in uids))
    out, start, prev = [], None, None
    for u in uids:
        if start is None:
            start = prev = u
        elif u == prev + 1:
            prev = u
        else:
            out.append(f"{start}:{prev}" if start != prev else str(start))
            start = prev = u
    if start is not None:
        out.append(f"{start}:{prev}" if start != prev else str(start))
    return ",".join(out)


def chunks(items, size):
    items = list(items)
    for i in range(0, len(items), size):
        yield items[i:i + size]


class Refused(MailError):
    """The server answered NO: it understood, and won't. `code` is its short reason, like TRYCREATE."""
    def __init__(self, msg, code=""):
        super().__init__(msg)
        self.code = code


class Selected:
    """What the server said when a folder was opened."""
    __slots__ = ("exists", "uidvalidity", "uidnext", "modseq")

    def __init__(self, exists, uidvalidity, uidnext, modseq):
        self.exists, self.uidvalidity, self.uidnext, self.modseq = exists, uidvalidity, uidnext, modseq


class Connection:
    def __init__(self, account, config, password=None):
        self.account = account
        self.config = config
        self.password = password
        self.exists = None          # messages in the open folder when it was opened
        self.settings_path = None   # the hidden folder that shares rules (see settingssync.py)
        self.imap = None
        self.selected = None
        self.knows = 0                # messages from this number on came in after the folder was opened
        self.last_used = 0
        self.caps = set()
        self.suspect = False        # the computer slept or changed network: the line may be dead
        self._sock_lock = threading.Lock()

    # ------------------------------------------------------------ opening and closing
    def connect(self):
        a = self.account
        ctx = ssl_context(a)
        try:
            if a.imap_security == "ssl":
                c = imaplib.IMAP4_SSL(a.imap_host, a.imap_port, ssl_context=ctx, timeout=TIMEOUT)
            else:
                c = imaplib.IMAP4(a.imap_host, a.imap_port, timeout=TIMEOUT)
                if "STARTTLS" in c.capabilities:
                    c.starttls(ssl_context=ctx)
            if not isinstance(c.sock, ssl.SSLSocket):
                # Never send a password or a sign-in token without encryption.
                try:
                    c.shutdown()
                except Exception:
                    pass
                raise MailError(INSECURE.format(host=a.imap_host, port=a.imap_port), "insecure")
            pin_check(a, a.imap_host, a.imap_port, c.sock)
            user = a.username or a.email
            if a.auth.startswith("oauth"):
                token = oauth.access_token(a, self.config)
                auth = oauth.xoauth2_string(user, token).encode()
                c.authenticate("XOAUTH2", lambda _: auth)
            else:
                pw = self.password if self.password is not None else get_secret(a, self.config)
                try:
                    c.login(user, pw)
                except UnicodeEncodeError:
                    c._encoding = "utf-8"  # passwords with accents: try UTF-8
                    c.login(user, pw)
            typ, data = c.capability()
            self.caps = set(data[0].decode().upper().split()) if data and data[0] else set()
        except Exception as e:
            raise friendly(e, a.imap_host) from e
        with self._sock_lock:
            self.imap = c
        self.selected = None
        self.suspect = False
        self.last_used = time.time()

    def close(self, politely=True):
        with self._sock_lock:
            c, self.imap = self.imap, None
        self.selected = None
        if c:
            try:
                if politely and not self.suspect:
                    c.sock.settimeout(4)
                    c.logout()
                else:
                    c.shutdown()
            except Exception:
                pass

    def cut(self):
        """Break the line from another thread, so whoever is waiting on it stops waiting."""
        with self._sock_lock:
            c = self.imap
        if c:
            try:
                c.sock.shutdown(2)
            except Exception:
                pass

    def ensure(self):
        """Connected and alive."""
        if self.imap is None:
            self.connect()
            return
        idle = time.time() - self.last_used
        if self.suspect or idle > 120 or idle < -5:
            try:
                self.imap.sock.settimeout(6)
                self.imap.noop()
                self.imap.sock.settimeout(TIMEOUT)
                self.suspect = False
            except Exception:
                self.close(politely=False)
                self.connect()
        self.last_used = time.time()

    def check(self, typ, data, what):
        if typ != "OK":
            msg = (data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else str(data))
            low = msg.lower()
            if "try again" in low or "temporar" in low or "[unavailable]" in low or "[inuse]" in low:
                raise MailError(f"{self.account.imap_host} is busy for a moment: {msg}", "network")
            m = re.match(r"\s*\[([A-Z]+)", msg)
            raise Refused(f"{what} failed: {msg}", m.group(1) if m else "")
        return data

    def _uid(self, command, *args):
        """UID FETCH/SEARCH/STORE/... with the arguments just as given. imaplib's own uid() changes what it
        accepts from one Python version to the next; 3.15 has no room for CHANGEDSINCE, for one."""
        c = self.imap
        typ, dat = c._simple_command("UID", command, *args)
        return c._untagged_response(typ, dat, "SEARCH" if command == "SEARCH" else "FETCH")

    # ------------------------------------------------------------ folders
    def _folders_from(self, data):
        out = []
        self.settings_path = None
        from .settingssync import FOLDER_NAME
        for flags, delim, raw in ip.parse_list(data):
            path = utf7.decode(raw)
            leaf0 = path.split(delim)[-1] if delim else path
            if leaf0 == FOLDER_NAME and path.count(delim or "\0") <= 1:
                # where rules are shared between computers: never shown, never synced as mail
                self.settings_path = path
                continue
            special = ""
            if path.upper() == "INBOX":
                path, special = "INBOX", "inbox"
            else:
                for f in flags:
                    if f in SPECIAL_FLAGS:
                        special = SPECIAL_FLAGS[f]
            leaf = path.split(delim)[-1] if delim else path
            out.append({"path": path, "name": "Inbox" if special == "inbox" else leaf,
                        "special": special, "delim": delim or "",
                        "selectable": "\\noselect" not in flags and "\\nonexistent" not in flags})
        # name-based guesses for servers without SPECIAL-USE (common on cPanel)
        taken = {f["special"] for f in out if f["special"]}
        for kind, names in SPECIAL_NAMES.items():
            if kind in taken:
                continue
            for f in sorted(out, key=lambda f: f["path"].count(f["delim"] or "\0")):
                if not f["special"] and f["selectable"] and f["name"].lower() in names:
                    f["special"] = kind
                    break
        for kind, path in (getattr(self.account, "folders", None) or {}).items():       # the ones you chose yourself
            mine = next((f for f in out if f["path"] == path and f["selectable"] and f["special"] != "inbox"), None)
            if mine:
                for f in out:
                    if f["special"] == kind:
                        f["special"] = ""
                mine["special"] = kind
        return out

    def list_folders(self):
        typ, data = self.imap.list('""', "*")
        self.check(typ, data, "Listing folders")
        return self._folders_from(data)

    STATUS_ITEMS = "(MESSAGES UNSEEN)"

    def statuses(self, paths):
        """{path: (unread, total)} for many folders, asked in as few round trips as possible."""
        c = self.imap
        found = {}
        for part in chunks(paths, STATUS_AT_ONCE):
            tags = []
            c.untagged_responses.pop("STATUS", None)
            for p in part:
                # several questions on the line at once; the answers come back together
                tags.append(c._command("STATUS", ip.quote_mailbox(p), self.STATUS_ITEMS))
            for tag in tags:
                c._command_complete("STATUS", tag)
            _, data = c.response("STATUS")
            found.update(ip.parse_status(data))
        out = {}
        for p in paths:
            st = found.get(utf7.encode(p)) or found.get(p)
            if st is None and p == "INBOX":
                st = next((v for k, v in found.items() if k.upper() == "INBOX"), None)
            if st and "MESSAGES" in st:
                out[p] = (st.get("UNSEEN", 0), st["MESSAGES"])
        return out

    def list_with_counts(self):
        """The folders and their counts in one go, for servers that can (LIST-STATUS)."""
        c = self.imap
        c.untagged_responses.pop("STATUS", None)
        typ, dat = c._simple_command("LIST", '""', '"*"', "RETURN", f"(SPECIAL-USE STATUS {self.STATUS_ITEMS})")
        typ, data = c._untagged_response(typ, dat, "LIST")
        self.check(typ, data, "Listing folders")
        _, sdata = c.response("STATUS")
        st = ip.parse_status(sdata)
        counts = {}
        for name, v in st.items():
            path = utf7.decode(name)
            counts["INBOX" if path.upper() == "INBOX" else path] = (v.get("UNSEEN", 0), v.get("MESSAGES", 0))
        return self._folders_from(data), counts

    def select(self, path, force=False, uids=()):
        """Open a folder. Returns a Selected, or None when it was open already. uids: the messages it's about. One that
        came in after this line opened the folder isn't there yet for this line: the server says OK to everything you
        ask about it and does nothing (RFC 3501, 6.4.8). Then the folder is opened again."""
        if self.selected == path and not force and (not uids or max(uids) < self.knows):
            return None
        c = self.imap
        if "CONDSTORE" in self.caps:
            # imaplib's own select() has no room for (CONDSTORE), which also tells the last change number
            c.untagged_responses = {}
            c.is_readonly = False
            typ, dat = c._simple_command("SELECT", ip.quote_mailbox(path), "(CONDSTORE)")
            if typ == "OK":
                c.state = "SELECTED"
                c.is_readonly = "READ-ONLY" in c.untagged_responses     # a shared folder you may only look at
                typ, data = c._untagged_response(typ, dat, "EXISTS")
            else:
                c.state = "AUTH"
                data = dat
        else:
            try:
                typ, data = c.select(ip.quote_mailbox(path))
            except imaplib.IMAP4.readonly:
                typ, data = c.select(ip.quote_mailbox(path), readonly=True)
        if typ != "OK":
            self.selected = None
        self.check(typ, data, f"Opening {path}")

        def number(name):
            _, d = c.response(name)
            try:
                return int(d[-1]) if d and d[-1] else None
            except (TypeError, ValueError):
                return None
        self.selected = path
        self.exists = int(data[-1] or 0) if data else 0
        after = number("UIDNEXT")
        self.knows = after or 0
        return Selected(self.exists, number("UIDVALIDITY"), after,
                        number("HIGHESTMODSEQ"))

    def create(self, path):
        typ, data = self.imap.create(ip.quote_mailbox(path))
        self.check(typ, data, f"Creating {path}")
        try:
            self.imap.subscribe(ip.quote_mailbox(path))
        except Exception:
            pass

    def rename(self, old, new):
        typ, data = self.imap.rename(ip.quote_mailbox(old), ip.quote_mailbox(new))
        self.check(typ, data, "Renaming the folder")
        for fn, p in ((self.imap.unsubscribe, old), (self.imap.subscribe, new)):
            try:
                fn(ip.quote_mailbox(p))
            except Exception:
                pass

    def remove_folder(self, path):
        if self.selected == path:
            self.select("INBOX")
        typ, data = self.imap.delete(ip.quote_mailbox(path))
        self.check(typ, data, "Deleting the folder")

    # ------------------------------------------------------------ looking
    def uid_search(self, *criteria):
        typ, data = self._uid("SEARCH", *criteria)
        self.check(typ, data, "Searching")
        return [int(x) for x in b" ".join(d for d in data if d).split() if x.isdigit()]

    def find_text(self, keys):
        """Search with keys from search.Query.imap(), in any alphabet."""
        parts, text = [], None
        plain = all(k.isascii() if isinstance(k, str) else k[1].isascii() for k in keys)
        if plain:
            for k in keys:
                parts += [k] if isinstance(k, str) else [k[0], ip.quote(k[1])]
            return self.uid_search(*(parts or ["ALL"]))
        # Accents need a literal, and imaplib can carry one per command: ask per word and keep what matches all
        hits = None
        for k in keys:
            if isinstance(k, str):
                got = set(self.uid_search(k))
            elif k[1].isascii():
                got = set(self.uid_search(k[0], ip.quote(k[1])))
            else:
                text = k[1].encode("utf-8")
                self.imap.literal = text
                got = set(self.uid_search("CHARSET", "UTF-8", k[0]))
            hits = got if hits is None else hits & got
            if not hits:
                return []
        return sorted(hits or ())

    def fetch_headers(self, uids, on_part=None):
        rows = []
        for part in chunks(sorted(uids, reverse=True), CHUNK):      # newest first
            typ, data = self._uid("FETCH", uidset(part), FETCH_SPEC)
            self.check(typ, data, "Fetching messages")
            got = []
            for d in ip.parse_fetch(data):
                if "UID" not in d or not any(k.startswith("BODY[HEADER") for k in d):
                    continue            # news about some other message, sent along by the server
                try:
                    got.append(self._row(d))
                except Exception:
                    traceback.print_exc()
            rows += got
            if on_part:
                on_part(got)
        return rows

    def _row(self, d):
        uid = int(d["UID"])
        hdr = ip.as_bytes(ip.body_key(d, "BODY[HEADER"))
        txt = ip.as_bytes(ip.body_key(d, "BODY[TEXT]"))
        m = email.message_from_bytes(hdr)
        flags = ip.flags_of(d)
        fallback = None
        if d.get("INTERNALDATE"):
            try:
                tt = imaplib.Internaldate2tuple(b'INTERNALDATE "' + str(d["INTERNALDATE"]).encode() + b'"')
                fallback = int(time.mktime(tt)) if tt else None
            except Exception:
                pass
        frm = mime.addresses(m.get("From"))
        snippet, attach, fulltext, links = mime.preview_parts(hdr, txt)
        try:
            from . import spam as _spam
            sig = json.dumps(_spam.header_signals(m, frm[0][0] if frm else "", frm[0][1] if frm else ""))
        except Exception:
            sig = None
        msgid = str(m.get("Message-ID") or "").strip()
        subject = mime.decode_str(m.get("Subject")) or ""
        date = mime.parse_date(m.get("Date"), fallback) if m.get("Date") else (fallback or int(time.time()))
        return {
            "uid": uid, "msgid": msgid,
            "thread": mime.thread_key(msgid, m.get("In-Reply-To"), m.get("References"), subject),
            "subject": subject,
            "from_name": frm[0][0] if frm else "", "from_addr": frm[0][1] if frm else "",
            "to_addrs": mime.fmt_addresses(mime.addresses(m.get("To"))),
            "cc_addrs": mime.fmt_addresses(mime.addresses(m.get("Cc"))),
            "date": date,
            "seen": int("\\Seen" in flags), "flagged": int("\\Flagged" in flags),
            "answered": int("\\Answered" in flags), "attach": int(attach),
            "snippet": snippet, "size": int(d.get("RFC822.SIZE") or 0),
            "sig": sig, "spam": None, "_text": fulltext, "_links": links,
        }

    def fetch_flags(self, uids, since=None):
        """{uid: flags}. uids: a set like "5:*" or "1,4,9". since: only what changed after that change number."""
        extra = [f"(CHANGEDSINCE {since})"] if since else []
        typ, data = self._uid("FETCH", uids, "(UID FLAGS)", *extra)
        self.check(typ, data, "Checking messages")
        out = {}
        for d in ip.parse_fetch(data):
            if "UID" in d and "FLAGS" in d:
                out[int(d["UID"])] = ip.flags_of(d)
        return out

    def fetch_flags_by_place(self, low, high=None):
        """The numbers of messages by their place in the folder: the last 300 of 80 000 without asking
        about the other 79 700."""
        c = self.imap
        typ, dat = c._simple_command("FETCH", f"{low}:{high or '*'}", "(UID FLAGS)")
        typ, data = c._untagged_response(typ, dat, "FETCH")
        self.check(typ, data, "Checking messages")
        return {int(d["UID"]): ip.flags_of(d) for d in ip.parse_fetch(data) if "UID" in d}

    def exists_now(self, default=0):
        return self.exists if self.exists is not None else default

    def fetch_all_headers(self, uids):
        """{uid: [(name, value), ...]} with every header line."""
        out = {}
        for part in chunks(sorted(uids), CHUNK):
            typ, data = self._uid("FETCH", uidset(part), "(UID BODY.PEEK[HEADER])")
            self.check(typ, data, "Reading the message headers")
            for d in ip.parse_fetch(data):
                raw = ip.body_key(d, "BODY[HEADER]")
                if "UID" in d and raw is not None:
                    m = email.message_from_bytes(ip.as_bytes(raw))
                    out[int(d["UID"])] = [(str(k), mime.decode_str(str(v))) for k, v in m.raw_items()]
        return out

    def fetch_size(self, uid):
        typ, data = self._uid("FETCH", str(uid), "(UID RFC822.SIZE)")
        self.check(typ, data, "Opening the message")
        for d in ip.parse_fetch(data):
            if int(d.get("UID", -1)) == int(uid) and d.get("RFC822.SIZE"):
                return int(d["RFC822.SIZE"])
        return 0

    def fetch_body(self, uid, size=0, progress=None, have=b""):
        """The whole message. Big ones come in pieces; `have` is what an earlier, broken-off try got."""
        if not have and size <= PIECE * 2:
            return self._piece(uid, "BODY.PEEK[]")
        buf = bytearray(have)
        while True:
            part = self._piece(uid, f"BODY.PEEK[]<{len(buf)}.{PIECE}>")
            if part is None:
                return None
            buf += part
            if progress:
                progress(len(buf), max(size, len(buf)), buf)
            if len(part) < PIECE:
                return bytes(buf)

    def _piece(self, uid, what):
        typ, data = self._uid("FETCH", str(uid), f"(UID {what})")
        self.check(typ, data, "Opening the message")
        for d in ip.parse_fetch(data):
            if int(d.get("UID", -1)) == int(uid) and ip.body_key(d, "BODY[]") is not None:
                return ip.as_bytes(ip.body_key(d, "BODY[]"))
        return None

    # ------------------------------------------------------------ changing
    def store_flag(self, uids, flag, on):
        uids = [uids] if isinstance(uids, int) else uids
        for part in chunks(uids, 400):
            typ, data = self._uid("STORE", uidset(part), "+FLAGS.SILENT" if on else "-FLAGS.SILENT", f"({flag})")
            self.check(typ, data, "Updating the message")

    def _where_to(self, dat):
        """The COPYUID answer: where the messages went. Servers put it in the last line or in one of its own."""
        extra = []
        _, d = self.imap.response("COPYUID")
        for x in d or []:
            if isinstance(x, bytes):
                extra.append(b"COPYUID " + x)
        return ip.parse_copyuid(list(dat or []) + extra)

    def copy(self, uids, dest):
        """Returns {uid: uid in the other folder}, or {} when the server doesn't say."""
        c, out = self.imap, {}
        for part in chunks(uids, 400):
            c.untagged_responses.pop("COPYUID", None)
            typ, dat = c._simple_command("UID", "COPY", uidset(part), ip.quote_mailbox(dest))
            self.check(typ, dat, "Copying the message")
            out.update(self._where_to(dat))
        return out

    def move(self, uids, dest):
        """Move in one step, for servers that can. Otherwise copy() and then expunge()."""
        c, out = self.imap, {}
        if "MOVE" not in self.caps:
            out = self.copy(uids, dest)
            self.expunge(uids)
            return out
        for part in chunks(uids, 400):
            c.untagged_responses.pop("COPYUID", None)
            typ, dat = c._simple_command("UID", "MOVE", uidset(part), ip.quote_mailbox(dest))
            self.check(typ, dat, "Moving the message")
            out.update(self._where_to(dat))
        return out

    def expunge(self, uids):
        """Remove exactly these messages for good."""
        uids = list(uids)
        self.store_flag(uids, r"\Deleted", True)
        if "UIDPLUS" in self.caps:
            for part in chunks(uids, 400):
                typ, data = self._uid("EXPUNGE", uidset(part))
                self.check(typ, data, "Deleting the message")
            return
        # A plain EXPUNGE clears everything marked as deleted, also what another program marked and
        # perhaps still wants to show. Take those marks off for a moment, so only ours go.
        others = set(self.uid_search("DELETED")) - set(uids)
        if others:
            self.store_flag(others, r"\Deleted", False)
        try:
            typ, data = self.imap.expunge()
            self.check(typ, data, "Deleting the message")
        finally:
            if others:
                self.store_flag(others, r"\Deleted", True)

    def append(self, path, raw, flags=r"(\Seen)"):
        typ, data = self.imap.append(ip.quote_mailbox(path), flags,
                                     imaplib.Time2Internaldate(time.time()), raw)
        self.check(typ, data, f"Saving to {path}")
        m = re.search(rb"APPENDUID \d+ (\d+)", data[0] or b"") if data and isinstance(data[0], bytes) else None
        return int(m.group(1)) if m else None

    def find_msgid(self, msgid):
        """UIDs in the open folder of the message with this Message-ID."""
        msgid = (msgid or "").strip()
        return self.uid_search("HEADER", "Message-ID", ip.quote(msgid)) if msgid else []
