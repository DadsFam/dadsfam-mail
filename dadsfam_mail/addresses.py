"""Addresses people type: reading them, and catching the usual slips. (No windows in here.)"""
import re

GOOD = re.compile(r"^[^@\s,;<>()\[\]\"]+@[^@\s,;<>()\[\]\"]+\.[^@\s,;<>()\[\]\".]{2,}$")


def is_good(addr):
    return bool(GOOD.match(addr or "")) and ".." not in addr and not addr.startswith(".") and ".@" not in addr and "@." not in addr


def _split(words):
    """At commas, semicolons and new lines, but not inside quotes or <>."""
    out, now, quoted, angle = [], "", False, False
    for ch in words:
        if ch == '"':
            quoted = not quoted
        elif ch == "<" and not quoted:
            angle = True
        elif ch == ">" and not quoted:
            angle = False
        if ch in ",;\n\r" and not quoted and not angle:
            out.append(now)
            now = ""
        else:
            now += ch
    out.append(now)
    return [x.strip() for x in out if x.strip()]


def parse(words):
    """([(name, address), ...], [what isn't an address, ...]). Takes whatever people paste: "Thandi <t@x.co>; b@y.co",
    Outlook's "Mokoena, Thandi <t@x.co>", one per line."""
    good, bad, waiting = [], [], []
    for part in _split(words or ""):
        m = re.match(r"^(.*?)\s*<\s*(?:mailto:)?([^<>]*)>\s*$", part, re.S)
        if m:
            name, addr = m.group(1), "".join(m.group(2).split())
            if waiting:                                         # "Mokoena, Thandi <...>": the first half of a name
                name = ", ".join(waiting + [name])
                waiting = []
            name = " ".join(name.replace('\\"', '"').strip().strip("\"'").split())
            (good.append((name if name.lower() != addr.lower() else "", addr)) if is_good(addr) else bad.append(addr or part))
            continue
        bits = part.split()
        addr = re.sub(r"^mailto:", "", part, flags=re.I).strip("\"'()[]")
        if is_good(addr):
            bad.extend(waiting)
            waiting = []
            good.append(("", addr))
        elif len(bits) > 1 and sum("@" in b for b in bits) == len(bits):      # several with only spaces between them
            for b in bits:
                (good.append(("", b)) if is_good(b) else bad.append(b))
        elif len(bits) > 1 and is_good(bits[-1].strip("()[]")) and "@" not in " ".join(bits[:-1]):     # Thandi thandi@x.co
            good.append((" ".join(bits[:-1]).strip("\"'"), bits[-1].strip("()[]")))
        elif "@" in part:
            bad.append(part)
        else:
            waiting.append(part)
    return good, bad + waiting


COMMON = ("gmail.com", "hotmail.com", "outlook.com", "yahoo.com", "icloud.com", "live.com", "webmail.co.za", "mweb.co.za", "telkomsa.net",
          "vodamail.co.za", "iafrica.com", "absamail.co.za", "lantic.net", "yahoo.co.uk", "hotmail.co.uk", "yahoo.co.za", "outlook.co.za",
          "googlemail.com", "proton.me", "protonmail.com", "btinternet.com", "axxess.co.za", "afrihost.co.za", "cybersmart.co.za")
# real ones that look like a slip of the ones above
FINE = {"ymail.com", "gmx.com", "gmx.de", "gmx.net", "mail.com", "email.com", "me.com", "mac.com", "aol.com", "msn.com", "live.co.uk",
        "live.co.za", "hotmail.fr", "hotmail.de", "hotmail.it", "hotmail.es", "outlook.fr", "outlook.de", "outlook.es", "yahoo.ca", "yahoo.fr",
        "yahoo.de", "yahoo.in", "yahoo.it", "yahoo.es", "rocketmail.com", "zoho.com", "fastmail.com", "tutanota.com", "pm.me", "inbox.com",
        "hotmail.ca", "hotmail.nl", "live.nl", "live.ca", "live.fr", "outlook.in", "outlook.pt", "webmail.com", "gmail.co.za"}


def _one_off(a, b):
    """One letter wrong, missing, extra, or two swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        return len(d) == 1 or (len(d) == 2 and d[1] == d[0] + 1 and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]])
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1:] == a for i in range(len(b)))


def slip(addr):
    """The address they probably meant (thandi@gmial.com -> thandi@gmail.com), or None."""
    who, _, domain = (addr or "").rpartition("@")
    domain = domain.lower()
    if not who or domain in COMMON or domain in FINE:
        return None
    for d in COMMON:
        if _one_off(domain, d) and domain != d:
            return f"{who}@{d}"
    base, _, end = domain.rpartition(".")
    if end in ("con", "cmo", "ocm", "comm", "vom", "xom", "coom", "cim", "clm"):
        return f"{who}@{base}.com"
    if domain.endswith((".co.zs", ".co.xa", ".co.za.", ".co.zaa", ".c.za", ".coza", ".co.sa", ".oc.za")):
        return f"{who}@{re.sub(r'[.](co[.]zs|co[.]xa|co[.]za[.]|co[.]zaa|c[.]za|coza|co[.]sa|oc[.]za)$', '.co.za', domain)}"
    return None
