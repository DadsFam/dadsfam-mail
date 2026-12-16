"""A pretend mail server for the tests: IMAP and SMTP over TLS, kept in memory.

It answers like a real server (UIDs, flags, IDLE, MOVE, UIDPLUS, SPECIAL-USE, literals), and it can
be told to misbehave: drop the line at a chosen moment, answer slowly, refuse a command or hide an
extension. Nothing here is part of the app, and it only listens on this computer.

    srv = MailServer()                     # starts IMAP and SMTP on free ports of 127.0.0.1
    srv.box("INBOX").add(make_mail(...))
    srv.stop()
"""
import base64
import email
import email.policy
import os
import re
import socket
import ssl
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path

CRLF = b"\r\n"


# ------------------------------------------------------------------ certificate
_cert = None
_cert_lock = threading.Lock()


def test_certificate():
    """(certificate file, key file): made fresh for this test run with openssl, valid for one day."""
    global _cert
    with _cert_lock:
        if _cert is None and os.environ.get("DFM_TEST_CERT"):          # (in Wine there is no openssl)
            folder = Path(os.environ["DFM_TEST_CERT"])
            _cert = (folder / "cert.pem", folder / "key.pem")
        if _cert is None:
            folder = Path(tempfile.mkdtemp(prefix="dfm-test-cert-"))
            crt, key = folder / "cert.pem", folder / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1",
                            "-keyout", str(key), "-out", str(crt)], check=True, capture_output=True)
            _cert = (crt, key)
        return _cert


def server_context():
    crt, key = test_certificate()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    return ctx


# ------------------------------------------------------------------ messages
def make_mail(subject="Hello", text="Hi there", sender="Thandi Mokoena <thandi@example.org>",
              to="You <you@example.test>", cc="", date=None, msgid=None, reply_to=None, refs=None,
              html=None, files=(), headers=()):
    """The bytes of a message. files: (name, mime type, bytes)."""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, subject
    if cc:
        m["Cc"] = cc
    if date is None:
        date = datetime.now(timezone.utc)
    elif isinstance(date, (int, float)):
        date = datetime.fromtimestamp(date, timezone.utc)
    m["Date"] = format_datetime(date)
    m["Message-ID"] = msgid or make_msgid(domain="example.org")
    if reply_to:
        m["In-Reply-To"] = reply_to
        m["References"] = refs or reply_to
    for k, v in headers:
        m[k] = v
    m.set_content(text)
    if html:
        m.add_alternative(html, subtype="html")
    for name, ctype, data in files:
        maintype, subtype = ctype.split("/", 1)
        m.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return m.as_bytes(policy=email.policy.SMTP)


class Msg:
    __slots__ = ("uid", "flags", "date", "raw", "modseq")

    def __init__(self, uid, raw, flags, date, modseq):
        self.uid, self.raw, self.flags, self.date, self.modseq = uid, raw, set(flags), date, modseq


class Box:
    def __init__(self, server, name, special=""):
        self.server, self.name, self.special = server, name, special
        self.uidvalidity = int(time.time()) % 1_000_000 + 1
        self.uidnext = 1
        self.msgs = []
        self.modseq = 1
        self.subscribed = True
        self.noselect = False

    def bump(self):
        self.modseq += 1
        return self.modseq

    def add(self, raw, flags=(), date=None, uid=None):
        """Put a message in the mailbox, as if it just arrived. Returns its UID."""
        if isinstance(raw, str):
            raw = raw.encode()
        with self.server.lock:
            uid = uid or self.uidnext
            self.uidnext = max(self.uidnext, uid + 1)
            if date is None:
                try:
                    date = email.utils.parsedate_to_datetime(
                        email.message_from_bytes(raw, policy=email.policy.default)["Date"])
                except Exception:
                    date = datetime.now(timezone.utc)
            self.msgs.append(Msg(uid, raw, flags, date, self.bump()))
            self.server.changed.notify_all()
            return uid

    def get(self, uid):
        return next((m for m in self.msgs if m.uid == uid), None)

    def by_subject(self, subject):
        out = []
        for m in self.msgs:
            s = str(email.message_from_bytes(m.raw, policy=email.policy.default)["Subject"] or "")
            if s == subject:
                out.append(m)
        return out

    def subjects(self):
        return [str(email.message_from_bytes(m.raw, policy=email.policy.default)["Subject"] or "")
                for m in self.msgs]

    def set_flag(self, uid, flag, on=True):
        with self.server.lock:
            m = self.get(uid)
            (m.flags.add if on else m.flags.discard)(flag)
            m.modseq = self.bump()
            self.server.changed.notify_all()

    def remove(self, uids):
        with self.server.lock:
            uids = set(uids)
            self.msgs = [m for m in self.msgs if m.uid not in uids]
            self.bump()
            self.server.changed.notify_all()


# ------------------------------------------------------------------ IMAP
class BadCommand(Exception):
    pass


def tokenize(chunks):
    """Command pieces (bytes, or ("lit", bytes)) to nested lists of bytes."""
    stack = [[]]
    for c in chunks:
        if isinstance(c, tuple):
            stack[-1].append(c[1])
            continue
        i, n = 0, len(c)
        while i < n:
            ch = c[i:i + 1]
            if ch == b" ":
                i += 1
            elif ch == b"(":
                stack.append([])
                i += 1
            elif ch == b")":
                done = stack.pop()
                stack[-1].append(done)
                i += 1
            elif ch == b'"':
                buf, i = bytearray(), i + 1
                while c[i:i + 1] != b'"':
                    if i >= n:
                        raise BadCommand("unterminated string")
                    if c[i:i + 1] == b"\\":
                        i += 1
                    buf += c[i:i + 1]
                    i += 1
                stack[-1].append(bytes(buf))
                i += 1
            else:
                j, depth = i, 0
                while j < n:
                    x = c[j:j + 1]
                    if x == b"[":
                        depth += 1
                    elif x == b"]":
                        depth -= 1
                    elif depth <= 0 and x in (b" ", b"(", b")"):
                        break
                    j += 1
                stack[-1].append(c[i:j])
                i = j
    return stack[0]


def quoted(text):
    if isinstance(text, str):
        text = text.encode()
    return b'"' + text.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


def split_raw(raw):
    head, sep, body = raw.partition(b"\r\n\r\n")
    return head + b"\r\n\r\n", body


class ImapSession(threading.Thread):
    def __init__(self, server, sock):
        super().__init__(daemon=True, name="fake-imap")
        self.server, self.sock = server, sock
        self.buf = b""
        self.authed = False
        self.box = None
        self.view = []          # what this client knows: [uid, frozenset(flags)]
        self.alive = True
        self.utf8 = False

    # sending and receiving
    def send(self, data):
        self.sock.sendall(data)

    def _fill(self):
        data = self.sock.recv(65536)
        if not data:
            raise EOFError
        self.buf += data

    def line(self):
        while CRLF not in self.buf:
            self._fill()
        ln, self.buf = self.buf.split(CRLF, 1)
        return ln

    def exactly(self, n):
        while len(self.buf) < n:
            self._fill()
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def command(self):
        chunks, ln = [], self.line()
        while True:
            m = re.search(rb"\{(\d+)(\+?)\}$", ln)
            if not m:
                chunks.append(ln)
                return chunks
            chunks.append(ln[:m.start()])
            if not m.group(2):
                self.send(b"+ go on\r\n")
            chunks.append(("lit", self.exactly(int(m.group(1)))))
            ln = self.line()

    # the conversation
    def run(self):
        srv = self.server
        try:
            self.sock = server_context().wrap_socket(self.sock, server_side=True)
            srv.sessions.append(self)
            self.send(b"* OK [CAPABILITY " + srv.capabilities().encode() + b"] pretend server ready\r\n")
            while self.alive:
                chunks = self.command()
                head = chunks[0]
                tag, _, rest = head.partition(b" ")
                word, _, rest = rest.partition(b" ")
                chunks[0] = rest
                name = word.decode().upper()
                if name == "UID":
                    sub, _, rest = chunks[0].partition(b" ")
                    chunks[0] = rest
                    name = "UID " + sub.decode().upper()
                with srv.lock:
                    srv.log.append((name, b" ".join(c if isinstance(c, bytes) else b"{literal}" for c in chunks)))
                act = srv.fault(name)
                if act == "drop":
                    raise EOFError
                if act == "no":
                    self.send(tag + b" NO the pretend server was told to refuse this\r\n")
                    continue
                try:
                    fn = getattr(self, "do_" + name.replace(" ", "_").lower(), None)
                    if fn is None:
                        self.send(tag + b" BAD unknown command\r\n")
                        continue
                    args = tokenize(chunks) if name not in ("LOGIN",) else tokenize(chunks)
                    done = fn(tag, args)
                    if act == "drop-after":       # did it, but the answer never arrives
                        raise EOFError
                    self.sync(expunge=name.startswith(("UID", "NOOP", "EXPUNGE", "CLOSE", "CHECK")))
                    self.send(tag + b" " + (done or b"OK done") + b"\r\n")
                except BadCommand as e:
                    self.send(tag + b" BAD " + str(e).encode() + b"\r\n")
        except (EOFError, OSError, ssl.SSLError):
            pass
        finally:
            if self in srv.sessions:
                srv.sessions.remove(self)
            try:
                self.sock.close()
            except OSError:
                pass

    def sync(self, expunge=True):
        """Tell the client what changed in the open mailbox since it last looked."""
        if not self.box:
            return
        with self.server.lock:
            now = {m.uid: m for m in self.box.msgs}
            out = []
            if expunge:
                i = 0
                while i < len(self.view):
                    if self.view[i][0] not in now:
                        out.append(b"* %d EXPUNGE" % (i + 1))
                        del self.view[i]
                    else:
                        i += 1
            known = {u for u, _ in self.view}
            for i, (uid, flags) in enumerate(self.view):
                m = now.get(uid)
                if m is not None and frozenset(m.flags) != flags:
                    self.view[i] = [uid, frozenset(m.flags)]
                    out.append(b"* %d FETCH (UID %d FLAGS (%s))" % (i + 1, uid, " ".join(sorted(m.flags)).encode()))
            fresh = [m for m in self.box.msgs if m.uid not in known]
            if fresh:
                self.view += [[m.uid, frozenset(m.flags)] for m in fresh]
                out.append(b"* %d EXISTS" % len(self.view))
        for ln in out:
            self.send(ln + CRLF)

    # signing in
    def do_capability(self, tag, args):
        self.send(b"* CAPABILITY " + self.server.capabilities().encode() + CRLF)

    def do_login(self, tag, args):
        user, pw = args[0].decode("utf-8", "replace"), args[1].decode("utf-8", "replace")
        if self.server.password is not None and pw != self.server.password:
            return b"NO [AUTHENTICATIONFAILED] Authentication failed."
        if self.server.max_lines and sum(s.authed for s in self.server.sessions) >= self.server.max_lines:
            return b"NO [LIMIT] Maximum number of connections from user+IP exceeded"
        self.server.logins.append(user)
        self.authed = True

    def do_authenticate(self, tag, args):
        self.send(b"+ \r\n")
        self.server.auth_strings.append(base64.b64decode(self.line()))
        if self.server.reject_tokens:
            return b"NO [AUTHENTICATIONFAILED] Invalid credentials (Failure)"
        self.authed = True

    def do_logout(self, tag, args):
        self.send(b"* BYE see you\r\n")
        self.alive = False

    def do_noop(self, tag, args):
        pass

    do_check = do_noop

    def do_id(self, tag, args):
        self.send(b'* ID ("name" "pretend")\r\n')

    def do_enable(self, tag, args):
        self.send(b"* ENABLED\r\n")

    def do_namespace(self, tag, args):
        self.send(b'* NAMESPACE (("" "%s")) NIL NIL\r\n' % self.server.delim.encode())

    # folders
    def do_list(self, tag, args):
        want = []
        if len(args) > 3 and args[2].upper() == b"RETURN":
            if "LIST-STATUS" not in self.server.extensions:
                raise BadCommand("LIST-STATUS isn't supported")
            opts = args[3]
            for i, o in enumerate(opts):
                if not isinstance(o, list) and o.upper() == b"STATUS":
                    want = [opts[i + 1]]
        for b in self.server.boxes.values():
            flags = ["\\HasNoChildren"]
            if b.noselect:
                flags.append("\\Noselect")
            if b.special and self.server.special_use:
                flags.append("\\" + b.special)
            self.send(b"* LIST (%s) %s %s\r\n" % (" ".join(flags).encode(), quoted(self.server.delim),
                                                  quoted(b.name)))
            if want and not b.noselect:
                self.do_status(tag, [b.name.encode(), want[0]])

    def do_lsub(self, tag, args):
        for b in self.server.boxes.values():
            if b.subscribed:
                self.send(b"* LSUB () %s %s\r\n" % (quoted(self.server.delim), quoted(b.name)))

    def _open(self, args, readonly):
        name = args[0].decode()
        b = self.server.find(name)
        if b is None or b.noselect:
            self.box = None
            return b"NO [NONEXISTENT] no such mailbox"
        self.box = b
        with self.server.lock:
            self.view = [[m.uid, frozenset(m.flags)] for m in b.msgs]
        self.send(b"* FLAGS (\\Answered \\Flagged \\Deleted \\Seen \\Draft)\r\n")
        self.send(b"* OK [PERMANENTFLAGS (\\Answered \\Flagged \\Deleted \\Seen \\Draft \\*)] ok\r\n")
        self.send(b"* %d EXISTS\r\n* 0 RECENT\r\n" % len(b.msgs))
        self.send(b"* OK [UIDVALIDITY %d] ok\r\n* OK [UIDNEXT %d] ok\r\n" % (b.uidvalidity, b.uidnext))
        if "CONDSTORE" in self.server.extensions:
            self.send(b"* OK [HIGHESTMODSEQ %d] ok\r\n" % b.modseq)
        return b"OK [READ-ONLY] done" if readonly else b"OK [READ-WRITE] done"

    def do_select(self, tag, args):
        return self._open(args, False)

    def do_examine(self, tag, args):
        return self._open(args, True)

    def do_close(self, tag, args):
        gone = [m.uid for m in self.box.msgs if "\\Deleted" in m.flags]
        self.box.remove(gone)
        self.box = None

    def do_unselect(self, tag, args):
        self.box = None

    def do_status(self, tag, args):
        b = self.server.find(args[0].decode())
        if b is None:
            return b"NO [NONEXISTENT] no such mailbox"
        vals = {"MESSAGES": len(b.msgs), "UNSEEN": sum("\\Seen" not in m.flags for m in b.msgs),
                "UIDNEXT": b.uidnext, "UIDVALIDITY": b.uidvalidity, "RECENT": 0, "HIGHESTMODSEQ": b.modseq}
        want = [x.decode().upper() for x in args[1]]
        self.send(b"* STATUS %s (%s)\r\n" % (quoted(b.name), " ".join(f"{k} {vals[k]}" for k in want
                                                                      if k in vals).encode()))

    def do_create(self, tag, args):
        name = args[0].decode().rstrip(self.server.delim)
        if self.server.find(name):
            return b"NO [ALREADYEXISTS] it is already there"
        if self.server.need_prefix and not name.startswith("INBOX" + self.server.delim):
            return b"NO client tried to create a folder outside the namespace"
        self.server.add_box(name)

    def do_delete(self, tag, args):
        name = args[0].decode()
        if not self.server.find(name):
            return b"NO [NONEXISTENT] no such mailbox"
        with self.server.lock:
            del self.server.boxes[name]

    def do_rename(self, tag, args):
        old, new = args[0].decode(), args[1].decode()
        if not self.server.find(old):
            return b"NO [NONEXISTENT] no such mailbox"
        if self.server.find(new):
            return b"NO [ALREADYEXISTS] it is already there"
        d = self.server.delim
        with self.server.lock:
            for name in list(self.server.boxes):
                if name == old or name.startswith(old + d):
                    b = self.server.boxes.pop(name)
                    b.name = new + name[len(old):]
                    self.server.boxes[b.name] = b

    def do_subscribe(self, tag, args):
        b = self.server.find(args[0].decode())
        if b:
            b.subscribed = True

    def do_unsubscribe(self, tag, args):
        b = self.server.find(args[0].decode())
        if b:
            b.subscribed = False

    # messages
    def _set(self, text):
        """UIDs of the open mailbox named by a set like 1:5,7,10:*."""
        out, uids = [], [u for u, _ in self.view]
        top = max(uids) if uids else 0
        for part in text.decode().split(","):
            a, _, b = part.partition(":")
            lo = top if a == "*" else int(a)
            hi = lo if not b else (top if b == "*" else int(b))
            lo, hi = min(lo, hi), max(lo, hi)
            out += [u for u in uids if lo <= u <= hi and u not in out]
        return out

    def _need_box(self):
        if self.box is None:
            raise BadCommand("no mailbox is open")

    def _item(self, m, want):
        """(shown name, bytes) for one FETCH item."""
        up = want.upper()
        if up == b"UID":
            return b"UID %d" % m.uid
        if up == b"FLAGS":
            return b"FLAGS (%s)" % " ".join(sorted(m.flags)).encode()
        if up == b"RFC822.SIZE":
            return b"RFC822.SIZE %d" % len(m.raw)
        if up == b"MODSEQ":
            return b"MODSEQ (%d)" % m.modseq
        if up == b"INTERNALDATE":
            return b'INTERNALDATE "%s"' % m.date.strftime("%d-%b-%Y %H:%M:%S %z").encode()
        mm = re.match(rb"^BODY(\.PEEK)?\[([^\]]*)\](?:<(\d+)\.(\d+)>)?$", want, re.I)
        if not mm:
            raise BadCommand(f"can't fetch {want!r}")
        peek, part, start, count = mm.groups()
        head, body = split_raw(m.raw)
        pu = part.upper()
        if pu == b"":
            data = m.raw
        elif pu == b"TEXT":
            data = body
        elif pu == b"HEADER":
            data = head
        elif pu.startswith(b"HEADER.FIELDS"):
            names = {x.lower() for x in re.search(rb"\(([^)]*)\)", part).group(1).split()}
            keep, on = [], False
            for ln in head.split(CRLF):
                if ln[:1] in (b" ", b"\t"):
                    if on:
                        keep.append(ln)
                    continue
                on = ln.split(b":", 1)[0].strip().lower() in names
                if on:
                    keep.append(ln)
            data = CRLF.join(keep) + CRLF + CRLF
        else:
            raise BadCommand("parts aren't supported here")
        if not peek and "\\Seen" not in m.flags:
            self.box.set_flag(m.uid, "\\Seen")
        shown = b"BODY[" + part + b"]"
        if start is not None:
            data = data[int(start):int(start) + int(count)]
            shown += b"<" + start + b">"
        return shown + b" {%d}\r\n" % len(data) + data

    def do_fetch(self, tag, args):
        """By place in the folder instead of by number."""
        self._need_box()
        n, places = len(self.view), []
        for part in args[0].decode().split(","):
            a, _, b = part.partition(":")
            lo = n if a == "*" else int(a)
            hi = lo if not b else (n if b == "*" else int(b))
            places += range(max(1, min(lo, hi)), min(n, max(lo, hi)) + 1)
        if places:
            self.do_uid_fetch(tag, [",".join(str(self.view[p - 1][0]) for p in places).encode(), *args[1:]])

    def do_uid_fetch(self, tag, args):
        self._need_box()
        uids = self._set(args[0])
        items = args[1] if isinstance(args[1], list) else [args[1]]
        flat, i = [], 0
        while i < len(items):                     # "BODY.PEEK[HEADER.FIELDS (A B)]" comes as one atom
            flat.append(items[i])
            i += 1
        since = None
        if len(args) > 2 and isinstance(args[2], list) and args[2][0].upper() == b"CHANGEDSINCE":
            since = int(args[2][1])
        if not any(x.upper() == b"UID" for x in flat):
            flat.insert(0, b"UID")
        if since is not None and not any(x.upper() == b"MODSEQ" for x in flat):
            flat.append(b"MODSEQ")
        pos = {u: i + 1 for i, (u, _) in enumerate(self.view)}
        for u in uids:
            m = self.box.get(u)
            if m is None or (since is not None and m.modseq <= since):
                continue
            self.send(b"* %d FETCH (" % pos[u] + b" ".join(self._item(m, x) for x in flat) + b")\r\n")
            if self.server.slow_fetch:
                time.sleep(self.server.slow_fetch)

    def do_uid_store(self, tag, args):
        self._need_box()
        how = args[1].decode().upper()
        flags = {f.decode() for f in (args[2] if isinstance(args[2], list) else args[2:])}
        for u in self._set(args[0]):
            m = self.box.get(u)
            if m is None:
                continue
            with self.server.lock:
                if how.startswith("+"):
                    m.flags |= flags
                elif how.startswith("-"):
                    m.flags -= flags
                else:
                    m.flags = set(flags)
                m.modseq = self.box.bump()
                for v in self.view:
                    if v[0] == u:
                        v[1] = frozenset(m.flags)
                self.server.changed.notify_all()

    def _copy(self, args, move):
        self._need_box()
        dest = self.server.find(args[1].decode())
        if dest is None:
            return None, b"NO [TRYCREATE] no such mailbox"
        src, new = [], []
        for u in self._set(args[0]):
            m = self.box.get(u)
            if m is None:
                continue
            src.append(u)
            new.append(dest.add(m.raw, m.flags, m.date))
        if move:
            self.box.remove(src)
        if not src or "UIDPLUS" not in self.server.extensions:
            return None, b"OK done"
        code = b"[COPYUID %d %s %s]" % (dest.uidvalidity, ",".join(map(str, src)).encode(),
                                        ",".join(map(str, new)).encode())
        return code, b"OK " + code + b" done"

    def do_uid_copy(self, tag, args):
        return self._copy(args, False)[1]

    def do_uid_move(self, tag, args):
        if "MOVE" not in self.server.extensions:
            raise BadCommand("MOVE isn't supported")
        code, done = self._copy(args, True)
        if code:
            self.send(b"* OK " + code + b" moved\r\n")
            return b"OK done"
        return done

    def do_uid_expunge(self, tag, args):
        self._need_box()
        want = set(self._set(args[0]))
        self.box.remove([m.uid for m in self.box.msgs if m.uid in want and "\\Deleted" in m.flags])

    def do_expunge(self, tag, args):
        self._need_box()
        self.box.remove([m.uid for m in self.box.msgs if "\\Deleted" in m.flags])

    def do_append(self, tag, args):
        b = self.server.find(args[0].decode())
        if b is None:
            return b"NO [TRYCREATE] no such mailbox"
        flags = next((a for a in args[1:-1] if isinstance(a, list)), [])
        uid = b.add(args[-1], [f.decode() for f in flags])
        if "UIDPLUS" in self.server.extensions:
            return b"OK [APPENDUID %d %d] saved" % (b.uidvalidity, uid)

    # searching
    def _matches(self, m, keys):
        pos, ok = 0, True
        msg = None

        def parsed():
            nonlocal msg
            if msg is None:
                msg = email.message_from_bytes(m.raw, policy=email.policy.default)
            return msg

        def text_of():
            out = []
            for part in parsed().walk():
                if part.get_content_maintype() == "text":
                    try:
                        out.append(part.get_content())
                    except Exception:
                        pass
            return "\n".join(out)

        def one():
            nonlocal pos
            k = keys[pos]
            pos += 1
            if isinstance(k, list):
                return self._matches(m, k)
            u = k.decode("utf-8", "replace").upper()

            def arg():
                nonlocal pos
                v = keys[pos].decode("utf-8", "replace")
                pos += 1
                return v
            if u == "ALL":
                return True
            if u in ("SEEN", "FLAGGED", "ANSWERED", "DELETED", "DRAFT"):
                return "\\" + u.title() in m.flags
            if u in ("UNSEEN", "UNFLAGGED", "UNANSWERED", "UNDELETED", "UNDRAFT"):
                return "\\" + u[2:].title() not in m.flags
            if u == "UID":
                return m.uid in self._set(arg().encode())
            if u == "NOT":
                return not one()
            if u == "OR":
                a, b = one(), one()
                return a or b
            if u == "HEADER":
                name, want = arg(), arg()
                return any(want.lower() in str(v).lower() for v in parsed().get_all(name) or [])
            if u in ("SUBJECT", "FROM", "TO", "CC"):
                want = arg()
                return want.lower() in str(parsed().get(u) or "").lower()
            if u in ("TEXT", "BODY"):
                want = arg().lower()
                hay = text_of().lower()
                if u == "TEXT":
                    hay += " ".join(str(v) for v in parsed().values()).lower()
                return want in hay
            if u in ("SINCE", "BEFORE", "ON"):
                d = datetime.strptime(arg(), "%d-%b-%Y").date()
                return {"SINCE": m.date.date() >= d, "BEFORE": m.date.date() < d, "ON": m.date.date() == d}[u]
            if re.match(r"^[\d:*,]+$", u):
                return True
            raise BadCommand(f"unknown search key {u}")
        while pos < len(keys):
            ok = one() and ok
        return ok

    def do_uid_search(self, tag, args):
        self._need_box()
        if args and args[0].upper() == b"CHARSET":
            args = args[2:]
        hits = [u for u, _ in self.view if self.box.get(u) and self._matches(self.box.get(u), args)]
        self.send(b"* SEARCH" + b"".join(b" %d" % u for u in hits) + CRLF)

    # push
    def do_idle(self, tag, args):
        if "IDLE" not in self.server.extensions:
            raise BadCommand("IDLE isn't supported")
        self.send(b"+ idling\r\n")
        self.server.idlers += 1
        stop = threading.Event()

        def push():
            while not stop.is_set():
                with self.server.lock:
                    self.server.changed.wait(0.25)
                if stop.is_set():
                    return
                try:
                    self.sync()
                except OSError:
                    return
        t = threading.Thread(target=push, daemon=True)
        t.start()
        try:
            while self.line().strip().upper() != b"DONE":
                pass
        finally:
            stop.set()
            with self.server.lock:
                self.server.changed.notify_all()
            t.join(2)
            self.server.idlers -= 1


# ------------------------------------------------------------------ SMTP
class SmtpSession(threading.Thread):
    def __init__(self, server, sock):
        super().__init__(daemon=True, name="fake-smtp")
        self.server, self.sock = server, sock
        self.f = None

    def say(self, text):
        self.sock.sendall(text.encode() + CRLF)

    def run(self):
        srv = self.server
        try:
            self.sock = server_context().wrap_socket(self.sock, server_side=True)
            self.f = self.sock.makefile("rb")
            self.say("220 pretend.example ESMTP")
            sender, rcpts, authed = None, [], False
            while True:
                ln = self.f.readline()
                if not ln:
                    return
                cmd = ln.decode("utf-8", "replace").strip()
                up = cmd.upper()
                word = up.split(" ")[0]
                with srv.lock:
                    srv.smtp_log.append(word)
                act = srv.fault("SMTP " + word)
                if act == "drop":
                    return
                if act == "no":
                    self.say("451 4.3.0 try again later")
                    continue
                if word in ("EHLO", "HELO"):
                    self.sock.sendall(b"250-pretend.example\r\n250-AUTH PLAIN LOGIN XOAUTH2\r\n"
                                      b"250-8BITMIME\r\n250-SMTPUTF8\r\n250 SIZE 50000000\r\n")
                elif word == "AUTH":
                    mech = up.split(" ")[1]
                    arg = cmd.split(" ")[2] if len(cmd.split(" ")) > 2 else ""
                    if mech == "LOGIN":
                        if not arg:
                            self.say("334 VXNlcm5hbWU6")
                            self.f.readline()
                        self.say("334 UGFzc3dvcmQ6")
                        pw = base64.b64decode(self.f.readline().strip()).decode()
                    elif mech == "PLAIN":
                        if not arg:
                            self.say("334 ")
                            arg = self.f.readline().strip().decode()
                        pw = base64.b64decode(arg).split(b"\0")[2].decode()
                    else:
                        srv.auth_strings.append(base64.b64decode(arg))
                        pw = srv.password
                    if srv.password is not None and pw != srv.password:
                        self.say("535 5.7.8 Authentication failed")
                    else:
                        authed = True
                        self.say("235 2.7.0 welcome")
                elif word == "MAIL":
                    if not authed:
                        self.say("530 5.7.0 Authentication required")
                        continue
                    sender, rcpts = cmd[10:].split(">")[0].strip("<> "), []
                    self.say("250 ok")
                elif word == "RCPT":
                    who = cmd[8:].split(">")[0].strip("<> ")
                    if who.lower() in srv.unknown_people:
                        self.say("550 5.1.1 No such user here")
                    else:
                        rcpts.append(who)
                        self.say("250 ok")
                elif word == "DATA":
                    self.say("354 go ahead")
                    data = bytearray()
                    while True:
                        ln = self.f.readline()
                        if not ln:
                            return
                        if ln in (b".\r\n", b".\n"):
                            break
                        data += ln[1:] if ln.startswith(b"..") else ln
                    act = srv.fault("SMTP data-end")
                    if act == "no":
                        self.say("554 5.7.1 blocked as spam")
                        continue
                    with srv.lock:
                        srv.sent.append({"from": sender, "to": list(rcpts), "raw": bytes(data)})
                        srv.changed.notify_all()
                    if act in ("drop", "drop-after"):     # took the message, but never says so
                        return
                    self.say("250 2.0.0 queued")
                elif word == "RSET":
                    sender, rcpts = None, []
                    self.say("250 ok")
                elif word == "NOOP":
                    self.say("250 ok")
                elif word == "QUIT":
                    self.say("221 bye")
                    return
                else:
                    self.say("502 unknown command")
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            try:
                self.sock.close()
            except OSError:
                pass


# ------------------------------------------------------------------ the server
class MailServer:
    def __init__(self, password="secret", delim="/", special_use=True, need_prefix=False,
                 extensions=("IDLE", "MOVE", "UIDPLUS", "CONDSTORE"), folders=None):
        self.password = password
        self.delim, self.special_use, self.need_prefix = delim, special_use, need_prefix
        self.extensions = set(extensions)
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.boxes = {}
        self.sessions = []
        self.log = []                 # every IMAP command: (name, arguments)
        self.smtp_log = []
        self.sent = []                # messages the SMTP side took
        self.logins, self.auth_strings = [], []
        self.reject_tokens = False
        self.max_lines = 0            # refuse more IMAP connections than this
        self.unknown_people = set()
        self.slow_fetch = 0
        self.idlers = 0
        self._faults = []
        if folders is None:
            folders = [("INBOX", ""), ("Drafts", "Drafts"), ("Sent", "Sent"), ("Archive", "Archive"),
                       ("Junk", "Junk"), ("Trash", "Trash")]
        for name, special in folders:
            self.add_box(name, special)
        self._listeners = []
        self.imap_port = self._listen(ImapSession)
        self.smtp_port = self._listen(SmtpSession)

    def _listen(self, kind):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(16)
        self._listeners.append(s)

        def loop():
            while True:
                try:
                    c, _ = s.accept()
                except OSError:
                    return
                act = self.fault("connect")
                if act:
                    c.close()
                    continue
                kind(self, c).start()
        threading.Thread(target=loop, daemon=True, name="fake-listener").start()
        return s.getsockname()[1]

    def capabilities(self):
        return " ".join(["IMAP4REV1", "AUTH=PLAIN", "AUTH=XOAUTH2", "LITERAL+", "NAMESPACE", "SPECIAL-USE"]
                        + sorted(self.extensions))

    def add_box(self, name, special=""):
        with self.lock:
            self.boxes[name] = Box(self, name, special)
            return self.boxes[name]

    def find(self, name):
        if name.upper() == "INBOX":
            name = "INBOX"
        return self.boxes.get(name)

    box = find

    # misbehaving
    def break_next(self, command, how="drop", times=1, after=0):
        """The next time this command arrives: "drop" the line before doing it, "drop-after" doing it but
        before answering, refuse it ("no"), or wait ("slow:2" seconds). after: let that many pass first."""
        with self.lock:
            self._faults.append([command, how, times, after])

    def fault(self, command):
        with self.lock:
            for f in self._faults:
                if f[0] == command and f[2] > 0:
                    if f[3] > 0:
                        f[3] -= 1
                        return None
                    f[2] -= 1
                    how = f[1]
                    break
            else:
                return None
        if how.startswith("slow:"):
            time.sleep(float(how[5:]))
            return None
        return how

    def drop_everyone(self):
        for s in list(self.sessions):
            try:
                s.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def count(self, command):
        with self.lock:
            return sum(1 for n, _ in self.log if n == command)

    def commands(self):
        with self.lock:
            return [n for n, _ in self.log]

    def stop(self):
        for s in self._listeners:
            try:
                s.close()
            except OSError:
                pass
        self.drop_everyone()
