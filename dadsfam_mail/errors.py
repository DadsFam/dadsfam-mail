"""What went wrong, in words that help.

Every error the app shows is a MailError. Its `kind` says what can be done about it:
    network        no internet or the server is away: wait, the app tries again by itself
    auth           the password or sign-in was refused
    cert           the server's security certificate isn't right
    insecure       the server offers no encryption, so no password is sent
    keyring        the saved password can't be read
    smtp_settings  the outgoing settings are wrong
    address        somebody's address was refused
    busy           the server allows no more connections right now
    unsure         the line broke at the one moment nobody can tell whether the message went
    other          anything else
"""
import imaplib
import re
import smtplib
import socket
import ssl

from . import keyring, oauth


class MailError(Exception):
    """An error with a message fit to show a person."""
    def __init__(self, msg, kind="other"):
        super().__init__(msg)
        self.kind = kind


class SmtpSettingsError(Exception):
    """The outgoing settings can't send (no sign-in offered, relay refused, bad greeting).
    Another port or server might work, so the caller may try the next one."""
    def __init__(self, msg, said=""):
        super().__init__(msg)
        self.said = said


INSECURE = ("{host} port {port} doesn't offer a secure (encrypted) connection, so DadsFam Mail won't "
            "send your password there. Open Mailbox settings and pick SSL/TLS under Server settings.")

NOT_SENT_YET = "It's safe in your Outbox."


def said(code, text):
    """What the server said, short enough to show."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = " ".join(str(text).split())
    return (f"{code} {text}" if code else text)[:240]


def refusal_kind(code, text):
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


def temporary(exc):
    """The server said "not now, try again later" (busy, greylisting, daily limits)."""
    code = getattr(exc, "smtp_code", None)
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [c for c, _ in exc.recipients.values()]
        return bool(codes) and all(400 <= (c or 0) < 500 for c in codes)
    return bool(code) and 400 <= code < 500 and not isinstance(exc, smtplib.SMTPAuthenticationError)


def explain_refused(refused, sender=""):
    """Plain words for SMTPRecipientsRefused.recipients: {addr: (code, text)}."""
    lines, quotes = [], []
    kinds = {}
    for addr, (code, text) in refused.items():
        kinds.setdefault(refusal_kind(code, text), []).append(addr)
        quotes.append(f"{addr}: {said(code, text)}")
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
    return " ".join(lines), "; ".join(quotes)


_TOO_MANY = ("too many", "maximum number of connections", "connection limit", "max connections",
             "exceeded the number of simultaneous", "simultaneous connections", "[limit]", "userip-connections")


def friendly(exc, host=""):
    if isinstance(exc, MailError):
        return exc
    if isinstance(exc, oauth.OAuthOffline):
        return MailError(str(exc), "network")
    if isinstance(exc, oauth.OAuthError):
        return MailError(str(exc), "auth")
    if isinstance(exc, keyring.KeyringError):
        return MailError(str(exc), "keyring")
    if isinstance(exc, ssl.SSLCertVerificationError):
        return MailError(f"{host} has a security certificate for a different name. If this is your own "
                         "hosting server, open this mailbox's settings and switch on "
                         "“Accept my server's certificate” under Mail servers.", "cert")
    if isinstance(exc, socket.gaierror):
        return MailError(f"Can't find the server {host}. Check your internet or the server name.", "network")
    if isinstance(exc, TimeoutError):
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
        text, quote = explain_refused(exc.recipients)
        kinds = {refusal_kind(c, t) for c, t in exc.recipients.values()}
        kind = "smtp_settings" if kinds & {"auth", "helo"} else "address"
        return MailError(f"{text}\n\nThe server said: {quote}", kind)
    if isinstance(exc, smtplib.SMTPSenderRefused):
        k = refusal_kind(exc.smtp_code, exc.smtp_error)
        if k in ("auth", "helo"):
            text = ("Your mail server wanted DadsFam Mail to sign in before sending, and it couldn't. "
                    "Open Mailbox settings and check the outgoing server, port and password.")
        else:
            text = f"The server won't let this mailbox send as {exc.sender}."
        return MailError(f"{text}\n\nThe server said: {said(exc.smtp_code, exc.smtp_error)}",
                         "smtp_settings" if k in ("auth", "helo") else "other")
    if isinstance(exc, smtplib.SMTPDataError):
        k = refusal_kind(exc.smtp_code, exc.smtp_error)
        text = ("The receiving server blocked this message (it may think it's spam)." if k == "blocked"
                else "The server refused the message itself.")
        return MailError(f"{text}\n\nThe server said: {said(exc.smtp_code, exc.smtp_error)}", "other")
    if isinstance(exc, smtplib.SMTPServerDisconnected):
        return MailError(f"{host} hung up before it took the message. Check the outgoing server and port in "
                         "Mailbox settings.", "smtp_settings")
    if isinstance(exc, smtplib.SMTPResponseException):
        return MailError(f"Sending failed.\n\nThe server said: {said(exc.smtp_code, exc.smtp_error)}", "other")
    if isinstance(exc, smtplib.SMTPException):
        return MailError(f"Sending failed: {exc}", "other")
    if isinstance(exc, imaplib.IMAP4.error):
        text = str(exc)
        if text.startswith("b'") or text.startswith('b"'):
            text = text[2:-1]
        low = text.lower()
        if any(w in low for w in _TOO_MANY):
            return MailError(f"{host} doesn't allow more connections right now.", "busy")
        if isinstance(exc, imaplib.IMAP4.abort):
            # imaplib's own words ("command: UID => socket error: EOF") say nothing more than that
            text = re.sub(r"^command: .*? => ", "", text)
            why = "" if not text or text.startswith("socket error") else f": {text}"
            return MailError(f"Lost the connection to {host}{why or '.'}", "network")
        if "unavailable" in low or "try again" in low or "temporar" in low:
            return MailError(f"{host} is busy or down for a moment: {text}", "network")
        if any(w in low for w in ("authenticat", "login", "credentials", "password", "logon", "auth")):
            return MailError("The mail server didn't accept the password. Check it and try again "
                             "(Gmail and Yahoo need an app password, not your normal one).", "auth")
        return MailError(f"The mail server said: {text}", "other")
    if isinstance(exc, (OSError, EOFError)):
        return MailError(f"Lost the connection to {host}: {exc}", "network")
    return MailError(f"Something went wrong: {exc}", "other")
