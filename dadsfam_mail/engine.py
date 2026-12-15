"""The mail engine: one background worker per mailbox talking IMAP/SMTP.

The UI never waits on the network. Each mailbox has a worker thread with a
job queue and a single IMAP connection; results come back to the UI thread
through `dispatch` (GLib.idle_add in the app)."""
import base64
import email
import json
import imaplib
import itertools
import queue
import re
import smtplib
import socket
import ssl
import threading
import time
import traceback

from . import imapproto as ip
from . import SECRET_STORE
from . import certpins, keyring, mime, oauth, utf7

HEADER_FIELDS = ("FROM TO CC SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES CONTENT-TYPE "
                 "CONTENT-TRANSFER-ENCODING AUTHENTICATION-RESULTS REPLY-TO LIST-UNSUBSCRIBE LIST-ID")
FETCH_SPEC = (f"(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})] "
              f"BODY.PEEK[TEXT]<0.2500>)")
FIRST_SYNC = 300
OLDER_BATCH = 200
CHUNK = 100

SPECIAL_FLAGS = {"\\sent": "sent", "\\drafts": "drafts", "\\trash": "trash", "\\junk": "junk",
                 "\\archive": "archive", "\\all": "all", "\\flagged": "starred"}
SPECIAL_NAMES = {
    "sent": ["sent", "sent items", "sent messages", "sent mail", "gesendet", "verzonden"],
    "drafts": ["drafts", "draft", "concepts", "entwürfe"],
    "trash": ["trash", "deleted items", "deleted messages", "bin", "deleted", "papierkorb"],
    "junk": ["junk", "spam", "junk email", "junk e-mail", "bulk mail"],
    "archive": ["archive", "archives"],
}
SPECIAL_ORDER = ["inbox", "drafts", "sent", "archive", "all", "starred", "junk", "trash", ""]


class MailError(Exception):
    """An error with a message fit to show a person."""
    def __init__(self, msg, kind="other"):
        super().__init__(msg)
        self.kind = kind


def friendly(exc, host=""):
    if isinstance(exc, MailError):
        return exc
    if isinstance(exc, oauth.OAuthError):
        return MailError(str(exc), "auth")
    if isinstance(exc, keyring.KeyringError):
        return MailError(str(exc), "keyring")
    if isinstance(exc, ssl.SSLCertVerificationError):
        return MailError(f"{host} has a security certificate for a different name. If this is your own "
                         "hosting server, open this mailbox's settings and turn on "
                         "“Accept my server's certificate” under Advanced.", "cert")
    if isinstance(exc, socket.gaierror):
        return MailError(f"Can't find the server {host}. Check your internet or the server name.", "network")
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return MailError(f"{host} took too long to answer. Check your internet.", "network")
    if isinstance(exc, ConnectionRefusedError):
        return MailError(f"{host} refused the connection. Check the server and port.", "network")
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return MailError("The mail server didn't accept the password for sending. "
                         "Check the password (Gmail and Yahoo need an app password).", "auth")
    if isinstance(exc, SmtpSettingsError):
        return MailError(f"{exc} I tried the usual outgoing settings for your server too, and none let "
                         "DadsFam Mail sign in. Open Mailbox settings and check the outgoing server and port "
                         "your host gave you.", "smtp_settings")
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        text, said = explain_refused(exc.recipients)
        kinds = {_refusal_kind(c, t) for c, t in exc.recipients.values()}
        kind = "smtp_settings" if kinds & {"auth", "helo"} else "address"
        return MailError(f"{text}\n\nThe server said: {said}", kind)
    if isinstance(exc, smtplib.SMTPSenderRefused):
        k = _refusal_kind(exc.smtp_code, exc.smtp_error)
        if k in ("auth", "helo"):
            text = ("Your mail server wanted DadsFam Mail to sign in before sending, and it couldn't. "
                    "Open Mailbox settings and check the outgoing server, port and password.")
        else:
            text = f"The server won't let this mailbox send as {exc.sender}."
        return MailError(f"{text}\n\nThe server said: {_said(exc.smtp_code, exc.smtp_error)}",
                         "smtp_settings" if k in ("auth", "helo") else "other")
    if isinstance(exc, smtplib.SMTPDataError):
        k = _refusal_kind(exc.smtp_code, exc.smtp_error)
        text = ("The receiving server blocked this message (it may think it's spam)." if k == "blocked"
                else "The server refused the message itself.")
        return MailError(f"{text}\n\nThe server said: {_said(exc.smtp_code, exc.smtp_error)}", "other")
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return MailError(f"{host} hung up before the message went. Check the outgoing server and port in "
                         "Mailbox settings.", "smtp_settings")
    if isinstance(exc, smtplib.SMTPResponseException):
        return MailError(f"Sending failed.\n\nThe server said: {_said(exc.smtp_code, exc.smtp_error)}", "other")
    if isinstance(exc, smtplib.SMTPException):
        return MailError(f"Sending failed: {exc}", "other")
    if isinstance(exc, imaplib.IMAP4.error):
        text = str(exc)
        low = text.lower()
        if any(w in low for w in ("authenticat", "login", "credentials", "password", "logon", "auth")):
            return MailError("The mail server didn't accept the password. Check it and try again "
                             "(Gmail and Yahoo need an app password, not your normal one).", "auth")
        return MailError(f"The mail server said: {text.strip('b')}", "other")
    if isinstance(exc, (OSError, EOFError)):
        return MailError(f"Lost the connection to {host}: {exc}", "network")
    return MailError(f"Something went wrong: {exc}", "other")


def _pin_check(account, host, port, sslsock):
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


INSECURE = ("{host} port {port} doesn't offer a secure (encrypted) connection, so DadsFam Mail won't "
            "send your password there. Open Mailbox settings and pick SSL/TLS under Server settings.")


def _ssl_context(account):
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


class Connection:
    """One IMAP connection for one mailbox."""

    def __init__(self, account, config, password=None):
        self.account = account
        self.config = config
        self.password = password
        self.settings_path = None   # the hidden folder that shares rules (see settingssync.py)
        self.imap = None
        self.selected = None
        self.last_used = 0
        self.caps = set()

    def connect(self):
        a = self.account
        ctx = _ssl_context(a)
        try:
            if a.imap_security == "ssl":
                c = imaplib.IMAP4_SSL(a.imap_host, a.imap_port, ssl_context=ctx, timeout=40)
            else:
                c = imaplib.IMAP4(a.imap_host, a.imap_port, timeout=40)
                if "STARTTLS" in c.capabilities:
                    c.starttls(ssl_context=ctx)
            if not isinstance(c.sock, ssl.SSLSocket):
                # Never send a password or a sign-in token without encryption.
                try:
                    c.shutdown()
                except Exception:
                    pass
                raise MailError(INSECURE.format(host=a.imap_host, port=a.imap_port), "network")
            _pin_check(a, a.imap_host, a.imap_port, c.sock)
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
            if "ENABLE" in self.caps and "UTF8=ACCEPT" in self.caps:
                pass  # keep modified UTF-7 names; widely supported
        except Exception as e:
            raise friendly(e, a.imap_host) from e
        self.imap = c
        self.selected = None
        self.last_used = time.time()

    def close(self):
        if self.imap:
            try:
                self.imap.logout()
            except Exception:
                pass
        self.imap = None
        self.selected = None

    def ensure(self):
        if self.imap is None:
            self.connect()
            return
        if time.time() - self.last_used > 120:
            try:
                self.imap.noop()
            except Exception:
                self.close()
                self.connect()
        self.last_used = time.time()

    def check(self, typ, data, what):
        if typ != "OK":
            msg = (data[0].decode("utf-8", "replace") if data and isinstance(data[0], bytes) else str(data))
            raise MailError(f"{what} failed: {msg}")
        return data

    # folders
    def list_folders(self):
        typ, data = self.imap.list('""', "*")
        self.check(typ, data, "Listing folders")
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
        return out

    def status(self, path):
        typ, data = self.imap.status(ip.quote_mailbox(path), "(MESSAGES UNSEEN)")
        if typ != "OK" or not data or not data[0]:
            return None
        line = data[0] if isinstance(data[0], bytes) else data[0][0]
        m1 = re.search(rb"MESSAGES (\d+)", line)
        m2 = re.search(rb"UNSEEN (\d+)", line)
        return (int(m2.group(1)) if m2 else 0, int(m1.group(1)) if m1 else 0)

    def select(self, path, force=False):
        if self.selected == path and not force:
            return None
        typ, data = self.imap.select(ip.quote_mailbox(path))
        self.check(typ, data, f"Opening {path}")
        exists = int(data[0] or 0)
        _, uv = self.imap.response("UIDVALIDITY")
        self.selected = path
        uidvalidity = int(uv[0]) if uv and uv[0] else None
        return exists, uidvalidity

    def uid_search(self, *criteria):
        typ, data = self.imap.uid("SEARCH", *criteria)
        self.check(typ, data, "Searching")
        return [int(x) for x in b" ".join(d for d in data if d).split()]

    def fetch_headers(self, uids):
        rows = []
        uids = sorted(uids)
        for i in range(0, len(uids), CHUNK):
            part = uids[i:i + CHUNK]
            typ, data = self.imap.uid("FETCH", uidset(part), FETCH_SPEC)
            self.check(typ, data, "Fetching messages")
            for d in ip.parse_fetch(data):
                try:
                    rows.append(self._row(d))
                except Exception:
                    traceback.print_exc()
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
        return {
            "uid": uid, "msgid": msgid,
            "thread": mime.thread_key(msgid, m.get("In-Reply-To"), m.get("References"), subject),
            "subject": subject,
            "from_name": frm[0][0] if frm else "", "from_addr": frm[0][1] if frm else "",
            "to_addrs": mime.fmt_addresses(mime.addresses(m.get("To"))),
            "cc_addrs": mime.fmt_addresses(mime.addresses(m.get("Cc"))),
            "date": mime.parse_date(m.get("Date"), fallback) if m.get("Date") else (fallback or int(time.time())),
            "seen": int("\\Seen" in flags), "flagged": int("\\Flagged" in flags),
            "answered": int("\\Answered" in flags), "attach": int(attach),
            "snippet": snippet, "size": int(d.get("RFC822.SIZE") or 0),
            "sig": sig, "spam": None, "_text": fulltext, "_links": links,
        }

    def fetch_flags(self, low_uid):
        typ, data = self.imap.uid("FETCH", f"{low_uid}:*", "(UID FLAGS)")
        self.check(typ, data, "Checking message flags")
        out = {}
        for d in ip.parse_fetch(data):
            if "UID" in d:
                out[int(d["UID"])] = ip.flags_of(d)
        return out

    def fetch_body(self, uid):
        typ, data = self.imap.uid("FETCH", str(uid), "(UID BODY.PEEK[])")
        self.check(typ, data, "Opening the message")
        for d in ip.parse_fetch(data):
            if int(d.get("UID", -1)) == int(uid):
                return ip.as_bytes(ip.body_key(d, "BODY[]"))
        return None

    def store_flag(self, uid, flag, on):
        typ, data = self.imap.uid("STORE", uidset([uid]) if not isinstance(uid, str) else uid,
                                  "+FLAGS.SILENT" if on else "-FLAGS.SILENT", f"({flag})")
        self.check(typ, data, "Updating the message")

    def move(self, uids, dest):
        s = uidset(uids)
        qd = ip.quote_mailbox(dest)
        if "MOVE" in self.caps:
            typ, data = self.imap.uid("MOVE", s, qd)
            self.check(typ, data, "Moving the message")
            return
        typ, data = self.imap.uid("COPY", s, qd)
        self.check(typ, data, "Copying the message")
        self.expunge(uids)

    def copy(self, uids, dest):
        typ, data = self.imap.uid("COPY", uidset(uids), ip.quote_mailbox(dest))
        self.check(typ, data, "Copying the message")

    def expunge(self, uids):
        s = uidset(uids)
        typ, data = self.imap.uid("STORE", s, "+FLAGS.SILENT", r"(\Deleted)")
        self.check(typ, data, "Deleting the message")
        if "UIDPLUS" in self.caps:
            self.imap.uid("EXPUNGE", s)
        else:
            self.imap.expunge()

    def append(self, path, raw, flags=r"(\Seen)"):
        typ, data = self.imap.append(ip.quote_mailbox(path), flags,
                                     imaplib.Time2Internaldate(time.time()), raw)
        self.check(typ, data, f"Saving to {path}")
        m = re.search(rb"APPENDUID \d+ (\d+)", data[0] or b"") if data and isinstance(data[0], bytes) else None
        return int(m.group(1)) if m else None

    def create(self, path):
        typ, data = self.imap.create(ip.quote_mailbox(path))
        self.check(typ, data, f"Creating {path}")
        try:
            self.imap.subscribe(ip.quote_mailbox(path))
        except Exception:
            pass


# Outgoing settings tried, in order, when the saved ones can't send (nothing is sent twice:
# we only move on when the server took nothing).
SETTINGS_EVERY = 5 * 60   # seconds between checks for rules changed on other computers
SETTINGS_DELAY = 3        # seconds after a change here before it is shared

FALLBACK_PORTS = [(465, "ssl"), (587, "starttls")]
FALLBACK_TIMEOUT = 20


class SmtpSettingsError(Exception):
    """The outgoing settings can't send (no sign-in offered, relay refused, bad greeting).
    Another port or server might work, so the caller may try the next one."""
    def __init__(self, msg, said=""):
        super().__init__(msg)
        self.said = said


def _said(code, text):
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = " ".join(str(text).split())
    return (f"{code} {text}" if code else text)[:240]


def _refusal_kind(code, text):
    t = (text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)).lower()
    if any(k in t for k in ("authenticat", "auth required", "relay", "not permitted", "sign in", "log in",
                            "login", "turn on smtp")):
        return "auth"
    if "helo" in t or "ehlo" in t:
        return "helo"
    if any(k in t for k in ("no such user", "user unknown", "unknown user", "does not exist", "doesn't exist",
                            "not exist", "invalid recipient", "recipient address rejected", "no mailbox",
                            "mailbox unavailable", "unrouteable", "unroutable", "5.1.1", "address rejected")):
        return "nouser"
    if any(k in t for k in ("full", "quota", "5.2.2")):
        return "full"
    if any(k in t for k in ("spam", "blocked", "blacklist", "blocklist", "dnsbl", "reputation", "policy")):
        return "blocked"
    if any(k in t for k in ("sender", "not allowed to send", "from address", "verify")):
        return "sender"
    return "other"


def explain_refused(refused, sender=""):
    """Plain words for SMTPRecipientsRefused.recipients: {addr: (code, text)}."""
    lines, said = [], []
    kinds = {}
    for addr, (code, text) in refused.items():
        kinds.setdefault(_refusal_kind(code, text), []).append(addr)
        said.append(f"{addr}: {_said(code, text)}")
    for kind, addrs in kinds.items():
        who = ", ".join(addrs)
        if kind == "nouser":
            lines.append(f"This address doesn't exist on the receiving server: {who}. Check the spelling.")
        elif kind == "full":
            lines.append(f"The mailbox is full, so it can't take new mail right now: {who}.")
        elif kind == "blocked":
            lines.append(f"The receiving server blocked the message for {who} (it may think it's spam).")
        elif kind == "sender":
            lines.append(f"The server won't let this mailbox send as {sender or 'this address'}. "
                         "Check that the From mailbox is right.")
        elif kind in ("auth", "helo"):
            lines.append("Your mail server wanted DadsFam Mail to sign in before sending, and it couldn't. "
                         "Open Mailbox settings and check the outgoing server, port and password.")
        else:
            lines.append(f"The server wouldn't take the message for {who}.")
    return " ".join(lines), "; ".join(said)


def _helo_name(sock):
    """Like Thunderbird: greet with our own address in brackets. A bare computer name such as
    'fedora' gets refused by cPanel/Exim ("Invalid HELO name")."""
    try:
        ip_addr = sock.getsockname()[0]
        return f"[IPv6:{ip_addr}]" if ":" in ip_addr else f"[{ip_addr}]"
    except Exception:
        return "localhost.localdomain"


def _smtp_try(a, config, host, port, security, password, msg, recipients, test_only, timeout):
    """One attempt with one set of outgoing settings. Returns the refused dict (some recipients)."""
    ctx = _ssl_context(a)
    if security == "ssl":
        s = smtplib.SMTP_SSL(host, port, context=ctx, timeout=timeout)
    else:
        s = smtplib.SMTP(host, port, timeout=timeout)
    try:
        s.local_hostname = _helo_name(s.sock)
        s.ehlo()
        if security != "ssl" and (security == "starttls" or s.has_extn("starttls")):
            if not s.has_extn("starttls"):
                raise SmtpSettingsError(f"{host} port {port} doesn't offer a secure connection (STARTTLS).")
            s.starttls(context=ctx)
            s.ehlo()
        encrypted = isinstance(s.sock, ssl.SSLSocket)
        if encrypted:
            _pin_check(a, host, port, s.sock)
        user = a.username or a.email
        if a.auth.startswith("oauth"):
            if not encrypted:
                raise SmtpSettingsError(INSECURE.format(host=host, port=port))
            token = oauth.access_token(a, config)
            b64 = base64.b64encode(oauth.xoauth2_string(user, token).encode()).decode()
            code, resp = s.docmd("AUTH", "XOAUTH2 " + b64)
            if code == 334:
                code, resp = s.docmd("")
            if code != 235:
                raise smtplib.SMTPAuthenticationError(code, resp)
        else:
            pw = password if password is not None else get_secret(a, config)
            if pw:
                if not encrypted:
                    raise SmtpSettingsError(INSECURE.format(host=host, port=port))
                if not s.has_extn("auth"):
                    raise SmtpSettingsError(f"{host} port {port} doesn't let you sign in for sending.")
                s.login(user, pw)
        if test_only:
            # Ask the server whether it would take a message from us to us, then cancel it. Nothing is sent.
            code, resp = s.mail(a.email)
            if code >= 400:
                raise smtplib.SMTPSenderRefused(code, resp, a.email)
            code, resp = s.rcpt(a.email)
            if code >= 400:
                raise smtplib.SMTPRecipientsRefused({a.email: (code, resp)})
            s.rset()
            return {}
        try:
            return s.send_message(msg, from_addr=a.email, to_addrs=recipients) or {}
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused):
            raise  # refused before the message went: nothing was sent
        except Exception as e:
            e.dfm_after_send = True  # the server may have the message already: never send it again
            raise
    finally:
        try:
            s.quit()
        except Exception:
            try:
                s.close()
            except Exception:
                pass


def _retryable(e):
    """True when other outgoing settings might work and the server took nothing."""
    if getattr(e, "dfm_after_send", False):
        return False
    if isinstance(e, SmtpSettingsError):
        return True
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return all(_refusal_kind(c, t) in ("auth", "helo") for c, t in e.recipients.values())
    if isinstance(e, smtplib.SMTPSenderRefused):
        return _refusal_kind(e.smtp_code, e.smtp_error) in ("auth", "helo")
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return False  # a wrong password stays wrong; retrying can get the address locked out
    if isinstance(e, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, smtplib.SMTPHeloError,
                      ssl.SSLError, ConnectionError, socket.timeout, TimeoutError, socket.gaierror)):
        return True
    if isinstance(e, smtplib.SMTPNotSupportedError):
        return True
    return isinstance(e, OSError) and not isinstance(e, smtplib.SMTPException)


def smtp_candidates(a):
    first = (a.smtp_host, int(a.smtp_port), a.smtp_security)
    hosts = [a.smtp_host]
    domain = a.email.rsplit("@", 1)[-1].lower() if "@" in a.email else ""
    for h in (a.imap_host, f"mail.{domain}" if domain else ""):
        if h and h not in hosts and not h.startswith("imap.gmail"):
            hosts.append(h)
    out = [first]
    for h in hosts:
        for port, sec in FALLBACK_PORTS:
            c = (h, port, sec)
            if c not in out:
                out.append(c)
    return out


def smtp_send(account, config, msg, recipients, password=None, test_only=False, result=None):
    """Send (or just check, with test_only). If the saved outgoing settings can't send, try the
    usual ones for this server; when one works, the account is switched to it and `result`
    gets "fixed" = (host, port, security). `result["refused"]` lists recipients the server
    turned down while the rest went out."""
    a = account
    result = {} if result is None else result
    first_err = None
    for i, (host, port, sec) in enumerate(smtp_candidates(a)):
        if i and not host:
            continue
        try:
            refused = _smtp_try(a, config, host, port, sec, password, msg, recipients, test_only,
                                60 if i == 0 else FALLBACK_TIMEOUT)
        except Exception as e:
            if first_err is None:
                first_err = e
            if _retryable(e) and not a.auth.startswith("oauth"):
                continue
            # On a later try, a server that read the message and said why (bad address, wrong
            # password) gives the real answer; otherwise the first problem is the one to show.
            show = e if i == 0 or isinstance(e, (smtplib.SMTPResponseException,
                                                 smtplib.SMTPRecipientsRefused)) else first_err
            raise friendly(show, a.smtp_host) from e
        if i:
            result["fixed"] = (host, port, sec)
            a.smtp_host, a.smtp_port, a.smtp_security = host, port, sec
        result["refused"] = refused
        return result
    raise friendly(first_err, a.smtp_host) from first_err


def test_account(account, config, password=None):
    """Log in to IMAP and SMTP once. Raises MailError with a plain message."""
    conn = Connection(account, config, password)
    conn.connect()
    try:
        folders = conn.list_folders()
    finally:
        conn.close()
    smtp_send(account, config, None, [], password=password, test_only=True)
    return folders


class AccountWorker(threading.Thread):
    def __init__(self, service, account):
        super().__init__(daemon=True, name=f"mail-{account.email}")
        self.service = service
        self.account = account
        self.q = queue.PriorityQueue()
        self.counter = itertools.count()
        self.pending = set()
        self.pending_lock = threading.Lock()
        self.conn = Connection(account, service.config)
        self.stopped = False
        self.synced_once = set()

    def submit(self, prio, fn, *args, key=None, callback=None):
        if key:
            with self.pending_lock:
                if key in self.pending:
                    return
                self.pending.add(key)
        self.q.put((prio, next(self.counter), fn, args, key, callback))

    def stop(self):
        self.stopped = True
        self.q.put((-1, next(self.counter), None, (), None, None))

    def run(self):
        while not self.stopped:
            prio, _, fn, args, key, cb = self.q.get()
            if fn is None:
                break
            if key:
                with self.pending_lock:
                    self.pending.discard(key)
            result, error = None, None
            for attempt in (1, 2):
                try:
                    self.conn.ensure()
                    result = fn(self.conn, *args)
                    error = None
                    break
                except MailError as e:
                    error = e
                    if e.kind != "network" or attempt == 2:
                        break
                    self.conn.close()
                except (imaplib.IMAP4.abort, OSError, EOFError, ssl.SSLError) as e:
                    error = friendly(e, self.account.imap_host)
                    self.conn.close()
                except Exception as e:
                    traceback.print_exc()
                    error = friendly(e, self.account.imap_host)
                    break
            self.service._job_done(self.account, error)
            if cb:
                self.service.dispatch(cb, result, error)
        self.conn.close()


class MailService:
    def __init__(self, config, store, dispatch):
        self.config = config
        self.store = store
        self.dispatch = dispatch
        self.workers = {}
        self.listeners = {}
        self.status = {}  # account id -> (state, message)
        from .spam import SpamChecker
        self.spam = SpamChecker(self)
        self._settings_ran = {}       # account id -> when its shared rules were last checked
        self._settings_timer = None
        self._settings_lock = threading.Lock()
        config.watchers.append(self._local_rules_changed)

    # events
    def on(self, event, fn):
        self.listeners.setdefault(event, []).append(fn)

    def emit(self, event, *args):
        for fn in self.listeners.get(event, []):
            self.dispatch(fn, *args)

    def _job_done(self, account, error):
        old = self.status.get(account.id)
        new = ("error", str(error), error.kind) if error else ("ok", "", "")
        if error and error.kind == "other" and old and old[0] == "ok":
            new = ("ok", "", "")  # a single failed action isn't a broken mailbox
            self.emit("error", account.id, str(error))
        if new != old:
            self.status[account.id] = new
            self.emit("status", account.id)

    # lifecycle
    def start(self):
        for a in self.config.accounts:
            self.start_account(a)

    def start_account(self, account):
        self.stop_account(account.id)
        if not account.enabled:
            return
        w = AccountWorker(self, account)
        self.workers[account.id] = w
        w.start()
        self.sync_account(account.id, first=True)

    def stop_account(self, account_id):
        w = self.workers.pop(account_id, None)
        if w:
            w.stop()

    def stop(self):
        for aid in list(self.workers):
            self.stop_account(aid)

    def worker(self, account_id):
        return self.workers.get(account_id)

    # sync
    def sync_account(self, account_id, first=False, extra_folder=None):
        w = self.worker(account_id)
        if not w:
            return
        if first or not self.store.folders(account_id):
            w.submit(2, self._job_folders, account_id, key="folders")
        w.submit(1, self._job_sync, account_id, "INBOX", key="sync:INBOX")
        if extra_folder and extra_folder != "INBOX":
            w.submit(1, self._job_sync, account_id, extra_folder, key=f"sync:{extra_folder}")
        # your own replies, so conversations show both sides
        w.submit(3, self._job_sync_special, account_id, "sent", key="sync:special:sent")
        w.submit(3, self._job_counts, account_id, key="counts")
        if self.config.get("sync_rules") and (first or time.time() - self._settings_ran.get(account_id, 0)
                                               > SETTINGS_EVERY):
            w.submit(4, self._job_settings, account_id, key="settings")

    def _job_sync_special(self, conn, account_id, special):
        path = self.store.special_folder(account_id, special)
        if path and path != "INBOX":
            self._job_sync(conn, account_id, path)

    def refresh_all(self, open_folder=None):
        for aid in list(self.workers):
            extra = open_folder[1] if open_folder and open_folder[0] == aid else None
            self.sync_account(aid, extra_folder=extra)

    def sync_folder(self, account_id, path):
        w = self.worker(account_id)
        if w:
            w.submit(1, self._job_sync, account_id, path, key=f"sync:{path}")

    def load_older(self, account_id, path, callback=None):
        w = self.worker(account_id)
        if w:
            w.submit(1, self._job_older, account_id, path, key=f"older:{path}", callback=callback)

    def _job_folders(self, conn, account_id):
        folders = conn.list_folders()
        self.store.set_folders(account_id, folders)
        self.emit("folders", account_id)
        return folders

    def _job_counts(self, conn, account_id):
        for f in self.store.folders(account_id):
            if not f["selectable"] or f["path"] == conn.selected:
                continue
            try:
                st = conn.status(f["path"])
            except Exception:
                st = None
            if st:
                self.store.set_counts(account_id, f["path"], *st)
        self.emit("folders", account_id)

    def _job_sync(self, conn, account_id, path):
        if not self.store.folder(account_id, path):
            if not self.store.folders(account_id):
                self._job_folders(conn, account_id)
            if not self.store.folder(account_id, path):
                return
        exists, uidvalidity = conn.select(path, force=True)
        st = self.store.folder(account_id, path)
        if st["uidvalidity"] and uidvalidity and st["uidvalidity"] != uidvalidity:
            self.store.clear_folder(account_id, path)
        self.store.set_uidvalidity(account_id, path, uidvalidity)
        cached = set(self.store.uids(account_id, path))
        new_rows = []
        if exists == 0:
            if cached:
                self.store.delete_uids(account_id, path, cached)
            self.store.set_counts(account_id, path, 0, 0)
            self.emit("messages", account_id, path)
            mark_synced(self, account_id, path)
            return
        if not cached:
            all_uids = conn.uid_search("ALL")
            want = all_uids[-FIRST_SYNC:]
        else:
            top = max(cached)
            want = [u for u in conn.uid_search("UID", f"{top + 1}:*") if u > top]
        if want:
            rows = conn.fetch_headers(want)
            for r in rows:
                r["account"], r["folder"] = account_id, path
            self.store.upsert_messages(rows)
            new_rows = rows
        if cached:
            low = min(cached)
            flags = conn.fetch_flags(low)
            gone = [u for u in cached if u not in flags]
            if gone:
                self.store.delete_uids(account_id, path, gone)
            self.store.update_flags(account_id, path, [
                (int("\\Seen" in f), int("\\Flagged" in f), int("\\Answered" in f), u)
                for u, f in flags.items() if u in cached])
        unseen = len(conn.uid_search("UNSEEN"))
        self.store.set_counts(account_id, path, unseen, exists)
        self.emit("messages", account_id, path)
        self.emit("folders", account_id)
        if new_rows and path == "INBOX" and (cached or self._has_rules()):
            new_rows = self._apply_rules(conn, account_id, path, new_rows)
        if new_rows and not cached and path == "INBOX" and self.spam.enabled():
            # first look at this Inbox: mark spam that's already there, move nothing
            self.spam.submit(account_id, path, sorted(new_rows, key=lambda r: -(r.get("date") or 0))[:100],
                             initial=True)
        if new_rows and cached and path == "INBOX":
            fresh = [r for r in new_rows if not r["seen"]]

            def notify(rows, aid=account_id):
                rows = [r for r in rows if not r["seen"]]
                if rows:
                    for fn in self.listeners.get("new-mail", []):
                        fn(aid, rows)
            if self.spam.enabled():
                self.spam.submit(account_id, path, new_rows, notify=notify if fresh else None)
            elif fresh:
                self.emit("new-mail", account_id, fresh)
        mark_synced(self, account_id, path)

    # rules shared between computers, through a hidden folder in each mailbox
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
        for aid, w in list(self.workers.items()):
            if aid != except_account:
                w.submit(4, self._job_settings, aid, key="settings", callback=callback)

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
            for fn in self.listeners.get("rules-synced", []):
                try:
                    fn(account_id)
                except Exception:
                    traceback.print_exc()
            # other mailboxes on this computer may need the news too
            self.share_rules_now(except_account=account_id)
        return S.payload_for(self.config.settings, account_id, parsed)

    def _settings_folder(self, conn, account_id):
        from .settingssync import FOLDER_NAME
        if conn.settings_path is None:
            self._job_folders(conn, account_id)
        if conn.settings_path:
            return conn.settings_path
        folders = self.store.folders(account_id)
        inbox = next((f for f in folders if f["special"] == "inbox"), None)
        delim = (inbox or {}).get("delim") or "/"
        dest = f"INBOX{delim}{FOLDER_NAME}" if delim == "." else FOLDER_NAME
        try:
            conn.create(dest)
        except MailError:
            pass
        try:
            conn.imap.unsubscribe(ip.quote_mailbox(dest))   # keep it out of other mail apps' lists
        except Exception:
            pass
        conn.settings_path = dest
        return dest

    def _job_settings(self, conn, account_id):
        from . import settingssync as S
        self._settings_ran[account_id] = time.time()
        acc = self.config.account(account_id)
        if not acc or not self.config.get("sync_rules"):
            return None
        path = self._settings_folder(conn, account_id)
        try:
            exists, _ = conn.select(path, force=True)
        except MailError:
            return None
        uids = conn.uid_search("ALL")[-20:] if exists else []
        parsed, ours = [], []
        for uid in uids:
            try:
                p = S.parse_payload(conn.fetch_body(uid))
            except MailError:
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

    # rules and blocked senders (run inside the account's worker thread)
    def _has_rules(self):
        return bool(self.config.get("rules")) or bool(self.config.get("blocked_senders"))

    def _special_path(self, conn, account_id, special):
        """Path of the Junk/Archive folder, creating one if the server has none."""
        found = self.store.special_folder(account_id, special)
        if special == "archive" and not found:
            found = self.store.special_folder(account_id, "all")
        if found:
            return found
        folders = self.store.folders(account_id)
        inbox = next((f for f in folders if f["special"] == "inbox"), None)
        delim = (inbox or {}).get("delim") or "/"
        name = {"junk": "Junk", "archive": "Archive"}[special]
        dest = f"INBOX{delim}{name}" if delim == "." else name
        try:
            conn.create(dest)
        except MailError:
            pass
        self._job_folders(conn, account_id)
        return dest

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
        except MailError:
            pass
        self._job_folders(conn, account_id)
        return dest

    def _apply_rules(self, conn, account_id, path, rows):
        """Run blocked senders and rules on rows that are already in the cache.
        Returns the rows that stayed in the folder."""
        from . import rules as R
        rules = R.upgrade_all(self.config.get("rules") or [])
        acc = self.config.account(account_id)
        me = acc.email if acc else ""
        conn.select(path)
        if R.needs_body(rules):
            for r in rows:
                if r.get("_body") and r.get("_headers") is not None:
                    continue
                raw = self.store.body(account_id, path, r["uid"])
                if raw is None and (r.get("size") or 0) < 3_000_000:
                    try:
                        raw = conn.fetch_body(r["uid"])
                        if raw:
                            self.store.save_body(account_id, path, r["uid"], raw)
                    except MailError:
                        raw = None
                if raw:
                    try:
                        pm = mime.ParsedMessage(raw)
                        r["_body"] = pm.plain_text() or ""
                        r["_headers"] = [(str(k), mime.decode_str(str(v))) for k, v in pm.msg.raw_items()]
                    except Exception:
                        pass
        decided = R.plan(rows, account_id, rules, self.config.get("blocked_senders") or [], me=me)
        if not decided:
            return rows
        by_dest, by_copy, touched = {}, {}, set()
        for uid, acts in decided.items():
            for act in acts:
                kind = act[0]
                try:
                    if kind == "read":
                        conn.store_flag(uid, r"\Seen", True)
                        self.store.set_flag(account_id, path, uid, "seen", True)
                    elif kind == "star":
                        conn.store_flag(uid, r"\Flagged", True)
                        self.store.set_flag(account_id, path, uid, "flagged", True)
                    elif kind == "move":
                        by_dest.setdefault(self._rule_folder(conn, account_id, act[1]), []).append(uid)
                    elif kind == "copy":
                        by_copy.setdefault(self._rule_folder(conn, account_id, act[1]), []).append(uid)
                    elif kind in ("junk", "archive"):
                        by_dest.setdefault(self._special_path(conn, account_id, kind), []).append(uid)
                    elif kind == "delete":
                        trash = self.store.special_folder(account_id, "trash")
                        by_dest.setdefault(trash or "", []).append(uid)
                except MailError as e:
                    self.emit("error", account_id, str(e))
            touched.add(uid)
        for dest, uids in by_copy.items():
            if dest == path:
                continue
            try:
                conn.select(path)
                conn.copy(uids, dest)
                if self.store.folder(account_id, dest):
                    self.sync_folder(account_id, dest)
            except MailError as e:
                self.emit("error", account_id, f"A rule couldn't copy mail to {dest}: {e}")
        moved = set()
        for dest, uids in by_dest.items():
            if dest == path:
                continue
            try:
                conn.select(path)
                if dest:
                    conn.move(uids, dest)
                else:
                    conn.expunge(uids)
                self.store.delete_uids(account_id, path, uids)
                moved.update(uids)
                if dest and self.store.folder(account_id, dest):
                    self.sync_folder(account_id, dest)
            except MailError as e:
                self.emit("error", account_id, f"A rule couldn't move mail to {dest}: {e}")
        if touched:
            try:
                unseen = len(conn.uid_search("UNSEEN"))
                f = self.store.folder(account_id, path) or {}
                self.store.set_counts(account_id, path, unseen, max(0, (f.get("total") or 0) - len(moved)))
            except MailError:
                pass
            self.emit("messages", account_id, path)
            self.emit("folders", account_id)
            self.emit("rules-ran", account_id, len(touched))
        self._touched_last = len(touched)
        keep = []
        for r in rows:
            if r["uid"] in moved:
                continue
            if r["uid"] in touched:
                r = self.store.message(account_id, path, r["uid"]) or r
            keep.append(r)
        return keep

    def run_rules(self, account_id, callback=None):
        """Run rules on everything cached in this mailbox's Inbox."""
        w = self.worker(account_id)
        if not w:
            return

        def job(conn):
            rows = self.store.list_messages(account_id, "INBOX")
            self._touched_last = 0
            self._apply_rules(conn, account_id, "INBOX", rows)
            return self._touched_last
        w.submit(1, job, callback=callback)

    # spam checks (results arrive on the main thread)
    def spam_result(self, account_id, path, uid, verdict):
        row = self.store.message(account_id, path, uid)
        if not row:
            return
        self.store.set_spam(account_id, path, uid, json.dumps(verdict))
        if verdict.get("auto") and not verdict.get("initial") and self.config.get("spam_move") and path == "INBOX":
            self.report_spam(account_id, path, uid, learn=False)
            self.emit("spam-moved", account_id, path, row)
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

    def not_spam(self, account_id, path, uid, callback=None):
        """Not junk: learn it's real, trust the sender and move it back to the Inbox."""
        self.learn_spam(account_id, path, uid, "ham")
        self.move(account_id, path, uid, "INBOX", callback=callback)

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
        w = self.worker(account_id)
        if not w:
            return

        def job(conn):
            junk = self.store.special_folder(account_id, "junk")
            if junk:
                try:
                    self._job_sync(conn, account_id, junk)
                except MailError:
                    pass
            sent = self.store.special_folder(account_id, "sent")
            if sent and not self.store.list_messages(account_id, sent, limit=1):
                try:
                    self._job_sync(conn, account_id, sent)
                except MailError:
                    pass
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
        w.submit(2, job, callback=callback)

    def report_spam(self, account_id, path, uid, callback=None, learn=True):
        """Move one message to Junk (the Junk folder is created if the server has none)."""
        w = self.worker(account_id)
        row = self.store.message(account_id, path, uid)
        if learn and row:
            try:
                self.learn_spam(account_id, path, uid, "spam", row=row)
            except Exception:
                traceback.print_exc()
        self.store.delete_uids(account_id, path, [uid])
        if row and not row["seen"]:
            self.store.adjust_unread(account_id, path, -1)
        self.emit("messages", account_id, path)
        self.emit("folders", account_id)
        if not w:
            return

        def job(conn):
            dest = self._special_path(conn, account_id, "junk")
            if dest == path:
                return dest
            conn.select(path)
            conn.move([uid], dest)
            if self.store.folder(account_id, dest):
                self.sync_folder(account_id, dest)
            return dest
        w.submit(0, job, callback=callback)

    def _job_older(self, conn, account_id, path):
        conn.select(path)
        low = self.store.min_uid(account_id, path)
        if not low or low <= 1:
            return 0
        uids = [u for u in conn.uid_search("UID", f"1:{low - 1}") if u < low]
        want = uids[-OLDER_BATCH:]
        if not want:
            return 0
        rows = conn.fetch_headers(want)
        for r in rows:
            r["account"], r["folder"] = account_id, path
        self.store.upsert_messages(rows)
        self.emit("messages", account_id, path)
        return len(rows)

    # reading
    def fetch_body(self, account_id, path, uid, callback):
        raw = self.store.body(account_id, path, uid)
        if raw:
            self.dispatch(callback, raw, None)
            return
        w = self.worker(account_id)
        if not w:
            self.dispatch(callback, None, MailError("This mailbox is switched off."))
            return

        def job(conn):
            conn.select(path)
            data = conn.fetch_body(uid)
            if data is None:
                raise MailError("This message isn't on the server any more.")
            self.store.save_body(account_id, path, uid, data)
            return data
        w.submit(0, job, callback=callback)

    # actions (optimistic: the cache changes now, the server follows)
    def set_seen(self, account_id, path, uid, seen):
        row = self.store.message(account_id, path, uid)
        if not row or bool(row["seen"]) == bool(seen):
            return
        self.store.set_flag(account_id, path, uid, "seen", seen)
        self.store.adjust_unread(account_id, path, -1 if seen else 1)
        self.emit("folders", account_id)
        self._flag_job(account_id, path, uid, r"\Seen", seen)

    def set_flagged(self, account_id, path, uid, on):
        self.store.set_flag(account_id, path, uid, "flagged", on)
        self._flag_job(account_id, path, uid, r"\Flagged", on)

    def set_answered(self, account_id, path, uid):
        self.store.set_flag(account_id, path, uid, "answered", True)
        self._flag_job(account_id, path, uid, r"\Answered", True)

    def _flag_job(self, account_id, path, uid, flag, on):
        w = self.worker(account_id)
        if not w:
            return

        def job(conn):
            conn.select(path)
            conn.store_flag(uid, flag, on)
        w.submit(0, job)

    def move(self, account_id, path, uid, dest, callback=None):
        row = self.store.message(account_id, path, uid)
        self.store.delete_uids(account_id, path, [uid])
        if row and not row["seen"]:
            self.store.adjust_unread(account_id, path, -1)
        self.emit("messages", account_id, path)
        self.emit("folders", account_id)
        w = self.worker(account_id)

        def job(conn):
            conn.select(path)
            conn.move([uid], dest)
            if self.store.folder(account_id, dest):
                self.sync_folder(account_id, dest)
        if w:
            w.submit(0, job, callback=callback)

    def delete(self, account_id, path, uid, callback=None):
        trash = self.store.special_folder(account_id, "trash")
        if trash and trash != path:
            self.move(account_id, path, uid, trash, callback)
            return "trash"
        self.store.delete_uids(account_id, path, [uid])
        self.emit("messages", account_id, path)
        w = self.worker(account_id)

        def job(conn):
            conn.select(path)
            conn.expunge([uid])
        if w:
            w.submit(0, job, callback=callback)
        return "gone"

    def archive(self, account_id, path, uid, callback=None):
        dest = (self.store.special_folder(account_id, "archive") or
                self.store.special_folder(account_id, "all"))
        if dest == path:
            return None
        if not dest:
            folders = self.store.folders(account_id)
            inbox = next((f for f in folders if f["special"] == "inbox"), None)
            delim = (inbox or {}).get("delim") or "/"
            # cPanel/Dovecot often keep folders under INBOX.
            dest = f"INBOX{delim}Archive" if delim == "." else "Archive"
            w = self.worker(account_id)
            if w:
                def mk(conn, d=dest):
                    try:
                        conn.create(d)
                    except MailError:
                        pass
                w.submit(0, mk)
                w.submit(2, self._job_folders, account_id, key="folders")
        self.move(account_id, path, uid, dest, callback)
        return dest

    def move_back(self, account_id, from_folder, msgid, to_folder, callback=None):
        """Undo a delete/archive: find the message by its Message-ID and move it back."""
        w = self.worker(account_id)
        if not w or not msgid:
            return

        def job(conn):
            conn.select(from_folder, force=True)
            uids = conn.uid_search("HEADER", "Message-ID", ip.quote(msgid))
            if not uids:
                raise MailError("Couldn't find the message to bring it back.")
            conn.move(uids[-1:], to_folder)
            self.store.delete_uids(account_id, from_folder, uids[-1:])
            self.sync_folder(account_id, to_folder)
            self.emit("messages", account_id, from_folder)
        w.submit(0, job, callback=callback)

    def search_server(self, account_id, path, text, callback):
        w = self.worker(account_id)
        if not w:
            return

        def job(conn):
            conn.select(path)
            try:
                text.encode("ascii")
                uids = conn.uid_search("TEXT", ip.quote(text))
            except UnicodeEncodeError:
                conn.imap.literal = text.encode("utf-8")
                uids = conn.uid_search("CHARSET", "UTF-8", "TEXT")
            uids = uids[-200:]
            have = set(self.store.uids(account_id, path))
            missing = [u for u in uids if u not in have]
            if missing:
                rows = conn.fetch_headers(missing)
                for r in rows:
                    r["account"], r["folder"] = account_id, path
                self.store.upsert_messages(rows)
            return [(account_id, path, u) for u in uids]
        w.submit(0, job, callback=callback)

    # sending
    def _send_notes(self, account, result):
        notes = []
        if result.get("fixed"):
            host, port, sec = result["fixed"]
            try:
                self.config.update_account(account)
            except Exception:
                pass
            notes.append(f"I fixed your outgoing settings: now {host}, port {port}")
        refused = result.get("refused") or {}
        if refused:
            text, said = explain_refused(refused, account.email)
            notes.insert(0, f"but not to {', '.join(refused)}. {text}")
        return notes

    def send(self, account, msg, recipients, callback, replied=None, draft_to_remove=None):
        w = self.worker(account.id)
        raw = msg.as_bytes()

        def job(conn):
            notes = self._send_notes(account, smtp_send(account, self.config, msg, recipients))
            if account.save_sent:
                sent = self.store.special_folder(account.id, "sent")
                if sent:
                    try:
                        conn.append(sent, raw)
                        self.sync_folder(account.id, sent)
                    except Exception as e:
                        notes.append(f"Sent, but couldn't save a copy in Sent: {friendly(e)}")
            if replied:
                try:
                    conn.select(replied[0])
                    conn.store_flag(replied[1], r"\Answered", True)
                    self.store.set_flag(account.id, replied[0], replied[1], "answered", True)
                except Exception:
                    pass
            if draft_to_remove:
                try:
                    conn.select(draft_to_remove[0])
                    conn.expunge([draft_to_remove[1]])
                    self.store.delete_uids(account.id, *draft_to_remove[:1], [draft_to_remove[1]])
                    self.emit("messages", account.id, draft_to_remove[0])
                except Exception:
                    pass
            return notes
        if w:
            w.submit(0, job, callback=callback)
        else:
            def direct():
                try:
                    notes = self._send_notes(account, smtp_send(account, self.config, msg, recipients))
                    self.dispatch(callback, notes, None)
                except Exception as e:
                    self.dispatch(callback, None, friendly(e))
            threading.Thread(target=direct, daemon=True).start()

    def save_draft(self, account, msg, callback, replace=None):
        w = self.worker(account.id)
        raw = msg.as_bytes()

        def job(conn):
            drafts = self.store.special_folder(account.id, "drafts")
            if not drafts:
                drafts = "INBOX.Drafts" if any(f["delim"] == "." for f in self.store.folders(account.id)) else "Drafts"
                try:
                    conn.create(drafts)
                except MailError:
                    pass
                self._job_folders(conn, account.id)
            uid = conn.append(drafts, raw, r"(\Draft \Seen)")
            if replace:
                try:
                    conn.select(replace[0])
                    conn.expunge([replace[1]])
                    self.store.delete_uids(account.id, replace[0], [replace[1]])
                except Exception:
                    pass
            if uid is None:  # server without UIDPLUS: find the copy we just saved by its Message-ID
                try:
                    conn.select(drafts)
                    found = conn.uid_search("HEADER", "Message-ID", ip.quote(msg["Message-ID"] or ""))
                    uid = found[-1] if found else None
                except Exception:
                    uid = None
            self.sync_folder(account.id, drafts)
            return {"folder": drafts, "uid": uid}
        if w:
            w.submit(0, job, callback=callback)
        else:
            self.dispatch(callback, None, MailError("This mailbox is switched off."))


def conn_synced(service, account_id):
    w = service.worker(account_id)
    return w.synced_once if w else set()


def mark_synced(service, account_id, path):
    w = service.worker(account_id)
    if w:
        w.synced_once.add((account_id, path))
