"""From elements with finished styles to boxes: blocks, paragraphs, tables and pictures."""
import re
import time

from .css import AUTO, Calc, Pct, anonymous, root_style
from .dom import HIDDEN, Node
from .layout import GLUE, HOLE, NEWLINE, NEWPARA, STRUT, Atom, Block, Image, Lines, Rule, Table, edge

MAX_BOXES = 60_000
MAX_SECONDS = 4.0
MAX_COLUMNS = 1000
MAX_SPAN = 300
MAX_PICTURES = 4000
# Pango gets slow with endless paragraphs, and beyond two million pixels it can't count any more. So long ones are cut:
LONG_PARAGRAPH = 16_000        # bytes; from here on at the next line break, where nobody can see it
MOST_BYTES = 30_000            # at the next space
MOST_JOINED = 1000             # letters with no place for a new line between them. The time grows with their square
MANY_PARTS = 200               # changes of look, pictures and inline blocks: at the next line break
MOST_PARTS = 400               # and at once
_SPACE = re.compile(r"[ \t\r\n\f]+")
_ENDLESS = re.compile(r"([ \t\u00a0]{300})[ \t\u00a0]++")
_JOINED = re.compile("[^ \u2e80-\ud7ff\uf900-\uffef\U0001f000-\U0003ffff]++")      # Chinese and emoji can break anywhere
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
INNER = {"row", "cell", "section", "head", "foot", "caption"}
BLOCKS = {"block", "item", "flex", "table"}
_PIPED = {ord(a): b for a, b in zip("\x00\x01\x02\x03\x04\x05\x06\x07\x08\x0b\x0c\x0e\x0f", [None] * 13)}
# letters that old Office mail uses as pictures, in fonts other computers don't have
_SYMBOL = str.maketrans({"·": "•", "\uf0b7": "•", "¨": "♦", "Þ": "⇒", "®": "→"})
_WINGDINGS = str.maketrans({"§": "▪", "\uf0a7": "▪", "Ø": "➢", "\uf0d8": "➢", "ü": "✓",
                            "\uf0fc": "✓", "J": "\U0001f642", "L": "\U0001f641", "K": "\U0001f610", "l": "●", "n": "■",
                            "q": "❑", "v": "❖", "à": "→", "è": "→", "þ": "☑", "¨": "☐",
                            "Ð": "→", "w": "♦"})


def _blen(s):
    return len(s) if s.isascii() else len(s.encode("utf-8", "surrogatepass"))


def _roman(n):
    out = ""
    for v, r in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"), (40, "xl"),
                 (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= v:
            out += r
            n -= v
    return out


def marker_text(kind, n):
    """What stands in front of a list item."""
    if kind == "disc":
        return "•"
    if kind == "circle":
        return "◦"
    if kind == "square":
        return "▪"
    if kind in ("more", "less"):                # the title of <details>, closed and open
        return "▶" if kind == "more" else "▼"
    if kind in ("lower-alpha", "lower-latin", "upper-alpha", "upper-latin") and 0 < n < 100_000:
        t, k = "", n
        while k:
            k, r = divmod(k - 1, 26)
            t = chr(97 + r) + t
        return (t.upper() if kind.startswith("upper") else t) + "."
    if kind in ("lower-roman", "upper-roman") and 0 < n < 4000:
        t = _roman(n)
        return (t.upper() if kind.startswith("upper") else t) + "."
    if kind == "decimal-leading-zero":
        return f"{n:02d}."
    return f"{n}."


def _shown(node):
    """What there is to see inside an element: of closed <details> only the title."""
    if node.tag == "details":
        title = next((k for k in node.kids if type(k) is not str and k.tag == "summary"), None)
        if title is not None:
            return [title] + ([k for k in node.kids if k is not title] if node.on else [])
    return node.kids


class Flow:
    """Fills one block. Text and inline things gather into a paragraph until a block comes along."""
    __slots__ = ("mk", "box", "style", "parts", "n", "runs", "spans", "open", "atoms", "spacers", "fresh", "wait",
                 "clear", "auto_dir", "joined", "goes_on")

    def __init__(self, mk, box):
        self.mk = mk
        self.box = box
        self.style = box.style
        self.open = []                  # inline elements with edges that we are inside of: [first byte, style]
        self.clear = None
        self.auto_dir = False
        self.goes_on = False
        self._new()

    def _new(self):
        self.parts, self.runs, self.spans, self.atoms, self.spacers = [], [], [], [], []
        self.n = 0
        self.joined = 0                 # letters since the last place where the line could break
        self.fresh = True               # nothing on this line yet: a space would vanish
        self.wait = None                # a space that counts only if something follows it

    # ------------------------------------------------------------ writing
    def raw(self, s, style):
        size = _blen(s)
        self.parts.append(s)
        runs = self.runs
        if runs and runs[-1][2] is style:
            runs[-1][1] += size
        else:
            runs.append([self.n, self.n + size, style])
        self.n += size

    def settle(self):
        if self.wait is not None:
            if not self.fresh:
                self.raw(" ", self.wait)
                self.joined = 0
            self.wait = None

    def text(self, s, style):
        if style.size < 0.5:
            if style.lh and type(style.lh) is float and style.lh > 1 and s.strip(" \t\r\n\f"):
                self.raw(STRUT, style)
                self.fresh = False
            return
        white = style.white
        if white in ("pre", "pre-wrap", "break-spaces"):
            s = s.replace("\r\n", "\n").replace("\r", "\n")
            first = True
            for line in s.split("\n"):
                if not first:
                    self.newline(style)
                first = False
                if line:
                    self.settle()
                    self.say(self._look(line, style), style)
            return
        if white == "pre-line" and "\n" in s:
            first = True
            for line in s.split("\n"):
                if not first:
                    self.newline(style)
                first = False
                self._plain(line, style)
            return
        self._plain(s, style)

    def _plain(self, s, style):
        s = _SPACE.sub(" ", s)
        if not s:
            return
        if s[0] == " ":
            if not self.fresh and self.wait is None:
                self.wait = style
            s = s[1:]
            if not s:
                return
        trail = s[-1] == " "
        if trail:
            s = s[:-1]
        self.settle()
        self.say(self._look(s, style), style)
        self.wait = style if trail else None

    def say(self, s, style):
        """Add words that are ready to be shown."""
        if len(s) > 300:
            s = _ENDLESS.sub(r"\1", s)
        if self.joined + len(s) > MOST_JOINED:
            done = 0
            for m in _JOINED.finditer(s):
                a, b = m.span()
                a = max(a, a + MOST_JOINED - (0 if a else self.joined))
                for k in range(a, b, MOST_JOINED):
                    self._say(s[done:k], style)
                    self.split()
                    done = k
            s = s[done:]
        self._say(s, style)

    def _say(self, s, style):
        if not s:
            return
        if self.n + len(s) > MOST_BYTES or self.full():
            self.split()
            while len(s) > MOST_BYTES:
                at = s.rfind(" ", MOST_BYTES - 400, MOST_BYTES) + 1 or MOST_BYTES
                self.raw(s[:at], style)
                self.split()
                s = s[at:]
        self.raw(s, style)
        self.fresh = False
        at = s.rfind(" ")
        if at < 0 and not s.isascii():
            at = next((n for n in range(len(s) - 1, -1, -1) if not _JOINED.match(s[n])), -1)
        self.joined = len(s) - at - 1 + (self.joined if at < 0 else 0)

    @staticmethod
    def _look(s, style):
        t = style.transform
        if t == "upper":
            s = s.upper()
        elif t == "lower":
            s = s.lower()
        elif t == "title":
            s = _WORD.sub(lambda m: m.group()[0].upper() + m.group()[1:], s)
        if style.symbol:
            s = s.translate(_SYMBOL if style.symbol == "s" else _WINGDINGS)
        if not s.isprintable():
            s = s.translate(_PIPED).replace(NEWLINE, " ").replace("\u2029", " ").replace("\n", " ").replace("\r", " ")
        if HOLE in s:
            s = s.replace(HOLE, " ")
        return s

    def full(self, most=MOST_PARTS):
        return len(self.runs) > most or len(self.atoms) > most or len(self.spacers) > most or len(self.spans) > most

    def newline(self, style, clear=None):
        self.wait = None
        if self.fresh:
            self.raw(STRUT, style)
        self.raw(NEWPARA if self.auto_dir else NEWLINE, style)
        self.joined = 0
        self.fresh = True
        if clear or ((self.n > LONG_PARAGRAPH or self.full(MANY_PARTS)) and not self.open):
            self.flush()
            self.clear = clear

    def atom(self, box, style):
        self.settle()
        if self.full():
            self.split()
        self.atoms.append(Atom(self.n, box, style))
        self.raw(HOLE, style)
        self.joined = 0
        if self.style.size >= 0.5:
            self.raw(STRUT, self.style)
        self.fresh = False

    # ------------------------------------------------------------ inline elements with a background or padding
    def enter(self, style):
        if style.edges or style.ml or style.mr:
            self.settle()
            if self.full():
                self.split()
            self.open.append([self.n, style])
            self._room(style, "l")

    def leave(self, style):
        if style.edges or style.ml or style.mr:
            if not self.open:
                return
            start, st = self.open.pop()
            self._room(style, "r")
            if self.n > start:
                self.spans.append([start, self.n, st])

    def _room(self, st, side):
        if side == "l":
            w = (edge(st.ml, 0) if st.ml is not AUTO else 0.0) + st.bl + edge(st.pl, 0)
        else:
            w = (edge(st.mr, 0) if st.mr is not AUTO else 0.0) + st.br + edge(st.pr, 0)
        if w:
            if w > 0:
                self.spacers.append([self.n, w])
            self.raw(GLUE, st)

    # ------------------------------------------------------------ blocks
    def split(self):
        """The paragraph is too long for Pango, so it goes on in a new one."""
        there = len(self.box.kids)
        self.flush()
        self.goes_on = len(self.box.kids) > there

    def flush(self):
        """The paragraph ends here."""
        self.wait = None
        if self.n:
            text = "".join(self.parts)
            if text.endswith((NEWLINE, NEWPARA)):
                text = text[:-1]
                self.n -= 3
                last = self.runs[-1]
                last[1] -= 3
                if last[1] <= last[0]:
                    self.runs.pop()
            spans = [s for s in self.spans if s[1] > s[0]]
            spans += [[start, self.n, st] for start, st in self.open if self.n > start]
            solid = self.atoms or text.strip(GLUE) or any(st.edges for _, _, st in spans)
            if text and solid:
                spans.sort(key=lambda s: (s[0], -s[1]))
                if text.isascii():
                    data = text.encode()
                else:
                    data = text.encode("utf-8", "replace")
                    if len(data) != self.n:         # half characters somebody smuggled in
                        text, data = self._clean(text)
                box = Lines(self.style, text, data, self.runs, spans, self.atoms, self.spacers)
                box.auto_dir = self.auto_dir
                box.clear = self.clear
                box.goes_on = self.goes_on
                box.link = self.style.href
                self.clear = None
                self.box.add(box)
                self.mk.count += 1
        keep = self.open
        self.goes_on = False
        self._new()
        for o in keep:
            o[0] = 0
        self.open = keep

    def _clean(self, text):
        """Lone surrogates can't be drawn. Swap each for a sign that takes the same three bytes."""
        text = "".join("\ufffd" if 0xd800 <= ord(c) < 0xe000 else c for c in text)
        return text, text.encode("utf-8")

    def block(self, box):
        self.flush()
        if self.clear and box.style.clear is None:
            gap = Block(anonymous(self.style, "block", clear=self.clear))
            self.box.add(gap)
            self.clear = None
        self.box.add(box)
        self.mk.count += 1


class Maker:
    """Walks over the elements once and builds the boxes."""

    def __init__(self, pictures):
        self.pictures = pictures        # .find(src) -> a Picture or None; .allowed
        self.count = 0
        self.shown = 0                  # pictures
        self.cut = False                # there was more than we can show
        self.until = time.monotonic() + MAX_SECONDS
        self.formats = []               # the closed boxes we're in; they need to know about floats
        self.anon = {}

    def make(self, body):
        top = Block(root_style(body.style.rtl), bfc=True)
        top.style.mt = top.style.mr = top.style.mb = top.style.ml = 0.0
        top.style.__dict__.update(bt=0.0, br=0.0, bb=0.0, bl=0.0)
        self.formats.append(top)
        top.add(self.block(body, body.style))
        self.formats.pop()
        return top

    def _anon(self, parent, display, **more):
        key = (id(parent), display, tuple(more.items()))
        s = self.anon.get(key)
        if s is None:
            s = self.anon[key] = anonymous(parent, display, **more)
        return s

    def fill(self, box, kids, style, counter=None):
        flow = Flow(self, box)
        self.kids(flow, kids, style, counter)
        flow.flush()
        return box

    def block(self, node, style, kids=None, bfc=False):
        box = Block(style, bfc)
        box.link = style.href
        if box.bfc or style.side:
            box.bfc = True
            self.formats.append(box)
        tag = node.tag if node is not None else ""
        counter = None
        if tag in ("ol", "ul", "dir", "menu"):
            try:
                counter = [int(node.attrs.get("start", "1")) - 1]
            except ValueError:
                counter = [0]
            counter[0] = max(-100_000, min(1_000_000, counter[0]))
        self.fill(box, _shown(node) if kids is None else kids, style, counter)
        if box.bfc:
            self.formats.pop()
        return box

    # ------------------------------------------------------------ children
    def kids(self, flow, kids, style, counter=None):
        i, n = 0, len(kids)
        while i < n:
            kid = kids[i]
            i += 1
            if type(kid) is str:
                flow.text(kid, style)
                continue
            if self.count > MAX_BOXES or (not i & 15 and time.monotonic() > self.until):
                self.count = MAX_BOXES + 1
                self.cut = True
                return
            tag = kid.tag
            st = kid.style
            if st is None or st.display == "none" or tag in HIDDEN:
                continue
            disp = st.display
            if tag == "br":
                flow.newline(st, st.clear)
                continue
            if tag == "img":
                self.image(flow, kid, st)
                continue
            if tag == "wbr":
                flow.raw(STRUT, st)
                continue
            if tag in ("input", "select", "textarea"):
                self.control(flow, kid, st)
                continue
            if tag == "hr":
                if disp.startswith("inline") and (st.ml is AUTO or st.mr is AUTO):
                    st = self._anon(st, "block", ml=0.0, mr=0.0, mt=st.mt, mb=st.mb, width=st.width, height=st.height,
                                    bg=st.bg, edges=st.edges, **{k + e: getattr(st, k + e) for k in "bsc" for e in "trbl"})
                box = Rule(st)
                self._float(box)
                flow.block(box)
                continue
            if disp == "inline":
                if tag == "q":
                    flow.text("“", st)
                flow.enter(st)
                self.kids(flow, _shown(kid), st, counter)
                flow.leave(st)
                if tag == "q":
                    flow.text("”", st)
                continue
            if disp == "block":
                box = self.block(kid, st)
                self._float(box)
                flow.block(box)
            elif disp == "item":
                flow.block(self.item(kid, st, counter))
            elif disp == "table":
                box = self.table(kid.kids, st)
                self._float(box)
                flow.block(box)
            elif disp == "inline-block":
                flow.atom(self.block(kid, st, bfc=True), style)
            elif disp == "inline-table":
                flow.atom(self.table(kid.kids, st), style)
            elif disp == "flex":
                box = self.flex(kid, st)
                self._float(box)
                flow.block(box)
            elif disp in INNER:
                # part of a table without the table: give it one
                group = [kid]
                while i < n:
                    k = kids[i]
                    if type(k) is str:
                        if k.strip():
                            break
                    elif k.style is None or k.style.display == "none":
                        pass
                    elif k.style.display in INNER:
                        group.append(k)
                    else:
                        break
                    i += 1
                flow.block(self.table(group, self._anon(style, "table", gaph=0.0, gapv=0.0)))
            else:
                self.kids(flow, kid.kids, st, counter)

    def _float(self, box):
        if box.style.side and self.formats:
            self.formats[-1].floats = True

    def item(self, node, style, counter):
        if counter is None:
            counter = [0]
        try:
            counter[0] = max(-100_000, min(1_000_000, int(node.attrs["value"])))
        except (KeyError, ValueError):
            counter[0] += 1
        mark = marker_text(style.marker, counter[0]) if style.marker != "none" else None
        kids = None
        if mark and style.inside:                       # it is the first word of the text then
            kids = [k for k in node.kids]
            while kids and type(kids[0]) is str and not kids[0].strip():
                kids.pop(0)
            if kids and type(kids[0]) is not str and kids[0].style is not None and kids[0].style.display in BLOCKS:
                kids = None
            else:
                if kids and type(kids[0]) is str:
                    kids[0] = kids[0].lstrip(" \t\r\n\f")
                kids.insert(0, mark + ("\u00a0\u00a0" if mark in "•◦▪" else "\u00a0"))
                mark = None
        box = self.block(node, style, kids)
        self._float(box)
        box.marker = mark
        return box

    def flex(self, node, style):
        """Side by side boxes; a table does nearly the same and is here already."""
        if style.direction_ in ("column", "column-reverse"):
            return self.block(node, style)
        kids = []
        for k in node.kids:
            if type(k) is str:
                if k.strip():
                    kids.append(k)
            elif k.style is not None and k.style.display != "none" and k.tag not in HIDDEN:
                kids.append(k)
        if not 0 < len(kids) <= 100:
            return self.block(node, style)
        outer = Block(style, True)
        outer.link = style.href
        wide = any(type(k) is not str and (k.style.grow or type(k.style.width) in (Pct, Calc)) for k in kids)
        just = style.justify or ""
        spread = just in ("space-between", "space-around", "space-evenly")
        ts = self._anon(style, "table", gaph=0.0, gapv=0.0, collapse=False,
                        width=Pct(100) if wide or spread else None,
                        ml=AUTO if just in ("center", "flex-end", "end", "right") else 0.0,
                        mr=AUTO if just == "center" else 0.0)
        table = Table(ts)
        table.rows.append((ts, ts))
        for i, k in enumerate(kids):
            kw = None if type(k) is str else k.style.width
            align = "start"
            if spread and len(kids) > 1:
                align = "wright" if i == len(kids) - 1 else "start" if not i else "wcenter"
            cs = self._anon(ts, "cell", valign="top", width=kw if type(kw) in (Pct, Calc) else None,
                            align=align if spread else ts.align)
            cell = Block(cs, True)
            cell.cell = True
            cell.row, cell.col = 0, i
            self.formats.append(cell)
            self.fill(cell, [k], cs)
            self.formats.pop()
            table.cells.append(cell)
            self.count += 1
        table.finish()
        outer.add(table)
        return outer

    # ------------------------------------------------------------ pictures and form parts
    def image(self, flow, node, st):
        a = node.attrs
        src = (a.get("src") or "").strip()
        alt = " ".join((a.get("alt") or "").split())[:300]
        w = st.width if type(st.width) is float else None
        h = st.height if type(st.height) is float else None
        pic = self.pictures.find(src) if src else None
        if (w is not None and w <= 2 and (h is None or h <= 2)) or (h is not None and h <= 2 and (w is None or w <= 2)) \
                or w == 0 or h == 0:
            return                                      # a counter that tells the sender you looked
        box = Image(st, pic, alt)
        box.link = st.href
        thin = (w is not None and w < 8) or (h is not None and h < 8)
        box.tiny = thin or not (alt or w or h or (pic is not None and pic.width)
                                or type(st.width) in (Pct, Calc))
        if pic is None or not pic.width:
            if pic is None and st.width is None and st.height is None:
                if alt:
                    if st.display in ("block", "table") or st.side:
                        b = Block(anonymous(st, "block"))
                        b.link = st.href
                        self.fill(b, [alt], b.style)
                        flow.block(b)
                    else:
                        flow.text(alt, st)
                return
        self.count += 1
        self.shown += 1
        if self.shown > MAX_PICTURES:
            self.cut = True
            return
        if st.side:
            self._float(box)
            flow.block(box)
        elif st.display in ("block", "table", "item", "flex"):
            flow.block(box)
        else:
            flow.atom(box, st)

    def control(self, flow, node, st):
        """Form fields only look like themselves; nothing can be typed or sent."""
        a, tag = node.attrs, node.tag
        kind = (a.get("type") or "text").lower() if tag == "input" else tag
        if kind == "hidden":
            return
        if kind == "image":
            node.attrs.setdefault("alt", a.get("value", ""))
            self.image(flow, node, st)
            return
        if kind in ("checkbox", "radio"):
            on = "checked" in a
            flow.text({("checkbox", True): "☑", ("checkbox", False): "☐", ("radio", True): "◉",
                       ("radio", False): "○"}[kind, on], anonymous(st, "inline"))
            return
        if kind in ("submit", "reset", "button"):
            text = a.get("value") or {"submit": "Submit", "reset": "Reset"}.get(kind, "")
        elif tag == "select":
            opts = [k for k in _walk(node) if k.tag == "option"]
            pick = next((o for o in opts if "selected" in o.attrs), opts[0] if opts else None)
            text = (" ".join(pick.text().split())[:80] if pick else "") + " ▾"
        elif tag == "textarea":
            text = node.text()[:5000]
        else:
            text = a.get("value") or a.get("placeholder") or ""
        more = {}
        if st.width is None and kind not in ("submit", "reset", "button", "select"):
            more["width"] = 170.0 if tag == "input" else 260.0
        if tag == "textarea":
            more["white"] = "pre-wrap"
        s = type(st).__new__(type(st))
        s.__dict__.update({k: v for k, v in st.__dict__.items() if k != "_pass"})
        s.__dict__.update(more)
        if s.display == "none":
            return
        box = Block(s, True)
        self.formats.append(box)
        self.fill(box, [text or STRUT], s)
        self.formats.pop()
        self.count += 1
        if s.display in BLOCKS or s.side:
            self._float(box)
            flow.block(box)
        else:
            flow.atom(box, s)

    # ------------------------------------------------------------ tables
    def table(self, kids, style):
        table = Table(style)
        table.link = style.href
        parts = {"head": [], "section": [], "foot": []}
        loose = []

        def put_loose():
            if loose:
                parts["section"].append((style, list(loose)))
                loose.clear()
        for k in kids:
            if type(k) is str:
                if k.strip():
                    loose.append(k)
                continue
            st = k.style
            if k.tag in ("col", "colgroup"):
                self._cols(table, k)
                continue
            if st is None or st.display == "none" or k.tag in HIDDEN:
                continue
            d = st.display
            if d == "caption":
                c = self.block(k, st, bfc=True)
                table.captions.append(c)
            elif d in ("head", "section", "foot"):
                put_loose()
                parts[d].append((st, k.kids))
            else:
                loose.append(k)
        put_loose()
        for d in ("head", "section", "foot"):
            for st, rows in parts[d]:
                self._section(table, st, rows)
        table.finish()
        return table

    def _cols(self, table, node):
        for c in (node.kids if node.tag == "colgroup" and node.kids else [node]):
            if type(c) is str:
                continue
            try:
                many = max(1, min(100, int(c.attrs.get("span", "1"))))
            except ValueError:
                many = 1
            w = c.style.width if c.style is not None else None
            if w is None and "width" in c.attrs:
                from .css import _dim
                w = _dim(c.attrs["width"]) or None
            if len(table.col_specs) < 1000:
                table.col_specs += [w if w is not AUTO else None] * many

    def _section(self, table, st, kids):
        first = len(table.rows)
        taken = {}                                      # column -> the first row below the tall cell that stands in it
        loose = []

        def put_loose():
            if loose:
                self._row(table, self._anon(st, "row", valign="middle"), st, list(loose), taken)
                loose.clear()
        for k in kids:
            if type(k) is str:
                if k.strip():
                    loose.append(k)
                continue
            ks = k.style
            if ks is None or ks.display == "none" or k.tag in HIDDEN:
                continue
            if ks.display == "row":
                put_loose()
                self._row(table, ks, st, k.kids, taken)
            else:
                loose.append(k)
        put_loose()
        end = len(table.rows)
        if end > first:
            table.groups.append((first, end, st))
            for c in table.cells:
                if c.row >= first and c.row + c.rows > end:
                    c.rows = end - c.row

    def _row(self, table, style, section, kids, taken):
        if len(table.rows) > 20_000:
            return
        row = len(table.rows)
        table.rows.append((style, section))
        col = 0
        loose = []

        def put(node, st, inner):
            nonlocal col
            while taken.get(col, 0) > row:
                col += 1
            if col >= MAX_COLUMNS:
                return
            cell = Block(st, True)
            cell.cell = True
            cell.link = st.href
            cell.row, cell.col = row, col
            if node is not None:
                cell.cols = _span(node.attrs.get("colspan"), min(MAX_SPAN, MAX_COLUMNS - col))
                cell.rows = _span(node.attrs.get("rowspan"), 1000)
                if cell.rows > 1:
                    for c in range(col, col + cell.cols):
                        taken[c] = row + cell.rows
            self.formats.append(cell)
            self.fill(cell, inner, st)
            self.formats.pop()
            table.cells.append(cell)
            self.count += 1
            col += cell.cols

        def put_loose():
            if loose:
                put(None, self._anon(style, "cell", valign="baseline"), list(loose))
                loose.clear()
        for k in kids:
            if type(k) is str:
                if k.strip():
                    loose.append(k)
                continue
            ks = k.style
            if ks is None or ks.display == "none" or k.tag in HIDDEN:
                continue
            if ks.display == "cell":
                put_loose()
                put(k, ks, k.kids)
            else:
                loose.append(k)
        put_loose()


def _span(v, top):
    m = re.match(r"\s*\+?(\d{1,6})", v or "")
    return max(1, min(top, int(m.group(1)))) if m else 1


def _walk(node):
    for k in node.kids:
        if isinstance(k, Node):
            yield k
            yield from _walk(k)
