"""Known mail providers and server auto-detection for other domains."""
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass


@dataclass
class Provider:
    key: str
    name: str
    blurb: str
    color: str
    mark: str                # a letter, or the name of one of our pictures
    imap: tuple = None   # (host, port, security)
    smtp: tuple = None
    domains: tuple = ()
    auth: str = "password"
    save_sent: bool = True
    password_label: str = "Password"
    password_help: str = ""
    help_url: str = ""
    help_url_label: str = ""


PROVIDERS = [
    Provider("gmail", "Gmail", "Gmail and Google Workspace", "#d93025", "G",
             ("imap.gmail.com", 993, "ssl"), ("smtp.gmail.com", 465, "ssl"),
             ("gmail.com", "googlemail.com"), auth="oauth-google", save_sent=False,
             password_label="App password",
             password_help="An app password is 16 letters that Google makes just for a mail app. You need 2-Step Verification "
                           "for it. Press the button, give it any name, and paste the letters here.",
             help_url="https://myaccount.google.com/apppasswords",
             help_url_label="Make an app password"),
    Provider("outlook", "Outlook", "Outlook, Hotmail, Live and Microsoft 365", "#0f6cbd", "O",
             ("outlook.office365.com", 993, "ssl"), ("smtp-mail.outlook.com", 587, "starttls"),
             ("outlook.com", "hotmail.com", "live.com", "msn.com", "outlook.co.za", "hotmail.co.za",
              "live.co.za"),
             auth="oauth-microsoft", save_sent=False),
    Provider("yahoo", "Yahoo", "Yahoo Mail", "#6001d2", "Y",
             ("imap.mail.yahoo.com", 993, "ssl"), ("smtp.mail.yahoo.com", 465, "ssl"),
             ("yahoo.com", "yahoo.co.za", "ymail.com", "rocketmail.com"), save_sent=False,
             password_label="App password",
             password_help="Yahoo needs an app password for mail apps. Make one in your Yahoo account security page.",
             help_url="https://login.yahoo.com/account/security",
             help_url_label="Open Yahoo security"),
    Provider("icloud", "iCloud", "Apple's iCloud Mail", "#5f6470", "cloud",
             ("imap.mail.me.com", 993, "ssl"), ("smtp.mail.me.com", 587, "starttls"),
             ("icloud.com", "me.com", "mac.com"),
             password_label="App-specific password",
             password_help="Apple needs an app-specific password. Make one at account.apple.com under Sign-In and Security.",
             help_url="https://account.apple.com",
             help_url_label="Open Apple account"),
    Provider("domain", "Your own domain", "Business mail on a hosting server, like SA Domainz", "#17804f", "globe"),
    Provider("other", "Something else", "Any mailbox that works with IMAP", "#5a5d73", "at"),
]

BY_KEY = {p.key: p for p in PROVIDERS}


def provider_for_email(email):
    domain = email.rsplit("@", 1)[-1].lower().strip()
    for p in PROVIDERS:
        if domain in p.domains:
            return p
    return None


def find_out(email):
    """(provider, servers or None) for an address. Asks the internet, so never on the main thread."""
    p = provider_for_email(email)
    if p is None:
        from . import mx
        p = BY_KEY.get(mx.provider(email.rsplit("@", 1)[-1]))
    if p is not None and p.imap:
        smtp = p.smtp
        if p.key == "outlook" and provider_for_email(email) is None:
            smtp = ("smtp.office365.com", 587, "starttls")        # Microsoft 365 for companies sends through another server
        return p, ServerGuess(p.imap, smtp, p.key)
    return BY_KEY["domain"], detect(email)


@dataclass
class ServerGuess:
    imap: tuple
    smtp: tuple
    source: str
    username_is_email: bool = True


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """A redirect may only go to another https address: plain http could be anybody's answer."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise urllib.error.URLError("redirect away from https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_HttpsOnly)


def _fetch_xml(url, timeout=6):
    if not url.lower().startswith("https://"):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": "DadsFamMail/1.0"})
    with _opener.open(req, timeout=timeout) as r:
        if r.status != 200 or not r.geturl().lower().startswith("https://"):
            return None
        data = r.read(200_000)
    return ET.fromstring(data)


def _parse_autoconfig(root, email):
    local, domain = email.split("@", 1)
    def server(kind):
        best = None
        for s in root.iter(kind + "Server"):
            if s.get("type") not in ("imap", "smtp"):
                continue
            host = (s.findtext("hostname") or "").replace("%EMAILDOMAIN%", domain)
            port = int(s.findtext("port") or 0)
            sock = (s.findtext("socketType") or "").upper()
            sec = {"SSL": "ssl", "STARTTLS": "starttls"}.get(sock, "none")
            user = s.findtext("username") or "%EMAILADDRESS%"
            cand = (host, port, sec, user)
            if not host or not port:
                continue
            if best is None or (best[2] == "none" and sec != "none"):
                best = cand
            if sec == "ssl":
                break
        return best
    imap = server("incoming")
    smtp = server("outgoing")
    if not imap or not smtp:
        return None
    return ServerGuess(imap[:3], smtp[:3], "autoconfig",
                       username_is_email="%EMAILLOCALPART%" not in imap[3])


def _port_open(host, port, timeout=4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _cert_matches(host, port, timeout=5):
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            with ctx.wrap_socket(s, server_hostname=host):
                return True
    except (OSError, ssl.SSLError):
        return False


def detect(email):
    """Best guess at the IMAP and SMTP servers for an address.

    Order: known providers, the domain's own autoconfig file (cPanel serves
    one), Thunderbird's public provider list, then mail.<domain>."""
    email = email.strip()
    p = provider_for_email(email)
    if p and p.imap:
        return ServerGuess(p.imap, p.smtp, p.key)
    domain = email.rsplit("@", 1)[-1].lower()
    urls = [f"https://autoconfig.{domain}/mail/config-v1.1.xml?emailaddress={urllib.parse.quote(email, safe='@')}",
            f"https://{domain}/.well-known/autoconfig/mail/config-v1.1.xml",
            f"https://autoconfig.thunderbird.net/v1.1/{domain}"]
    for url in urls:
        try:
            root = _fetch_xml(url)
        except Exception:
            continue
        if root is not None:
            guess = _parse_autoconfig(root, email)
            if guess:
                return guess
    for host in (f"mail.{domain}", f"imap.{domain}", domain):
        if _port_open(host, 993):
            smtp_host = host if host != f"imap.{domain}" else f"smtp.{domain}"
            smtp = (smtp_host, 465, "ssl") if _port_open(smtp_host, 465) else (smtp_host, 587, "starttls")
            return ServerGuess((host, 993, "ssl"), smtp, "guess")
    return None


def certificate_ok(host, port, security):
    if security != "ssl":
        return True
    return _cert_matches(host, port)
