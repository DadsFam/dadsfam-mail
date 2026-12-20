"""Spam and scam checks, linked to DadsFam Shield.

Works the same way as the DadsFam Mailbox plugin's Brain link:

* Your own filter: learns on this computer from what you mark as Junk / Not junk.
* Sender checks: did the sender's server pass SPF/DKIM/DMARC, does the name pretend to
  be a bank or a company it isn't, does the reply go somewhere else?
* The Brain on your website (DadsFam Anti-Spam), which DadsFam Shield feeds with shared
  spam fingerprints, scam websites and public spam lists. The app asks your own
  WordPress site through its Abilities API, signed in with an Application Password.

The votes are combined by judge(), ported from the Mailbox plugin, so the two agree.
"""
import base64
import email
import json
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import keyring

KEYRING_KIND = "shield"
ABILITY_ROOT = "/wp-json/wp-abilities/v1/abilities/"
# A check that only reads (analyze-message, shield-link) is one plain GET with its input in the web address:
# WordPress reads a read-only ability's input only from there (its run endpoint takes those with GET and never
# looks at a body). https encrypts the whole address on the way (ShieldClient insists on https), and the words are
# base64 because web hosts' filters answer spam words with "406 Not Acceptable".
ADDRESS_ROOM = 7000         # Apache and nginx refuse a request line over about 8 KB
TEXT_BYTES = 4500           # at most this much of a mail's text goes along (UTF-8)
SUBJECT_BYTES = 740         # base64 makes this at most 988 characters: the plugin takes up to 1000

# Brands scammers pretend to be. A display name with one of these, sent from a domain
# that isn't theirs, is a classic phishing sign.
BRANDS = {
    "paypal": ("paypal",), "fnb": ("fnb", "firstrand"), "absa": ("absa",), "capitec": ("capitec", "capitecbank"),
    "nedbank": ("nedbank",), "standard bank": ("standardbank",), "discovery": ("discovery",),
    "investec": ("investec",), "tymebank": ("tymebank",), "sars": ("sars.gov.za",),
    "microsoft": ("microsoft", "microsoftonline", "office", "office365", "outlook", "live.com", "hotmail"),
    "office 365": ("microsoft", "office"), "outlook": ("microsoft", "outlook", "office"),
    "apple": ("apple", "icloud"), "icloud": ("apple", "icloud"), "netflix": ("netflix",),
    "amazon": ("amazon", "amazonses"), "takealot": ("takealot",), "dhl": ("dhl",), "fedex": ("fedex",),
    "the courier guy": ("thecourierguy",), "post office": ("postoffice", "sapo"), "google": ("google",),
    "gmail": ("google", "gmail"), "facebook": ("facebook", "meta", "facebookmail"), "meta": ("meta", "facebook"),
    "instagram": ("instagram", "facebook", "meta"), "whatsapp": ("whatsapp", "facebook", "meta"),
    "vodacom": ("vodacom",), "mtn": ("mtn",), "telkom": ("telkom",), "cell c": ("cellc",),
    "eskom": ("eskom",), "uber": ("uber",), "dstv": ("dstv", "multichoice"), "showmax": ("showmax", "multichoice"),
    "wordpress": ("wordpress", "automattic"), "godaddy": ("godaddy",), "afrihost": ("afrihost",),
    "elitehost": ("elitehost",), "norton": ("norton",), "mcafee": ("mcafee",), "coinbase": ("coinbase",),
    "binance": ("binance",), "luno": ("luno",),
}

_ADDR = re.compile(r"[\w.+'-]+@([\w-]+(?:\.[\w-]+)+)")
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)
_WORD = re.compile(r"[a-z0-9$€£][a-z0-9'$€£%.-]{1,30}", re.I)


def _dom(addr):
    return (addr or "").rsplit("@", 1)[-1].lower().strip(">") if "@" in (addr or "") else ""


def _owns(domain, owner):
    """True when the domain really belongs to the brand (fnb.co.za yes, fnb-secure.top no)."""
    if "." in owner:
        return domain == owner or domain.endswith("." + owner)
    return _base(domain) == owner


def _base(domain):
    """example.co.za -> example; mail.example.com -> example."""
    parts = [p for p in (domain or "").lower().split(".") if p]
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "gov", "ac", "edu") and len(parts[-1]) == 2:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")


# ---------------------------------------------------------------- sender checks
def _org(domain):
    """mail.fnb.co.za -> fnb.co.za: the part somebody has to own."""
    parts = [p for p in (domain or "").lower().strip(".").split(".") if p]
    n = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in (
        "co", "com", "org", "net", "gov", "ac", "edu", "web", "law", "nom", "school", "or", "ne", "go") else 2
    return ".".join(parts[-n:])


def _checks(msg, fdom):
    """What the mail server that received this says about the sender: (pass|fail|weak|none, who says so).

    Anybody can put such a line in their own mail. A server writes its line above everything that was there, so
    good news only counts from the line at the top; bad news counts from every line by the same server. And a check
    that passed for another domain says nothing about the one you see."""
    lines = [" ".join(str(v).split()) for v in msg.get_all("Authentication-Results") or []]
    if not lines:
        return "none", ""

    def writer(line):
        first = line.split(";")[0].split()
        return "-" if not first or "=" in first[0] else first[0].lower().strip('"')       # (Microsoft leaves it out)
    by = writer(lines[0])
    good = {"dmarc": False, "dkim": False, "spf": False}
    seen = {"dmarc": "", "dkim": "", "spf": ""}
    for i, line in enumerate(lines):
        if writer(line) != by:
            continue
        low = re.sub(r"\([^()]*\)", " ", line.lower())
        for m in re.finditer(r"\b(dmarc|dkim|spf)=(\w+)([^;]*)", low):
            how, result, more = m.groups()
            key = {"dkim": r"header\.(?:d|i)=(?:[^\s@;]*@)?([\w.-]+)", "spf": r"smtp\.(?:mailfrom|mail|helo)=(?:[^\s@;]*@)?([\w.-]+)",
                   "dmarc": r"header\.from=(?:[^\s@;]*@)?([\w.-]+)"}[how]
            d = re.search(key, more)
            ours = bool(d) and _org(d.group(1)) == _org(fdom) or how == "dmarc" and not d
            if i == 0 and result == "pass" and ours and fdom:
                good[how] = True
            if how == "dkim":                  # a message can have several; one good one is enough
                seen[how] = "pass" if "pass" in (result, seen[how]) else result
            elif not seen[how] or result in ("fail", "softfail"):
                seen[how] = result
    if seen["dmarc"] == "fail":
        return "fail", by
    if any(good.values()):
        return "pass", by
    if (seen["spf"] in ("fail", "softfail") and seen["dkim"] in ("fail", "none", "")) or \
            (seen["dkim"] == "fail" and seen["spf"] in ("", "none", "neutral")):
        return "fail", by
    return ("weak" if any(seen.values()) else "none"), by


def header_signals(msg, from_name, from_addr):
    """What the headers say about the sender. msg is an email.message.Message of the headers."""
    fdom = _dom(from_addr)
    auth, by = _checks(msg, fdom)

    name = (from_name or "").lower()
    spoof = kind = ""
    m = _ADDR.search(name)
    if m and fdom and m.group(1).lower() != fdom and _base(m.group(1)) != _base(fdom):
        spoof, kind = f"The name shows the address {m.group(0)}, but it really came from {fdom}.", "addr"
    if not spoof and fdom:
        for brand, owners in BRANDS.items():
            if re.search(r"(?<![a-z])" + re.escape(brand) + r"(?![a-z])", name):
                if not any(_owns(fdom, o) for o in owners):
                    spoof, kind = f"It says it's from {brand.title()}, but it came from {fdom}.", "brand"
                break

    rt = ""
    for a in _ADDR.finditer(str(msg.get("Reply-To") or "")):
        rd = a.group(1).lower()
        if fdom and rd != fdom and _base(rd) != _base(fdom):
            rt = rd
            break
    return {"auth": auth, "by": by, "spoof": spoof, "spoof_kind": kind, "rt": rt,
            "bulk": bool(msg.get("List-Unsubscribe") or msg.get("List-Id"))}


# ---------------------------------------------------------------- own filter
def tokens(subject, text, from_addr="", links=()):
    out = set()
    for w in _WORD.findall(f"{subject or ''} {text or ''}".lower()):
        w = w.strip(".-'")
        if 2 < len(w) <= 30 and not w.isdigit():
            out.add(w)
    for w in _WORD.findall((subject or "").lower()):
        out.add("subj:" + w.strip(".-'"))
    d = _dom(from_addr)
    if d:
        out.add("from:" + d)
        out.add("fromb:" + _base(d))
    for u in links:
        host = urllib.parse.urlsplit(u).hostname or ""
        if host:
            out.add("url:" + _base(host))
    return out


class OwnFilter:
    """A small naive-Bayes filter kept in the local cache (one-way word counts, nothing else)."""
    MIN_EACH = 5

    def __init__(self, store):
        self.store = store

    def ready(self):
        s, h = self.store.spam_totals()
        return s >= self.MIN_EACH and h >= self.MIN_EACH

    def learn(self, toks, kind, delta=1):
        if toks:
            self.store.spam_learn(toks, kind, delta)

    def probability(self, toks):
        if not toks or not self.ready():
            return None
        ns, nh = self.store.spam_totals()
        counts = self.store.spam_counts(toks)
        probs = []
        for t, (s, h) in counts.items():
            if s + h < 2:
                continue
            ps = min(1.0, s / ns)
            ph = min(1.0, h / nh)
            p = ps / (ps + ph) if ps + ph else 0.5
            # Robinson's adjustment for rare words
            n = s + h
            p = (0.45 + n * p) / (1 + n)
            probs.append(min(0.99, max(0.01, p)))
        if len(probs) < 3:
            return None
        probs.sort(key=lambda p: -abs(p - 0.5))
        probs = probs[:20]
        # Fisher's method
        hs = -2 * sum(math.log(1 - p) for p in probs)
        ss = -2 * sum(math.log(p) for p in probs)

        def chi2q(x, v):
            m = x / 2.0
            term = total = math.exp(-m)
            for i in range(1, v // 2):
                term *= m / i
                total += term
            return min(total, 1.0)
        S = 1 - chi2q(hs, 2 * len(probs))
        H = 1 - chi2q(ss, 2 * len(probs))
        return round((1 + S - H) / 2, 3)


# ---------------------------------------------------------------- the vote
def judge(brain=None, own=None, sig=None, net=False, bad_url=False, friend=False, brain_why=""):
    """Combine the votes the way the DadsFam Mailbox plugin does.
    Returns {"label": spam|suspect|clean|unknown, "score": 0..1, "why": [...], "auto": bool}."""
    sig = sig or {}
    failed = sig.get("auth") == "fail"
    verified = sig.get("auth") == "pass"
    spoof = bool(sig.get("spoof")) and not (verified and sig.get("spoof_kind") == "addr")
    rtd = bool(sig.get("rt"))
    why = []
    bump = 0.0
    if failed:
        bump += 0.25
        why.append("The sender's mail server didn't prove it's allowed to send for that address.")
    if spoof:
        bump += 0.25
        why.append(sig["spoof"])
    if rtd and not verified:
        bump += 0.05
        why.append(f"Replies would go to a different place ({sig['rt']}).")
    votes = []
    if brain is not None:
        votes.append(("brain", min(1.0, brain + bump)))
        if brain >= 0.85:
            why.insert(0, brain_why or "Your website's Brain recognises this as spam.")
    if own is not None:
        votes.append(("own", min(1.0, own + bump)))
        if own >= 0.85:
            why.append("It looks like mail you marked as junk before.")
    score = None
    if net:
        score = 0.99
        why.insert(0, "DadsFam Shield knows this as spam or a scam (shared by other sites).")
    elif votes:
        if len(votes) == 1:
            score = votes[0][1]
            if votes[0][0] == "brain" and verified:
                score = min(score, 0.8)
        else:
            hi, lo = max(v for _, v in votes), min(v for _, v in votes)
            score = (3 * hi + lo) / 4 if lo >= 0.5 else min(hi, 0.9)
    if bad_url:
        score = max(score or 0, 0.88)
        why.append("It links to a website that's known for scams.")
    if failed and spoof:
        score = max(score or 0, 0.97)
    elif failed and rtd:
        score = max(score or 0, 0.88)
    elif spoof and score is None:
        score = 0.86
    if friend:
        if net or failed:
            score = max(min(score or 0, 0.9), 0.85)
            why.append("You've written to this sender before, so it was only marked suspicious.")
        else:
            return {"label": "clean", "score": round(min(score or 0, 0.3), 3),
                    "why": ["You've written to this sender before."], "auto": False}
    if score is None:
        return {"label": "unknown", "score": None, "why": why, "auto": False}
    label = "spam" if score >= 0.95 else "suspect" if score >= 0.85 else "clean"
    auto = (not friend) and (net or (brain is not None and own is not None and brain >= 0.9 and own >= 0.9)
                             or (failed and spoof))
    if label == "clean":
        why = [w for w in why if not w.startswith("Your website")]
    return {"label": label, "score": round(score, 3), "why": why[:5], "auto": bool(auto and label == "spam")}


def read_shield(result):
    """Pull the votes out of an analyze-message answer."""
    result = result or {}
    brain = (result.get("brain") or {})
    p = brain.get("spam_probability")
    p = float(p) if isinstance(p, (int, float)) and brain.get("helps_decide", True) else None
    texts = [str(x) for x in (result.get("hard_stops") or []) + (result.get("notes") or []) +
             ((result.get("content") or {}).get("reasons") or [])]
    low = " ".join(texts).lower()
    net = "shield" in low or "shared spam fingerprint" in low or "public spam list" in low
    bad_url = bool(re.search(r"(scam|phishing|dangerous|malware|blocked)[^.]{0,60}(link|website|site|url|domain)"
                             r"|(link|website|site|url|domain)[^.]{0,60}(scam|phishing|dangerous|malware)", low))
    if (result.get("content") or {}).get("spam") and p is None:
        p = 0.9
    verdict = (brain.get("verdict") or "").strip()
    return p, net, bad_url, verdict, texts


# ---------------------------------------------------------------- your website
def _utf8_cut(text, room):
    """`text` as UTF-8, at most `room` bytes, cut between two characters."""
    data = (text or "").encode("utf-8", "replace")
    if len(data) <= room:
        return data
    return data[:max(room, 0)].decode("utf-8", "ignore").encode("utf-8")


class ShieldError(Exception):
    pass


class ShieldClient:
    def __init__(self, site, user, password, timeout=20):
        site = (site or "").strip().rstrip("/")
        if site and not site.startswith(("http://", "https://")):
            site = "https://" + site
        self.site, self.user, self.password, self.timeout = site, (user or "").strip(), password or "", timeout

    def _url(self, ability):
        return self.site + ABILITY_ROOT + ability + "/run"

    def _open(self, req):
        if not self.site.startswith("https://") and not ALLOW_HTTP:
            raise ShieldError("Your website must use https:// (a safe connection), so the password can't be read on the way. "
                              "Connect again with the https:// address.")
        tok = base64.b64encode(f"{self.user}:{self.password.replace(' ', '')}".encode()).decode()
        # (not sent along when the website redirects somewhere else)
        req.add_unredirected_header("Authorization", "Basic " + tok)
        req.add_header("Accept", "application/json")
        req.add_header("User-Agent", "DadsFamMail/" + __import__("dadsfam_mail").VERSION)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace") or "null")
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode("utf-8", "replace"))
            except Exception:
                body = {}
            raise ShieldError(self._friendly(e.code, body)) from None
        except urllib.error.URLError as e:
            raise ShieldError(f"Couldn't reach {self.site}: {getattr(e, 'reason', e)}") from None
        except (TimeoutError, OSError) as e:
            raise ShieldError(f"Couldn't reach {self.site}: {e}") from None
        except ValueError:
            raise ShieldError(f"{self.site} didn't answer like a WordPress site. Check the address.") from None

    def _friendly(self, status, body):
        code = (body or {}).get("code", "") if isinstance(body, dict) else ""
        msg = (body or {}).get("message", "") if isinstance(body, dict) else ""
        if status == 401 or code in ("incorrect_password", "invalid_username", "rest_not_logged_in"):
            return "Your website didn't accept the username or Application Password."
        if status == 403:
            if "abilit" in code or "remote" in msg.lower() or "switch" in msg.lower():
                return ("Your website said no. In WordPress go to DadsFam Anti-Spam → Remote control and turn on "
                        "“Look” and “Manage”, then try again.")
            return "Your website said no. The user must be an administrator, and Anti-Spam's Remote control must be on."
        if status == 404:
            if code == "rest_no_route":
                return ("Your website doesn't have the WordPress Abilities API or DadsFam Anti-Spam. Update "
                        "WordPress and DadsFam Anti-Spam, then try again.")
            return msg or "Your website doesn't know this check. Update DadsFam Anti-Spam."
        if status == 406:
            return "Your web host blocked the check (HTTP 406)."
        return msg or f"Your website answered with an error ({status})."

    def _address(self, ability, inp=None):
        q = urllib.parse.urlencode({f"input[{k}]": (int(v) if isinstance(v, bool) else v) for k, v in (inp or {}).items()})
        return self._url(ability) + ("?" + q if q else "")

    def run_read(self, ability, inp=None):
        """A check that only reads: one plain GET, with the input in the web address (see ADDRESS_ROOM)."""
        return self._open(urllib.request.Request(self._address(ability, inp), method="GET"))

    def run_write(self, ability, inp):
        req = urllib.request.Request(self._url(ability), data=json.dumps({"input": inp}).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        return self._open(req)

    def status(self):
        return self.run_read("dadsfam-antispam/shield-link")

    def analyze(self, text, subject="", email="", name=""):
        ability = "dadsfam-antispam/analyze-message"
        inp = {"message_base64": "", "subject_base64": base64.b64encode(_utf8_cut(subject, SUBJECT_BYTES)).decode()}
        if email:
            inp["email"] = email[:254]
        if name:
            inp["name"] = name[:120]

        def address(room):
            inp["message_base64"] = base64.b64encode(_utf8_cut(text, room) or b" ").decode()
            return self._address(ability, inp)
        low, high = 0, TEXT_BYTES
        if len(address(high)) >= ADDRESS_ROOM:
            # the most of the text that fits in the address (base64 makes 4 letters of 3 bytes, and in an address
            # + and / take 3 characters each, so how much fits depends on the text)
            while low < high:
                mid = (low + high + 1) // 2
                if len(address(mid)) < ADDRESS_ROOM:
                    low = mid
                else:
                    high = mid - 1
            address(low)
        return self.run_read(ability, inp)

    def teach(self, text, kind, email=""):
        inp = {"message_base64": base64.b64encode((text or " ")[:4000].encode()).decode(), "kind": kind}
        if email:
            inp["email"] = email
        return self.run_write("dadsfam-antispam/teach-brain", inp)


# ---------------------------------------------------------------- one-click link
ALLOW_HTTP = False   # tests only: lets a pretend website on this computer use http://
APP_UUID = "6f1c9a52-8d3e-4b7a-9f20-5d2e7c4a1b38"   # DadsFam Mail, the same on every computer


def _norm_site(site):
    site = (site or "").strip().rstrip("/")
    if site and not site.startswith(("http://", "https://")):
        site = "https://" + site
    return site


def discover(site, timeout=20):
    """Find the website's WordPress REST address and its 'approve an app' page.

    Returns (base, authorize_url). base is the address the REST API really answers on
    (after any redirect, e.g. to www.), without /wp-json.
    """
    site = _norm_site(site)
    if not site:
        raise ShieldError("Type your website's address first, e.g. mysite.co.za")
    req = urllib.request.Request(site + "/wp-json/", headers={"Accept": "application/json",
                                                             "User-Agent": "DadsFamMail/" + __import__("dadsfam_mail").VERSION})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            final = r.geturl()
            data = json.loads(r.read().decode("utf-8", "replace") or "null")
    except urllib.error.HTTPError as e:
        raise ShieldError(f"{site} answered with an error ({e.code}). Check the address.") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ShieldError(f"Couldn't reach {site}: {getattr(e, 'reason', e)}") from None
    except ValueError:
        raise ShieldError(f"{site} didn't answer like a WordPress website. Check the address.") from None
    if not isinstance(data, dict):
        raise ShieldError(f"{site} didn't answer like a WordPress website. Check the address.")
    base = final.split("/wp-json", 1)[0].rstrip("/") if "/wp-json" in final else site
    if not base.startswith("https://") and not ALLOW_HTTP:
        raise ShieldError("Your website must use https:// for a safe link.")
    auth = (((data.get("authentication") or {}).get("application-passwords") or {})
            .get("endpoints") or {}).get("authorization")
    if not auth or not isinstance(auth, str) or not (auth.startswith("https://") or ALLOW_HTTP):
        raise ShieldError("Your website has Application Passwords switched off, so the one-click link can't "
                          "work. Use the other way below, or ask your web host.")
    return base, auth


class BrowserApproval:
    """Let the person approve the app in their browser, the way WordPress apps do.

    A tiny web server listens on this computer only (127.0.0.1) for the one answer
    WordPress sends back after "Yes, I approve this connection". WordPress 7.0 and
    newer allow that address. Nothing is reachable from outside this computer.
    """

    WAIT = 15 * 60

    def __init__(self, base, authorize_url, on_done):
        import secrets
        import socketserver
        from http.server import BaseHTTPRequestHandler
        self.base, self.on_done = base, on_done
        self.state = secrets.token_urlsafe(24)
        self._finished = False
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
                if u.path != "/approved" or q.get("state") != outer.state:
                    self._page(404, "Nothing here", "This page is only for DadsFam Mail.")
                    return
                user, pw = q.get("user_login", ""), q.get("password", "")
                if not user or not pw:
                    self._page(400, "Not linked", "Your website didn't send the link details. Go back to "
                                                  "DadsFam Mail and press Connect again.")
                    outer._finish(None, None, "Your website didn't send the link details. Press Connect again.")
                    return
                self._page(200, "DadsFam Mail is linked", "You can close this tab and go back to DadsFam Mail.")
                outer._finish(user, pw, None)

            def _page(self, code, title, text):
                body = ("<!doctype html><meta charset=utf-8><title>" + title + "</title>"
                        "<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;display:flex;"
                        "align-items:center;justify-content:center;height:100vh;margin:0}"
                        "div{background:linear-gradient(135deg,#1e293b,#312e81);padding:40px 48px;border-radius:18px;"
                        "box-shadow:0 0 40px #6366f155;text-align:center;max-width:480px}"
                        "h1{margin:0 0 12px;font-size:26px}p{margin:0;font-size:17px;color:#cbd5e1}</style>"
                        "<div><h1>" + ("✅ " if code == 200 else "") + title + "</h1><p>" + text + "</p></div>")
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(data)

        class Server(socketserver.TCPServer):
            allow_reuse_address = True

        self.server = Server(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        success = f"http://127.0.0.1:{self.port}/approved?state={self.state}"
        self.url = authorize_url + ("&" if "?" in authorize_url else "?") + urllib.parse.urlencode(
            {"app_name": "DadsFam Mail", "app_id": APP_UUID, "success_url": success})
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.3}, daemon=True).start()
        self._timer = threading.Timer(self.WAIT, lambda: self._finish(
            None, None, "Nothing came back from your browser in time. Press Connect to try again."))
        self._timer.daemon = True
        self._timer.start()

    def _finish(self, user, pw, err):
        with self._lock:
            if self._finished:
                return
            self._finished = True
        self._timer.cancel()
        threading.Thread(target=self.server.shutdown, daemon=True).start()
        self.on_done(self.base, user, pw, err)

    def cancel(self):
        with self._lock:
            if self._finished:
                return
            self._finished = True
        self._timer.cancel()
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def forget_link(config):
    site = (config.get("shield_site") or "").strip()
    user = (config.get("shield_user") or "").strip()
    if site and user:
        try:
            keyring.clear(shield_key(site, user), KEYRING_KIND)
        except Exception:
            pass
    config.set("shield_on", False)


def shield_key(site, user):
    return "shield:" + site.strip().lower().rstrip("/") + "|" + user.strip().lower()


def save_password(site, user, password):
    keyring.store(shield_key(site, user), KEYRING_KIND, password.replace(" ", ""),
                  f"DadsFam Mail: DadsFam Shield link to {site}")


def shield_settings(config):
    site = (config.get("shield_site") or "").strip()
    user = (config.get("shield_user") or "").strip()
    if not (config.get("shield_on") and site and user):
        return None
    try:
        pw = keyring.lookup(shield_key(site, user), KEYRING_KIND)
    except keyring.KeyringError:
        pw = None
    if not pw:
        return None
    return site, user, pw


def client_for(config):
    s = shield_settings(config)
    return ShieldClient(*s) if s else None


# ---------------------------------------------------------------- the checker
class SpamChecker:
    """Checks new Inbox mail in the background, one message at a time, and reports back."""

    def __init__(self, service):
        self.service = service
        self.store = service.store
        self.config = service.config
        self.own = OwnFilter(self.store)
        self._q = []
        self._cv = threading.Condition()
        self._thread = None
        self._people = None
        self._people_at = 0
        self._writers = {}             # mailbox -> who writes the sender checks there
        self.last_error = ""
        self.checked = 0

    def enabled(self):
        return bool(self.config.get("spam_check"))

    # who you know
    def friends(self):
        if self._people is None or time.time() - self._people_at > 300:
            people = set(self.store.sent_people())
            people |= self.config.my_addresses()
            people |= {x.lower() for x in self.config.get("spam_trusted") or []}
            self._people, self._people_at = people, time.time()
        return self._people

    def is_friend(self, addr):
        a = (addr or "").lower()
        if not a:
            return False
        f = self.friends()
        return a in f or ("@" + _dom(a)) in f

    def forget_people(self):
        self._people = None

    def server_writes(self, account_id, by):
        """Does this mailbox's own server normally add that check? If it never does, the line came from the sender."""
        if not by:
            return False
        at, count, n = self._writers.get(account_id, (0, {}, 0))
        if time.time() - at > 600:
            count, n = {}, 0
            for sig, head in self.store.recent_checks(account_id):
                try:
                    who = json.loads(sig or "{}").get("by")
                except (TypeError, ValueError, AttributeError):
                    who = None
                if who is None and head:          # fetched by an older version: look at the message itself
                    who = _checks(email.message_from_bytes(bytes(head)), "")[1]
                if who is not None:
                    n += 1
                    count[who] = count.get(who, 0) + 1
            self._writers[account_id] = (time.time(), count, n)
        return count.get(by, 0) >= max(2, n * 0.25)

    # queue
    SHIELD_PER_BATCH = 40

    def submit(self, account_id, path, rows, notify=None, initial=False):
        """Check a batch of new rows. notify(rows_that_are_not_spam) is called when done."""
        if not rows:
            return
        if not self.enabled():
            if notify:
                self.service.dispatch(notify, rows)
            return
        with self._cv:
            self._q.append((account_id, path, [dict(r) for r in rows], notify, initial))
            if not self._thread or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, daemon=True, name="spam-checker")
                self._thread.start()
            self._cv.notify()

    def _run(self):
        idle = 0
        while True:
            with self._cv:
                if not self._q:
                    self._cv.wait(30)
                    if not self._q:
                        idle += 1
                        if idle > 2:
                            return
                        continue
                idle = 0
                account_id, path, rows, notify, initial = self._q.pop(0)
            keep = []
            for i, row in enumerate(rows):
                try:
                    verdict = self.check(row, use_shield=i < self.SHIELD_PER_BATCH)
                except Exception as e:  # never let one message stop the checker
                    verdict = None
                    self.last_error = str(e)
                if verdict:
                    if initial:
                        verdict["initial"] = True   # mail that was already there: mark it, don't move it
                    self.service.dispatch(self.service.spam_result, account_id, path, row["uid"], verdict)
                if not verdict or verdict["label"] != "spam":
                    keep.append(row)
            if notify:
                self.service.dispatch(notify, keep)

    def check(self, row, use_shield=True):
        """Decide about one row (needs sig, subject, snippet, and optionally _text/_links)."""
        sig = row.get("sig")
        if isinstance(sig, str):
            try:
                sig = json.loads(sig)
            except ValueError:
                sig = {}
        sig = dict(sig or {})
        if sig.get("auth") == "pass" and not self.server_writes(row.get("account"), sig.get("by")):
            sig["auth"] = "weak"
        text = row.get("_text") or row.get("snippet") or ""
        links = row.get("_links") or _URL.findall(text)
        friend = self.is_friend(row.get("from_addr"))
        own = self.own.probability(tokens(row.get("subject"), text, row.get("from_addr"), links))
        brain = net = bad = None
        brain_why = ""
        shield_used = False
        client = client_for(self.config) if (use_shield and not friend) else None
        if client:
            try:
                res = client.analyze(text + ("\n" + "\n".join(links[:15]) if links else ""),
                                     row.get("subject") or "", row.get("from_addr") or "",
                                     row.get("from_name") or "")
                brain, net, bad, verdict_text, _ = read_shield(res)
                brain_why = verdict_text if len(verdict_text.split()) > 3 else ""
                shield_used = True
                self.last_error = ""
            except ShieldError as e:
                self.last_error = str(e)
            time.sleep(0.4)          # be gentle with the website
        v = judge(brain=brain, own=own, sig=sig, net=bool(net), bad_url=bool(bad), friend=friend,
                  brain_why=brain_why)
        v["shield"] = shield_used
        v["at"] = int(time.time())
        self.checked += 1
        return v

    # learning
    def unlearn(self, row, text):
        """Undo: forget what this message taught."""
        try:
            old = json.loads(row.get("spam") or "{}")
        except (TypeError, ValueError):
            old = {}
        if old.get("taught") in ("spam", "ham"):
            toks = tokens(row.get("subject"), text, row.get("from_addr"), _URL.findall(text or ""))
            self.own.learn(toks, old["taught"], -1)
            return True
        return False

    def learn(self, row, text, kind, teach_site=True):
        """Junk / Report scam (kind=spam) or Not junk (kind=ham)."""
        links = _URL.findall(text or "")
        toks = tokens(row.get("subject"), text, row.get("from_addr"), links)
        old = row.get("spam")
        try:
            old = json.loads(old) if isinstance(old, str) else (old or {})
        except ValueError:
            old = {}
        # undo an earlier opposite lesson for this message
        if old.get("taught") and old["taught"] != kind:
            self.own.learn(toks, old["taught"], -1)
        if old.get("taught") != kind:
            self.own.learn(toks, kind, 1)
        if kind == "ham" and row.get("from_addr"):
            lst = list(self.config.get("spam_trusted") or [])
            a = row["from_addr"].lower()
            if a not in lst:
                lst.append(a)
                self.config.set("spam_trusted", lst)
            self.forget_people()
        result = {"site": None}
        if teach_site and self.config.get("shield_teach"):
            client = client_for(self.config)
            if client:
                def go():
                    try:
                        client.teach(f"{row.get('subject') or ''}\n{text or ''}", kind, row.get("from_addr") or "")
                        result["site"] = True
                    except ShieldError as e:
                        self.last_error = str(e)
                        result["site"] = False
                threading.Thread(target=go, daemon=True).start()
        return result
