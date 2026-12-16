"""What you type in the search box, turned into something the store and the mail server understand.

Plain words just work, and every word has to be in the message. People who like shortcuts can also type
    from:thandi   to:school   subject:invoice   has:file   is:unread   is:read   is:starred
    after:2026-11-01   before:2026-12-01   newer:7d   "exact words"
The buttons under the search box set the same things without typing.
"""
import re
import time
from datetime import datetime, timedelta

_PART = re.compile(r'(?:(from|to|subject|has|is|after|before|newer|older):)?(?:"([^"]*)"?|(\S+))', re.I)
_WORD = re.compile(r"\w+", re.U)
_SPAN = {"d": 1, "w": 7, "m": 30, "y": 365}


def _day(text):
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return int(datetime.strptime(text, fmt).timestamp())
        except ValueError:
            continue
    return None


def _ago(text):
    m = re.fullmatch(r"(\d{1,4})([dwmy])", text.lower())
    if not m:
        return None
    return int((datetime.now() - timedelta(days=int(m.group(1)) * _SPAN[m.group(2)])).timestamp())


class Query:
    def __init__(self, text=""):
        self.text = text.strip()
        self.words, self.exact = [], set()
        self.sender, self.to, self.subject = [], [], []
        self.files = self.unread = self.read = self.starred = False
        self.after = self.before = None
        for key, quoted, plain in _PART.findall(self.text):
            value = (quoted or plain).strip()
            key = key.lower()
            if not value:
                continue
            low = value.lower()
            if key in ("from", "to", "subject"):
                getattr(self, {"from": "sender"}.get(key, key)).append(low)
            elif key == "has" and low.startswith(("file", "attach")):
                self.files = True
            elif key == "is" and low == "unread":
                self.unread = True
            elif key == "is" and low == "read":
                self.read = True
            elif key == "is" and low in ("starred", "star", "flagged"):
                self.starred = True
            elif key == "after" and _day(value):
                self.after = _day(value)
            elif key == "before" and _day(value):
                self.before = _day(value)
            elif key == "newer" and _ago(value):
                self.after = _ago(value)
            elif key == "older" and _ago(value):
                self.before = _ago(value)
            else:
                word = f"{key}:{value}" if key else value
                self.words.append(word.lower())
                if quoted:
                    self.exact.add(word.lower())

    @property
    def empty(self):
        return not (self.words or self.sender or self.to or self.subject or self.files or self.unread or self.read
                    or self.starred or self.after or self.before)

    def fts(self):
        """The full-text form: every word, as the start of a word ("invo" finds invoice).
        Empty when there's nothing to look up that way, like a single % sign."""
        out = []
        for w in self.words:
            parts = _WORD.findall(w)
            if not parts:
                return ""
            if w in self.exact or len(parts) > 1:      # exact words, or something like a web address
                out.append('"' + " ".join(parts) + '"' + ("" if w in self.exact else "*"))
            else:
                out.append(f'"{parts[0]}"*')
        return " AND ".join(out)

    def imap(self):
        """Search keys for the mail server: a list of (key, text) and plain keys."""
        out = []
        for w in self.words:
            out.append(("TEXT", w))
        for key, values in (("FROM", self.sender), ("TO", self.to), ("SUBJECT", self.subject)):
            out += [(key, v) for v in values]
        if self.unread:
            out.append("UNSEEN")
        if self.read:
            out.append("SEEN")
        if self.starred:
            out.append("FLAGGED")
        for key, t in (("SINCE", self.after), ("BEFORE", self.before)):
            if t:
                d = time.localtime(t)
                month = ("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())[d.tm_mon - 1]
                out.append(f"{key} {d.tm_mday}-{month}-{d.tm_year}")
        return out
