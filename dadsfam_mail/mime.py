"""Turning raw mail into what the app shows, and building mail to send."""
import base64
import binascii
import email
import email.policy
import functools
import html
import mimetypes
import os
import quopri
import re
import time
from email.generator import BytesGenerator
from email.header import Header
from email.message import EmailMessage
from email.utils import formatdate, getaddresses, make_msgid, parsedate_to_datetime
from io import BytesIO
from urllib.parse import unquote, urlsplit

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^<>]+>")          # (not [^>]: a mail full of "<" without ">" made that take minutes)
_DROP = ("script", "style", "head", "title")
_PICTURE_TYPE = re.compile(r"image/[a-z0-9][a-z0-9.+-]{0,62}")
INLINE_ROOM = 64 << 20       # letters of pictures written into one page; a picture asked for again and again stops there


@functools.lru_cache(maxsize=8)
def _blocks(tags):
    return re.compile(r"<(%s)\b" % "|".join(tags), re.I), {t: re.compile(r"</%s\s*>" % t, re.I) for t in tags}


def cut_blocks(src, tags):
    """src without its <tag ...> ... </tag> blocks, each from its start to the first end after it (what the pattern
    <tag\\b.*?</tag\\s*> does), in one pass: a mail full of starts without ends can't make it take minutes."""
    opener, ends = _blocks(tuple(tags))
    out, at, pos, dead = [], 0, 0, set()
    while True:
        m = opener.search(src, pos)
        if not m:
            break
        tag = m.group(1).lower()
        close = None if tag in dead else ends[tag].search(src, m.end())
        if close is None:
            dead.add(tag)               # no end after this one, so none after a later one either
            pos = m.end()
            continue
        out.append(src[at:m.start()])
        out.append(" ")
        at = pos = close.end()
    out.append(src[at:])
    return "".join(out)


def data_uri(a):
    """A picture from the mail as a data: address. Its type is only used when it really is one: the sender writes it."""
    kind = (a.content_type or "").lower()
    return f"data:{kind if _PICTURE_TYPE.fullmatch(kind) else 'application/octet-stream'};base64,{base64.b64encode(a.data).decode()}"


def inline_pictures(html_src, pictures):
    """cid: pictures written into the page itself ({content id: Attachment}), up to INLINE_ROOM in all."""
    made, room = {}, [INLINE_ROOM]

    def swap(m):
        key = unquote(m.group(1)).strip("<>")
        a = pictures.get(key)
        if a is None:
            return m.group(0)
        uri = made.get(key) or made.setdefault(key, data_uri(a))
        if len(uri) > room[0]:
            return m.group(0)
        room[0] -= len(uri)
        return uri
    return re.sub(r"cid:([^\"'\s)>]+)", swap, html_src, flags=re.I)


# ---------------------------------------------------------------- letters and names
_CHARSETS = {"iso-8859-1": "cp1252", "latin1": "cp1252", "latin-1": "cp1252", "windows-1252": "cp1252", "gb2312": "gb18030",
             "gbk": "gb18030", "x-gbk": "gb18030", "ks_c_5601-1987": "cp949", "euc-kr": "cp949", "iso-8859-8-i": "iso-8859-8",
             "x-sjis": "cp932", "shift_jis": "cp932", "utf8": "utf-8", "cp-1252": "cp1252", "macintosh": "mac-roman"}


def decode_bytes(raw, charset=None):
    """Bytes as text, also when the sender forgot to say which letters they used (or said it wrong)."""
    cs = (charset or "").strip().strip("\"'").lower()
    cs = _CHARSETS.get(cs, cs)
    if cs not in ("", "us-ascii", "ascii", "unknown-8bit", "x-unknown", "default", "utf-8"):
        try:
            return raw.decode(cs, "replace")
        except (LookupError, ValueError):
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8" if cs == "utf-8" else "cp1252", "replace")


def _raw_header(value):
    """A header's own text on one line, also with letters in it that should have been encoded."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = decode_bytes(value)
    if isinstance(value, Header):
        value = "".join(part for part, _cs in value._chunks)
    value = re.sub(r"\r?\n(?=[ \t])", "", str(value)).replace("\r", "").replace("\n", " ")
    try:
        return decode_bytes(value.encode("ascii", "surrogateescape"))
    except UnicodeEncodeError:
        return value


_ENCODED = re.compile(r"=\?([^?]*)\?([bq])\?(.*?)\?=", re.I | re.S)


def decode_str(value):
    """A header as people should see it: =?utf-8?q?Zo=C3=AB?= -> Zoë"""
    s = _raw_header(value)
    if "=?" not in s:
        return s
    out, at, run = [], 0, None          # run: [charset, bytes] of encoded pieces that belong together

    def flush():
        if run:
            out.append(decode_bytes(run[1], run[0]))
    for m in _ENCODED.finditer(s):
        gap = s[at:m.start()]
        cs, how, data = m.group(1).split("*")[0].lower(), m.group(2).lower(), m.group(3)
        try:
            if how == "q":
                got = quopri.decodestring(data.encode("utf-8", "surrogateescape"), header=True)
            else:
                data = re.sub(r"[^A-Za-z0-9+/]", "", data)
                got = base64.b64decode(data + "=" * (-len(data) % 4))
        except (ValueError, binascii.Error):
            got = None
        if got is None:
            continue
        if run and not gap.strip() and run[0] == cs:
            run[1] += got                # a letter may be cut in two between pieces
        else:
            flush()
            if gap.strip() or not run:
                out.append(gap)
            run = [cs, got]
        at = m.end()
    flush()
    out.append(s[at:])
    return "".join(out)


def addresses(value):
    """'A <a@x>, b@y' -> [(name, addr)] with decoded names."""
    raw = _raw_header(value)
    if not raw.strip():
        return []
    # take the names apart before decoding them: a decoded name can have a comma in it
    found = getaddresses([raw])
    if not any(a for _n, a in found):
        try:
            found = getaddresses([raw], strict=False)
        except TypeError:
            pass
    out = []
    for name, addr in found:
        name, addr = " ".join(decode_str(name).split()), addr.strip()
        while len(name) > 1 and name[0] == name[-1] and name[0] in "\"'":     # Outlook writes "'Thandi'"
            name = name[1:-1].strip()
        if addr or name:
            out.append((name, addr))
    return out


_SPECIAL = re.compile(r'[()<>@,;:\\".\[\]]')


def fmt_address(name, addr):
    if not name or name == addr:
        return addr
    if _SPECIAL.search(name):
        name = '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"{name} <{addr}>" if addr else name


def fmt_addresses(pairs):
    """Readable, and can be typed back in. (EmailMessage encodes it when it goes out.)"""
    return ", ".join(fmt_address(n, a) for n, a in pairs)


def names_of(pairs, most=0):
    """Thandi Mokoena, Sipho and 3 others"""
    names = [n or a for n, a in pairs if n or a]
    if most and len(names) > most + 1:
        return f"{', '.join(names[:most])} and {len(names) - most} others"
    return ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1] if names else ""


def parse_date(value, fallback=None):
    try:
        return int(parsedate_to_datetime(_raw_header(value)).timestamp())
    except Exception:
        return fallback or int(time.time())


# ---------------------------------------------------------------- plain words out of a message
def html_to_text(src):
    src = cut_blocks(src, _DROP)
    src = re.sub(r"<!--.*?(-->|$)", " ", src, flags=re.S)
    src = re.sub(r"<(script|style|head|title)\b[^<]*$", " ", src, flags=re.S | re.I)
    src = re.sub(r"<(br|/p|/div|/tr|/li|/h\d)\b[^<>]*>", "\n", src, flags=re.I)
    src = _TAG.sub("", src)
    # A preview only has the first part of a message, so a tag can be cut off half-way.
    src = re.sub(r"<[a-zA-Z/!][^<>]*$", "", src)
    return html.unescape(src).replace("‌", "").replace(" ", " ").replace("͏", "")


_URL_ONLY = re.compile(r"^[\s<(\[]*(https?://|www\.|mailto:)\S*[\s>)\]]*$", re.I)
_URL_IN = re.compile(r"<?(https?://|mailto:)[^\s>]+>?", re.I)


def preview_clean(body):
    """Make preview text readable: no quoted lines, no bare links, no leftover markup."""
    out = []
    for line in body.splitlines():
        s = line.strip()
        if not s or s.startswith(">") or _URL_ONLY.match(s):
            continue
        s = _URL_IN.sub("", s)
        s = re.sub(r"\[(image|cid):[^\]]*\]", "", s, flags=re.I)
        s = re.sub(r"<[a-zA-Z/!][^>]*>?", "", s)
        if s.strip(" -_=*|.:"):
            out.append(s)
    return _WS.sub(" ", " ".join(out)).strip()


def _payload_text(part):
    try:
        raw = part.get_payload(decode=True) or b""
    except Exception:
        raw = part.get_payload() or ""
        if isinstance(raw, list):
            return ""
        raw = raw.encode("utf-8", "replace")
    try:
        charset = part.get_content_charset()
    except Exception:
        charset = None
    words = decode_bytes(raw, charset).lstrip("﻿").replace("\r\n", "\n").replace("\x00", "")
    if part.get_content_type() == "text/plain" and str(part.get_param("format") or "").lower() == "flowed":
        words = _unflow(words, str(part.get_param("delsp") or "").lower() == "yes")
    return words


def _unflow(words, delsp=False):
    """Text that was cut into short lines for old screens, back into whole paragraphs (RFC 3676)."""
    out, joined = [], False
    last = None
    for line in words.split("\n"):
        bare = line.lstrip(">")
        depth = len(line) - len(bare)
        if bare.startswith(" "):
            bare = bare[1:]
        if joined and depth == last and bare != "-- ":
            out[-1] += bare
        else:
            out.append((">" * depth + " " if depth else "") + bare)
        joined = bare.endswith(" ") and bare != "-- "
        if joined and delsp:
            out[-1] = out[-1][:-1]
        last = depth
    return "\n".join(out)


_HREF = re.compile(r"""href\s*=\s*["']?(https?://[^"'\s>]+)""", re.I)
_URLX = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def preview_parts(header_bytes, partial_text):
    """Preview text, attachment guess, a longer clean text and the links, from headers +
    the first bytes of the body."""
    ctype_lines = []
    for line in header_bytes.split(b"\r\n" if b"\r\n" in header_bytes else b"\n"):
        if ctype_lines and line[:1] in (b" ", b"\t"):
            ctype_lines.append(line)
        elif line.lower().startswith((b"content-type:", b"content-transfer-encoding:")):
            ctype_lines.append(line)
    blob = b"\r\n".join(ctype_lines) + b"\r\n\r\n" + (partial_text or b"")
    try:
        msg = email.message_from_bytes(blob)
    except Exception:
        return "", False, "", []
    attach = msg.get_content_type() in ("multipart/mixed", "multipart/report")
    words = ""
    html_raw = ""
    for part in msg.walk():
        if part.is_multipart():
            continue
        # a header with raw non-English letters comes back as a Header object, not text
        disp = str(part.get("Content-Disposition") or "").lower()
        if disp.startswith("attachment"):
            attach = True
            continue
        ct = part.get_content_type()
        if ct == "text/plain" and not words:
            words = _payload_text(part)
        elif ct == "text/html" and not html_raw:
            html_raw = _payload_text(part)
    links = list(dict.fromkeys(_HREF.findall(html_raw) + _URLX.findall(words)))[:30]
    body = preview_clean(words) if words else ""
    if not body and html_raw:
        body = preview_clean(html_to_text(html_raw))
    return body[:220], attach, body[:3000], links


def snippet_and_attach(header_bytes, partial_text):
    """Preview text and an attachment guess from headers + first bytes of body."""
    snip, attach, _, _ = preview_parts(header_bytes, partial_text)
    return snip, attach


def human_size(n):
    n = float(n or 0)
    if n < 1024:
        return f"{int(n)} bytes"
    if n < 1024 * 1024:
        return f"{max(1, round(n / 1024))} KB"
    n /= 1024 * 1024
    return f"{n:.1f} MB" if n < 1024 else f"{n / 1024:.1f} GB"


# ---------------------------------------------------------------- one message
class Attachment:
    """A file that came with a message. It's only unpacked when somebody wants it."""

    def __init__(self, filename, content_type, data=None, content_id=None, inline=False, part=None, technical=False):
        self.filename = filename
        self.content_type = content_type
        self.content_id = content_id
        self.inline = inline            # a picture meant to show inside the text
        self.technical = technical      # signatures and delivery codes: nothing for people
        self._data, self._part = data, part

    @property
    def data(self):
        if self._data is None:
            try:
                self._data = self._part.get_payload(decode=True) or b""
            except Exception:
                self._data = b""
        return self._data

    @property
    def size(self):
        if self._data is None and str(self._part.get("Content-Transfer-Encoding") or "").strip().lower() == "base64":
            packed = self._part.get_payload()
            if isinstance(packed, str):
                return max(0, (len(packed) - packed.count("\n") - packed.count("\r")) * 3 // 4
                           - packed.rstrip()[-2:].count("="))
        return len(self.data)


_TECHNICAL = {"application/pgp-signature", "application/pkcs7-signature", "application/x-pkcs7-signature",
              "message/delivery-status", "message/disposition-notification", "text/rfc822-headers",
              "application/pgp-encrypted"}


class ParsedMessage:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.msg = m = email.message_from_bytes(raw)
        self.subject = " ".join(decode_str(m.get("Subject")).split()) or "(no subject)"
        self.from_ = addresses(m.get("From"))
        self.to = addresses(m.get("To"))
        self.cc = addresses(m.get("Cc"))
        self.bcc = addresses(m.get("Bcc"))
        self.reply_to = addresses(m.get("Reply-To"))
        self.date = parse_date(m.get("Date"))
        self.message_id = _raw_header(m.get("Message-ID")).strip()
        self.in_reply_to = _raw_header(m.get("In-Reply-To")).strip()
        self.references = _raw_header(m.get("References")).strip()
        self.calendar = ""              # an invitation, as it came
        self.sealed = False             # encrypted, so it can't be shown
        self.attachments: list[Attachment] = []
        self.text, self.html = self._read(m)
        if self.sealed and not self.text.strip() and not self.html.strip():
            self.text = ("This message is encrypted: locked with a key that only certain mail programs can use. "
                         "DadsFam Mail can't open it. Ask the sender to send it without encryption.")

    def _read(self, part, depth=0):
        """(plain text, HTML) of this part with everything in it. Files go into self.attachments."""
        ct = part.get_content_type()
        if ct.startswith("multipart/") and part.is_multipart() and depth < 40:
            if ct == "multipart/encrypted":
                self.sealed = True
            got = [self._read(p, depth + 1) for p in part.get_payload()]
            got = [(t, h) for t, h in got if t.strip() or h.strip()]
            if not got:
                return "", ""
            if ct == "multipart/alternative":            # the same message twice; the last HTML one is the richest
                return (next((t for t, _h in got if t.strip()), ""), next((h for _t, h in reversed(got) if h.strip()), ""))
            words = "\n\n".join((t if t.strip() else html_to_text(h)).strip("\n") for t, h in got)
            if len(got) == 1:
                return got[0]
            if not any(h.strip() for _t, h in got):
                return words, ""
            return words, "\n".join(h if h.strip() else f"<div style='white-space:pre-wrap'>{linkify(t)}</div>" for t, h in got)
        disp = str(part.get("Content-Disposition") or "").split(";")[0].strip().lower()
        try:
            name = shown_name(decode_str(part.get_filename() or ""))
        except Exception:
            name = ""
        if disp != "attachment" and not name and ct in ("text/plain", "text/html"):
            words = _payload_text(part)
            return (words, "") if ct == "text/plain" else ("", words)
        if ct == "text/calendar":
            if not self.calendar:
                self.calendar = _payload_text(part)
            if not name and disp != "attachment":
                return "", ""
        if ct in ("application/pkcs7-mime", "application/x-pkcs7-mime") and \
                str(part.get_param("smime-type") or "").lower() != "signed-data":
            self.sealed = True
        cid = _raw_header(part.get("Content-ID")).strip().strip("<>") or None
        if ct.startswith("message/") and part.is_multipart():
            inner = part.get_payload()[0]
            try:
                f = BytesIO()
                BytesGenerator(f, mangle_from_=False).flatten(inner)
                data = f.getvalue()
            except Exception:
                data = b""
            if not name:
                about = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", decode_str(inner.get("Subject")))
                name = (" ".join(about.split())[:80].strip(" .") or "Attached message") + ".eml"
            self.attachments.append(Attachment(name, ct, data, technical=ct in _TECHNICAL))
            return "", ""
        if not name:
            ext = {"image/jpeg": ".jpg", "text/plain": ".txt", "text/html": ".html"}.get(ct) or \
                mimetypes.guess_extension(ct) or ".bin"
            name = ("Picture" if ct.startswith("image/") else "File") + ext
        self.attachments.append(Attachment(name, ct, None, cid, bool(cid) and disp != "attachment" and ct.startswith("image/"),
                                           part, ct in _TECHNICAL))
        return "", ""

    def header(self, name):
        return decode_str(self.msg.get(name)).strip()

    def pictures(self):
        """{content id: Attachment} for the pictures the text asks for."""
        used = {unquote(c).strip("<>") for c in re.findall(r"cid:([^\"'\s)>]+)", self.html, re.I)}
        return {a.content_id: a for a in self.attachments
                if a.content_id in used and a.content_type.startswith("image/")}

    @property
    def visible_attachments(self):
        if not hasattr(self, "_files"):
            inside = self.pictures() if self.html else {}
            self._files = [a for a in self.attachments if not a.technical and a.content_id not in inside]
        return self._files

    @property
    def from_name(self):
        if not self.from_:
            return "Unknown sender"
        n, a = self.from_[0]
        return n or a

    @property
    def from_addr(self):
        return self.from_[0][1] if self.from_ else ""

    def plain_text(self):
        # Some senders put an empty text part next to the real HTML one.
        if self.text and self.text.strip():
            return self.text
        return html_to_text(self.html or "")

    def unsubscribe(self):
        """How to stop this newsletter: ("click", https address), ("mail", address, subject, text),
        ("web", address) or None."""
        raw = _raw_header(self.msg.get("List-Unsubscribe"))
        mail = web = None
        for uri in re.findall(r"<([^<>]+)>", raw) or raw.split(","):
            uri = "".join(uri.split())
            low = uri.lower()
            if low.startswith("mailto:") and not mail:
                from .ui_util import mailto_parts
                to, f = mailto_parts(uri)
                if to:
                    mail = ("mail", to, f.get("subject") or "unsubscribe", f.get("body") or "Please take me off this list.")
            elif low.startswith("https://") and not web and _public_host(uri):
                once = "one-click" in _raw_header(self.msg.get("List-Unsubscribe-Post")).lower()
                web = ("click" if once else "web", uri)
            elif low.startswith("http://") and not web and _public_host(uri):
                web = ("web", uri)
        if web and web[0] == "click":
            return web
        return mail or web


def _public_host(uri):
    """Is this a normal website name? (Not a number, and not something inside the home or office.)"""
    try:
        host = (urlsplit(uri).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return "." in host and not re.fullmatch(r"[0-9.]+", host) and ":" not in host and \
        not host.endswith((".local", ".localhost", ".internal", ".lan", ".home", ".home.arpa", ".test", ".onion"))


# ---------------------------------------------------------------- showing it
_REMOTE = re.compile(r"""(?i)\b(src|srcset|background|poster)\s*=\s*(["']?)\s*(https?:)?//""")


def has_remote_content(html_src):
    return bool(_REMOTE.search(html_src)) or bool(re.search(r"url\(\s*[\"']?\s*(https?:)?//", html_src, re.I))


_LINK = re.compile(r"""(?P<web>\bhttps?://[^\s<>"“”]+|\bwww\.[a-z0-9-]+\.[^\s<>"“”]+)"""
                   r"""|(?P<mail>\b[\w.+-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+)""", re.I)


def linkify(words):
    """Plain text as HTML, with its web and mail addresses clickable."""
    out, at = [], 0
    for m in _LINK.finditer(words):
        shown = m.group(0)
        while shown and (shown[-1] in ".,;:!?'*_" or (shown[-1] == ")" and shown.count("(") < shown.count(")"))
                         or (shown[-1] == "]" and shown.count("[") < shown.count("]"))):
            shown = shown[:-1]
        if not shown:
            continue
        uri = "mailto:" + shown if m.group("mail") else (shown if "://" in shown else "http://" + shown)
        out.append(html.escape(words[at:m.start()], quote=False))
        out.append(f'<a href="{html.escape(uri)}">{html.escape(shown, quote=False)}</a>')
        at = m.start() + len(shown)
    out.append(html.escape(words[at:], quote=False))
    return "".join(out)


def safe_html(src):
    """A mail's HTML without anything that does something by itself. Scripts are also off in the viewer, and the
    page's own rules stop the rest; but a page that sends you elsewhere after a moment needs no script at all."""
    src = cut_blocks(src, ("script",))
    # an unfinished tag at the very end would swallow what comes after it
    bad = re.compile(r"<(meta|base|link|script|object|embed|iframe|frame|frameset|portal|applet)\b[^>]*(>|$)", re.I)
    for _ in range(5):
        src, n = bad.subn(" ", src)       # a space, so what's left on both sides can't join up into a new one
        if not n:
            break
    return src


FONTS = "'Adwaita Sans','Inter','Cantarell','Segoe UI','Noto Sans',system-ui,sans-serif"
_PAPER = {"text": "#1b1b24", "muted": "#5d6070", "card": "#ffffff", "accent_text": "#1a5fd0", "line": "rgba(40,40,70,0.16)",
          "soft": "rgba(26,95,208,0.10)"}
_DARK = {"text": "#f1f1f6", "muted": "#b3b5c4", "card": "#1b1b24", "accent_text": "#9db8ff", "line": "rgba(214,212,255,0.16)",
         "soft": "rgba(157,184,255,0.16)"}
_BLACK = re.compile(r"(?<![-\w])color\s*:\s*(black|windowtext|#000(000)?|#222(222)?|rgba?\(\s*0\s*,\s*0\s*,\s*0\s*(,\s*1\s*)?\)|"
                    r"rgb\(\s*34\s*,\s*34\s*,\s*34\s*\))\s*(!important)?\s*(?=[;\"'}])", re.I)
_WHITE = re.compile(r"background(-color)?\s*:\s*(white|#fff(fff)?|transparent|rgb\(\s*255\s*,\s*255\s*,\s*255\s*\))\s*"
                    r"(!important)?\s*(?=[;\"'}])", re.I)


def plain_looking(src):
    """The HTML without its plain black-on-white colours when it has no others (a normal letter), else None.
    Such a message can follow the dark look; a designed newsletter can't."""
    if re.search(r"<(img|table|font)\b[^<>]*\b(bgcolor|background|color)\s*=|<img\b", src, re.I):
        return None
    src = _WHITE.sub("", _BLACK.sub("", src))
    return None if re.search(r"(?<![-\w])(color|background(-color|-image)?)\s*[:=]|\bbgcolor\s*=", src, re.I) else src


_QUOTE = re.compile(r"<(?:div|blockquote)\b[^<>]*(?:class\s*=\s*[\"'][^\"']*\b(?:gmail_quote|moz-cite-prefix|yahoo_quoted|protonmail_quote)\b"
                    r"|id\s*=\s*[\"'](?:appendonsend|divRplyFwdMsg|mail-editor-reference-message-container)[\"']"
                    r"|type\s*=\s*[\"']?cite\b)[^<>]*>", re.I)
_OLDER = "Show the older messages"


def _fold_quote(body, pm):
    """Hide the copy of the older messages under a reply until somebody wants it. Only with the page's own means:
    a tick box and a style rule."""
    if not (pm.in_reply_to or pm.references):
        return body, ""
    m = _QUOTE.search(body)
    if not m or len(preview_clean(html_to_text(body[:m.start()]))) < 2 or \
            re.match(r"\s*-{3,}\s*(forwarded|original)", html_to_text(body[m.start():m.start() + 3000]), re.I):
        return body, ""
    label = f"<label for='dfm-older' class='dfm-older'>{_OLDER}</label>"
    quotes = ".gmail_quote,.yahoo_quoted,.protonmail_quote,.moz-cite-prefix,.moz-cite-prefix~*,blockquote[type=cite]," \
             "#appendonsend,#appendonsend~*,#divRplyFwdMsg,#divRplyFwdMsg~*,#mail-editor-reference-message-container"
    css = (",".join(f"#dfm-older:not(:checked)~* {q},#dfm-older:not(:checked)~{q}" for q in quotes.split(","))
           + "{display:none!important}#dfm-older{display:none}#dfm-older:checked~* .dfm-older,#dfm-older:checked~.dfm-older"
             "{display:none}")
    return (f"<input type='checkbox' id='dfm-older'><div>{body[:m.start()]}{label}{body[m.start():]}</div>", css)


_WIDTHS = re.compile(r"""<(?:table|td|th|div|center)\b[^<>]{0,600}?(?:\bwidth\s*=\s*["']?|(?<![-\w])(?:min-)?width\s*:\s*)(\d{3,4})"""
                     r"""(?:px)?(?![\d%])""", re.I)


def widest(html):
    """The widest part a message asks for, at a glance (a guess: styles elsewhere in the message can change it)."""
    return max((int(n) for n in _WIDTHS.findall(html[:400_000]) if int(n) < 2000), default=0)


def build_view_html(pm: ParsedMessage, dark: bool, allow_remote: bool, colours=None, fold=False, margin=20):
    """A full HTML page for the reader. Scripts are off in the viewer and a Content-Security-Policy stops remote
    images (trackers) unless allowed. fold: hide the copy of older messages behind a button."""
    far = "https: http:" if allow_remote else ""
    csp = (f"default-src 'none'; img-src data: cid: {far}; style-src 'unsafe-inline' {far}; font-src data: {far}; "
           "media-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'")
    c = colours or (_DARK if dark else _PAPER)
    body = css = ""
    if pm.html:
        body = safe_html(pm.html)
        plain = plain_looking(body) if dark else None
        if plain is None:
            c = _PAPER                  # designed for a white page, so it sits on paper
        else:
            body = plain
        pictures = pm.pictures()
        if pictures:
            body = inline_pictures(body, pictures)
        if fold:
            body, css = _fold_quote(body, pm)
        # big photos fit; pictures in a table keep the size they were given (a table would squeeze them flat)
        css += ("img:not(table img[width],table img[style*=width]){max-width:100%;height:auto}td,th{overflow-wrap:normal;word-break:normal}table{max-width:100%}"
                "html{overflow-x:auto}")
    else:
        css = "body{white-space:pre-wrap;overflow-wrap:anywhere}.q{color:%s}" % c["muted"]
        body = _plain_body(pm, fold)
    page = (f"html{{background:{c['card']};color:{c['text']}}}"
            f"body{{margin:{margin}px;font:15px/1.6 {FONTS};overflow-wrap:break-word}}"
            f"a{{color:{c['accent_text']}}}"
            f"blockquote{{border-left:3px solid {c['line']};margin:0 0 0 4px;padding-left:12px;color:{c['muted']}}}"
            f".dfm-older,summary{{display:inline-block;margin:10px 0;padding:5px 14px;border-radius:99px;cursor:pointer;"
            f"font:600 13px/1.5 {FONTS};background:{c['soft']};color:{c['accent_text']};list-style:none}}"
            f"summary::-webkit-details-marker{{display:none}}details[open]>summary{{display:none}}")
    return (f"<!doctype html><html><head><meta charset='utf-8'>"
            f"<meta http-equiv='Content-Security-Policy' content=\"{csp}\">"
            f"<style>{page}{css}</style></head><body>{body}</body></html>")


def _plain_body(pm, fold):
    words = (pm.text or "").replace("\r\n", "\n").strip("\n")
    lines = words.split("\n")
    # the copy of older messages at the very end: "On ... wrote:" and lines with > in front
    end = len(lines)
    while end and (not lines[end - 1].strip() or lines[end - 1].startswith(">")):
        end -= 1
    quoted = sum(1 for x in lines[end:] if x.startswith(">"))

    def show(some):
        return "\n".join(f"<span class='q'>{linkify(x)}</span>" if x.startswith(">") else linkify(x) for x in some)
    if not fold or quoted < 3 or not any(x.strip() and not x.startswith(">") for x in lines[:end]):
        return show(lines)
    start = end
    for back in (1, 2, 3):               # its introduction may take up to three lines
        if end - back >= 0 and re.match(r"\s*(On|Op|Am|Le|El|Il|Em)\b", lines[end - back]) and lines[end - 1].rstrip().endswith(":"):
            start = end - back
            break
    if not any(x.strip() for x in lines[:start]):
        return show(lines)
    return f"{show(lines[:start])}\n<details><summary>{_OLDER}</summary>{show(lines[start:])}</details>"


def text_to_html(words):
    """The HTML twin of a message that was written as plain text."""
    paras = []
    for block in re.split(r"\n{2,}", words):
        lines = block.split("\n")
        if all(x.startswith(">") for x in lines if x):
            inner = "<br>".join(linkify(x[1:].lstrip()) for x in lines)
            paras.append(f'<blockquote style="border-left:3px solid #c0bfbc;margin:0 0 0 4px;'
                         f'padding-left:12px;color:#5e5c64">{inner}</blockquote>')
        else:
            paras.append("<p style=\"margin:0 0 1em 0\">" + "<br>".join(linkify(x) for x in lines) + "</p>")
    return ('<!doctype html><html><body style="font-family:Arial,Helvetica,sans-serif;font-size:15px;'
            'line-height:1.55;color:#1e1e22">' + "".join(paras) + "</body></html>")


# ---------------------------------------------------------------- making a message
_DATA_IMG = re.compile(r'src="data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)"')
TOO_OLD = 12          # the conversation's first message and this many of the last ones go into References


def _one_line(words):
    return " ".join(str(words or "").split())


def _kind_of(name):
    ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if name.lower().endswith((".gz", ".tgz", ".bz2", ".xz", ".zst")):     # (guess_type names what's packed inside)
        ctype = "application/octet-stream"
    return ctype.split("/", 1)


def build_message(account, to, cc, bcc, subject, body_text, attachments_paths,
                  in_reply_to=None, references=None, forward_parts=None, body_html=None,
                  important=False, read_receipt=False, draft=False, calendar=None, look=("", 15)):
    """(the message, everybody who must get it). draft: also remember who was in Bcc; mail that's really sent
    never says that. look: (font, size) from clean.FONTS."""
    msg = EmailMessage()
    msg["From"] = fmt_address(_one_line(account.display_name), account.email)
    if to:
        msg["To"] = fmt_addresses(to)
    if cc:
        msg["Cc"] = fmt_addresses(cc)
    if draft and bcc:
        msg["Bcc"] = fmt_addresses(bcc)
    elif not to and not cc and not draft:
        msg["To"] = "undisclosed-recipients:;"
    msg["Subject"] = _one_line(subject)
    msg["Date"] = formatdate(localtime=True)
    domain = account.email.rsplit("@", 1)[-1] or "localhost"
    msg["Message-ID"] = make_msgid(domain=domain)
    msg["User-Agent"] = "DadsFam Mail"
    if important:
        # Outlook, Gmail and Thunderbird all understand one or the other
        msg["Importance"] = "High"
        msg["X-Priority"] = "1 (Highest)"
    if read_receipt:
        msg["Disposition-Notification-To"] = account.email
    if in_reply_to:
        before = [r for r in _ID_RE.findall(str(references or "")) if r != in_reply_to]
        if len(before) > TOO_OLD:
            before = before[:1] + before[-TOO_OLD:]
        msg["In-Reply-To"] = _one_line(in_reply_to)
        msg["References"] = " ".join(before + [_one_line(in_reply_to)])
    msg.set_content(body_text or "")
    # pictures put inside the message travel as inline parts (cid:), which every mail program shows;
    # many (Gmail included) block data: pictures
    inline = []
    if body_html is not None:
        def to_cid(m):
            try:
                data = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=True)
            except (ValueError, binascii.Error):
                return 'src=""'
            cid = make_msgid(domain=domain)[1:-1]
            inline.append((cid, m.group(1).lower(), data))
            return f'src="cid:{cid}"'
        body_html = _DATA_IMG.sub(to_cid, body_html)
        from .clean import wrap_for_mail
        msg.add_alternative(wrap_for_mail(body_html, *look), subtype="html")
    else:
        msg.add_alternative(text_to_html(body_text or ""), subtype="html")
    if calendar:
        method, ics = calendar
        msg.add_alternative(ics, subtype="calendar", params={"method": method})
    if inline:
        html_part = msg.get_body(("html",))
        for n, (cid, ctype, data) in enumerate(inline, 1):
            maintype, subtype = ctype.split("/", 1)
            ext = {"jpeg": "jpg", "svg+xml": "svg"}.get(subtype, subtype)
            html_part.add_related(data, maintype=maintype, subtype=subtype, cid=f"<{cid}>",
                                  disposition="inline", filename=f"picture-{n}.{ext}")
    for path in attachments_paths or ():
        with open(path, "rb") as f:
            data = f.read()
        name = os.path.basename(path.replace("\\", "/") if os.name == "nt" else path)
        maintype, subtype = _kind_of(name)
        if maintype == "message":
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    for att in forward_parts or ():
        maintype, _, subtype = (att.content_type or "application/octet-stream").partition("/")
        if maintype in ("message", "multipart") or not subtype:
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(att.data, maintype=maintype, subtype=subtype, filename=_one_line(att.filename))
    recipients = list(dict.fromkeys(a for _, a in to + cc + bcc if a))
    return msg, recipients


def cid_to_data(pm, html_src):
    """Turn a saved draft's inline pictures (cid:) back into data: pictures the editor can show."""
    uris = {a.content_id: a for a in pm.attachments if a.content_id and a.content_type.startswith("image/")}
    return inline_pictures(html_src or "", uris) if uris else html_src


_ID_RE = re.compile(r"<[^<>\s]+>")
_SUBJ_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|wg|sv|vs|antw|tr|rif|r)\s*(\[\d+\])?\s*:\s*)+", re.I)


def clean_subject(subject):
    return _SUBJ_PREFIX.sub("", subject or "").strip()


def thread_key(msgid, in_reply_to, references, subject):
    """Conversation key: the first message of the chain (References/In-Reply-To), else this message,
    else the cleaned subject."""
    refs = _ID_RE.findall(str(references or ""))
    if refs:
        return refs[0].lower()
    irt = _ID_RE.findall(str(in_reply_to or ""))
    if irt:
        return irt[0].lower()
    ids = _ID_RE.findall(str(msgid or ""))
    if ids:
        return ids[0].lower()
    return "subj:" + clean_subject(subject).lower()


# ---------------------------------------------------------------- attachment safety
_PROGRAMS = {"exe", "com", "scr", "pif", "bat", "cmd", "msi", "msp", "msix", "appx", "appxbundle", "cpl",
             "dll", "sys", "drv", "ocx", "hta", "js", "jse", "vbs", "vbe", "wsf", "wsh", "wsc", "ps1", "psm1",
             "psd1", "reg", "lnk", "url", "scf", "inf", "jar", "gadget", "application", "chm", "msc", "xll",
             "sh", "bash", "run", "bin", "appimage", "desktop", "command", "deb", "rpm", "apk", "py", "pyw",
             "pkg", "dmg", "elf", "csh", "ksh", "settingcontent-ms", "library-ms", "website", "iqy", "slk",
             "flatpakref", "flatpakrepo", "ms-one-stub", "vhdm", "search-ms", "appref-ms", "diagcab", "mjs", "scpt",
             # 2.1.0: more that Windows runs or installs with one click
             "rdp", "theme", "themepack", "deskthemepack", "appinstaller", "searchconnector-ms", "mst", "sct", "ws",
             "xbap", "pyz", "pyzw", "accde", "accdb", "accdr", "mdb", "mde", "ade", "adp", "mam", "maf", "mda",
             "cer", "crt", "der", "p7b", "p7c", "pfx", "p12", "sst", "stl", "ins", "isp", "mof", "msh", "msh1",
             "msh2", "mshxml", "msh1xml", "msh2xml", "ps1xml", "ps2", "ps2xml", "psc1", "psc2", "shb", "shs",
             "vb", "vxd", "wiz", "xnk", "hlp", "grp", "plg", "cnt", "crx", "nsh", "partial", "printerexport"}
_MACROS = {"docm", "dotm", "xlsm", "xltm", "xlam", "xlsb", "pptm", "potm", "ppsm", "sldm", "ppam", "one", "svg",
           # the older Office kinds can carry macros just the same
           "doc", "dot", "xls", "xlt", "xla", "ppt", "pot", "pps", "ppa"}
_PACKED = {"zip", "rar", "7z", "iso", "img", "vhd", "vhdx", "cab", "ace", "arj", "gz", "tgz", "xz", "bz2", "zst",
           "tar", "lzh", "uue", "xxe"}
_PAGES = {"htm", "html", "shtml", "xhtml", "xht", "mht", "mhtml"}
_DECOYS = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "rtf", "txt", "csv", "jpg", "jpeg",
           "png", "gif", "bmp", "heic", "mp3", "mp4", "wav", "mov", "avi", "htm", "html", "zip", "eml", "ics"}
RISK_TEXT = {
    "program": "This is a program or script. Opening it can install malware, so DadsFam Mail won't open it. "
               "Save it only if you know exactly what it is.",
    "macro": "This document can contain macros: small programs that can harm your computer.",
    "packed": "This is a packed file (like a zip). Scam mails often hide harmful programs inside these.",
    "page": "This is a web page. Scam mails use these to show a fake sign-in page that steals your password.",
    "disguised": "This file pretends to be a document or picture but is really a program: a classic scam "
                 "trick. DadsFam Mail won't open it.",
}


def attachment_risk(filename, content_type=""):
    """"" (fine), "program", "macro", "packed", "page" or "disguised" for an attachment's name."""
    name = (filename or "").strip(" .\t\r\n").lower()       # (Windows drops dots and spaces at the end: "a.exe. ." is a.exe)
    # right-to-left override and friends make "invoice[RLO]fdp.exe" look like "invoiceexe.pdf"
    if any(ch in name for ch in "‮‭‪‫⁦⁧⁨"):
        return "disguised"
    parts = name.rsplit(".", 2)
    ext = parts[-1].strip() if len(parts) > 1 else ""
    ct = (content_type or "").lower()
    if ext in _PROGRAMS or ct in ("application/x-msdownload", "application/x-msdos-program",
                                  "application/x-ms-installer", "application/x-sh", "application/hta",
                                  "application/x-executable", "application/vnd.microsoft.portable-executable"):
        # "report.pdf.exe" or "photo.jpg   .scr" is dressed up to look harmless
        if len(parts) == 3 and parts[1].strip() in _DECOYS:
            return "disguised"
        return "program"
    if ext in _MACROS:
        return "macro"
    if ext in _PACKED:
        return "packed"
    if ext in _PAGES or ct in ("text/html", "application/xhtml+xml"):
        return "page"
    return ""


def file_risk(filename, content_type=""):
    """attachment_risk() of the name the sender gave and of the name the file is saved under: the worse one."""
    risks = {attachment_risk(filename, content_type), attachment_risk(safe_name(filename), content_type)}
    return next((r for r in ("disguised", "program", "macro", "page", "packed") if r in risks), "")


def shown_name(name):
    """A file's name as the sender gave it, but without folders in front, and without the signs that make letters
    read backwards (holiday<turn>gpj.exe looks like holidayexe.jpg)."""
    name = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f\u200b\u2060\ufeff\u202a-\u202e\u2066-\u2069]+", "", name or "").split())
    if re.match(r"[A-Za-z]:[\\/]|[\\/~]|\.{1,2}[\\/]", name):
        name = re.split(r"[\\/]+", name.rstrip("\\/"))[-1]
    return re.sub(r"[\\/]+", "-", name).strip()


def safe_name(name, other="File"):
    """A file name that's fine on every computer. A long name is made shorter in the middle: its
    ending (what kind of file it is) stays, and the cut can never make a new ending such as ".exe"."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f‪-‮⁦-⁩]+', "_", name or "").strip(" .")
    if len(name) > 120:
        stem, dot, ext = name.rpartition(".")
        if dot and stem and len(ext) <= 16:
            name = stem[:119 - len(ext)].rstrip(" .") + "." + ext
        else:
            name = name[:120].replace(".", "_").rstrip(" _") or other
    if re.fullmatch(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name, re.I):
        name = "_" + name
    return name or other


def mark_from_internet(path):
    """On Windows, tag a saved attachment as coming from the internet (the "Mark of the Web"), so
    Windows SmartScreen and Office's Protected View check it before it can run anything."""
    if os.name != "nt":
        return
    try:
        with open(path + ":Zone.Identifier", "w") as f:
            f.write("[ZoneTransfer]\r\nZoneId=3\r\n")
    except OSError:
        pass


# ---------------------------------------------------------------- link safety
def plain_address(uri):
    """An address without the trimmings a browser tidies away, only to see whether two of them are the same."""
    u = re.sub(r"[\x00-\x20\x7f]+", "", unquote(uri or "")).replace("\\", "/").casefold()
    u = re.sub(r"^(https?):/*", r"\1://", u)
    return re.sub(r"^(https?://[^/?#]*)/+$", r"\1", u)


_INVISIBLE = re.compile(r"(display\s*:\s*none|visibility\s*:\s*hidden|mso-hide\s*:\s*all|max-height\s*:\s*0(px)?\s*(;|!|$)|"
                        r"(?<![-\w])font-size\s*:\s*0*\.?0*(px|pt|em|rem|%)?\s*(;|!|$)|(?<![-\w])opacity\s*:\s*0*\.?0*\s*(;|!|$))", re.I)
_VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())
_BREAKS = frozenset("br p div td th tr li table h1 h2 h3 h4 h5 h6 img hr".split())


def link_texts(html_src):
    """{address: [the words shown for it, ...]} for every link in a mail's HTML, by plain_address(). Only words that
    can be seen: "https://www.mybank.co.za<span style=display:none>.trick.example</span>" shows the bank's address."""
    from html.parser import HTMLParser
    out = {}

    class P(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.href, self.words = None, []
            self.open, self.hiding, self.count = [], 0, {}      # the elements around this point (up to 400), how many hide it

        def done(self):
            if self.href:
                words, known = " ".join("".join(self.words).split()), out.setdefault(plain_address(self.href), [])
                if words and words not in known and len(known) < 50:
                    known.append(words)
            self.href, self.words = None, []

        def handle_starttag(self, tag, attrs):
            if tag in ("a", "area"):
                self.done()
                self.href = next((v for k, v in attrs if k == "href"), "") or ""
            elif tag in _BREAKS and self.href is not None:
                self.words.append(" ")               # "shop.example<br>now" doesn't say "shop.examplenow"
            if tag in _VOID or len(self.open) >= 400:
                return
            hide = any(k == "hidden" or k == "style" and v and _INVISIBLE.search(v) for k, v in attrs)
            self.open.append((tag, hide))
            self.hiding += hide
            self.count[tag] = self.count.get(tag, 0) + 1

        def handle_data(self, data):
            if self.href is not None and not self.hiding:
                self.words.append(data)

        def handle_endtag(self, tag):
            if tag == "a":
                self.done()
            if not self.count.get(tag):
                return
            for i in range(len(self.open) - 1, -1, -1):
                if self.open[i][0] == tag:
                    for t, h in self.open[i:]:
                        self.hiding -= h
                        self.count[t] -= 1
                    del self.open[i:]
                    break
    p = P()
    try:
        p.feed(html_src or "")
        p.close()
        p.done()
    except Exception:
        pass
    return out


_SHOWN_DOMAIN = re.compile(r"(?:https?://)?(?:www\.)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?:[/:?#]|\s|$)", re.I)


def _site(domain):
    """mail.example.co.za -> example.co.za (the part somebody registered)."""
    parts = [p for p in (domain or "").lower().split(".") if p]
    if len(parts) >= 3 and len(parts[-1]) == 2 and (parts[-2] in ("co", "com", "org", "net", "gov", "ac", "edu", "web", "law",
                                                                 "nom", "school", "mil", "gob", "go", "ne", "or", "ltd", "plc")):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def link_warning(uri, shown=""):
    """A plain-words warning when a link looks like a trick, else ""."""
    try:
        parts = urlsplit(uri)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "This link's address is broken."
    if not host:
        return ""
    if re.fullmatch(r"[0-9.]+|\[?[0-9a-f:]+\]?", host):
        return f"This link goes to a bare number address ({host}) instead of a website name. Scams do this."
    if "xn--" in host or not host.isascii():
        return (f"This link's website name uses look-alike letters ({host}). It may be pretending to be "
                "a site you know.")
    if parts.username and "." in unquote(parts.username):
        return f"This link is made to look like {unquote(parts.username)}, but it really goes to {host}."
    m = _SHOWN_DOMAIN.search((shown or "").strip())
    if m:
        said = m.group(1).lower()
        if host != said and _site(host) != _site(said):
            return f"This link says {said}, but it really goes to {host}."
    return ""
