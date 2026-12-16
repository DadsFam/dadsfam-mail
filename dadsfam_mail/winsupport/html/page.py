"""One message as a page: read, laid out for a width, drawn, searched and selected from."""
import html as _html
import math
import re
import threading
import traceback
import unicodedata

from . import css, dom
from .boxes import Flow, Maker
from .css import Switch, safe_link
from .layout import GLUE, HOLE, NEWLINE, NEWPARA, PU, STRUT, Block, Context, TooSlow
from .paint import light, stretches
from .pictures import Pictures

LEAST = 60.0
MIN_SCALE = 0.62               # a wide mail is made smaller to fit, but not smaller than this
MAX_WIDTH = 8000.0
MAX_HEIGHT = 1_500_000
MAX_TEXT = 500_000
MAX_LINES = 50_000
MORE = "\n\n[This message is very long, so the rest of it isn't shown here.]"
SHADE = (0.27, 0.30, 0.36, 1.0)
_LINK = re.compile(r"(?:https?://|www\.)[^\s<>\"“”]+|[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+", re.I)
_TAIL = ".,;:!?'’*_"


def links_in(text):
    """[(start, end, address)] of web and mail addresses in plain text."""
    out = []
    for m in _LINK.finditer(text):
        t = m.group()
        while t and (t[-1] in _TAIL or (t[-1] == ")" and t.count("(") < t.count(")"))
                     or (t[-1] == "]" and t.count("[") < t.count("]"))):
            t = t[:-1]
        low = t.lower()
        if low.startswith(("http://", "https://")):
            href = t if len(t) > 10 else None
        elif low.startswith("www."):
            href = "http://" + t if "." in t[4:] else None
        else:
            href = "mailto:" + t
        href = safe_link(href) if href else None
        if href:
            out.append((m.start(), m.start() + len(t), href))
    return out


class Page:
    """Build it on any thread; lay it out and draw it on the main one."""

    def __init__(self, source=None, text=None, images=None, allowed=False, dark=False, medium="screen", paper=False,
                 colours=None):
        self.pictures = Pictures(images, allowed, paper)
        self.medium = medium
        self.html = source is not None
        self.source = source or ""
        self.words = text
        self.look = css.look(colours, dark and not self.html)
        self.paper = self.look["card"]
        self.lock = threading.Lock()
        self.doc = self.sheets = self.root = None
        self.key = None
        self.cx = None
        self.width = self.height = 0.0
        self.lines = []                 # every paragraph in reading order
        self.gaps = []                  # what stands between it and the one before: "", "\t", "\n" or "\n\n"
        self.marks = []                 # "1. " and the like in front of it
        self.at = []                    # where each paragraph is, after layout
        self.areas = []                 # (x, y, w, h, address) of boxes that are links
        self.users = {}                 # picture -> the boxes that show it
        self.cut = False
        self.simple = False             # shown as plain text because the layout was too much
        self.pdf_links = []
        self._surfaces = {}
        self._built = {}                # the boxes for other sets of @media parts, for when the window changes back
        self.flow = False               # what was wider than the window fills it now, like on a phone
        self.own = {}                   # set of @media parts -> how wide the page came out the way its sender made it
        self.stiff = set()              # ... the sets where flowing doesn't help (a table with very many columns)

    # ------------------------------------------------------------ reading (any thread)
    def read(self, width):
        """Do everything that doesn't need fonts, for a window of about this width."""
        with self.lock:
            self._build(max(LEAST, width))
        return self

    def _build(self, width, flow=False):
        if not self.html:
            if self.root is None:
                self._plain_text()
            return
        if self.doc is None:
            self.doc = dom.parse(self.source)
            self.cut = self.doc.cut
            self.sheets = css.Sheets(self.doc.sheets)
        media = self._media(width)
        key = (media, flow)
        self.flow = flow
        if self.root is not None and key == self.key:
            return
        old = self._built.get(key)
        if old is not None:
            self.root, self.lines, self.gaps, self.marks, self.users, self.paper = old
            self.at, self.key = [], key
            return
        css.Cascade(self.doc, self.sheets, media, zero_margin=self.medium == "print", look=self.look).run()
        maker = Maker(self.pictures)
        root = maker.make(self.doc.body)
        if flow:
            _let_flow(root, width)
        if self.doc.cut or maker.cut:
            self.cut = True
            self._say_more(maker, root)
        self.paper = self.look["card"]
        for bg in (self.doc.top.style.bg, self.doc.body.style.bg):
            if bg is not None:
                a = bg[3]
                self.paper = tuple(bg[i] * a + self.paper[i] * (1 - a) for i in range(3)) + (1.0,)
        self._set_root(root)
        self.key = key
        if len(self._built) < 3:
            self._built[key] = (root, self.lines, self.gaps, self.marks, self.users, self.paper)

    def _media(self, width):
        return self.sheets.key(max(width, 800.0) if self.medium == "print" else width, self.medium)

    def _say_more(self, maker, root):
        """Words at the end for a message that was too long to be read to its end."""
        st = css.anonymous(css.root_style(), "block", color=self.look["muted"])
        st.mt = st.mr = st.mb = st.ml = css.MARGIN
        box = Block(st)
        flow = Flow(maker, box)
        flow.text(MORE.strip(), st)
        flow.flush()
        root.add(box)

    def _set_root(self, root):
        self.lines, self.gaps, self.marks, self.users = [], [], [], {}
        _Reader(self).read(root)
        if self.html:
            self._shade(root)
        self.root = root
        self.at = []

    def _plain_text(self):
        text = self.words or ""
        if len(text) > MAX_TEXT or text.count("\n") > MAX_LINES:
            self.words = text = "\n".join(text[:MAX_TEXT].split("\n", MAX_LINES)[:MAX_LINES])
            self.cut = True
        if self.cut:
            text += MORE
        blue = self.look["accent_text"]
        st = css.root_style(ink=self.look["text"])
        st.__dict__.update(white="pre-wrap", bt=0.0, br=0.0, bb=0.0, bl=0.0)
        st.mt = st.mr = st.mb = st.ml = 0.0
        body = css.anonymous(st, "block")
        body.mt = body.mr = body.mb = body.ml = 0.0 if self.medium == "print" else css.MARGIN
        quote = css.anonymous(st, "inline", color=self.look["muted"])

        def linked(base, href):
            return css.anonymous(base, "inline", color=blue, under=blue, href=href)
        root, box = Block(st, bfc=True), Block(body)
        root.add(box)
        maker = Maker(self.pictures)
        flow = Flow(maker, box)
        flow.auto_dir = True
        text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip()
        for n, line in enumerate(text.split("\n")):
            if n:
                flow.newline(body)
                if flow.n > 5000:
                    flow.flush()
                    flow.auto_dir = True
            base = quote if line.startswith(">") else body
            pos = 0
            if ":" in line or "@" in line or "www." in line:
                for a, b, href in links_in(line[:20000]):
                    if a > pos:
                        flow.text(line[pos:a], base)
                    flow.text(line[a:b], linked(base, href))
                    pos = b
            if pos < len(line):
                flow.text(line[pos:], base)
        flow.flush()
        self._set_root(root)

    def _shade(self, root):
        """White words on a photo that isn't shown would vanish: give them something dark to stand on."""
        todo = [(root, self.paper)]
        while todo:
            b, ground = todo.pop()
            s = b.style
            if b.kind == "lines":
                b.ground = ground
            else:
                if s.bg is not None and s.bg[3] > 0.5:
                    ground = s.bg
                img = s.bgimg
                if img is not None and img[0] == "url":
                    pic = self.pictures.find(img[1])
                    b.shade = SHADE if pic.state != "ready" and light(ground) > 0.3 and _pale_words(b) else None
                    if b.shade or pic.state == "ready":
                        ground = SHADE
                elif img is not None:
                    ground = img[-1][0][0]
            if b.kind == "table":
                for c in b.cells:
                    row, part = b.rows[c.row]
                    todo.append((c, row.bg or part.bg or ground))
                todo.extend((c, ground) for c in b.captions)
            else:
                todo.extend((k, ground) for k in _inside(b))

    def background(self, src):
        pic = self.pictures.find(src)
        return pic if pic.state == "ready" and pic.width else None

    # ------------------------------------------------------------ layout (main thread)
    def fit(self, cx, width, seconds=2.0, limit=0.0):
        """Lay out for a window this wide: (width, height). The page can come out wider than that.

        If it takes longer than this many seconds, the mail is shown as plain text instead.
        limit: mail that only fits when it is made smaller than this (0.75: three quarters) flows into the window, if it can."""
        self.cx = cx
        width = max(LEAST, min(float(width), MAX_WIDTH))
        media = self._media(width) if limit and self.html and self.sheets is not None else None
        small = media not in self.stiff and width < self.own.get(media, 0.0) * limit
        self._lay(cx, width, seconds, small)
        if limit and self.html and not self.flow:
            media = self.key[0]
            own = self.own[media] = self.width if self.width > width else 0.0
            if width < own * limit and media not in self.stiff:
                self._lay(cx, width, seconds, True)
                if self.width > own * 0.9:
                    self.stiff.add(media)
                    self._lay(cx, width, seconds, False)
        return self.width, self.height

    def _lay(self, cx, width, seconds, flow):
        rounds = 0
        with self.lock:
            while True:
                # every round has fewer words than the one before, and the last one gets the time it needs
                cx.again(seconds if self.html else seconds / 3 if rounds < 4 else 60.0)
                rounds += 1
                try:
                    self._build(width, flow)
                    w = max(width, min(math.ceil(self.root.minmax(cx)[0]), MAX_WIDTH))
                    if self.width != w or self.root.laid is None:
                        self.root.layout(cx, w, width=w)
                    break
                except (TooSlow, RecursionError):
                    self.fall_back()
                except Exception:           # a mistake of ours must not keep anybody from reading their mail
                    if not self.html:
                        raise
                    traceback.print_exc()
                    self.fall_back()
            self.width, self.height = w, min(round(self.root.h), MAX_HEIGHT)      # boxes end on the nearest pixel too
            self._place()

    def least(self):
        """The narrowest window that still fits the page after making it smaller."""
        if self.root is None or self.cx is None or self.root._mm is None:
            return LEAST
        return max(LEAST, min(math.ceil(self.root._mm[0]), MAX_WIDTH) * MIN_SCALE)

    def fall_back(self):
        """Too much for a layout: show the words and the links. If even that is too much, show the first part."""
        if not self.html:
            done = sum(len(b.text) for b in self.lines if b._mm is not None)       # that much was measured in time
            self.words = self.words[:max(2000, min(len(self.words) // 2, done // 3))]
            self.cut = True
        elif self.lines:
            words = []
            for n, box in enumerate(self.lines[:-1] if self.cut else self.lines):       # the last one only says that
                words.append(self.gaps[n] + self.marks[n] + plain(box.text))
            self.words = "".join(words).strip()
        else:
            self.words = self._just_words()
        self.html = False
        self.simple = True
        self.paper = self.look["card"]
        self._built = {}
        self.root = None

    def _place(self):
        """Work out where every paragraph and link is on the page."""
        at = {}
        areas = []
        todo = [(self.root, 0.0, 0.0, None)]
        while todo:
            b, x, y, link = todo.pop()
            x += b.x
            y += b.y
            kind = b.kind
            if kind == "lines":
                at[id(b)] = (x, y)
                for a in b.atoms:
                    todo.append((a.box, x, y, b.link))
                continue
            if b.link and (b.link != link or kind == "image"):
                areas.append((x, y, b.w, b.h, b.link))
            if kind == "block":
                y += b.dy
                for k in b.kids:
                    todo.append((k, x, y, b.link))
            elif kind == "table":
                for k in b.captions:
                    todo.append((k, x, y, b.link))
                for k in b.cells:
                    todo.append((k, x, y, b.link))
        self.at = [at.get(id(b), (0.0, 0.0)) for b in self.lines]
        self.areas = areas

    def pictures_changed(self, pics):
        """Pictures arrived. True when the layout has to be done again."""
        again = False
        self._built = {k: v for k, v in self._built.items() if k == self.key}
        if pics and not self.flow:
            self.own, self.stiff = {}, set()
        for pic in pics:
            for b in self.users.get(id(pic), ()):
                s = b.style
                if s.width is None or s.height is None or type(s.height) is css.Pct:
                    b.dirty()
                    again = True
        if self.html and self.root is not None:
            self._shade(self.root)
        return again

    # ------------------------------------------------------------ pointing
    def line_at(self, x, y, near=False):
        """The paragraph at a point: (number, really on it). near: else the closest one."""
        best, far, size = None, 1e18, 1e18
        for n, b in enumerate(self.lines):
            bx, by = self.at[n]
            if by - 2 > y and not near:
                continue
            dy = by - y if y < by else y - by - b.h if y > by + b.h else 0.0
            dx = bx - x if x < bx else x - bx - b.w if x > bx + b.w else 0.0
            if not dx and not dy:
                if b.w * b.h <= size:
                    best, far, size = n, 0.0, b.w * b.h
            elif near and size == 1e18:
                d = dy * 4000 + dx
                if d < far:
                    best, far = n, d
        if best is None:
            return None, False
        return best, far == 0.0

    def index_at(self, n, x, y):
        """(byte, on a letter) at a point in paragraph n."""
        b = self.lines[n]
        bx, by = self.at[n]
        x, y = x - bx, y - by
        p = b.pieces[0] if b.pieces else None
        for q in b.pieces:
            if y >= q.y:
                p = q
        if p is None:
            return 0, False
        inside, i, trail = p.lay.xy_to_index(int((x - p.x) * PU), int((y - p.y) * PU))
        i += p.start
        here = i
        for _ in range(trail):
            i += 1
            while i < len(b.data) and b.data[i] & 0xc0 == 0x80:
                i += 1
        return min(i, p.end), here if inside else None

    def spot(self, x, y):
        """The place in the text closest to a point: (paragraph, byte)."""
        n, _ = self.line_at(x, y, near=True)
        if n is None:
            return None
        bx, by = self.at[n]
        if y < by:
            return n, 0
        if y > by + self.lines[n].h:
            return n, len(self.lines[n].data)
        return n, self.index_at(n, x, y)[0]

    def link_at(self, x, y):
        n, on = self.line_at(x, y)
        if on:
            _, i = self.index_at(n, x, y)
            b = self.lines[n]
            if i is not None:
                for lo, hi, st in b.runs:
                    if lo <= i < hi:
                        if st.href:
                            return st.href
                        break
            bx, by = self.at[n]
            for lo, hi, st in b.spans:
                if not st.href:
                    continue
                asc, desc = self.cx.font(st)[:2]
                for left, right, _t, _b, base, _f, _l in stretches(b, lo, hi):
                    if bx + left <= x <= bx + right and by + base - asc - _num(st.pt) - st.bt <= y \
                            <= by + base + desc + _num(st.pb) + st.bb:
                        return st.href
        best = None
        for ax, ay, w, h, href in self.areas:
            if ax <= x <= ax + w and ay <= y <= ay + h and (best is None or w * h <= best[0]):
                best = (w * h, href)
        return best[1] if best else None

    def links(self):
        """Every link in reading order: (paragraph, first byte, last byte, address); images have no bytes."""
        out = []
        for n, b in enumerate(self.lines):
            for lo, hi, st in b.runs:
                if not st.href:
                    continue
                if out and out[-1][0] == n and out[-1][2] == lo and out[-1][3] is st.href:
                    out[-1] = (n, out[-1][1], hi, st.href)
                else:
                    out.append((n, lo, hi, st.href))
        return out

    def words_of(self, link):
        """What the mail shows for a link from link_at() or links(). Only what can be read: hidden words don't count."""
        out = []
        for b in self.lines:
            out.append("".join(plain(b.data[lo:hi].decode("utf-8", "ignore")) for lo, hi, st in b.runs
                               if st.href is link and not st.hidden and st.size >= 5 and st.color[3] > 0.2))
        todo = [link.node] if getattr(link, "node", None) is not None else []
        while todo:
            n = todo.pop()
            if type(n) is not str:
                if n.tag == "img":
                    out.append(n.attrs.get("alt", ""))      # stands there until the picture is fetched
                todo.extend(reversed(n.kids))
        return " ".join(" ".join(out).split())[:500]

    # ------------------------------------------------------------ choosing text
    def rects(self, start, end):
        """Where the text between two places is: [(x, y, w, h)]."""
        out = []
        (n0, i0), (n1, i1) = start, end
        for n in range(n0, n1 + 1):
            b = self.lines[n]
            lo = i0 if n == n0 else 0
            hi = i1 if n == n1 else len(b.data)
            if lo >= hi:
                continue
            x, y = self.at[n]
            out += [(x + left, y + top, max(right - left, 3.0), bottom - top)
                    for left, right, top, bottom, _base, _f, _l in stretches(b, lo, hi) if bottom - top > 4]
        return out

    def word(self, spot):
        n, i = spot
        data = self.lines[n].data
        text = data.decode("utf-8", "replace")
        at = len(data[:i].decode("utf-8", "ignore"))
        for m in re.finditer(r"\w++(?:['’@.-]++\w++)*+|[^\w\s]++", text):
            if m.start() <= at <= m.end():
                return (n, len(text[:m.start()].encode())), (n, len(text[:m.end()].encode()))
        return spot, spot

    def paragraph(self, spot):
        """The stretch between two line breaks that holds a place."""
        n, i = spot
        data = self.lines[n].data
        marks = (NEWLINE.encode(), NEWPARA.encode())
        a = max(data.rfind(m, 0, i) for m in marks)
        b = min((k for k in (data.find(m, i) for m in marks) if k >= 0), default=-1)
        return (n, a + 3 if a >= 0 else 0), (n, b if b >= 0 else len(data))

    def step(self, spot, way, unit="letter"):
        """The next place to the left (-1) or right (1), by letter or by word."""
        n, i = spot
        data = self.lines[n].data
        if unit == "word":
            text = data.decode("utf-8", "replace")
            at = len(data[:i].decode("utf-8", "ignore"))
            edges = [m.end() if way > 0 else m.start() for m in re.finditer(r"\w+", text)]
            edges = [e for e in edges if (e > at if way > 0 else e < at)]
            if edges:
                return n, len(text[:edges[0] if way > 0 else edges[-1]].encode())
            i = len(data) if way > 0 else 0
        while True:
            i += way
            if i < 0:
                return (n - 1, len(self.lines[n - 1].data)) if n else (0, 0)
            if i > len(data):
                return (n + 1, 0) if n + 1 < len(self.lines) else (n, len(data))
            if i == len(data) or (data[i] & 0xc0 != 0x80 and data[i:i + 3] not in _SILENT):
                return n, i

    def caret(self, spot):
        """(x, top, bottom) of the place between two letters."""
        n, i = spot
        b = self.lines[n]
        x, y = self.at[n]
        for p in b.pieces:
            if p.start <= i <= p.end:
                r = p.lay.index_to_pos(i - p.start)
                return x + p.x + r.x / PU, y + p.y + r.y / PU, y + p.y + (r.y + r.height) / PU
        return x, y, y + b.h

    def next_line(self, spot, x, way):
        """The place right above (-1) or below (1), as close to x as it goes."""
        n, i = spot
        rows = [r for p in self.lines[n].pieces for r in p.lines()]
        k = max((k for k, r in enumerate(rows) if r[3] <= i), default=0) + way
        if not 0 <= k < len(rows):
            n += way
            if not 0 <= n < len(self.lines):
                return (n - way, 0 if way < 0 else len(self.lines[n - way].data))
            rows = [r for p in self.lines[n].pieces for r in p.lines()]
            k = 0 if way > 0 else len(rows) - 1
        if not rows:
            return n, 0
        return n, self.index_at(n, x, self.at[n][1] + (rows[k][0] + rows[k][1]) / 2)[0]

    def toggle(self, link):
        """Show or hide what a title or a tick box in the mail is for. The layout has to be done again."""
        node = link.node
        with self.lock:
            if node.attrs.get("type", "").lower() == "radio":
                for other in self.doc.ticks().values():
                    if other is not node and other.attrs.get("name") == node.attrs.get("name"):
                        other.on = False
                node.on = True
            else:
                node.on = not node.on
            self._built, self.root, self.key, self.own, self.stiff = {}, None, None, {}, set()

    def forget(self):
        """The fonts changed: measure everything again."""
        self._built, self.own, self.stiff = {}, {}, set()
        self.root = None

    def give_up(self):
        """Something in this mail couldn't be read. Its words are better than nothing."""
        self.words = self._just_words()
        self.html, self.simple, self.paper = False, True, self.look["card"]
        self._plain_text()

    def _just_words(self):
        if self.doc is not None:
            return "\n".join(t.strip() for t in self.doc.body.text().splitlines() if t.strip())
        return dom.unescape(re.sub(r"<[^<>]*+>?", " ", self.source[:MAX_TEXT]))

    def everything(self):
        if not self.lines:
            return None
        return (0, 0), (len(self.lines) - 1, len(self.lines[-1].data))

    def text_between(self, start, end):
        out = []
        (n0, i0), (n1, i1) = start, end
        for n in range(n0, n1 + 1):
            b = self.lines[n]
            lo = i0 if n == n0 else 0
            hi = i1 if n == n1 else len(b.data)
            if out:
                out.append(self.gaps[n])
            if lo == 0 and (n > n0 or hi == len(b.data)):
                out.append(self.marks[n])
            out.append(plain(b.data[lo:hi].decode("utf-8", "ignore")))
        text = "".join(out)
        if self.html:
            # empty cells and spacers would leave long gaps
            text = _LONG_GAP.sub("\n\n", _END_SPACE.sub("\n", text))
        return text

    def html_between(self, start, end):
        """The chosen text with its bold, links and colours, for pasting into a document."""
        out, room = [], 3_000_000                   # letters for addresses; only an attack needs more
        (n0, i0), (n1, i1) = start, end
        for n in range(n0, n1 + 1):
            b = self.lines[n]
            lo = i0 if n == n0 else 0
            hi = i1 if n == n1 else len(b.data)
            part = []
            for a, z, st in b.runs:
                a, z = max(a, lo), min(z, hi)
                if a >= z:
                    continue
                t = plain(b.data[a:z].decode("utf-8", "ignore"), keep_space=True)
                if not t:
                    continue
                t = _html.escape(t).replace("\n", "<br>").replace("\u00a0", "&nbsp;")
                look = []
                if st.weight >= 600:
                    t = f"<b>{t}</b>"
                if st.italic:
                    t = f"<i>{t}</i>"
                href = None if isinstance(st.href, Switch) else st.href
                if st.color[:3] != b.style.color[:3] and not href:
                    look.append("color:#%02x%02x%02x" % tuple(round(c * 255) for c in st.color[:3]))
                if abs(st.size - 16) > 1:
                    look.append(f"font-size:{st.size:g}px")
                if look:
                    t = f'<span style="{";".join(look)}">{t}</span>'
                if href and room > 0:
                    room -= len(href)
                    t = f'<a href="{_html.escape(href)}">{t}</a>'
                part.append(t)
            if part:
                mark = _html.escape(self.marks[n]) if lo == 0 else ""
                if n0 == n1:
                    out.append("".join(part))
                elif b.goes_on and out:
                    out[-1] = out[-1][:-4] + "".join(part) + "</p>"
                else:
                    out.append(f"<p>{mark}{''.join(part)}</p>")
        return "<html><body>" + "\n".join(out) + "</body></html>"

    def plain(self):
        every = self.everything()
        return self.text_between(*every).strip() if every else ""

    # ------------------------------------------------------------ finding words
    def find(self, what, most=5000):
        """Every place the words occur: [(paragraph, first byte, last byte)]."""
        want = " ".join(fold(what).split())
        if not want:
            return []
        out = []
        for n, b in enumerate(self.lines):
            text, where = b.text, None
            if not text.isascii() and _GONE.search(text):
                where = [i for i, c in enumerate(text) if c not in _SILENT_SIGNS]
                text = "".join(text[i] for i in where)
            have = fold(text)
            at = have.find(want)
            while at >= 0:
                a, z = at, at + len(want)
                if where is not None:
                    a, z = where[a], where[z - 1] + 1
                if not b.text.isascii():
                    a, z = len(b.text[:a].encode()), len(b.text[:z].encode())
                out.append((n, a, z))
                if len(out) >= most:
                    return out
                at = have.find(want, at + len(want))
        return out

    # ------------------------------------------------------------ paper
    def surface(self, pic):
        """A picture for cairo. A photo goes into a PDF as the JPEG it was, so nothing is lost."""
        got = self._surfaces.get(id(pic), 0)
        if got != 0:
            return got
        import cairo
        out = None
        buf = pic.pixbuf
        if buf is not None:
            out = _surface_from(buf)
        elif pic.texture is not None:
            out = _surface_of(pic.texture)
        if out is not None and pic.data:
            try:
                out.set_mime_data(cairo.MIME_TYPE_JPEG, pic.data)
            except (cairo.Error, AttributeError, TypeError):
                pass
        self._surfaces[id(pic)] = out
        return out

    def stops(self):
        """Stretches a page break shouldn't cut: [(top, bottom)] of lines and pictures, and the same of what would
        rather stay together: buttons, rows of a table, a heading with what comes after it."""
        hard, soft = [], []
        todo = [(self.root, 0.0)]
        while todo:
            b, y = todo.pop()
            y += b.y
            if b.kind == "lines":
                for p in b.pieces:
                    hard.extend((y + r[0], y + r[1]) for r in p.lines())
                for a in b.atoms:
                    todo.append((a.box, y))
            elif b.kind == "image":
                hard.append((y, y + b.h))
            elif b.kind == "block":
                s = b.style
                if s.edges and 0 < b.h < 90 and (s.bg is not None or s.bt):
                    soft.append((y, y + b.h))
                kids = b.kids
                for k, nxt in zip(kids, kids[1:]):
                    if k.style.weight >= 600 and 0 < k.h < 80 and nxt.y > k.y:
                        soft.append((y + b.dy + k.y, y + b.dy + nxt.y + min(nxt.h, 48.0)))
                for k in kids:
                    todo.append((k, y + b.dy))
            elif b.kind == "table":
                for k in b.captions:
                    todo.append((k, y))
                for k in b.cells:
                    if k.h < 180:
                        soft.append((y + k.y, y + k.y + k.h))
                    todo.append((k, y))
        return hard, soft


def _num(v):
    return float(v) if isinstance(v, float) and type(v) is float else 0.0


def _surface_from(buf):
    """GdkPixbuf -> cairo surface, through GDK so the bytes end up in the right order."""
    import cairo
    from gi.repository import Gdk
    has = buf.get_has_alpha()
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32 if has else cairo.FORMAT_RGB24, buf.get_width(), buf.get_height())
    cr = cairo.Context(s)
    Gdk.cairo_set_source_pixbuf(cr, buf, 0, 0)
    cr.paint()
    return s


def _surface_of(tex):
    from gi.repository import GdkPixbuf, GLib
    try:
        ld = GdkPixbuf.PixbufLoader.new()
        ld.write(tex.save_to_png_bytes().get_data())
        ld.close()
        return _surface_from(ld.get_pixbuf())
    except GLib.Error:
        return None


def _inside(b):
    if b.kind == "block":
        return b.kids
    if b.kind == "table":
        return b.captions + b.cells
    if b.kind == "lines":
        return [a.box for a in b.atoms]
    return ()


def _let_flow(root, width):
    """What was made wider than the window fills it instead. The same as MEASURE in bodyview.py does for the web engine."""
    far, todo = width - 8, [root]

    def wide(v):
        return type(v) is float and v > far
    while todo:
        b = todo.pop()
        todo.extend(_inside(b))
        s = b.style
        if b.kind == "lines":
            continue
        if wide(s.minw):
            s.minw = None
        if b.kind == "image":
            if wide(s.width) or s.width is None:
                s.maxw = css.Pct(100.0)
                if wide(s.width):
                    s.height = None
        elif wide(s.width) or type(s.width) is float and s.white == "nowrap" and b.kind == "block" and b.cell:
            s.width = css.Pct(100.0) if b.kind == "table" else None
        if b.kind == "table":
            b.col_specs = [None if wide(v) else v for v in b.col_specs]


def _pale_words(box):
    todo = list(_inside(box))
    n = 0
    while todo and n < 400:
        b = todo.pop(0)
        n += 1
        if b.kind == "lines":
            for _, _, st in b.runs:
                if st.bg is None and light(st.color) > 0.6:
                    return True
        if b.kind != "lines" and b.style.bg is not None:
            continue
        todo.extend(_inside(b))
    return False


_SILENT_SIGNS = STRUT + GLUE + HOLE + "\u00ad"           # in the text for our own use, never to be copied
_SILENT = {c.encode() for c in STRUT + GLUE}
_GONE = re.compile("[" + _SILENT_SIGNS + "]")
_END_SPACE = re.compile(r"(?<![ \t])[ \t]++\n")
_LONG_GAP = re.compile(r"\n{3,}+")


def plain(text, keep_space=False):
    text = _GONE.sub("", text).replace(NEWLINE, "\n").replace(NEWPARA, "\n")
    return text if keep_space else text.replace("\u00a0", " ")


def fold(text):
    """For comparing: no capitals, no accents, every letter still one letter long."""
    if text.isascii():
        return text.lower()
    out = []
    for c in text:
        if c < "\x80":
            out.append(c.lower())
            continue
        if c in "\u00a0" + NEWLINE + NEWPARA:
            out.append(" ")
            continue
        d = unicodedata.normalize("NFD", c)[0].lower()
        out.append(d if len(d) == 1 else c)
    return "".join(out).replace("’", "'")


class _Reader:
    """Goes through the boxes in reading order."""

    def __init__(self, page):
        self.page = page
        self.gap = 0                    # 0 nothing, 1 new line, 2 empty line
        self.tab = False
        self.mark = ""

    def read(self, box):
        self._box(box)

    def _want(self, n):
        self.gap = max(self.gap, n)

    def _box(self, b):
        kind = b.kind
        page = self.page
        if kind == "lines":
            b.order = len(page.lines)
            page.lines.append(b)
            page.gaps.append("" if b.goes_on or not page.lines[1:] else "\n\n" if self.gap > 1
                             else "\t" if self.tab and not self.gap else "\n")
            page.marks.append(self.mark)
            self.gap, self.tab, self.mark = 0, False, ""
            for a in b.atoms:
                self.tab = True
                self._box(a.box)
            self.gap = max(self.gap, 1)
        elif kind == "image":
            if b.pic is not None:
                page.users.setdefault(id(b.pic), []).append(b)
        elif kind == "block":
            s = b.style
            big = s.size * 0.6
            if not b.cell:
                self._want(2 if type(s.mt) is float and s.mt >= big else 1)
            if b.marker:
                self.mark = b.marker + " "
            for k in b.kids:
                self._box(k)
            if not b.cell:
                self._want(2 if type(s.mb) is float and s.mb >= big else 1)
        elif kind == "table":
            self._want(1)
            for c in b.captions:
                self._box(c)
            row = -1
            for c in b.cells:
                if c.row != row:
                    self._want(1)
                    row = c.row
                else:
                    self.tab = True
                    if self.gap == 1:
                        self.gap = 0
                self._box(c)
            self._want(1)
        elif kind == "rule":
            self._want(2)


def context_for(pango):
    return Context(pango)
