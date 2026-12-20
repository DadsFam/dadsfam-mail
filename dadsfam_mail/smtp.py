"""Sending mail, with one promise: nothing is ever sent twice, and you always know where you stand.

The message itself is handed over in two steps. Until its closing dot is on the line the server can't have
taken it, so a broken line means "not sent" and it's safe to try again. Once the dot is out and no answer
comes back, nobody can tell; then the app says so instead of guessing.
"""
import base64
import smtplib
import socket
import ssl

from . import certpins, oauth
from .errors import INSECURE, MailError, SmtpSettingsError, explain_refused, friendly, refusal_kind
from .imapconn import get_secret, pin_check, ssl_context

# Outgoing settings tried, in order, when the saved ones can't send (we only move on when the
# server took nothing).
FALLBACK_PORTS = [(465, "ssl"), (587, "starttls")]
FALLBACK_TIMEOUT = 20
ANSWER_TIMEOUT = 300      # servers that scan for viruses can think for minutes about a big message


class Unsure(Exception):
    """The line broke after the whole message was handed over and before the server answered."""


class NotHandedOver(Exception):
    """The line broke while the message was still on its way: the server doesn't have it."""


def _helo_name(sock):
    """Like Thunderbird: greet with our own address in brackets. A bare computer name such as
    'fedora' gets refused by cPanel/Exim ("Invalid HELO name")."""
    try:
        ip_addr = sock.getsockname()[0]
        return f"[IPv6:{ip_addr}]" if ":" in ip_addr else f"[{ip_addr}]"
    except Exception:
        return "localhost.localdomain"


def _hand_over(s, raw, size_known=None, progress=None):
    """The DATA step. Returns when the server has taken the message."""
    code, resp = s.docmd("DATA")
    if code != 354:
        raise smtplib.SMTPDataError(code, resp)
    body = smtplib._quote_periods(smtplib._fix_eols(raw.decode("latin-1")).encode("latin-1"))
    if not body.endswith(b"\r\n"):
        body += b"\r\n"
    try:
        step = 64 * 1024
        for i in range(0, len(body), step):
            s.sock.sendall(body[i:i + step])
            if progress:
                progress(min(i + step, len(body)), len(body))
    except (OSError, ssl.SSLError) as e:
        raise NotHandedOver(str(e)) from e
    try:
        s.sock.settimeout(ANSWER_TIMEOUT)
        s.sock.sendall(b".\r\n")
        code, resp = s.getreply()
    except (OSError, ssl.SSLError, smtplib.SMTPServerDisconnected) as e:
        raise Unsure(str(e)) from e
    if code == -1:
        raise Unsure("no answer")
    if code != 250:
        raise smtplib.SMTPDataError(code, resp)


def _attempt(a, config, host, port, security, password, raw, recipients, test_only, timeout, progress=None, fallback=False):
    """One attempt with one set of outgoing settings. Returns {refused address: (code, text)}.
    fallback: settings DadsFam Mail tries by itself, because the saved ones didn't work."""
    ctx = ssl_context(a)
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
            if fallback and a.allow_untrusted and not test_only and not certpins.known(a.id, s.sock):
                # with "Accept my server's certificate" on, a server tried by itself must show the very certificate
                # you accepted before: anyone on the network could answer with one of their own
                raise SmtpSettingsError(f"{host} port {port} has a certificate that wasn't accepted for this mailbox.")
            pin_check(a, host, port, s.sock)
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
        limit = s.esmtp_features.get("size", "")
        if limit.isdigit() and 0 < int(limit) < len(raw):
            from .mime import human_size
            raise MailError(f"This message is {human_size(len(raw))}, and your mail server takes at most "
                            f"{human_size(int(limit))}. Send fewer or smaller files, or share them with a link.",
                            "other")
        options = []
        if s.has_extn("size"):
            options.append(f"size={len(raw)}")
        if any(not r.isascii() for r in recipients + [a.email]):
            if not s.has_extn("smtputf8"):
                raise MailError("Your mail server can't send to addresses with accents or other special letters.",
                                "address")
            options += ["SMTPUTF8", "BODY=8BITMIME"]
            s.command_encoding = "utf-8"
        elif s.has_extn("8bitmime") and not raw.isascii():
            options.append("BODY=8BITMIME")
        code, resp = s.mail(a.email, options)
        if code != 250:
            raise smtplib.SMTPSenderRefused(code, resp, a.email)
        refused = {}
        for r in recipients:
            code, resp = s.rcpt(r)
            if code not in (250, 251):
                refused[r] = (code, resp)
            if code == 421:
                raise smtplib.SMTPRecipientsRefused(refused)
        if len(refused) == len(recipients):
            raise smtplib.SMTPRecipientsRefused(refused)
        _hand_over(s, raw, progress=progress)
        return refused
    finally:
        # Whatever happens while saying goodbye changes nothing about what was sent.
        try:
            if s.sock:
                s.sock.settimeout(5)
            s.quit()
        except Exception:
            try:
                s.close()
            except Exception:
                pass


def _other_settings_may_work(e):
    """True when other outgoing settings might work and the server took nothing."""
    if isinstance(e, (Unsure, NotHandedOver, MailError)):
        return False
    if isinstance(e, SmtpSettingsError):
        return True
    if isinstance(e, smtplib.SMTPRecipientsRefused):
        return all(refusal_kind(c, t) in ("auth", "helo") for c, t in e.recipients.values())
    if isinstance(e, smtplib.SMTPSenderRefused):
        return refusal_kind(e.smtp_code, e.smtp_error) in ("auth", "helo")
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return False  # a wrong password stays wrong; retrying can get the address locked out
    if isinstance(e, (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, smtplib.SMTPHeloError,
                      smtplib.SMTPNotSupportedError, ssl.SSLError, ConnectionError, TimeoutError, socket.gaierror)):
        return True
    return isinstance(e, OSError) and not isinstance(e, smtplib.SMTPException)


def candidates(a):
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


def online(host, port, timeout=5):
    """Can this server be reached at all?"""
    try:
        socket.create_connection((host, int(port)), timeout).close()
        return True
    except OSError:
        return False


def send(account, config, raw, recipients, password=None, test_only=False, progress=None):
    """Send (or just check, with test_only). If the saved outgoing settings can't send, try the
    usual ones for this server; when one works, the account is switched to it.

    Returns {"refused": {address: (code, text)}, "fixed": (host, port, security) or None}.
    Raises MailError; its .kind tells whether trying again later makes sense, and .cause is the original."""
    a = account
    first_err = None
    for i, (host, port, sec) in enumerate(candidates(a)):
        if i and not host:
            continue
        try:
            refused = _attempt(a, config, host, port, sec, password, raw, recipients, test_only,
                               60 if i == 0 else FALLBACK_TIMEOUT, progress, fallback=i > 0)
        except Unsure as e:
            err = MailError("The connection broke at the very last moment, so DadsFam Mail can't tell whether "
                            "your message went out. Look in your Sent folder, or ask the person, before you "
                            "send it again.", "unsure")
            err.cause = e
            raise err from e
        except NotHandedOver as e:
            err = MailError(f"The connection to {host} broke while your message was on its way. It wasn't sent.",
                            "network")
            err.cause = e
            raise err from e
        except Exception as e:
            if first_err is None:
                first_err = e
                if isinstance(e, (OSError, smtplib.SMTPServerDisconnected)) and not test_only \
                        and not isinstance(e, ssl.SSLCertVerificationError) \
                        and not any(online(h, p) for h, p, _ in candidates(a)[:3] if h):
                    break             # no internet: other settings won't help
            if _other_settings_may_work(e) and not a.auth.startswith("oauth"):
                continue
            # On a later try, a server that read the message and said why (bad address, wrong
            # password) gives the real answer; otherwise the first problem is the one to show.
            show = e if i == 0 or isinstance(e, (smtplib.SMTPResponseException, MailError,
                                                 smtplib.SMTPRecipientsRefused)) else first_err
            err = friendly(show, a.smtp_host)
            err.cause = show
            raise err from e
        fixed = None
        if i:
            fixed = (host, port, sec)
            a.smtp_host, a.smtp_port, a.smtp_security = host, port, sec
        return {"refused": refused, "fixed": fixed}
    err = friendly(first_err, a.smtp_host)
    if isinstance(first_err, (OSError, smtplib.SMTPServerDisconnected)) and \
            not isinstance(first_err, ssl.SSLError):
        err = MailError(str(err), "network")
    err.cause = first_err
    raise err from first_err


def refused_note(refused, sender):
    text, _ = explain_refused(refused, sender)
    return f"but not to {', '.join(refused)}. {text}"
