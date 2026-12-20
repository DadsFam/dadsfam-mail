"""The HTML of messages you write: what may go into the editor, and what comes out of it. (No windows in here.)

Text you quote, forward or paste comes from strangers, so only simple formatting gets through: no scripts, no forms,
no frames, nothing that loads something or moves over the rest of the window."""
import html as _html
import re
from html.parser import HTMLParser

ALLOWED = {"a", "b", "strong", "i", "em", "u", "s", "strike", "del", "ins", "br", "p", "div", "span", "ul", "ol", "li", "dl", "dt",
           "dd", "blockquote", "font", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "code", "hr", "table", "caption", "colgroup", "col",
           "thead", "tbody", "tfoot", "tr", "td", "th", "img", "sub", "sup", "small", "big", "center", "mark", "cite", "q", "tt", "kbd"}
GONE = {"script", "style", "iframe", "object", "head", "title", "noscript", "template", "svg", "math", "select", "textarea",
        "button", "audio", "video", "canvas", "applet", "frameset", "datalist", "dialog"}         # with what's in them
EMPTY = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr", "frame"}
ATTRS = {"href", "src", "alt", "title", "style", "color", "size", "face", "align", "valign", "bgcolor", "colspan", "rowspan", "width",
         "height", "type", "start", "dir", "lang", "border", "cellpadding", "cellspacing", "nowrap"}
STYLES = re.compile(r"(color|background(-color)?|font(-(family|size|style|weight))?|text-(align|decoration(-line)?|indent|transform)|"
                    r"line-height|letter-spacing|(margin|padding)(-(top|right|bottom|left))?|"
                    r"border(-(top|right|bottom|left))?(-(color|style|width))?|border-(collapse|spacing|radius)|(max-|min-)?width|"
                    r"(max-)?height|vertical-align|white-space|word-break|overflow-wrap|list-style(-type)?|direction)$")
PLACES = {"display": {"inline", "block", "inline-block", "table", "table-row", "table-cell"}, "float": {"left", "right", "none"},
          "clear": {"left", "right", "both", "none"}}             # (buttons and columns; "none" for display went out before this)
_URL = re.compile(r"""url\s*\(\s*("[^"]*"|'[^']*'|[^()"']*)\s*\)""", re.I)
_PART = re.compile(r"""(?:[^;("']|\([^()]*\)|"[^"]*"|'[^']*'|[("'])+""")
KEEP_CLASS = {"dfm-sig", "dfm-head", "dfm-forward"}             # our own marks: signature, "On ... wrote:", what's passed on
_HIDDEN = re.compile(r"(display\s*:\s*none|visibility\s*:\s*hidden|mso-hide\s*:\s*all|max-height\s*:\s*0(px)?\s*(;|$))", re.I)
# stands in for a picture from the internet while you write: nothing is fetched, and the real one still goes along
STAND_IN = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 48' width='64' height='48'%3E%3Crect "
            "width='64' height='48' rx='5' fill='%23e7e8f0'/%3E%3Cpath d='M14 36l12-15 9 10 5-5 10 10z' fill='%23b3b6c8'/%3E%3Ccircle "
            "cx='43' cy='16' r='4' fill='%23b3b6c8'/%3E%3C/svg%3E")


def _style(value):
    out, value = [], value[:20_000]
    for part in _PART.findall(value) if re.search("[(\"']", value) else value.split(";"):
        k, _, v = part.partition(":")
        k, v = k.strip().lower(), " ".join(v.split())
        if k in PLACES:
            v = v.lower().replace("!important", "").strip()
            if v in PLACES[k]:
                out.append(f"{k}: {v}")
            continue
        if k == "background" and "(" in v:                          # its picture stays behind, its colour comes along
            v = " ".join(_URL.sub(" ", v).split())
        if STYLES.match(k) and v and len(v) < 200 and not re.search(r"url\s*\(|expression|javascript|@import|[<>{}\\]", v, re.I) and \
                not (k.startswith("margin") and "-" in v):          # (a minus margin can pull text over other text)
            out.append(f"{k}: {v}")
    return "; ".join(out)


class _Cleaner(HTMLParser):
    """pictures: "all" keeps the ones inside the message, "none" drops every picture, "far" also keeps the ones from
    the internet, as a stand-in (see STAND_IN). links: make typed web addresses clickable."""

    def __init__(self, pictures="all", links=False):
        super().__init__(convert_charrefs=True)
        self.pictures, self.links = pictures, links
        self.out, self.open = [], []
        self.gone, self.depth = None, 0

    def handle_starttag(self, tag, attrs):
        if tag == "body":                                     # (a <head> that was never closed ends here)
            self.gone = None
            return
        if self.gone:
            if tag == self.gone:
                self.depth += 1
            return
        a = {k.lower(): v or "" for k, v in attrs}
        if tag not in EMPTY and (tag in GONE or _HIDDEN.search(a.get("style", "")) or "hidden" in a):
            self.gone, self.depth = tag, 1
            return
        if tag not in ALLOWED:
            return
        keep = []
        for k, v in a.items():
            if k == "class":
                v = " ".join(c for c in v.split() if c in KEEP_CLASS)
            elif k == "style":
                v = _style(v)
            elif k == "href":
                v = v.strip()
                if not re.match(r"(https?:|mailto:|tel:)", v, re.I):
                    continue
            elif k == "src" or k not in ATTRS or len(v) > 4000:
                continue
            if v or k == "alt":
                keep.append(f' {k}="{_html.escape(v)}"')
        if tag == "img":
            src = self._picture(a)
            if not src:
                return
            keep.insert(0, src)
        self.out.append(f"<{tag}{''.join(keep)}>")
        if tag not in EMPTY:
            self.open.append(tag)

    def _picture(self, a):
        if self.pictures == "none":
            return ""
        src = (a.get("data-far") or a.get("src") or "").strip()
        low = src[:40].lower()
        if low.startswith(("data:image/png", "data:image/jpeg", "data:image/jpg", "data:image/gif", "data:image/webp", "data:image/bmp",
                           "cid:")):
            return f' src="{_html.escape(src)}"'
        if low.startswith(("https://", "http://")) and (a.get("data-far") or self.pictures in ("far", "back")):
            if any(re.match(r"[012](px)?$", (a.get(k) or "").strip()) for k in ("width", "height")):
                return ""                                     # too small to see: it only tells them you opened the mail
            if self.pictures == "far":
                return f' src="{STAND_IN}" data-far="{_html.escape(src)}"'
            return f' src="{_html.escape(src)}"'
        return ""

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in EMPTY:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.gone:
            if tag == self.gone:
                self.depth -= 1
                if not self.depth:
                    self.gone = None
            return
        if tag in EMPTY or tag not in self.open:              # a closing tag nobody opened would close one of ours
            return
        if tag in ("td", "th", "tr") and "table" in self.open[len(self.open) - self.open[::-1].index(tag):]:
            return                                            # not out of a table inside this cell
        while self.open:
            t = self.open.pop()
            self.out.append(f"</{t}>")
            if t == tag:
                break

    def handle_data(self, data):
        if self.gone:
            return
        if self.links and "a" not in self.open:
            from .mime import linkify
            self.out.append(linkify(data))
        else:
            self.out.append(_html.escape(data, quote=False))

    def result(self):
        self.out.extend(f"</{t}>" for t in reversed(self.open))
        self.open = []
        return "".join(self.out)


def sanitize(src, pictures="all", links=False):
    p = _Cleaner(pictures, links)
    m = re.search(r"<body\b[^<>]*>", src or "", re.I)
    p.feed((src or "")[m.end():] if m else (src or ""))
    p.close()
    return p.result()


# ---------------------------------------------------------------- as plain text
class _Plain(HTMLParser):
    BLOCK = {"div", "p", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "table", "tr", "center", "dl", "dt", "dd", "caption"}

    def __init__(self, own=False):
        super().__init__(convert_charrefs=True)
        self.lines, self.quote, self.lists, self.pre = [""], 0, [], 0
        self.href, self.words = None, ""
        self.own, self.skip, self.depth = own, None, 0
        self.cell = False

    def _blank(self, at=-1):
        return not self.lines[at].strip(" >")

    def _nl(self):
        self.lines.append("> " * self.quote if self.quote else "")

    def _soft(self):
        """A new line, unless we're on an empty one."""
        if not self._blank():
            self._nl()

    def _put(self, words):
        if not self.lines[-1] and self.quote:
            self.lines[-1] = "> " * self.quote
        self.lines[-1] += words

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.skip:
            self.depth += tag == self.skip
            return
        if self.own and ((tag == "blockquote" and (a.get("type") or "").lower() == "cite") or
                         set((a.get("class") or "").split()) & KEEP_CLASS):
            self.skip, self.depth = tag, 1
            return
        if tag == "br":
            self._nl()
        elif tag == "blockquote":
            self._soft()
            self.quote += 1
            if self._blank():
                self.lines[-1] = "> " * self.quote
        elif tag in ("ul", "ol"):
            self._soft()
            self.lists.append([tag, 0])
        elif tag == "li":
            self._soft()
            if self.lists:
                self.lists[-1][1] += 1
            mark = f"{self.lists[-1][1]}. " if self.lists and self.lists[-1][0] == "ol" else "• "
            self._put("  " * max(0, len(self.lists) - 1) + mark)
        elif tag == "a":
            self.href, self.words = a.get("href") or "", ""
        elif tag == "hr":
            self._soft()
            self._put("—" * 20)
            self._nl()
        elif tag == "img" and (a.get("alt") or "").strip():
            self._put(("" if self.lines[-1][-1:] in ("", " ") else " ") + f"[{a['alt'].strip()}]")
        elif tag in ("td", "th"):
            if self.cell:
                self._put("   ")
            self.cell = True
        elif tag in self.BLOCK:
            self._soft()
            if tag == "tr":
                self.cell = False
            self.pre += tag == "pre"

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.depth -= 1
                if not self.depth:
                    self.skip = None
            return
        if tag == "blockquote":
            self.quote = max(0, self.quote - 1)
            while len(self.lines) > 1 and self._blank() and self._blank(-2):
                self.lines.pop()
            if self._blank():
                self.lines[-1] = "> " * self.quote
            else:
                self._nl()
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._soft()
        elif tag == "a":
            if self.href and re.match(r"(https?:|mailto:|tel:)", self.href, re.I):
                def bare(x):
                    return re.sub(r"^(https?://|mailto:|tel:)", "", x.strip(), flags=re.I).rstrip("/").lower()
                if bare(self.href) != bare(self.words):
                    self._put(f" ({re.sub('^mailto:', '', self.href, flags=re.I)})" if self.words.strip() else self.href)
            self.href = None
        elif tag in self.BLOCK or tag == "li":
            self._soft()
            if tag == "pre":
                self.pre = max(0, self.pre - 1)
            if tag == "p" and self.lines and self._blank() and len(self.lines) > 1 and not self._blank(-2):
                self._nl()                                    # paragraphs have air between them

    def handle_data(self, data):
        if self.skip:
            return
        if self.pre:
            for i, part in enumerate(data.split("\n")):
                if i:
                    self._nl()
                self._put(part)
            return
        data = re.sub(r"[ \t\r\n]+", " ", data)
        if self.href is not None:
            self.words += data
        if data.strip() or not self._blank():
            if self._blank():
                data = data.lstrip(" ")
            self._put(data.replace("\xa0", " "))


def html_to_plain(body, own=False):
    """A readable plain copy: lists, quotes and links stay. own: without the signature and the copied older messages."""
    p = _Plain(own)
    p.feed(body or "")
    p.close()
    out = re.sub(r"\n{3,}", "\n\n", "\n".join("-- " if x.strip(" ") == "--" else x.rstrip() for x in p.lines))          # ("-- " is how mail programs know a signature)
    out = re.sub(r"(\n(?:> ?)+)(\1){2,}(?=\n)", r"\1\1", out)
    return out.strip("\n") + "\n"


def signature_words(html, words=""):
    """What a signature says, on one line, for a list of settings. A logo counts too."""
    if html:
        words = html_to_plain(re.sub(r"<img\b[^<>]*>", " ", html, flags=re.I))
        if not words.strip() and re.search(r"<img\b", html, re.I):
            return "A picture"
    return " ".join((words or "").split())


_OLDER = re.compile(r"(^|\n)[^\n]{0,20}\b(On|Op) [^\n]{3,200}\b(wrote|het [^\n]{1,60}geskryf):\s*(\n|$)|(^|\n)-{5,} ?Forwarded message")


def own_words(body):
    """Only what you typed yourself."""
    words = html_to_plain(body, own=True)
    m = _OLDER.search(words)
    return (words[:m.start()] if m else words).strip()


def text_to_html(words, links=False):
    """Plain text for the editor, line for line."""
    from .mime import linkify
    out = []
    for x in (words or "").replace("\r\n", "\n").split("\n"):
        x = linkify(x) if links else _html.escape(x, quote=False)
        out.append(re.sub(r"  +", lambda m: "&nbsp;" * (len(m.group()) - 1) + " ", x))
    return "<br>".join(out)


# ---------------------------------------------------------------- on its way out
FONTS = {"": ("Simple", "Arial, Helvetica, sans-serif"), "calibri": ("Calibri", "Calibri, Carlito, Candara, Arial, sans-serif"),
         "verdana": ("Verdana", "Verdana, 'DejaVu Sans', Geneva, sans-serif"),
         "georgia": ("Georgia", "Georgia, Gelasio, 'Times New Roman', serif"),
         "times": ("Times New Roman", "'Times New Roman', Times, 'Liberation Serif', serif")}
_QUOTE_LOOK = "margin: 0 0 0 4px; padding-left: 12px; border-left: 3px solid #c9cad6"


def wrap_for_mail(body, font="", size=15):
    """A whole page around it, with a font every mail program has. (Many throw the <body> tag away, so a div carries it.)"""
    family = FONTS.get(font or "", FONTS[""])[1]
    body = re.sub(r'<blockquote type="cite">', f'<blockquote type="cite" style="{_QUOTE_LOOK}">', body)
    return ('<!DOCTYPE html><html><head><meta charset="utf-8"></head><body><div class="dfm-mail" '
            f'style="font-family: {family}; font-size: {int(size or 15)}px; line-height: 1.5">{body}</div></body></html>')


def unwrap(page):
    """The other way round, for a draft you open again."""
    m = re.search(r'<div class="dfm-mail"[^>]*>(.*)</div>\s*</body>', page or "", re.S)
    body = m.group(1) if m else (page or "")
    return body.replace(f'<blockquote type="cite" style="{_QUOTE_LOOK}">', '<blockquote type="cite">')


def for_mail(body):
    """What the editor holds, ready to go: clean, pictures from the internet back in place, web addresses clickable."""
    return sanitize(body, "back", links=True)
