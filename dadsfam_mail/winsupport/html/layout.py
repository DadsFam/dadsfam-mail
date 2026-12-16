"""Boxes, and where they go.

A box knows its style, lays itself out for a width it is given and remembers the answer, so a resize
only does again what really changed. All sizes are CSS pixels. x and y are measured from the parent's
top left corner. Text is set by Pango: one Pango layout holds a whole paragraph, with pictures and
inline blocks as holes in it, so line breaking, kerning, emoji and right-to-left text are right.
"""
import math
import sys
import time
from bisect import bisect_left

import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango  # noqa: E402

from .css import AUTO, BASE_FONT, Calc, Factor, Pct  # noqa: E402

PU = Pango.SCALE
HOLE = "\ufffc"                # a picture or an inline block stands here
STRUT = "\u200b"               # no width, but as high as the paragraph's own letters
GLUE = "\u2060"                # room for an inline element's padding; never breaks the line
NEWLINE = "\u2028"
NEWPARA = "\u2029"             # the same, and the next line finds out for itself which way it reads
HUGE = 1 << 30
LONG_WORD = 360.0              # wider words (web addresses) are broken rather than pushing the mail sideways
LONG_LINE = 640.0              # and so are longer lines that asked not to be
if sys.getrecursionlimit() < 6000:
    sys.setrecursionlimit(6000)


class TooSlow(Exception):
    """The mail is too big or too odd to lay out in a reasonable time."""


def resolve(v, base):
    """A length that may depend on the space around it -> pixels, or None for auto."""
    if v is None or v is AUTO:
        return None
    t = type(v)
    if t is Pct:
        return None if base is None else base * v / 100
    if t is Calc:
        return None if base is None else max(0.0, v.px + v.pct * base / 100)
    return v


def edge(v, base):
    return resolve(v, base or 0) or 0.0


if sys.platform == "win32":
    # names that mail uses, in the fonts that Windows has
    _SAME = {"helvetica": "Arial", "helvetica neue": "Arial", "helveticaneue": "Arial", "times": "Times New Roman",
             "courier": "Courier New", "-apple-system": "Segoe UI", "blinkmacsystemfont": "Segoe UI",
             "system-ui": "Segoe UI", "ui-sans-serif": "Segoe UI", "sans-serif": "Arial", "sans": "Arial",
             "serif": "Times New Roman", "monospace": "Consolas, Courier New", "ui-monospace": "Consolas, Courier New",
             "menlo": "Consolas", "monaco": "Consolas", "sfmono-regular": "Consolas", "sf mono": "Consolas",
             "cursive": "Comic Sans MS", "fantasy": "Impact", "lucida grande": "Lucida Sans Unicode",
             "palatino": "Palatino Linotype", "aptos": "Segoe UI", "aptos_embeddedfont": "Segoe UI"}
    # Pango has fonts of its own for these names, but not the ones browsers take
    _GENERAL = {"sans-serif", "sans", "serif", "monospace", "cursive", "fantasy", "system-ui"}
    _KNOWN = set()
    # Pango on Windows only looks for a letter in the fonts we name. These come with Windows 10 and 11, and together
    # they have every script there is: symbols, Chinese, Japanese, Korean, the languages of India, Thai, Ethiopic...
    _ALSO = ("Segoe UI, Segoe UI Symbol, Microsoft YaHei, Yu Gothic, Malgun Gothic, Microsoft JhengHei, Nirmala UI, "
             "Leelawadee UI, Ebrima, Gadugi, Sylfaen, Myanmar Text, Mongolian Baiti, Microsoft Himalaya, MV Boli, "
             "Javanese Text, Segoe UI Historic, Cambria Math")
else:
    _SAME = {"-apple-system": "system-ui", "blinkmacsystemfont": "system-ui", "ui-sans-serif": "sans-serif",
             "ui-monospace": "monospace"}
    _GENERAL = set()
    _ALSO = ""                      # fontconfig finds the rest by itself
    # and it has look-alikes for these
    _KNOWN = {"sans-serif", "sans", "serif", "monospace", "cursive", "fantasy", "system-ui", "arial", "helvetica",
              "times", "times new roman", "courier", "courier new", "calibri", "cambria"}


class Context:
    """The fonts and the clock used while laying out."""

    def __init__(self, pango, seconds=2.0):
        self.ltr = pango
        self.rtl = None
        self.metrics = {}
        self.descs = {}
        self.until = time.monotonic() + seconds
        self.names = {}
        self.have = None                # the fonts on this computer

    def again(self, seconds=2.0):
        self.until = time.monotonic() + seconds

    def check(self):
        if time.monotonic() > self.until:
            raise TooSlow()

    def context(self, rtl):
        if not rtl:
            return self.ltr
        if self.rtl is None:
            c = self.ltr.get_font_map().create_context()
            c.set_font_description(self.ltr.get_font_description())
            c.set_language(self.ltr.get_language())
            c.set_round_glyph_positions(self.ltr.get_round_glyph_positions())
            try:
                from gi.repository import PangoCairo
                PangoCairo.context_set_font_options(c, PangoCairo.context_get_font_options(self.ltr))
                PangoCairo.context_set_resolution(c, PangoCairo.context_get_resolution(self.ltr))
            except Exception:
                pass
            c.set_base_dir(Pango.Direction.RTL)
            self.rtl = c
        return self.rtl

    def family(self, names):
        """Only the fonts that exist here. An unknown name would hide the next ones in the list."""
        got = self.names.get(names)
        if got is None:
            if self.have is None:
                self.have = {f.get_name().lower() for f in self.ltr.get_font_map().list_families()}
            out = (self._here(names) or self._here(BASE_FONT)) + self._here(_ALSO)
            # without spaces: on Windows Pango takes a space after a comma for a part of the name
            got = self.names[names] = ",".join(dict.fromkeys(out)) or "Sans"
        return got

    def _here(self, names):
        out = []
        for n in names.split(", "):
            low = n.lower()
            if low in _SAME and (low in _GENERAL or low not in self.have):
                n = _SAME[low]
            out += [k for k in n.split(", ") if k.lower() in self.have or k.lower() in _KNOWN]
        return out

    def desc(self, st):
        key = (st.family, st.size, st.weight, st.italic, st.caps)
        d = self.descs.get(key)
        if d is None:
            d = Pango.FontDescription.new()
            d.set_family(self.family(st.family))
            d.set_absolute_size(max(1.0, st.size) * PU)
            d.set_weight(_weight(st.weight))
            d.set_style(Pango.Style.ITALIC if st.italic else Pango.Style.NORMAL)
            if st.caps:
                d.set_variant(Pango.Variant.SMALL_CAPS)
            self.descs[key] = d
        return d

    def font(self, st):
        """(ascent, descent, normal line height) of an element's letters, in pixels."""
        key = (st.family, st.weight, st.italic)
        m = self.metrics.get(key)
        if m is None:
            d = Pango.FontDescription.new()
            d.set_family(self.family(st.family))
            d.set_absolute_size(100 * PU)
            d.set_weight(_weight(st.weight))
            d.set_style(Pango.Style.ITALIC if st.italic else Pango.Style.NORMAL)
            fm = self.ltr.get_metrics(d, None)
            a, b, h = fm.get_ascent() / PU, fm.get_descent() / PU, fm.get_height() / PU
            if a <= 0:
                a, b = 80.0, 20.0
            m = self.metrics[key] = (a / 100, b / 100, max(h, a + b) / 100)
        s = st.size
        a, b = round(m[0] * s), round(m[1] * s)
        return a, b, a + b + max(0, round((m[2] - m[0] - m[1]) * s))

    def line_height(self, st):
        lh = st.lh
        if lh is None:
            return self.font(st)[2]
        if type(lh) is Factor:
            return lh * st.size
        return float(lh)


_WEIGHTS = (100, 200, 300, 350, 380, 400, 500, 600, 700, 800, 900, 1000)


def _weight(w):
    """The closest weight that Pango has a name for. It takes no others, and mail has 450 and 550 too."""
    return Pango.Weight(min(_WEIGHTS, key=lambda k: abs(k - w)))


# ---------------------------------------------------------------- margins that melt together
def melt(a, b):
    return (a[0] if a[0] > b[0] else b[0], a[1] if a[1] < b[1] else b[1])


def margin(v):
    return (v, 0.0) if v >= 0 else (0.0, v)


NO_MARGIN = (0.0, 0.0)


class Space:
    """The boxes that float at the left and right of one block formatting context."""

    def __init__(self):
        self.items = []                 # (side, left, right, top, bottom)

    def free(self, y, x0, x1, h=1.0):
        """The free stretch between x0 and x1 in the strip from y to y+h."""
        for side, left, right, top, bottom in self.items:
            if top < y + h and bottom > y + 0.01:
                if side == "left":
                    x0 = max(x0, right)
                else:
                    x1 = min(x1, left)
        return x0, x1

    def next_edge(self, y):
        later = [b for _, _, _, _, b in self.items if b > y + 0.01]
        return min(later) if later else None

    def place(self, side, w, h, y, x0, x1):
        for _, _, _, top, _ in self.items:
            y = max(y, top)
        for _ in range(200):
            a, b = self.free(y, x0, x1, max(1.0, h))
            if b - a >= w - 0.01 or (a <= x0 and b >= x1):
                break
            nxt = self.next_edge(y)
            if nxt is None:
                break
            y = nxt
        x = a if side == "left" else max(a, b - w)
        self.items.append((side, x, x + w, y, y + h))
        return x, y

    def below(self, side, y):
        for s, _, _, _, bottom in self.items:
            if side == "both" or s == side:
                y = max(y, bottom)
        return y

    def bottom(self):
        return max((i[4] for i in self.items), default=0.0)


# ---------------------------------------------------------------- boxes
class Box:
    __slots__ = ("style", "up", "x", "y", "w", "h", "mtop", "mbot", "through", "link", "_mm", "laid", "shade")
    kind = "box"

    def __init__(self, style):
        self.style = style
        self.up = None
        self.x = self.y = self.w = self.h = 0.0
        self.mtop = self.mbot = NO_MARGIN
        self.through = False
        self.link = None
        self.shade = None               # stands in for a background picture that isn't shown
        self._mm = None
        self.laid = None

    def dirty(self):
        b = self
        while b is not None:
            b._mm = None
            b.laid = None
            b = b.up

    def edges(self, base):
        """Border and padding together: (top, right, bottom, left)."""
        s = self.style
        if not s.edges:
            return 0.0, 0.0, 0.0, 0.0
        return (s.bt + edge(s.pt, base), s.br + edge(s.pr, base), s.bb + edge(s.pb, base), s.bl + edge(s.pl, base))

    def sides(self, base):
        s = self.style
        return (resolve(s.ml, base) or 0.0, resolve(s.mr, base) or 0.0)

    def clamp(self, w, base, extra):
        """min-width and max-width, for a border-box width w."""
        s = self.style
        if s.maxw is not None:
            m = resolve(s.maxw, base)
            if m is not None:
                w = min(w, m if s.box == "border" else m + extra)
        if s.minw is not None:
            m = resolve(s.minw, base)
            if m is not None:
                w = max(w, m if s.box == "border" else m + extra)
        return max(w, extra)

    def put_sideways(self, avail, rtl, align):
        """Where a block of width self.w goes in its container: margins, centring, align=..."""
        s = self.style
        w = self.w
        ml, mr = self.sides(avail)
        left, right = s.ml is AUTO, s.mr is AUTO
        if left and right:
            return max(0.0, (avail - w) / 2) if w < avail else 0.0
        if left:
            return max(0.0, avail - w - mr)
        if right:
            return ml
        if align == "wcenter":
            return max(0.0, (avail - w - ml - mr) / 2) + ml
        if align == "wright" or (rtl and align != "wleft"):
            return max(ml, avail - w - mr) if w <= avail else ml
        return ml


class Block(Box):
    """A block with blocks or lines in it. Cells, list items, inline blocks and floats are blocks too."""
    __slots__ = ("kids", "bfc", "floats", "marker", "marker_lay", "row", "col", "rows", "cols", "dy", "cell",
                 "edge_cache")
    kind = "block"

    def __init__(self, style, bfc=False):
        super().__init__(style)
        self.kids = []
        self.bfc = bfc or style.overflow is not None
        self.floats = False             # something floats in this formatting context
        self.marker = None              # what stands in front of a list item, and its Pango layout
        self.marker_lay = None
        self.row = self.col = 0
        self.rows = self.cols = 1
        self.dy = 0.0
        self.cell = False
        self.edge_cache = None

    def add(self, box):
        box.up = self
        self.kids.append(box)

    def sides(self, base):
        return (0.0, 0.0) if self.cell else Box.sides(self, base)

    def edges(self, base):
        if self.edge_cache is not None:          # a cell in a table whose borders are shared
            s = self.style
            t, r, b, le = self.edge_cache
            return (t + edge(s.pt, base), r + edge(s.pr, base), b + edge(s.pb, base), le + edge(s.pl, base))
        return Box.edges(self, base)

    # ------------------------------------------------------------ how wide would it like to be
    def inner(self, cx):
        """(narrowest, widest) of what is inside, without its own edges."""
        mn = mx = 0.0
        fl = flmin = 0.0
        for k in self.kids:
            a, b = k.minmax(cx)
            mn = max(mn, a)
            if k.style.side and k.kind != "lines":
                fl += b
                flmin = max(flmin, a)
            else:
                if fl and not (k.kind == "lines" or k.kind == "table"):
                    mx = max(mx, fl)
                    fl = 0.0
                mx = max(mx, b + fl)
        return max(mn, flmin), max(mx, fl, mn)

    def minmax(self, cx):
        if self._mm is None:
            cx.check()
            s = self.style
            t, r, b, le = self.edges(None)
            extra = r + le
            w = s.width if type(s.width) is float else None
            if w is not None and not self.cell:
                w = w if s.box == "border" else w + extra
                mn = mx = max(w, extra)
                if s.side is None and s.display == "block" and type(s.maxw) is Pct:
                    mn = min(mn, max(self.inner(cx)[0] + extra, 0))
            else:
                mn, mx = self.inner(cx)
                mn += extra
                mx += extra
            if type(s.maxw) is float:
                m = s.maxw if s.box == "border" else s.maxw + extra
                mn, mx = min(mn, m), min(mx, m)
            if type(s.minw) is float:
                m = s.minw if s.box == "border" else s.minw + extra
                mn, mx = max(mn, m), max(mx, m)
            ml, mr = self.sides(None)
            self._mm = (max(0.0, mn + ml + mr), max(0.0, mx + ml + mr))
        return self._mm

    # ------------------------------------------------------------ layout
    def width_for(self, cx, avail, shrink=False):
        s = self.style
        t, r, b, le = self.edges(avail)
        ml, mr = self.sides(avail)
        w = resolve(s.width, avail)
        if w is not None:
            w = w if s.box == "border" else w + r + le
        elif shrink:
            mn, mx = self.minmax(cx)
            w = min(max(mn - ml - mr, avail - ml - mr), mx - ml - mr)
        else:
            w = avail - ml - mr
        return self.clamp(max(0.0, w), avail, r + le)

    def layout(self, cx, avail, shrink=False, space=None, sx=0.0, sy=0.0, width=None):
        """Lay out for a container that is avail wide. width: the border box is exactly this wide (cells)."""
        key = (avail, shrink, width)
        if self.laid == key and space is None:
            return
        cx.check()
        s = self.style
        t, r, b, le = self.edges(avail)
        w = width if width is not None else self.width_for(cx, avail, shrink)
        self.w = w
        cw = max(0.0, w - le - r)
        own = self.bfc or self.cell             # margins and floats inside stay inside
        if own:
            space = Space() if self.floats else None
            sx = sy = 0.0
        else:
            sx, sy = sx + le, sy + t
        top_open = not own and not t
        fixed = resolve(s.height, None)
        if fixed is not None and s.box == "border":
            fixed = max(0.0, fixed - t - b)
        bottom_open = not own and not b and fixed is None and not resolve(s.minh, None)
        h, mtop, mbot, solid = self._flow(cx, cw, le, t, top_open, bottom_open, space, sx, sy)
        if own and space is not None:
            h = max(h, space.bottom())
        if self.marker is not None:
            if self.marker_lay is None:
                lay = Pango.Layout.new(cx.context(s.rtl))
                lay.set_font_description(cx.desc(s))
                lay.set_text(self.marker, -1)
                self.marker_lay = (lay, lay.get_size()[0] / PU, lay.get_baseline() / PU)
            if not solid:
                h = max(h, cx.line_height(s))
                solid = True
        if fixed is not None and not self.cell:
            h = max(h, fixed) if s.overflow != "hidden" else fixed
        if s.minh is not None:
            m = resolve(s.minh, None)
            if m is not None:
                h = max(h, m if s.box != "border" else m - t - b)
        if s.maxh is not None and s.overflow:
            m = resolve(s.maxh, None)
            if m is not None:
                h = min(h, m)
        self.h = h + t + b
        mt, mb = margin(resolve(s.mt, avail) or 0.0), margin(resolve(s.mb, avail) or 0.0)
        self.through = not own and not solid and self.h <= 0
        if self.through:
            self.mtop = melt(melt(mt, mb), melt(mtop, mbot))
            self.mbot = NO_MARGIN
        else:
            self.mtop = melt(mt, mtop) if top_open else mt
            self.mbot = melt(mb, mbot) if bottom_open else mb
        self.laid = key if space is None or own else None

    def _flow(self, cx, cw, left, top, top_open, bottom_open, space, sx, sy):
        """Stack the children. Returns (height, margin leaving at the top, ... at the bottom, anything there?)."""
        y = 0.0
        pend = NO_MARGIN
        mtop = NO_MARGIN
        first = True
        s = self.style
        rtl, align = s.rtl, s.align
        for k in self.kids:
            ks = k.style
            kind = k.kind
            if ks.side and kind != "lines":
                if space is None:
                    space = Space()                # can't happen unless floats weren't announced
                at = y + (0.0 if first and top_open else pend[0] + pend[1])
                if ks.clear:
                    at = max(at, space.below(ks.clear, 0.0) - sy)
                k.layout(cx, cw, shrink=True)
                ml, mr = k.sides(cw)
                mt, mb = k.mtop[0] + k.mtop[1], k.mbot[0] + k.mbot[1]
                fx, fy = space.place(ks.side, k.w + ml + mr, k.h + mt + mb, sy + at, sx, sx + cw)
                k.x, k.y = left + fx - sx + ml, top + fy - sy + mt
                continue
            if kind == "lines":
                busy = space is not None and space.items
                at = y if first and top_open else y + pend[0] + pend[1]
                k.layout(cx, cw, space if busy else None, sx, sy + at)
                if k.through:
                    continue
                if first:
                    mtop = pend
                    y = 0.0 if top_open else pend[0] + pend[1]
                    first = False
                else:
                    y += pend[0] + pend[1]
                if k.clear and space is not None and space.items:
                    y = max(y, space.below(k.clear, sy + y) - sy)
                k.x, k.y = left, top + y
                y += k.h
                pend = NO_MARGIN
                continue
            # a block
            guess = y if first and top_open else y + pend[0] + pend[1]
            if ks.clear and space is not None and space.items:
                under = space.below(ks.clear, 0.0) - sy
                if under > guess:
                    y, pend, guess = under, NO_MARGIN, under
                    first = False
            shift = 0.0
            if kind == "block" and not k.bfc:
                k.layout(cx, cw, space=space, sx=sx, sy=sy + guess) if space is not None else k.layout(cx, cw)
                k.x = left + k.put_sideways(cw, rtl, align)
            else:
                room = cw
                if space is not None and space.items:
                    # a table or another closed box stands beside a float if it fits, else below it
                    for _ in range(60):
                        a, b = space.free(sy + guess + shift, sx, sx + cw, 4.0)
                        room = b - a
                        need = k.minmax(cx)[0] if resolve(ks.width, cw) is None else min(
                            max(resolve(ks.width, cw), 0.0), cw)
                        if room >= need - 0.5 or room >= cw - 0.5:
                            break
                        nxt = space.next_edge(sy + guess + shift)
                        if nxt is None:
                            break
                        shift = nxt - sy - guess
                    a, b = space.free(sy + guess + shift, sx, sx + cw, 4.0)
                    k.layout(cx, room if resolve(ks.width, cw) is None else cw)
                    k.x = left + (a - sx) + k.put_sideways(max(room, k.w), rtl, align)
                else:
                    k.layout(cx, cw)
                    k.x = left + k.put_sideways(cw, rtl, align)
            if k.through:
                pend = melt(pend, k.mtop)
                k.y = top + y
                continue
            m = melt(pend, k.mtop)
            if first:
                mtop = m
                y = 0.0 if top_open else m[0] + m[1]
                first = False
            else:
                y += m[0] + m[1]
            if shift:
                y = max(y, guess + shift)
            k.y = top + y
            y += k.h
            pend = k.mbot
        if first:                              # nothing solid inside
            if top_open and bottom_open:
                return 0.0, pend, NO_MARGIN, False
            return (0.0 if top_open else max(0.0, pend[0] + pend[1])), (pend if top_open else NO_MARGIN), \
                NO_MARGIN, not top_open and pend != NO_MARGIN
        if bottom_open:
            return y, mtop, pend, True
        return max(0.0, y + pend[0] + pend[1]), mtop, NO_MARGIN, True

    def first_base(self, cx):
        """Distance from the top to the first line's baseline, or None."""
        for k in self.kids:
            if k.style.side and k.kind != "lines":
                continue
            b = k.first_base(cx)
            if b is not None:
                return k.y + self.dy + b
        return None

    def last_base(self, cx):
        for k in reversed(self.kids):
            if k.style.side and k.kind != "lines":
                continue
            b = k.last_base(cx)
            if b is not None:
                return k.y + self.dy + b
        return None


class Rule(Box):
    """A block of its own size with nothing in it (<hr>)."""
    __slots__ = ()
    kind = "rule"

    def minmax(self, cx):
        s = self.style
        w = s.width if type(s.width) is float else 0.0
        return w, w

    def layout(self, cx, avail, **_):
        s = self.style
        w = resolve(s.width, avail)
        ml, mr = self.sides(avail)
        self.w = self.clamp(min(w if w is not None else avail - ml - mr, HUGE), avail, 0.0)
        self.h = (resolve(s.height, None) or 0.0) + s.bt + s.bb + edge(s.pt, avail) + edge(s.pb, avail)
        self.mtop, self.mbot = margin(resolve(s.mt, avail) or 0.0), margin(resolve(s.mb, avail) or 0.0)

    def first_base(self, cx):
        return None

    last_base = first_base


class Image(Box):
    """A picture, with its place kept while it is loading or when it isn't allowed."""
    __slots__ = ("pic", "alt", "alt_lay", "shown", "tiny")
    kind = "image"

    def __init__(self, style, pic, alt=""):
        super().__init__(style)
        self.pic = pic
        self.alt = alt
        self.alt_lay = None
        self.tiny = False

    def size(self, cx, avail):
        """The picture's own size (without edges) in a container that is avail wide."""
        s = self.style
        pic = self.pic
        nw, nh = (pic.width, pic.height) if pic is not None and pic.width else (None, None)
        w, h = resolve(s.width, avail), resolve(s.height, None)
        if w is None and h is None:
            if nw:
                w, h = float(nw), float(nh)
            else:
                w, h = self._alt_size(cx, avail)
        elif h is None:
            h = w * nh / nw if nw else self._alt_size(cx, w)[1]
        elif w is None:
            w = h * nw / nh if nw else max(h, min(self._alt_size(cx, avail)[0], 300.0))
        t, r, b, le = self.edges(avail)
        extra = r + le
        if s.box == "border":
            w, h = max(0.0, w - (extra if resolve(s.width, avail) is not None else 0)), max(0.0, h)
        if s.maxw is not None:
            m = resolve(s.maxw, avail)
            if m is not None and type(s.maxw) is Pct:
                m -= extra
            if m is not None and w > m >= 0:
                h = h * m / w if w else h
                w = m
        if s.minw is not None:
            m = resolve(s.minw, avail)
            if m is not None and w < m:
                h = h * m / w if w and resolve(s.height, None) is None else h
                w = m
        if s.maxh is not None:
            m = resolve(s.maxh, None)
            if m is not None and h > m:
                if resolve(s.width, avail) is None:
                    w = w * m / h
                h = m
        if s.minh is not None:
            m = resolve(s.minh, None)
            if m is not None and h < m:
                h = m
        return w, h

    def _alt_size(self, cx, avail):
        if self.tiny:
            return 0.0, 0.0
        if not self.alt:
            return 24.0, 24.0
        lay = self.alt_text(cx)
        lay.set_width(-1 if avail is None else int(max(1.0, min(avail, 4000.0) - 12) * PU))
        a, b = lay.get_size()
        return a / PU + 14, b / PU + 8

    def alt_text(self, cx):
        if self.alt_lay is None:
            lay = Pango.Layout.new(cx.context(self.style.rtl))
            lay.set_font_description(cx.desc(self.style))
            lay.set_text(self.alt, -1)
            lay.set_wrap(Pango.WrapMode.WORD_CHAR)
            lay.set_alignment(Pango.Alignment.CENTER)
            self.alt_lay = lay
        return self.alt_lay

    def minmax(self, cx):
        if self._mm is None:
            s = self.style
            t, r, b, le = self.edges(None)
            ml, mr = self.sides(None)
            extra = r + le + ml + mr
            if type(s.width) in (Pct, Calc):
                nw = self.pic.width if self.pic is not None and self.pic.width else 0
                own = min(float(nw), s.maxw) if type(s.maxw) is float else float(nw)
                mn, mx = 0.0, own
            else:
                mx = self.size(cx, None)[0]
                # our own "never wider than the window" lets a big picture shrink, but not to nothing
                mn = min(mx, 240.0) if type(s.maxw) is Pct else mx
            self._mm = (mn + extra, mx + extra)
        return self._mm

    def layout(self, cx, avail, shrink=False, **_):
        s = self.style
        w, h = self.size(cx, avail)
        t, r, b, le = self.edges(avail)
        self.w, self.h = w + r + le, h + t + b
        self.mtop, self.mbot = margin(resolve(s.mt, avail) or 0.0), margin(resolve(s.mb, avail) or 0.0)
        self.through = False

    def first_base(self, cx):
        return None

    last_base = first_base


# ---------------------------------------------------------------- lines of text
class Piece:
    """Part of a paragraph that has one width: usually all of it, more when text runs around a float."""
    __slots__ = ("lay", "x", "y", "start", "end", "_lines")

    def __init__(self, lay, x, y, start, end):
        self.lay, self.x, self.y, self.start, self.end = lay, x, y, start, end
        self._lines = None

    def lines(self):
        """[(top, bottom, baseline, first byte, last byte, left, right, LayoutLine)], from the paragraph's corner."""
        if self._lines is None:
            out = []
            it = self.lay.get_iter()
            while True:
                ln = it.get_line_readonly()
                r = it.get_line_extents()[1]
                out.append((self.y + r.y / PU, self.y + (r.y + r.height) / PU, self.y + it.get_baseline() / PU,
                            self.start + ln.start_index, self.start + ln.start_index + ln.length,
                            self.x + r.x / PU, self.x + (r.x + r.width) / PU, ln))
                if not it.next_line():
                    break
            self._lines = out
        return self._lines


class Atom:
    """An inline block or picture inside a line."""
    __slots__ = ("at", "box", "style", "shape", "dx", "dy")

    def __init__(self, at, box, style):
        self.at, self.box, self.style = at, box, style
        self.shape = None
        self.dx = self.dy = 0.0


_ALIGN = {"left": Pango.Alignment.LEFT, "right": Pango.Alignment.RIGHT, "center": Pango.Alignment.CENTER,
          "wleft": Pango.Alignment.LEFT, "wright": Pango.Alignment.RIGHT, "wcenter": Pango.Alignment.CENTER}


def alignment(style):
    a = style.align
    if a == "end":
        a = "left" if style.rtl else "right"
    elif a in ("start", "justify"):
        a = "right" if style.rtl else "left"
    return _ALIGN.get(a, Pango.Alignment.LEFT)


def _attr(al, a, start, end):
    a.start_index = start
    a.end_index = end
    al.insert(a)


class Lines(Box):
    """One paragraph: text in several looks, with pictures and inline blocks in it."""
    __slots__ = ("text", "data", "runs", "spans", "atoms", "pieces", "order", "nowrap", "spacers", "auto_dir", "sure",
                 "clear", "even", "loose", "ground", "goes_on")
    kind = "lines"

    def __init__(self, style, text, data, runs, spans, atoms, spacers):
        super().__init__(style)
        self.text = text
        self.data = data                # the same in UTF-8; Pango counts in bytes
        self.runs = runs                # [first byte, last byte, style]
        self.spans = spans              # inline elements with a background, border or padding: [first, last, style]
        self.atoms = atoms
        self.spacers = spacers          # [byte, width]
        self.pieces = []
        self.order = 0
        self.nowrap = all(r[2].white == "nowrap" for r in runs) if runs else False
        self.auto_dir = False
        self.sure = None                # a Pango layout made while measuring, ready to use
        self.even = None                # (line height, drop), see _one_size
        self.loose = max((r[2].spacing for r in runs), default=0.0)
        self.clear = None
        self.goes_on = False            # the paragraph before was cut off for being too long, and this is the rest
        self.ground = None              # the colour these words stand on, when it isn't the paper
        for a in atoms:
            a.box.up = self

    # ------------------------------------------------------------ Pango
    def make(self, cx, start=0, end=None, small=False):
        """A Pango layout for a stretch of the paragraph. small: holes as narrow as they can be."""
        s = self.style
        end = len(self.data) if end is None else end
        lay = Pango.Layout.new(cx.context(s.rtl))
        whole = start == 0 and end == len(self.data)
        lay.set_text(self.text if whole else self.data[start:end].decode("utf-8", "replace"), -1)
        lay.set_auto_dir(self.auto_dir)
        al = Pango.AttrList.new()
        base = cx.desc(s)
        lay.set_font_description(base)
        strut = cx.line_height(s)
        if self.even is None:
            self.even = self._one_size(cx, strut)
        even = self.even[0]
        holes = [a.at - start for a in self.atoms if start <= a.at < end]
        if self.spacers:
            holes += [at - start for at, _ in self.spacers if start <= at < end]
            holes.sort()
        for a, b, rs in self.runs:
            a, b = max(a, start) - start, min(b, end) - start
            if a >= b:
                continue
            d = cx.desc(rs)
            if d is not base:
                _attr(al, Pango.attr_font_desc_new(d), a, b)
            lh = even or cx.line_height(rs)
            if rs.size < s.size and lh < strut:
                lh = strut
            lh = max(1, round(lh * PU))
            at = a
            for h in holes:                     # a picture has its own height
                if a <= h < b:
                    if h > at:
                        _attr(al, Pango.attr_line_height_new_absolute(lh), at, h)
                    at = h + 3
            if at < b:
                _attr(al, Pango.attr_line_height_new_absolute(lh), at, b)
            c = rs.color
            if rs.hidden or rs.size < 0.5:
                _attr(al, Pango.attr_foreground_alpha_new(1), a, b)
            elif c != s.color:
                _attr(al, Pango.attr_foreground_new(int(c[0] * 65535), int(c[1] * 65535), int(c[2] * 65535)), a, b)
                if c[3] < 1:
                    _attr(al, Pango.attr_foreground_alpha_new(max(1, int(c[3] * 65535))), a, b)
            if rs.under:
                _attr(al, Pango.attr_underline_new(Pango.Underline.SINGLE), a, b)
                u = rs.under
                if u != c:
                    _attr(al, Pango.attr_underline_color_new(int(u[0] * 65535), int(u[1] * 65535),
                                                             int(u[2] * 65535)), a, b)
            if rs.strike:
                _attr(al, Pango.attr_strikethrough_new(True), a, b)
            if rs.spacing:
                _attr(al, Pango.attr_letter_spacing_new(round(rs.spacing * PU)), a, b)
            v = rs.valign
            if v != "baseline" and rs.display == "inline":
                up = {"super": rs.size * 0.4, "sub": -rs.size * 0.2}.get(v)
                if up is None and type(v) is float:
                    up = v
                if up:
                    _attr(al, Pango.attr_rise_new(round(up * PU)), a, b)
            if rs.white == "nowrap" and not self.nowrap and b - a < 400:
                _attr(al, Pango.attr_allow_breaks_new(False), a, b)
        for at, w in self.spacers:
            if start <= at < end:
                r = Pango.Rectangle()
                r.x, r.y, r.width, r.height = 0, 0, max(0, round(w * PU)), 0
                _attr(al, Pango.attr_shape_new(r, r), at - start, at - start + 3)
        for a in self.atoms:
            if start <= a.at < end:
                x, y, w, h = a.shape
                if small:
                    w = min(w, a.box.minmax(cx)[0])
                r = Pango.Rectangle()
                r.x, r.y, r.width, r.height = 0, round(y * PU), max(0, math.ceil(w * PU)), max(0, round(h * PU))
                _attr(al, Pango.attr_shape_new(r, r), a.at - start, a.at - start + 3)
        if "\u00ad" not in self.text:
            _attr(al, Pango.attr_insert_hyphens_new(False), 0, end - start)
        lay.set_attributes(al)
        lay.set_alignment(alignment(s))
        if s.align == "justify":
            lay.set_justify(True)
        if s.indent and start == 0:
            lay.set_indent(round(s.indent * PU))
        return lay

    def _shapes(self, cx, avail):
        """Lay out the inline blocks and decide how each hangs on the line. True when something changed."""
        changed = False
        s = self.style
        up = down = None
        for a in self.atoms:
            b = a.box
            bs = b.style
            if avail is None:
                mn, mx = b.minmax(cx)
                shape = (0.0, -10.0, mx, 10.0)
            else:
                b.layout(cx, avail, shrink=True)
                ml, mr = b.sides(avail)
                mt, mb = b.mtop[0] + b.mtop[1], b.mbot[0] + b.mbot[1]
                w, h = b.w + ml + mr, b.h + mt + mb
                v = bs.valign
                if up is None:
                    asc, desc, _ = cx.font(s)
                    half = (cx.line_height(s) - asc - desc) / 2
                    up, down = asc + half, desc + half
                if v in ("top", "text-top"):
                    y = -up
                elif v in ("bottom", "text-bottom"):
                    y = down - h
                elif v == "middle":
                    y = -s.size * 0.25 - h / 2
                else:
                    base = None
                    if b.kind != "image" and not (b.kind == "block" and bs.overflow):
                        base = b.last_base(cx) if b.kind == "block" else b.first_base(cx)
                    y = -(mt + base) if base is not None else -h
                    if v == "super":
                        y -= s.size * 0.33
                    elif v == "sub":
                        y += s.size * 0.2
                    elif type(v) is float:
                        y -= v
                a.dx, a.dy = ml, mt
                shape = (0.0, y, w, h)
            if a.shape != shape:
                a.shape = shape
                changed = True
        return changed

    def minmax(self, cx):
        if self._mm is None:
            cx.check()
            if self.through:
                self._mm = (0.0, 0.0)
                return self._mm
            if self.atoms:
                for a in self.atoms:
                    a.shape = None
                self._shapes(cx, None)
                self.laid = None
            lay = self.make(cx)
            # the space after the last letter counts for the line breaks, but Pango leaves it out of the size
            loose = max(0.0, self.loose)
            mx = math.ceil(lay.get_size()[0] / PU + loose)
            if self.nowrap and mx > LONG_LINE:
                self.nowrap = False
            if self.nowrap:
                mn = mx
            else:
                if self.atoms:
                    lay = self.make(cx, small=True)
                lay.set_wrap(Pango.WrapMode.WORD)
                lay.set_width(0)
                mn = math.ceil(lay.get_size()[0] / PU + loose)
                if not self.atoms:
                    mn = min(mx, mn)
            if not self.atoms:
                self.sure = lay
                if not self.nowrap:
                    mn = min(mn, LONG_WORD)
            self._mm = (float(mn), float(max(mn, mx)))
        return self._mm

    def layout(self, cx, width, space=None, sx=0.0, sy=0.0):
        if self.through:
            self.w = width
            self.h = 0.0
            return
        if space is None and self.laid == width:
            return
        cx.check()
        self.w = width
        changed = self._shapes(cx, width) if self.atoms else False
        if space is not None:
            lo, hi = space.free(sy, sx, sx + width, HUGE)
            if hi - lo < width - 0.5:
                self._around(cx, width, space, sx, sy)
                self.laid = None
                return
        lay = self.sure
        if lay is None and len(self.pieces) == 1 and not changed and self.laid is not None:
            lay = self.pieces[0].lay
        if lay is None:
            lay = self.make(cx)
        self.sure = None
        self._fit(lay, width)
        x = min(0.0, self.style.indent)
        if x:
            lay.set_width(int((width - x) * PU))
        self.pieces = [Piece(lay, x, self.even[1], 0, len(self.data))]
        self.h = lay.get_size()[1] / PU
        self.laid = width
        if self.atoms:
            self._hang()

    def _one_size(self, cx, strut):
        """A paragraph wholly in another size than its own block: every line must hold both, on one baseline.
        Returns (line height, how far the letters go down), or zeros when sizes are mixed."""
        s = self.style
        if self.atoms:
            return 0.0, 0.0
        first = None
        for r in self.runs:
            rs = r[2]
            if rs is s or rs.size == s.size and rs.family == s.family and rs.lh == s.lh:
                return 0.0, 0.0
            k = (cx.font(rs)[:2], cx.line_height(rs))
            if first is not None and k != first:
                return 0.0, 0.0
            first = k
        if first is None:
            return 0.0, 0.0
        (c, d), lh = first
        a, b, _ = cx.font(s)
        up, own_up = a + (strut - a - b) / 2, c + (lh - c - d) / 2
        high = max(up, own_up) + max(strut - up, lh - own_up)
        return high, max(up, own_up) - own_up - (high - lh) / 2

    def _fit(self, lay, width):
        if self.nowrap:
            lay.set_width(-1)
            if lay.get_size()[0] / PU <= width:
                lay.set_width(int(width * PU))
            return
        lay.set_wrap(Pango.WrapMode.WORD_CHAR)
        lay.set_width(int(max(1.0, width + 0.02) * PU))

    def _around(self, cx, width, space, sx, sy):
        """Text beside floating boxes: every stretch of lines gets the width that is free there."""
        self.pieces = []
        start, y, n = 0, 0.0, len(self.data)
        line = cx.line_height(self.style)
        for _ in range(60):
            if start >= n:
                break
            lo, hi = space.free(sy + y, sx, sx + width, line)
            edge_y = space.next_edge(sy + y)
            if hi - lo < width - 0.5 and edge_y is not None and hi - lo < min(60.0, self.minmax(cx)[0]):
                y = edge_y - sy
                continue
            lay = self.make(cx, start)
            self._fit(lay, hi - lo)
            p = Piece(lay, lo - sx, y, start, n)
            if hi - lo < width - 0.5 and edge_y is not None:
                cut = None
                for top, bottom, _b, first, _l, _x0, _x1, _ln in p.lines():
                    if top > y and top >= edge_y - sy - 0.5:
                        cut = first
                        break
                if cut is not None and cut > start:
                    lay = self.make(cx, start, cut)
                    self._fit(lay, hi - lo)
                    p = Piece(lay, lo - sx, y, start, cut)
                    self.pieces.append(p)
                    start = cut
                    y += lay.get_size()[1] / PU
                    continue
            self.pieces.append(p)
            y += lay.get_size()[1] / PU
            start = n
        self.h = y
        if self.atoms:
            self._hang()

    def _hang(self):
        """Put the inline blocks where Pango left a hole for them."""
        for p in self.pieces:
            rows = None
            for a in self.atoms:
                if not p.start <= a.at < p.end:
                    continue
                if rows is None:
                    rows = p.lines()
                pos = p.lay.index_to_pos(a.at - p.start)
                base = next((r[2] for r in rows if r[3] <= a.at < r[4]), rows[-1][2])
                left = pos.x if pos.width >= 0 else pos.x + pos.width
                a.box.x = p.x + left / PU + a.dx
                a.box.y = base + a.shape[1] + a.dy

    def first_base(self, cx):
        if self.through or not self.pieces:
            return None
        return self.pieces[0].lines()[0][2]

    def last_base(self, cx):
        if self.through or not self.pieces:
            return None
        return self.pieces[-1].lines()[-1][2]


# ---------------------------------------------------------------- tables
class Column:
    __slots__ = ("min", "max", "kind", "value", "empty", "emin", "emax", "ekind", "evalue", "w")

    def __init__(self):
        self.min = self.max = 0.0
        self.kind, self.value = "auto", 0.0
        self.empty = True
        self.w = 0.0


class Table(Box):
    __slots__ = ("captions", "rows", "cells", "n", "cols", "xs", "ys", "col_specs", "fixed", "groups", "body_y",
                 "shared", "lost")
    kind = "table"

    def __init__(self, style):
        super().__init__(style)
        self.captions = []
        self.rows = []                  # (style of the row, style of its section)
        self.cells = []
        self.n = 0
        self.cols = []
        self.col_specs = []
        self.groups = []                # (first row, last row, style) of every <tbody>
        self.body_y = 0.0
        self.shared = style.collapse
        self.lost = None

    def finish(self):
        """After the last cell was added: drop columns in which no cell starts."""
        starts = sorted({c.col for c in self.cells})
        self.n = len(starts)
        for c in self.cells:
            last = c.col + c.cols
            c.col = bisect_left(starts, c.col)
            c.cols = max(1, bisect_left(starts, last) - c.col)
            c.up = self
            c.rows = max(1, min(c.rows, len(self.rows) - c.row))
        if self.col_specs:
            self.col_specs = [self.col_specs[s] if s < len(self.col_specs) else None for s in starts]
        for c in self.captions:
            c.up = self
        if self.shared:
            self._share_borders()

    # ------------------------------------------------------------ borders that neighbours share
    def _share_borders(self):
        n, m = self.n, len(self.rows)
        grid = {}                                       # the squares along the edge of every cell
        for c in self.cells:
            if len(grid) > 400_000:
                break
            low, right = min(m, c.row + c.rows) - 1, min(n, c.col + c.cols) - 1
            for k in range(c.col, right + 1):
                grid[c.row, k] = grid[low, k] = c
            for r in range(c.row, low + 1):
                grid[r, c.col] = grid[r, right] = c
        ts = self.style
        rank = {"double": 8, "solid": 7, "dashed": 6, "dotted": 5, "ridge": 4, "outset": 3, "groove": 2, "inset": 1}

        def win(*edges):
            best = None
            for w, st, col in edges:
                if st == "hidden":
                    return (0.0, None, None)
                if not w or st in (None, "none"):
                    continue
                if best is None or (w, rank.get(st, 0)) > (best[0], rank.get(best[1], 0)):
                    best = (w, st, col)
            return best or (0.0, None, None)

        def side(st, k):
            return (getattr(st, "b" + k), getattr(st, "s" + k), getattr(st, "c" + k) or st.color)
        self.lost = {}
        for c in self.cells:
            cs, rs = c.style, self.rows[c.row][0]
            last = self.rows[min(m, c.row + c.rows) - 1][0]
            up = grid.get((c.row - 1, c.col))
            down = grid.get((c.row + c.rows, c.col))
            lf = grid.get((c.row, c.col - 1))
            rt = grid.get((c.row, c.col + c.cols))
            t = win(side(cs, "t"), side(rs, "t"), side(up.style, "b") if up else side(ts, "t"),
                    side(self.rows[c.row - 1][0], "b") if c.row else (0, None, None))
            b = win(side(cs, "b"), side(last, "b"), side(down.style, "t") if down else side(ts, "b"),
                    side(self.rows[c.row + c.rows][0], "t") if c.row + c.rows < m else (0, None, None))
            le = win(side(cs, "l"), side(lf.style, "r") if lf else side(ts, "l"),
                     side(rs, "l") if not c.col else (0, None, None))
            r = win(side(cs, "r"), side(rt.style, "l") if rt else side(ts, "r"),
                    side(rs, "r") if c.col + c.cols >= n else (0, None, None))
            self.lost[c] = (t, r, b, le)
            c.edge_cache = (t[0] / 2, r[0] / 2, b[0] / 2, le[0] / 2)

    def edges(self, base):
        if self.shared:
            out = [0.0, 0.0, 0.0, 0.0]
            if self.lost:
                for c, (t, r, b, le) in self.lost.items():
                    if not c.row:
                        out[0] = max(out[0], t[0] / 2)
                    if c.col + c.cols >= self.n:
                        out[1] = max(out[1], r[0] / 2)
                    if c.row + c.rows >= len(self.rows):
                        out[2] = max(out[2], b[0] / 2)
                    if not c.col:
                        out[3] = max(out[3], le[0] / 2)
            return tuple(out)
        return Box.edges(self, base)

    def gaps(self):
        return (0.0, 0.0) if self.shared else (float(self.style.gaph), float(self.style.gapv))

    # ------------------------------------------------------------ column widths, the way browsers do it
    def _columns(self, cx):
        cols = [Column() for _ in range(self.n)]
        wide = []
        for c in self.cells:
            cx.check()
            cs = c.style
            col = cols[c.col]
            full = bool(c.kids) or cs.edges
            if full:
                col.empty = False
            col.min = max(col.min, 1.0 if full else 0.0)
            col.max = max(col.max, 1.0)
            if c.cols > 1:
                wide.append(c)
                continue
            t, r, b, le = c.edges(None)
            mn, mx = c.minmax(cx)
            spec = cs.width
            if spec in (None, AUTO) and c.col < len(self.col_specs):
                spec = self.col_specs[c.col]
            if type(spec) is float and spec > 0:
                if cs.white == "nowrap":
                    mn = max(mn, spec)
                mx = max(mn, spec if cs.box == "border" else spec + r + le)
            col.min = max(col.min, math.ceil(mn - 0.01))
            col.max = max(col.max, math.ceil(mx - 0.01))
            if type(spec) is Pct:
                if spec > 0 and (col.kind != "pct" or spec > col.value):
                    col.kind, col.value = "pct", float(spec)
            elif type(spec) is float and spec > 0 and col.kind != "pct":
                w = spec if cs.box == "border" else spec + r + le
                if col.kind != "px" or w > col.value:
                    col.kind, col.value = "px", w
        for i, spec in enumerate(self.col_specs[:self.n]):
            col = cols[i]
            if col.kind == "auto" and type(spec) is Pct and spec > 0:
                col.kind, col.value = "pct", float(spec)
            elif col.kind == "auto" and type(spec) is float and spec > 0:
                col.kind, col.value = "px", spec
        for col in cols:
            col.max = max(col.max, col.min)
            col.emin, col.emax, col.ekind, col.evalue = col.min, col.max, col.kind, col.value
        most = 0.0
        gap = self.gaps()[0]
        for c in sorted(wide, key=lambda c: c.cols):
            most = max(most, self._spread(cx, cols, c, gap))
        self.cols = cols
        return most

    def _spread(self, cx, cols, c, gap):
        """A cell over several columns asks them for room."""
        span = cols[c.col:c.col + c.cols]
        mn, mx = c.minmax(cx)
        spec = c.style.width
        if type(spec) is float and spec > 0:
            t, r, b, le = c.edges(None)
            mx = max(mn, spec if c.style.box == "border" else spec + r + le)
        mn = math.ceil(mn - 0.01) - gap * (len(span) - 1)
        mx = math.ceil(mx - 0.01) - gap * (len(span) - 1)
        most = 0.0
        pct = sum(k.evalue for k in span if k.ekind == "pct")
        all_pct = all(k.ekind == "pct" for k in span)
        all_px = all(k.kind == "px" and k.value > 0 for k in span)
        have_auto = any(k.kind == "auto" for k in span)
        fixed = sum(k.value for k in span if k.kind == "px")
        smin, smax = sum(k.emin for k in span), sum(k.emax for k in span)
        if type(spec) is Pct and spec > 0:
            if not (pct > spec or all_pct):
                most = max(smax, mx) * 100 / spec
                missing = spec - pct
                total = sum(k.emax for k in span if k.ekind != "pct")
                for k in span:
                    if k.ekind != "pct" and total > 0:
                        p = missing * k.emax / total
                        total -= k.emax
                        missing -= p
                        k.ekind, k.evalue = ("pct", p) if p > 0 else ("auto", 0.0)
            else:
                spec = None
        if mn > smin:
            if all_px:
                for k in span:
                    if fixed <= 0:
                        break
                    w = max(k.emin, mn * k.value / fixed)
                    fixed -= k.value
                    mn -= w
                    k.emin = w
            elif all_pct:
                rest, total = mn, pct
                for k in span:
                    w = max(k.emin, rest * k.evalue / total if total else 0.0)
                    total -= k.evalue
                    rest -= w
                    k.emin = w
                    k.emax = max(k.emax, w)
            else:
                rmax, rmin = smax, smin
                taken = set()
                for i, k in enumerate(span):
                    if rmax >= 0 and k.kind == "px" and have_auto and fixed <= mn:
                        w = max(k.emin, k.value)
                        fixed -= k.value
                        rmin -= k.emin
                        rmax -= k.emax
                        mn -= w
                        k.emin = w
                        taken.add(i)
                for i, k in enumerate(span):
                    if i in taken or not (rmax >= 0 and rmin < mn):
                        continue
                    w = max(k.emin, mn * k.emax / rmax if rmax else mn)
                    w = min(k.emin + (mn - rmin), w)
                    rmax -= k.emax
                    rmin -= k.emin
                    mn -= w
                    k.emin = w
        if type(spec) is not Pct and mx > smax:
            for k in span:
                w = max(k.emax, mx * k.emax / smax if smax else mx)
                smax -= k.emax
                mx -= w
                k.emax = w
        for k in span:
            k.emax = max(k.emax, k.emin)
            k.empty = False
        return most

    def minmax(self, cx):
        if self._mm is None:
            cx.check()
            s = self.style
            most = self._columns(cx)
            mn = sum(c.emin for c in self.cols)
            mx = sum(c.emax for c in self.cols)
            left, max_pct, plain = 100.0, 0.0, 0.0
            for c in self.cols:
                if c.ekind == "pct":
                    p = min(c.evalue, left)
                    max_pct = max(max_pct, c.emax * 100 / max(p, 0.01))
                    left -= p
                else:
                    plain += c.emax
            if left < 100 and self._grows():
                mx = max(mx, min(plain * 100 / max(left, 0.01), 20000.0), min(max_pct, 20000.0))
            mx = max(mx, most)
            t, r, b, le = self.edges(None)
            extra = r + le + self.gaps()[0] * (self.n + 1 if self.n else 0)
            mn, mx = math.ceil(mn + extra - 0.01), math.ceil(mx + extra - 0.01)
            if type(s.width) is float and s.width > 0:
                mn = mx = max(mn, s.width if s.box == "border" else s.width + r + le)
            for c in self.captions:
                mn = max(mn, c.minmax(cx)[0])
            if type(s.maxw) is float:
                mx = max(mn, min(mx, s.maxw))
            if type(s.minw) is float:
                mn, mx = max(mn, s.minw), max(mx, s.minw)
            ml, mr = self.sides(None)
            self.fixed = mn
            self._mm = (max(0.0, mn + ml + mr), max(0.0, mx + ml + mr))
        return self._mm

    def _grows(self):
        """Percentages may ask for a wider table, except in a cell that takes its width from this table."""
        table = self
        while table is not None:
            w = table.style.width
            if type(w) is float:
                return True
            b = table.up
            while b is not None and not (b.kind == "block" and (b.cell or b.style.width is not None)):
                b = b.up
            if b is None or not b.cell or type(b.style.width) is float:
                return True
            if b.cols > 1 or b.up.style.width is None:
                return False
            table = b.up
        return True

    def least(self, cx):
        """The narrowest this table can be, also when it asks for more."""
        self.minmax(cx)
        t, r, b, le = self.edges(None)
        return sum(c.emin for c in self.cols) + r + le + self.gaps()[0] * (self.n + 1 if self.n else 0)

    def layout(self, cx, avail, shrink=False, **_):
        if self.laid == avail:
            return
        cx.check()
        s = self.style
        mn, mx = self.minmax(cx)
        ml, mr = self.sides(avail)
        t, r, b, le = self.edges(avail)
        w = resolve(s.width, avail)
        if w is not None and w > 0:
            w = w if s.box == "border" else w + r + le
        else:
            w = min(max(0.0, avail - ml - mr), mx - sum(self.sides(None)))
        w = max(self.clamp(w, avail, r + le), self.least(cx))
        w = float(math.floor(w + 0.01))
        self.w = w
        gh, gv = self.gaps()
        room = w - r - le - (gh * (self.n + 1) if self.n else 0)
        if s.layout == "fixed" and resolve(s.width, avail):
            self._fixed_widths(cx, room)
        else:
            self._auto_widths(room)
        self._whole(room)
        # across
        xs, x = [], le + gh
        for c in self.cols:
            xs.append(x)
            x += c.w + gh
        # every cell on its own
        for c in self.cells:
            cw = sum(k.w for k in self.cols[c.col:c.col + c.cols]) + gh * (c.cols - 1)
            c.dy = 0.0
            c.layout(cx, cw, width=cw)
            c.x = xs[c.col] if not s.rtl else w - xs[c.col] - cw
        self._rows(cx, gv, t, b, avail)
        self.mtop, self.mbot = margin(resolve(s.mt, avail) or 0.0), margin(resolve(s.mb, avail) or 0.0)
        self.through = False
        self.laid = avail

    def _whole(self, room):
        """Whole pixels, so neighbouring cells meet without a hairline between them."""
        if not self.cols:
            return
        sizes = [c.w for c in self.cols]
        whole = [max(math.floor(w + 0.001), math.ceil(min(c.emin, w))) for w, c in zip(sizes, self.cols)]
        left = int(round(room)) - sum(whole)
        order = sorted(range(len(sizes)), key=lambda i: whole[i] - sizes[i])
        i = 0
        while left > 0 and order and i < 4 * len(order):
            whole[order[i % len(order)]] += 1
            left -= 1
            i += 1
        for c, w in zip(self.cols, whole):
            c.w = float(w)

    def _auto_widths(self, total):
        cols = self.cols
        left = total
        pct = auto_max = auto_min = px_max = 0.0
        n_auto = n_px = n_empty = 0
        for c in cols:
            c.w = c.emin
            left -= c.w
            if c.ekind == "pct":
                pct += c.evalue
            elif c.ekind == "px":
                n_px += 1
                px_max += c.emax
            elif c.empty:
                n_empty += 1
            else:
                n_auto += 1
                auto_max += c.emax
                auto_min += c.w
        if left > 0 and pct:
            for c in cols:
                if c.ekind == "pct":
                    w = max(c.emin, total * c.evalue / 100)
                    left += c.w - w
                    c.w = w
            if pct > 100:
                over = total * (pct - 100) / 100
                for c in reversed(cols):
                    if c.ekind == "pct":
                        cut = min(c.w, over)
                        over -= cut
                        w = max(c.emin, c.w - cut)
                        left += c.w - w
                        c.w = w
        if left > 0:
            for c in cols:
                if c.ekind == "px" and c.evalue > c.w:
                    left += c.w - c.evalue
                    c.w = c.evalue
        if left > 0 and n_auto:
            left += auto_min
            for c in cols:
                if c.ekind == "auto" and not c.empty and auto_max:
                    w = max(c.w, left * c.emax / auto_max)
                    left -= w
                    auto_max -= c.emax
                    c.w = w
        if left > 0 and n_px:
            for c in cols:
                if c.ekind == "px" and px_max:
                    w = left * c.emax / px_max
                    left -= w
                    px_max -= c.emax
                    c.w += w
        if left > 0 and 0 < pct < 100:
            for c in cols:
                if c.ekind == "pct" and pct > 0:
                    w = left * c.evalue / pct
                    left -= w
                    pct -= c.evalue
                    c.w += w
        if left > 0 and len(cols) > n_empty:
            many = len(cols) - n_empty
            for c in reversed(cols):
                if c.ekind == "auto" and c.empty:
                    continue
                w = left / many
                left -= w
                many -= 1
                c.w += w
        elif left > 0 and cols:
            for c in cols:
                c.w += left / len(cols)
            left = 0
        for kind in ("auto", "px", "pct"):
            if left >= -0.001:
                break
            give = sum(c.w - c.emin for c in cols if c.ekind == kind)
            for c in reversed(cols):
                if c.ekind == kind and give > 0:
                    d = c.w - c.emin
                    cut = left * d / give
                    c.w += cut
                    left -= cut
                    give -= d
                    if left >= 0:
                        break

    def _fixed_widths(self, cx, total):
        cols = self.cols
        specs = [None] * len(cols)
        for i, s in enumerate(self.col_specs[:len(cols)]):
            if s not in (None, AUTO):
                specs[i] = s
        for c in self.cells:
            if c.row == 0:
                s = c.style.width
                if s in (None, AUTO):
                    continue
                t, r, b, le = c.edges(None)
                for k in range(c.col, min(len(cols), c.col + c.cols)):
                    if specs[k] is None:
                        if type(s) is Pct:
                            specs[k] = Pct(s / c.cols)
                        elif type(s) is float:
                            specs[k] = (s + (0 if c.style.box == "border" else r + le)) / c.cols
        for c, s in zip(cols, specs):
            c.w = 0.0 if s is None else (resolve(s, total) or 0.0)
        left = total - sum(c.w for c in cols)
        autos = [c for c, s in zip(cols, specs) if s is None]
        if autos:
            for c in autos:
                c.w = max(0.0, left / len(autos))
        elif left > 0 and cols:
            whole = sum(c.w for c in cols) or 1.0
            for c in cols:
                c.w += left * c.w / whole

    def _rows(self, cx, gv, t, b, avail):
        rows, m = self.rows, len(self.rows)
        hs = [0.0] * m
        bases = {}
        tall = []
        for c in self.cells:
            s = c.style
            h = c.h
            ask = resolve(s.height, None)
            if ask is not None:
                e = c.edges(None)
                h = max(h, ask if s.box == "border" else ask + e[0] + e[2])
            if s.valign not in ("top", "middle", "bottom") and c.rows == 1:
                fb = c.first_base(cx)
                if fb is not None:
                    bases.setdefault(c.row, []).append((c, fb, h))
            if c.rows == 1:
                hs[c.row] = max(hs[c.row], h)
            else:
                tall.append((c, h))
        drop = {}
        for r, items in bases.items():
            line = max(fb for _, fb, _ in items)
            for c, fb, h in items:
                drop[c] = line - fb
                hs[r] = max(hs[r], h + line - fb)
        auto = []
        asked = {c.row for c in self.cells if resolve(c.style.height, None)}
        for i, (rs, _ss) in enumerate(rows):
            ask = resolve(rs.height, None)
            if ask:
                hs[i] = max(hs[i], ask)
            elif i not in asked:
                auto.append(i)
        for c, h in sorted(tall, key=lambda x: x[0].row + x[0].rows):
            have = sum(hs[c.row:c.row + c.rows]) + gv * (c.rows - 1)
            if h > have:
                hs[min(m, c.row + c.rows) - 1] += h - have
        # captions
        y = 0.0
        for c in self.captions:
            c.layout(cx, self.w)
            c.x, c.y = 0.0, y
            y += c.h
        self.body_y = y
        total = sum(hs) + (gv * (m + 1) if m else 0) + t + b
        ask = resolve(self.style.height, None)
        if resolve(self.style.minh, None):
            ask = max(ask or 0.0, resolve(self.style.minh, None))
        if ask is not None and m:
            ask = ask if self.style.box == "border" else ask + t + b
            if ask > total:
                where = auto or list(range(m))
                for i in where:
                    hs[i] += (ask - total) / len(where)
                total = ask
        ys, yy = [], y + t + gv
        for h in hs:
            ys.append(yy)
            yy += h + gv
        self.ys = (ys, hs)
        for c in self.cells:
            h = sum(hs[c.row:c.row + c.rows]) + gv * (c.rows - 1)
            spare = h - c.h
            v = c.style.valign
            if c in drop:
                c.dy = drop[c]
            elif v == "middle":
                c.dy = max(0.0, spare / 2)
            elif v == "bottom":
                c.dy = max(0.0, spare)
            else:
                c.dy = 0.0
            c.h = h
            c.laid = None                       # its height belongs to the row now
            c.y = ys[c.row]
        self.h = y + (total if m else t + b)

    def first_base(self, cx):
        for c in self.cells:
            if c.row == 0:
                b = c.first_base(cx)
                if b is not None:
                    return c.y + b
        return None

    def last_base(self, cx):
        return self.first_base(cx)
