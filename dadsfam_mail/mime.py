"""Turning raw mail into what the app shows, and building mail to send."""
import base64
import binascii
import email
import email.policy
import html
import mimetypes
import os
import re
import time
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import getaddresses, parsedate_to_datetime, formataddr, make_msgid, formatdate

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")
_DROP = re.compile(r"<(script|style|head|title)\b.*?</\1\s*>", re.S | re.I)


def decode_str(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return str(value)


def addresses(value):
    """'A <a@x>, b@y' -> [(name, addr)] with decoded names."""
    if not value:
        return []
    out = []
    for name, addr in getaddresses([decode_str(value)]):
        if addr or name:
            out.append((name.strip().strip('"'), addr.strip()))
    return out


def fmt_addresses(pairs):
    return ", ".join(formataddr((n, a)) if n else a for n, a in pairs)


def parse_date(value, fallback=None):
    try:
        return int(parsedate_to_datetime(decode_str(value)).timestamp())
    except Exception:
        return fallback or int(time.time())


def html_to_text(src):
    src = _DROP.sub(" ", src)
    src = re.sub(r"<!--.*?(-->|$)", " ", src, flags=re.S)
    src = re.sub(r"<(script|style|head|title)\b[^<]*$", " ", src, flags=re.S | re.I)
    src = re.sub(r"<(br|/p|/div|/tr|/li|/h\d)\b[^>]*>", "\n", src, flags=re.I)
    src = _TAG.sub("", src)
    # A preview only has the first part of a message, so a tag can be cut off half-way.
    src = re.sub(r"<[a-zA-Z/!][^>]*$", "", src)
    return html.unescape(src).replace("\u200c", "").replace("\u00a0", " ").replace("\u034f", "")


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
    charset = part.get_content_charset() or "utf-8"
    try:
        return raw.decode(charset, "replace")
    except LookupError:
        return raw.decode("utf-8", "replace")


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
    text = ""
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
        if ct == "text/plain" and not text:
            text = _payload_text(part)
        elif ct == "text/html" and not html_raw:
            html_raw = _payload_text(part)
    links = list(dict.fromkeys(_HREF.findall(html_raw) + _URLX.findall(text)))[:30]
    body = preview_clean(text) if text else ""
    if not body and html_raw:
        body = preview_clean(html_to_text(html_raw))
    return body[:220], attach, body[:3000], links


def snippet_and_attach(header_bytes, partial_text):
    """Preview text and an attachment guess from headers + first bytes of body."""
    snip, attach, _, _ = preview_parts(header_bytes, partial_text)
    return snip, attach


def human_size(n):
    n = float(n or 0)
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{int(n)} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024


class Attachment:
    def __init__(self, filename, content_type, data, content_id=None, inline=False):
        self.filename = filename
        self.content_type = content_type
        self.data = data
        self.content_id = content_id
        self.inline = inline

    @property
    def size(self):
        return len(self.data)


class ParsedMessage:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.msg = email.message_from_bytes(raw, policy=email.policy.default)
        m = self.msg
        self.subject = decode_str(m.get("Subject", "")) or "(no subject)"
        self.from_ = addresses(m.get("From"))
        self.to = addresses(m.get("To"))
        self.cc = addresses(m.get("Cc"))
        self.reply_to = addresses(m.get("Reply-To"))
        self.date = parse_date(m.get("Date"))
        self.message_id = str(m.get("Message-ID") or "").strip()
        self.references = str(m.get("References") or "").strip()
        self.text = ""
        self.html = ""
        self.attachments: list[Attachment] = []
        self._walk()

    def _walk(self):
        for part in self.msg.walk():
            if part.is_multipart():
                continue
            ct = part.get_content_type()
            disp = part.get_content_disposition()
            filename = part.get_filename()
            if filename:
                filename = decode_str(filename)
            cid = str(part.get("Content-ID") or "").strip().strip("<>") or None
            is_body = disp != "attachment" and not filename and ct in ("text/plain", "text/html")
            if is_body:
                body = _payload_text(part)
                if ct == "text/plain" and not self.text:
                    self.text = body
                elif ct == "text/html" and not self.html:
                    self.html = body
                continue
            try:
                data = part.get_payload(decode=True) or b""
            except Exception:
                data = b""
            if ct == "message/rfc822" and not data:
                inner = part.get_payload()
                if isinstance(inner, list) and inner:
                    data = inner[0].as_bytes()
                filename = filename or "attached-message.eml"
            if not filename:
                ext = mimetypes.guess_extension(ct) or ".bin"
                filename = f"attachment{ext}"
            inline = bool(cid) and disp != "attachment" and ct.startswith("image/")
            self.attachments.append(Attachment(filename, ct, data, cid, inline))

    @property
    def visible_attachments(self):
        if not self.html:
            return self.attachments
        return [a for a in self.attachments if not (a.inline and a.content_id and
                ("cid:" + a.content_id) in self.html)]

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


_REMOTE = re.compile(r"""(?i)\b(src|background)\s*=\s*(["']?)(https?:)?//""")


def has_remote_content(html_src):
    return bool(_REMOTE.search(html_src)) or "url(http" in html_src.lower()


def build_view_html(pm: ParsedMessage, dark: bool, allow_remote: bool):
    """A full HTML page for the reader. Scripts are off in the viewer and a
    Content-Security-Policy stops remote images (trackers) unless allowed."""
    img_src = "data: cid: https: http:" if allow_remote else "data: cid:"
    csp = (f"default-src 'none'; img-src {img_src}; style-src 'unsafe-inline' "
           f"{'https: http:' if allow_remote else ''}; font-src data: "
           f"{'https: http:' if allow_remote else ''}; media-src 'none'; frame-src 'none'")
    if pm.html:
        body = pm.html
        for a in pm.attachments:
            if a.content_id and a.content_type.startswith("image/"):
                uri = f"data:{a.content_type};base64,{base64.b64encode(a.data).decode()}"
                body = body.replace(f"cid:{a.content_id}", uri)
        body = re.sub(r"<script\b.*?</script\s*>", "", body, flags=re.S | re.I)
        # HTML mail is designed for a white page, so it always sits on paper.
        return (f"<!doctype html><html><head><meta charset='utf-8'>"
                f"<meta http-equiv='Content-Security-Policy' content=\"{csp}\">"
                "<base target='_blank'>"
                "<style>html{background:#ffffff;}body{margin:18px;font-family:'Cantarell','Inter',sans-serif;"
                "color:#1e1e22;overflow-wrap:break-word}img{max-width:100%;height:auto}"
                "td,th{overflow-wrap:normal;word-break:normal}table{max-width:100%}html{overflow-x:auto}"
                "blockquote{border-left:3px solid #c0bfbc;margin-left:4px;padding-left:12px;color:#5e5c64}"
                "</style></head><body>" + body + "</body></html>")
    text = html.escape(pm.text or "")
    text = re.sub(r"(https?://[^\s<>&\"]+)", r"<a href='\1'>\1</a>", text)
    lines = []
    for line in text.split("\n"):
        if line.startswith("&gt;"):
            lines.append(f"<span class='q'>{line}</span>")
        else:
            lines.append(line)
    fg, bg, link, q = ("#f6f5f4", "#242428", "#78aeed", "#9a9996") if dark else \
                      ("#1e1e22", "#ffffff", "#1c71d8", "#77767b")
    return (f"<!doctype html><html><head><meta charset='utf-8'>"
            f"<meta http-equiv='Content-Security-Policy' content=\"{csp}\">"
            f"<style>html,body{{background:{bg};color:{fg};}}"
            f"body{{margin:20px;font:15px/1.6 'Cantarell','Inter',sans-serif;white-space:pre-wrap;"
            f"word-wrap:break-word;overflow-wrap:anywhere}}a{{color:{link}}}.q{{color:{q}}}</style>"
            f"</head><body>" + "\n".join(lines) + "</body></html>")


def text_to_html(text):
    esc = html.escape(text)
    esc = re.sub(r"(https?://[^\s<>&\"]+)", r'<a href="\1">\1</a>', esc)
    paras = []
    for block in re.split(r"\n{2,}", esc):
        lines = block.split("\n")
        if all(l.startswith("&gt;") for l in lines if l):
            inner = "<br>".join(l[4:].lstrip() for l in lines)
            paras.append(f'<blockquote style="border-left:3px solid #c0bfbc;margin:0 0 0 4px;'
                         f'padding-left:12px;color:#5e5c64">{inner}</blockquote>')
        else:
            paras.append("<p style=\"margin:0 0 1em 0\">" + "<br>".join(lines) + "</p>")
    return ('<!doctype html><html><body style="font-family:Arial,Helvetica,sans-serif;font-size:15px;'
            'line-height:1.55;color:#1e1e22">' + "".join(paras) + "</body></html>")


_DATA_IMG = re.compile(r'src="data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)"')


def build_message(account, to, cc, bcc, subject, body_text, attachments_paths,
                  in_reply_to=None, references=None, forward_parts=None, body_html=None,
                  important=False, read_receipt=False):
    msg = EmailMessage()
    msg["From"] = formataddr((account.display_name, account.email)) if account.display_name else account.email
    msg["To"] = fmt_addresses(to)
    if cc:
        msg["Cc"] = fmt_addresses(cc)
    msg["Subject"] = subject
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
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = ((references + " ") if references else "") + in_reply_to
    msg.set_content(body_text)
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
        from .editor import wrap_for_mail
        msg.add_alternative(wrap_for_mail(body_html), subtype="html")
    else:
        msg.add_alternative(text_to_html(body_text), subtype="html")
    if inline:
        html_part = msg.get_body(("html",))
        for n, (cid, ctype, data) in enumerate(inline, 1):
            maintype, subtype = ctype.split("/", 1)
            ext = {"jpeg": "jpg", "svg+xml": "svg"}.get(subtype, subtype)
            html_part.add_related(data, maintype=maintype, subtype=subtype, cid=f"<{cid}>",
                                  disposition="inline", filename=f"picture-{n}.{ext}")
    for path in attachments_paths:
        with open(path, "rb") as f:
            data = f.read()
        ctype, _ = mimetypes.guess_type(path)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype,
                           filename=path.rsplit("/", 1)[-1])
    for att in forward_parts or []:
        maintype, subtype = (att.content_type or "application/octet-stream").split("/", 1)
        if maintype == "message":
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(att.data, maintype=maintype, subtype=subtype, filename=att.filename)
    # Bcc goes in the SMTP envelope only, never in the headers people see.
    recipients = [a for _, a in to + cc + bcc if a]
    return msg, recipients


def cid_to_data(pm, html_src):
    """Turn a saved draft's inline pictures (cid:) back into data: pictures the editor can show."""
    for a in pm.attachments:
        if a.content_id and a.content_type.startswith("image/"):
            uri = f"data:{a.content_type};base64,{base64.b64encode(a.data).decode()}"
            html_src = html_src.replace(f"cid:{a.content_id}", uri)
    return html_src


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
             "pkg", "dmg", "elf", "csh", "ksh", "settingcontent-ms", "library-ms", "website", "iqy", "slk"}
_MACROS = {"docm", "dotm", "xlsm", "xltm", "xlam", "xlsb", "pptm", "potm", "ppsm", "sldm", "ppam", "one", "svg"}
_PACKED = {"zip", "rar", "7z", "iso", "img", "vhd", "vhdx", "cab", "ace", "arj", "gz", "tgz", "xz", "bz2", "zst",
           "tar", "lzh", "uue", "xxe"}
_DECOYS = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "rtf", "txt", "csv", "jpg", "jpeg",
           "png", "gif", "bmp", "heic", "mp3", "mp4", "wav", "mov", "avi", "htm", "html", "zip", "eml", "ics"}
RISK_TEXT = {
    "program": "This is a program or script. Opening it can install malware, so DadsFam Mail won't open it. "
               "Save it only if you know exactly what it is.",
    "macro": "This document can contain macros: small programs that can harm your computer.",
    "packed": "This is a packed file (like a zip). Scam mails often hide harmful programs inside these.",
    "disguised": "This file pretends to be a document or picture but is really a program: a classic scam "
                 "trick. DadsFam Mail won't open it.",
}


def attachment_risk(filename, content_type=""):
    """"" (fine), "program", "macro", "packed" or "disguised" for an attachment's name."""
    name = (filename or "").strip().strip(".").lower()
    # right-to-left override and friends make "invoice[RLO]fdp.exe" look like "invoiceexe.pdf"
    if any(ch in name for ch in "\u202e\u202d\u202a\u202b\u2066\u2067\u2068"):
        return "disguised"
    parts = name.rsplit(".", 2)
    ext = parts[-1] if len(parts) > 1 else ""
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
    return ""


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
def link_texts(html_src):
    """{address: the words shown for it} for every link in a mail's HTML."""
    from html.parser import HTMLParser
    out = {}

    class P(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.href, self.words = None, []

        def handle_starttag(self, tag, attrs):
            if tag == "a":
                self.href = (dict(attrs).get("href") or "").strip()
                self.words = []

        def handle_data(self, data):
            if self.href is not None:
                self.words.append(data)

        def handle_endtag(self, tag):
            if tag == "a" and self.href is not None:
                out.setdefault(self.href, " ".join("".join(self.words).split()))
                self.href = None
    try:
        P().feed(html_src or "")
    except Exception:
        pass
    return out


_SHOWN_DOMAIN = re.compile(r"(?:https?://)?(?:www\.)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?:[/:?#]|\s|$)", re.I)


def _site(domain):
    """mail.example.co.za -> example (the part that names the business)."""
    parts = [p for p in (domain or "").lower().split(".") if p]
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "gov", "ac", "edu") and len(parts[-1]) == 2:
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")


def link_warning(uri, shown=""):
    """A plain-words warning when a link looks like a trick, else ""."""
    from urllib.parse import urlsplit
    try:
        host = (urlsplit(uri).hostname or "").lower()
    except ValueError:
        return "This link's address is broken."
    if not host:
        return ""
    if re.fullmatch(r"[0-9.]+|\[?[0-9a-f:]+\]?", host):
        return f"This link goes to a bare number address ({host}) instead of a website name. Scams do this."
    if "xn--" in host:
        return (f"This link's website name uses look-alike letters ({host}). It may be pretending to be "
                "a site you know.")
    m = _SHOWN_DOMAIN.search((shown or "").strip())
    if m:
        said = m.group(1).lower()
        same = host == said or host.endswith("." + said) or said.endswith("." + host)
        if not same:
            if _site(host) != _site(said):
                return f"This link says {said}, but it really goes to {host}."
    return ""
