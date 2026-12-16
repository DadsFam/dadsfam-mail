"""Meeting invitations: what they say, and the Yes / Maybe / No that goes back."""
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

from . import mime
from .times import DAYS

# Outlook's names for the time zones people here are likely to meet; others are worked out from the invitation itself
_ZONES = {"south africa standard time": "Africa/Johannesburg", "gmt standard time": "Europe/London",
          "greenwich standard time": "Africa/Abidjan", "w. europe standard time": "Europe/Berlin",
          "romance standard time": "Europe/Paris", "central europe standard time": "Europe/Budapest",
          "central european standard time": "Europe/Warsaw", "e. africa standard time": "Africa/Nairobi",
          "w. central africa standard time": "Africa/Lagos", "egypt standard time": "Africa/Cairo",
          "namibia standard time": "Africa/Windhoek", "eastern standard time": "America/New_York",
          "central standard time": "America/Chicago", "mountain standard time": "America/Denver",
          "pacific standard time": "America/Los_Angeles", "india standard time": "Asia/Kolkata",
          "arabian standard time": "Asia/Dubai", "china standard time": "Asia/Shanghai",
          "aus eastern standard time": "Australia/Sydney", "new zealand standard time": "Pacific/Auckland",
          "mauritius standard time": "Indian/Mauritius", "utc": "UTC"}


def _lines(ics):
    """[(name, {param: value}, value)], with the long lines put back together."""
    out = []
    for raw in re.sub(r"\r?\n[ \t]", "", ics).splitlines():
        m = re.match(r'([A-Za-z0-9-]+)((?:;[^=:;]+=(?:"[^"]*"|[^":;,]*)(?:,(?:"[^"]*"|[^":;,]*))*)*):(.*)$', raw, re.S)
        if not m:
            continue
        params = {}
        for k, v in re.findall(r';([^=:;]+)=("[^"]*"|[^;:]*)', m.group(2)):
            params[k.upper()] = v.strip('"')
        out.append((m.group(1).upper(), params, m.group(3)))
    return out


def _plain(value):
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), value).strip()


def _quoted(value):
    return re.sub(r"([\\,;])", r"\\\1", value).replace("\n", "\\n")


def _offset(words):
    m = re.match(r"([+-])(\d\d)(\d\d)", words.strip())
    if not m:
        return None
    t = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
    return timezone(-t if m.group(1) == "-" else t)


_zones_found = False


def _find_zones():
    """Windows has no list of the world's time zones that Python can read, so the app brings one along (windows/assemble.py)."""
    global _zones_found
    if _zones_found:
        return
    _zones_found = True
    if sys.platform == "win32":
        import zoneinfo
        here = os.path.join(os.path.dirname(os.environ.get("SSL_CERT_FILE") or ""), "..", "share", "zoneinfo")
        here = os.path.abspath(here)
        if os.path.isdir(here):
            zoneinfo.reset_tzpath([here])


def _when(params, value, zones):
    """(a moment in this computer's own time, is it a whole day?)"""
    value = value.strip()
    if params.get("VALUE", "").upper() == "DATE" or re.fullmatch(r"\d{8}", value):
        return datetime.strptime(value[:8], "%Y%m%d"), True
    t = datetime.strptime(value.rstrip("Zz")[:15], "%Y%m%dT%H%M%S")
    if value[-1:] in "Zz":
        return t.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None), False
    name = params.get("TZID", "")
    if not name:
        return t, False
    zone = None
    try:
        from zoneinfo import ZoneInfo
        _find_zones()
        zone = ZoneInfo(_ZONES.get(name.lower(), name.lstrip("/")))
    except Exception:                       # not a known name, or no list of zones on this computer
        zone = zones.get(name)
    if zone is None:
        return t, False
    return t.replace(tzinfo=zone).astimezone().replace(tzinfo=None), False


class Invite:
    def __init__(self):
        self.method = "REQUEST"
        self.about = self.place = self.note = self.uid = self.repeats = ""
        self.start = self.end = None
        self.all_day = self.cancelled = False
        self.host = ("", "")
        self.guests = []                    # [(name, address, answer)]
        self.seq = "0"
        self.raw = {}

    @property
    def wants_answer(self):
        return self.method == "REQUEST" and bool(self.host[1]) and bool(self.uid) and not self.cancelled

    @property
    def over(self):
        return bool(self.start) and not self.repeats and (self.end or self.start) < datetime.now()

    def when(self):
        """Tuesday 16 December, 10:00 to 11:00"""
        a, b = self.start, self.end
        if a is None:
            return ""

        def day(t):
            year = "" if t.year == date.today().year else f" {t.year}"
            return f"{DAYS[t.weekday()]} {t.day} {t.strftime('%B')}{year}"
        if self.all_day:
            last = (b - timedelta(days=1)) if b and b > a else a
            return day(a) if last.date() <= a.date() else f"{day(a)} to {day(last)}"
        if b is None or b <= a:
            return f"{day(a)}, {a:%H:%M}"
        if a.date() == b.date():
            return f"{day(a)}, {a:%H:%M} to {b:%H:%M}"
        return f"{day(a)}, {a:%H:%M} to {day(b)}, {b:%H:%M}"


def _repeat_words(rule):
    f = dict(p.split("=", 1) for p in rule.upper().split(";") if "=" in p)
    one, many = {"DAILY": ("day", "days"), "WEEKLY": ("week", "weeks"), "MONTHLY": ("month", "months"),
                 "YEARLY": ("year", "years")}.get(f.get("FREQ", ""), ("", ""))
    if not one:
        return ""
    n = f.get("INTERVAL", "1")
    return f"Every {one}" if n == "1" else f"Every {n} {many}"


def read(ics):
    """The first event in an invitation, or None."""
    rows = _lines(ics or "")
    if not any(n == "BEGIN" and v.strip().upper() == "VEVENT" for n, _p, v in rows):
        return None
    inv = Invite()
    zones, zone, where, depth, length = {}, None, "", [], None
    for name, p, v in rows:
        if name == "BEGIN":
            depth.append(v.strip().upper())
            continue
        if name == "END":
            done = depth.pop() if depth else ""
            if done == "VEVENT":
                break
            continue
        where = depth[-1] if depth else ""
        if where == "VCALENDAR" and name == "METHOD":
            inv.method = v.strip().upper()
        elif where == "VTIMEZONE" and name == "TZID":
            zone = v.strip()
        elif where == "STANDARD" and name == "TZOFFSETTO" and zone:
            zones[zone] = _offset(v) or zones.get(zone)
        elif where == "VEVENT":
            inv.raw.setdefault(name, (p, v))
            try:
                if name == "DTSTART":
                    inv.start, inv.all_day = _when(p, v, zones)
                elif name == "DTEND":
                    inv.end = _when(p, v, zones)[0]
                elif name == "DURATION":
                    length = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?)?", v.strip())
            except (ValueError, OverflowError, OSError):
                continue
            if name == "SUMMARY":
                inv.about = " ".join(_plain(v).split())
            elif name == "LOCATION":
                inv.place = " ".join(_plain(v).split())
            elif name == "DESCRIPTION":
                inv.note = _plain(v)
            elif name == "UID":
                inv.uid = v.strip()
            elif name == "SEQUENCE":
                inv.seq = v.strip() or "0"
            elif name == "STATUS":
                inv.cancelled = v.strip().upper() == "CANCELLED"
            elif name == "RRULE":
                inv.repeats = _repeat_words(v)
            elif name == "ORGANIZER":
                inv.host = (_plain(p.get("CN", "")), re.sub(r"(?i)^mailto:", "", v.strip()))
            elif name == "ATTENDEE":
                inv.guests.append((_plain(p.get("CN", "")), re.sub(r"(?i)^mailto:", "", v.strip()),
                                   p.get("PARTSTAT", "").upper()))
    if inv.method == "CANCEL":
        inv.cancelled = True
    if length and inv.start and not inv.end:
        w, d, h, m = (int(x or 0) for x in length.groups())
        inv.end = inv.start + timedelta(weeks=w, days=d, hours=h, minutes=m)
    if inv.start is None and not inv.about:
        return None
    inv.about = inv.about or "Meeting"
    return inv


def find(pm):
    """The invitation in a message, or None."""
    ics = pm.calendar
    if not ics:
        a = next((a for a in pm.attachments if a.filename.lower().endswith(".ics") or a.content_type == "text/calendar"), None)
        ics = mime.decode_bytes(a.data) if a else ""
    try:
        return read(ics)
    except Exception as e:
        print("invitation:", e)
        return None


ANSWERS = {"yes": ("ACCEPTED", "Accepted", "{who} will be there."),
           "maybe": ("TENTATIVE", "Maybe", "{who} might be there."),
           "no": ("DECLINED", "Declined", "{who} can't make it.")}


def answer(inv, account, what, invited_as=None):
    """(message, recipients) that tells the host "yes", "maybe" or "no"."""
    state, word, words = ANSWERS[what]
    me = invited_as or next((a for _n, a, _s in inv.guests if a.lower() == account.email.lower()), account.email)
    who = " ".join((account.display_name or account.email).split())
    name = who.replace('"', "'")
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    def copy(key):
        if key not in inv.raw:
            return None
        p, v = inv.raw[key]
        return key + "".join(f';{k}="{x}"' if re.search(r"[:;,]", x) else f";{k}={x}" for k, x in p.items()) + ":" + v
    lines = ["BEGIN:VCALENDAR", "PRODID:-//DadsFam//DadsFam Mail//EN", "VERSION:2.0", "METHOD:REPLY", "BEGIN:VEVENT",
             f"UID:{inv.uid}", copy("RECURRENCE-ID"), f"SEQUENCE:{inv.seq}", f"DTSTAMP:{now}", copy("DTSTART"),
             copy("DTEND"), copy("ORGANIZER"), f'ATTENDEE;PARTSTAT={state};CN="{name}":mailto:{me}',
             f"SUMMARY:{_quoted(inv.about)}", "END:VEVENT", "END:VCALENDAR", ""]
    folded = []
    for ln in (x for x in lines if x is not None):
        while len(ln.encode()) > 73:                # no line longer than 75 bytes; the rest follows after a space
            cut = 73
            while len(ln[:cut].encode()) > 73:
                cut -= 1
            folded.append(ln[:cut])
            ln = " " + ln[cut:]
        folded.append(ln)
    body = words.format(who=who) + f"\n\n{inv.about}\n{inv.when()}" + (f"\n{inv.place}" if inv.place else "") + "\n"
    return mime.build_message(account, [inv.host], [], [], f"{word}: {inv.about}", body, [],
                              calendar=("REPLY", "\r\n".join(folded)))
