"""Draws laid-out boxes: on the screen with GTK's own drawing, or on paper (and in tests) with cairo."""
import math
import time

import gi

gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo  # noqa: E402

from .css import Calc, Pct, Switch, length  # noqa: E402
from .layout import PU, edge, resolve  # noqa: E402

PLACEHOLDER = (0.93, 0.94, 0.955, 1.0)
PLACEHOLDER_EDGE = (0.80, 0.82, 0.85, 1.0)
PLACEHOLDER_INK = (0.36, 0.39, 0.45, 1.0)
CARVED = ("inset", "outset", "groove", "ridge")
# chosen words and found words: the colour behind them on a light ground and on a dark one
MARKS = {"chosen": ((0.21, 0.52, 0.89, 0.30), (0.45, 0.70, 1.0, 0.42)),
         "found": ((1.0, 0.88, 0.42, 1.0), (0.50, 0.38, 0.0, 1.0)),
         "now": ((1.0, 0.66, 0.24, 1.0), (0.76, 0.36, 0.0, 1.0))}


def lighter(c):
    v = max(c[:3])
    if v <= 0:
        return (0.33, 0.33, 0.33, c[3])
    f = min(1.0, v + 0.33) / v
    return (c[0] * f, c[1] * f, c[2] * f, c[3])


def darker(c):
    v = max(c[:3])
    f = max(0.0, v - 0.33) / v if v else 0.0
    return (c[0] * f, c[1] * f, c[2] * f, c[3])


def carved(c, style, side):
    """The colour of one side of a border that should look pressed in or raised, as browsers have it."""
    dark = (side in "tl") == (style in ("inset", "groove"))
    r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in c[:3])
    bright = 0.2126 * r + 0.7152 * g + 0.0722 * b
    if bright < 0.01445:                        # nothing is darker than black, so both sides get lighter
        c = lighter(c)
        return c if dark else lighter(c)
    if bright > 0.83077:
        c = darker(c)
        return darker(c) if dark else c
    return darker(c) if dark else lighter(c)


DOTS = "\u2022\u25e6\u25aa"                 # disc, circle and square


def light(c):
    """How light a colour is, from 0 (black) to 1 (white)."""
    return 0.2126 * c[0] ** 2.2 + 0.7152 * c[1] ** 2.2 + 0.0722 * c[2] ** 2.2


def radii(st, w, h):
    """The four corner sizes in pixels, or None when all corners are square."""
    if not (st.r1 or st.r2 or st.r3 or st.r4) or w <= 0 or h <= 0:
        return None
    out = []
    for r in (st.r1, st.r2, st.r3, st.r4):
        r = resolve(r, min(w, h)) or 0.0 if type(r) in (Pct, Calc) else float(r or 0)
        out.append(r)
    f = min(1.0, w / max(0.01, out[0] + out[1]), w / max(0.01, out[3] + out[2]), h / max(0.01, out[0] + out[3]),
            h / max(0.01, out[1] + out[2]))
    return tuple(r * f for r in out)


def picture_place(st, w, h, pw, ph):
    """Where a background picture goes in a box: (x, y, width, height, repeat x, repeat y)."""
    size = st.bgsize or ()
    f = None
    if size[:1] == ("cover",):
        f = max(w / pw, h / ph)
    elif size[:1] == ("contain",):
        f = min(w / pw, h / ph)
    if f is not None:
        iw, ih = pw * f, ph * f
    else:
        a = resolve(length(size[0]), w) if size else None
        b = resolve(length(size[1]), h) if len(size) > 1 else None
        if a is None and b is None:
            iw, ih = pw, ph
        else:
            iw = a if a is not None else pw * b / ph
            ih = b if b is not None else ph * a / pw
    words = list(st.bgpos or ("0%", "0%"))
    if len(words) == 1:
        words = ["center", words[0]] if words[0] in ("top", "bottom") else [words[0], "center"]
    if words[0] in ("top", "bottom") or words[1] in ("left", "right"):
        words.reverse()
    out = []
    for word, room, own in ((words[0], w, iw), (words[1], h, ih)):
        share = {"left": 0.0, "top": 0.0, "center": 0.5, "right": 1.0, "bottom": 1.0}.get(word)
        if share is None:
            n = length(word)
            if type(n) is Pct:
                share = n / 100
            else:
                out.append(float(n) if type(n) is float else 0.0)
                continue
        out.append((room - own) * share)
    rep = st.bgrepeat or "repeat"
    return out[0], out[1], iw, ih, rep in ("repeat", "repeat-x"), rep in ("repeat", "repeat-y")


# ---------------------------------------------------------------- walking over the boxes
class Painter:
    """What to draw, in which order. Screen and Paper know how."""

    top = -1e9                      # only what lies between these two lines is drawn
    bottom = 1e9
    page = None
    marks = None                    # {paragraph: [(first byte, last byte, a name from MARKS)]}
    until = 0.0                     # when drawing has to be over, for a mail that is made to take forever

    def snap(self, v):
        return v

    def draw(self, box, x, y):
        x += box.x
        y += box.y
        if y > self.bottom or (y + box.h < self.top and box.h >= 0 and box.kind != "block"):
            return
        s = box.style
        kind = box.kind
        if kind == "lines":
            self.paragraph(box, x, y)
            return
        faint = s.opacity < 1 and kind != "rule"
        if faint:
            self.begin_faint(s.opacity, x, y, box.w, box.h)
        if kind == "block":
            if not s.hidden:
                if box.edge_cache is None:
                    self.back(box, s, x, y, box.w, box.h)
                    if s.bt or s.br or s.bb or s.bl:
                        self.borders(s, x, y, box.w, box.h)
                else:
                    self.back(box, s, x, y, box.w, box.h)
            if box.marker:
                self.marker(box, x, y)
            cut = s.overflow == "hidden" and (s.height is not None or s.maxh is not None or s.r1)
            if cut:
                self.begin_clip(x, y, box.w, box.h, radii(s, box.w, box.h))
            for k in box.kids:
                self.draw(k, x, y + box.dy)
            if cut:
                self.end_clip()
        elif kind == "table":
            self.table(box, x, y)
        elif kind == "image":
            self.image(box, x, y)
        elif kind == "rule":
            if not s.hidden:
                self.back(box, s, x, y, box.w, box.h)
                self.borders(s, x, y, box.w, box.h)
        if faint:
            self.end_faint()

    def back(self, box, s, x, y, w, h):
        """Background colour, gradient and picture."""
        img = s.bgimg
        if s.bg is None and img is None and box.shade is None:
            return
        r = radii(s, w, h)
        if s.bg is not None:
            self.fill(x, y, w, h, s.bg, r)
        elif box.shade is not None:
            self.fill(x, y, w, h, box.shade, r)
        if img is None:
            return
        if img[0] == "linear":
            if s.bgsize and s.bgrepeat == "no-repeat" and w > 0 and h > 0:
                px, py, pw, ph, _, _ = picture_place(s, w, h, w, h)
                self.gradient(x + px, y + py, min(pw, w), min(ph, h), img[1], img[2], None)
            else:
                self.gradient(x, y, w, h, img[1], img[2], r)
        elif img[0] == "radial":
            mid = img[1][len(img[1]) // 2 if len(img[1]) > 2 else 0][0]
            self.fill(x, y, w, h, mid, r)
        elif self.page is not None and w > 0 and h > 0:
            pic = self.page.background(img[1])
            if pic is not None:
                px, py, pw, ph, rx, ry = picture_place(s, w, h, pic.width, pic.height)
                if pw >= 1 and ph >= 1:
                    self.begin_clip(x, y, w, h, r)
                    xs = [px]
                    ys = [py]
                    if rx:
                        px -= math.ceil(px / pw) * pw
                        xs = [px + i * pw for i in range(min(200, math.ceil((w - px) / pw)))]
                    if ry:
                        py -= math.ceil(py / ph) * ph
                        ys = [py + i * ph for i in range(min(200, math.ceil((h - py) / ph)))]
                    if len(xs) * len(ys) <= 2000:
                        for b in ys:
                            for a in xs:
                                self.picture(pic, x + a, y + b, pw, ph, None)
                    self.end_clip()

    def borders(self, s, x, y, w, h):
        sides = []
        for k in "trbl":
            bw, st = getattr(s, "b" + k), getattr(s, "s" + k)
            c = getattr(s, "c" + k) or s.color
            if bw and st in CARVED:
                c, st = carved(c, st, k), "solid"
            sides.append((bw, st, c))
        self.border(x, y, w, h, sides, radii(s, w, h))

    def table(self, t, x, y):
        s = t.style
        for c in t.captions:
            self.draw(c, x, y)
        top, h = y + t.body_y, t.h - t.body_y
        if not s.hidden:
            self.back(t, s, x, top, t.w, h)
            if not t.shared and (s.bt or s.br or s.bb or s.bl):
                self.borders(s, x, top, t.w, h)
        sect = {}
        for a, b, st in t.groups:
            if st.bg is not None and st is not s:
                for r in range(a, b):
                    sect[r] = st.bg
        for c in t.cells:
            cy = y + c.y
            if cy > self.bottom or cy + c.h < self.top:
                continue
            bg = sect.get(c.row)
            if bg is not None:
                self.fill(x + c.x, cy, c.w, c.h, bg, None)
            rs = t.rows[c.row][0]
            if (rs.bg is not None or (rs.bgimg is not None and rs.bgimg[0] != "url")) and rs is not s:
                if rs.bg is not None:
                    self.fill(x + c.x, cy, c.w, c.h, rs.bg, None)
                else:
                    self.gradient(x + c.x, cy, c.w, c.h, rs.bgimg[1] if rs.bgimg[0] == "linear" else 180,
                                  rs.bgimg[-1], None)
            self.draw(c, x, y)
        if t.shared and t.lost and not s.hidden:
            for c, (a, b, d, e) in t.lost.items():
                cx, cy = x + c.x, y + c.y
                if cy - 20 > self.bottom or cy + c.h + 20 < self.top:
                    continue
                # across the corners the lines reach as far as the line they meet
                le, ri, to, bo = e[0] / 2, b[0] / 2, a[0] / 2, d[0] / 2
                for (bw, st, col), k in ((a, "t"), (b, "r"), (d, "b"), (e, "l")):
                    if not bw:
                        continue
                    if st in CARVED:
                        col, st = lighter(col), "solid"
                    half = bw / 2
                    if k == "t":
                        self.stroke(cx - le, cy - half, c.w + le + ri, bw, st, col)
                    elif k == "b":
                        self.stroke(cx - le, cy + c.h - half, c.w + le + ri, bw, st, col)
                    elif k == "l":
                        self.stroke(cx - half, cy - to, bw, c.h + to + bo, st, col)
                    else:
                        self.stroke(cx + c.w - half, cy - to, bw, c.h + to + bo, st, col)

    def stroke(self, x, y, w, h, st, c):
        """A straight line of a border."""
        if st in ("dashed", "dotted"):
            self.dashes(x, y, w, h, st, c)
        elif st == "double" and min(w, h) >= 3:
            if w > h:
                t = max(1.0, round(h / 3))
                self.fill(x, y, w, t, c, None)
                self.fill(x, y + h - t, w, t, c, None)
            else:
                t = max(1.0, round(w / 3))
                self.fill(x, y, t, h, c, None)
                self.fill(x + w - t, y, t, h, c, None)
        else:
            self.fill(x, y, w, h, c, None)

    def dashes(self, x, y, w, h, st, c):
        flat = w >= h
        long_, thick = (w, h) if flat else (h, w)
        dash = thick if st == "dotted" else max(thick * 3, 3.0) if thick < 3 else thick * 2
        n = max(1, int((long_ / dash + 1) // 2))
        n = min(n, 1500)
        gap = (long_ - n * dash) / (n - 1) if n > 1 else 0
        for i in range(n):
            at = i * (dash + gap)
            a, b, cw, ch = (x + at, y, dash, thick) if flat else (x, y + at, thick, dash)
            if b > self.bottom or b + ch < self.top:
                continue
            self.fill(a, b, cw, ch, c, (thick / 2,) * 4 if st == "dotted" and thick >= 3 else None)

    def image(self, box, x, y):
        s = box.style
        if s.hidden:
            return
        if s.edges:
            self.back(box, s, x, y, box.w, box.h)
        t, r, b, le = box.edges(box.up.w if box.up is not None else 0)
        ix, iy, w, h = x + le, y + t, box.w - le - r, box.h - t - b
        pic = box.pic
        if pic is not None and pic.state == "ready":
            if w > 0 and h > 0:
                self.picture(pic, ix, iy, w, h, radii(s, box.w, box.h))
        elif not box.tiny and w > 3 and h > 3 and (pic is None or pic.state != "waiting" or box.alt):
            self.placeholder(box, ix, iy, w, h)
        if s.bt or s.br or s.bb or s.bl:
            self.borders(s, x, y, box.w, box.h)

    def placeholder(self, box, x, y, w, h):
        """A picture that isn't shown: its place, and the words the sender gave it."""
        s = box.style
        dark = s.bg is not None and light(s.bg) < 0.4
        r = radii(s, w, h) or (min(6.0, w / 4, h / 4),) * 4
        if not dark:
            self.fill(x, y, w, h, PLACEHOLDER, r)
            self.border(x, y, w, h, [(1.0, "solid", PLACEHOLDER_EDGE)] * 4, r)
        if box.alt and w > 24 and h > 10 and (box.alt_lay is not None or self.page is not None):
            lay = box.alt_text(self.page.cx) if box.alt_lay is None else box.alt_lay
            lay.set_width(int((w - 12) * PU))
            lay.set_height(int(max(1.0, h - 4) * PU))
            lay.set_ellipsize(Pango.EllipsizeMode.END)
            a = lay.get_size()[1] / PU
            if a <= h:
                ink = s.color if dark or light(s.color) < 0.35 else PLACEHOLDER_INK
                self.text(lay, x + 6, y + (h - a) / 2, ink)

    def marker(self, box, x, y):
        lay, w, base = box.marker_lay
        s = box.style
        first = box.first_base(None)
        t, r, b, le = box.edges(box.up.w if box.up is not None else 0)
        base_y = y + (first if first is not None else t + base)
        asc = self.page.cx.font(s)[0] if self.page is not None else s.size
        off = int(asc * 2 / 3)
        if box.marker in DOTS:
            d = float((off + 1) // 2)
            mx = x + le - off - 7 if not s.rtl else x + box.w - r + off + 7 - d
            my = base_y - asc + 3 * (asc - off) // 2
            if box.marker == DOTS[0]:
                self.fill(mx, my, d, d, s.color, (d / 2,) * 4)
            elif box.marker == DOTS[1]:
                self.border(mx, my, d, d, [(1.0, "solid", s.color)] * 4, (d / 2,) * 4)
            else:
                self.fill(mx, my, d, d, s.color, None)
            return
        gap = off / 2
        self.text(lay, x + le - w - gap if not s.rtl else x + box.w - r + gap, base_y - base, s.color)

    def paragraph(self, box, x, y):
        s = box.style
        if self.until and time.monotonic() > self.until:
            return
        if box.spans:
            for start, end, st in box.spans:
                self.span(box, start, end, st, x, y)
        marks = self.marks.get(box.order) if self.marks else None
        if marks:
            dark = light(box.ground or self.page.paper) < 0.35
            for start, end, name in marks:
                for lo, hi in words_in(box, start, end):
                    for left, right, top, bottom, _base, _f, _l in stretches(box, lo, hi):
                        if bottom - top > 4 and right > left:
                            self.fill(x + left, y + top, right - left, bottom - top, MARKS[name][dark], None)
        for p in box.pieces:
            self.piece(box, p, x, y, s)
        for a in box.atoms:
            self.draw(a.box, x, y)
            if marks and a.box.kind == "image" and any(lo <= a.at < hi for lo, hi, _ in marks):
                self.fill(x + a.box.x, y + a.box.y, a.box.w, a.box.h, MARKS["chosen"][0], None)

    def piece(self, box, p, x, y, s):
        self.text(p.lay, x + p.x, y + p.y, s.color)

    def span(self, box, start, end, st, x, y):
        """The background and border of an inline element, line by line."""
        if not st.edges or st.hidden:
            return
        asc, desc = self.page.cx.font(st)[:2] if self.page is not None else (st.size * 0.9, st.size * 0.25)
        pt, pb = edge(st.pt, 0), edge(st.pb, 0)
        ml = edge(st.ml, 0) if type(st.ml) is float else 0.0
        mr = edge(st.mr, 0) if type(st.mr) is float else 0.0
        for left, right, top, bottom, base, first, last in stretches(box, start, end):
            a = x + left + (ml if first else 0)
            b = x + right - (mr if last else 0)
            t = y + base - asc - pt - st.bt
            h = asc + desc + pt + pb + st.bt + st.bb
            if b <= a:
                continue
            r = radii(st, b - a, h)
            if r and not (first and last):
                r = (r[0] if first else 0, r[1] if last else 0, r[2] if last else 0, r[3] if first else 0)
            if st.bg is not None:
                self.fill(a, t, b - a, h, st.bg, r)
            elif st.bgimg is not None and st.bgimg[0] == "linear":
                self.gradient(a, t, b - a, h, st.bgimg[1], st.bgimg[2], r)
            if st.bt or st.br or st.bb or st.bl:
                sides = [(st.bt, st.st, st.ct or st.color), (st.br if last else 0.0, st.sr, st.cr or st.color),
                         (st.bb, st.sb, st.cb or st.color), (st.bl if first else 0.0, st.sl, st.cl or st.color)]
                self.border(a, t, b - a, h, [(w, "solid" if k in CARVED else k, c) for w, k, c in sides], r)


def stretches(box, start, end):
    """Where the bytes from start to end are: (left, right, top, bottom, baseline, is first, is last) per line."""
    out = []
    for p in box.pieces:
        if p.end <= start or p.start >= end:
            continue
        lay = p.lay
        for top, bottom, base, a, b, x0, x1, ln in p.lines():
            lo, hi = max(a, start), min(b, end)
            if lo >= hi and not (a == b and start <= a < end):
                continue
            rtl = box.style.rtl or ln.get_resolved_direction() == Pango.Direction.RTL
            if lo <= a and hi >= b:
                out.append((x0, x1, top, bottom, base, start >= a, end <= b))
                continue
            i, j = lo - p.start, hi - p.start
            left = p.x + _x(lay, i)
            right = p.x + (_x(lay, j) if hi < b else 0)
            if hi >= b:
                right = x0 if rtl else x1
            if not rtl and right >= left:
                out.append((left, right, top, bottom, base, start >= a, end <= b))
            elif rtl and right <= left and _one_way(box.data[a:b]):
                out.append((right, left, top, bottom, base, start >= a, end <= b))
            else:
                # left-to-right and right-to-left mixed on one line: letter by letter
                part = []
                k = i
                data = box.data
                while k < j:
                    r = lay.index_to_pos(k)
                    u, v = r.x / PU, (r.x + r.width) / PU
                    part.append((min(u, v) + p.x, max(u, v) + p.x))
                    k += 1
                    while k < j and data[p.start + k] & 0xc0 == 0x80:
                        k += 1
                part.sort()
                cur = None
                for u, v in part:
                    if cur and u <= cur[1] + 0.6:
                        cur[1] = max(cur[1], v)
                    else:
                        if cur:
                            out.append((cur[0], cur[1], top, bottom, base, False, False))
                        cur = [u, v]
                if cur:
                    out.append((cur[0], cur[1], top, bottom, base, False, False))
    return out


def words_in(box, start, end):
    """The bytes from start to end without the blocks that stand in the line; those have words of their own."""
    for a in box.atoms:
        if start <= a.at < end and a.box.kind != "image":
            if a.at > start:
                yield start, a.at
            start = a.at + 3
    if start < end:
        yield start, end


def _one_way(data):
    return not any(65 <= c <= 90 or 97 <= c <= 122 or 48 <= c <= 57 for c in data)


def _x(lay, index):
    return lay.index_to_pos(index).x / PU


# ---------------------------------------------------------------- GTK
class Screen(Painter):
    """Draws into a Gtk.Snapshot. Edges land on whole pixels of the real screen."""

    def __init__(self, snapshot, page, scale=1.0):
        from gi.repository import Gdk, Graphene, Gsk
        self.s = snapshot
        self.page = page
        self.k = scale
        self.until = time.monotonic() + 1.0
        self.Gsk, self.Graphene, self.Gdk = Gsk, Graphene, Gdk
        self.colours = {}

    def snap(self, v):
        return math.floor(v * self.k + 0.5) / self.k

    def rgba(self, c):
        got = self.colours.get(c)
        if got is None:
            got = self.Gdk.RGBA()
            got.red, got.green, got.blue, got.alpha = c
            self.colours[c] = got
        return got

    def rect(self, x, y, w, h):
        a, b, one = self.snap(x), self.snap(y), 1 / self.k          # a thin line never disappears
        return self.Graphene.Rect().init(a, b, max(one, self.snap(x + w) - a) if w > 0 else 0.0,
                                         max(one, self.snap(y + h) - b) if h > 0 else 0.0)

    def round(self, rect, r):
        out = self.Gsk.RoundedRect()
        z = [self.Graphene.Size().init(v, v) for v in (r or (0, 0, 0, 0))]
        out.init(rect, *z)
        return out

    def fill(self, x, y, w, h, c, r):
        if w <= 0 or h <= 0 or not c[3]:
            return
        box = self.rect(x, y, w, h)
        if r:
            self.s.push_rounded_clip(self.round(box, r))
            self.s.append_color(self.rgba(c), box)
            self.s.pop()
        else:
            self.s.append_color(self.rgba(c), box)

    def gradient(self, x, y, w, h, angle, stops, r):
        if w <= 0 or h <= 0:
            return
        box = self.rect(x, y, w, h)
        if r:
            self.s.push_rounded_clip(self.round(box, r))
        (ax, ay), (bx, by) = gradient_line(x, y, w, h, angle)
        P = self.Graphene.Point
        out = []
        for c, at in stops:
            st = self.Gsk.ColorStop()
            st.offset = at
            st.color = self.rgba(c)
            out.append(st)
        self.s.append_linear_gradient(box, P().init(ax, ay), P().init(bx, by), out)
        if r:
            self.s.pop()

    def border(self, x, y, w, h, sides, r):
        if w <= 0 or h <= 0:
            return
        if all(not bw or st in ("solid", None, "none", "hidden") for bw, st, _ in sides):
            widths = []
            for bw, st, _ in sides:
                bw = 0.0 if st in (None, "none", "hidden") else bw
                widths.append(max(1.0, math.floor(bw * self.k + 0.2)) / self.k if bw else 0.0)
            if any(widths):
                self.s.append_border(self.round(self.rect(x, y, w, h), r), widths,
                                     [self.rgba(c) for _, _, c in sides])
            return
        if r:
            self.s.push_rounded_clip(self.round(self.rect(x, y, w, h), r))
        _straight(self, x, y, w, h, sides)
        if r:
            self.s.pop()

    def begin_clip(self, x, y, w, h, r):
        box = self.rect(x, y, w, h)
        if r:
            self.s.push_rounded_clip(self.round(box, r))
        else:
            self.s.push_clip(box)

    def end_clip(self):
        self.s.pop()

    def begin_faint(self, v, x, y, w, h):
        self.s.push_opacity(v)

    end_faint = end_clip

    def picture(self, pic, x, y, w, h, r):
        tex = pic.texture
        if tex is None:
            return
        box = self.rect(x, y, w, h)
        if r:
            self.s.push_rounded_clip(self.round(box, r))
        small = w * self.k < tex.get_width() * 0.75
        f = self.Gsk.ScalingFilter
        self.s.append_scaled_texture(tex, f.TRILINEAR if small else f.LINEAR, box)
        if r:
            self.s.pop()

    def text(self, lay, x, y, c):
        self.s.save()
        self.s.translate(self.Graphene.Point().init(self.snap(x), self.snap(y)))
        self.s.append_layout(lay, self.rgba(c))
        self.s.restore()


def gradient_line(x, y, w, h, angle):
    a = math.radians(angle)
    dx, dy = math.sin(a), -math.cos(a)
    half = (abs(w * dx) + abs(h * dy)) / 2
    cx, cy = x + w / 2, y + h / 2
    return (cx - dx * half, cy - dy * half), (cx + dx * half, cy + dy * half)


def _straight(p, x, y, w, h, sides):
    (tw, ts, tc), (rw, rs, rc), (bw, bs, bc), (lw, ls, lc) = sides
    if tw and ts not in (None, "none"):
        p.stroke(x, y, w, tw, ts, tc)
    if bw and bs not in (None, "none"):
        p.stroke(x, y + h - bw, w, bw, bs, bc)
    if lw and ls not in (None, "none"):
        p.stroke(x, y, lw, h, ls, lc)
    if rw and rs not in (None, "none"):
        p.stroke(x + w - rw, y, rw, h, rs, rc)


# ---------------------------------------------------------------- cairo
class Paper(Painter):
    """Draws with cairo: printing, PDF and the pictures in our tests."""

    def __init__(self, cr, page, links=False, pixels=False):
        self.cr = cr
        self.page = page
        self.links = links
        self.pixels = pixels            # the paper is a picture: edges land on whole pixels
        self.whole = False              # leave out lines of text that are cut by top or bottom

    def path(self, x, y, w, h, r):
        if self.pixels:
            a, b = math.floor(x + 0.5), math.floor(y + 0.5)
            w, h = math.floor(x + w + 0.5) - a, math.floor(y + h + 0.5) - b
            x, y = a, b
        self._path(x, y, w, h, r)

    def _path(self, x, y, w, h, r):
        cr = self.cr
        cr.new_path()
        if not r:
            cr.rectangle(x, y, w, h)
            return
        m = min(w, h) / 2
        a, b, c, d = (min(v, m) if r[0] == r[1] == r[2] == r[3] else v for v in r)
        cr.arc(x + a, y + a, a, math.pi, 1.5 * math.pi)
        cr.arc(x + w - b, y + b, b, 1.5 * math.pi, 2 * math.pi)
        cr.arc(x + w - c, y + h - c, c, 0, 0.5 * math.pi)
        cr.arc(x + d, y + h - d, d, 0.5 * math.pi, math.pi)
        cr.close_path()

    def fill(self, x, y, w, h, c, r):
        if w <= 0 or h <= 0 or not c[3]:
            return
        self.path(x, y, w, h, r)
        self.cr.set_source_rgba(*c)
        self.cr.fill()

    def gradient(self, x, y, w, h, angle, stops, r):
        import cairo
        if w <= 0 or h <= 0:
            return
        (ax, ay), (bx, by) = gradient_line(x, y, w, h, angle)
        g = cairo.LinearGradient(ax, ay, bx, by)
        for c, at in stops:
            g.add_color_stop_rgba(at, *c)
        self.path(x, y, w, h, r)
        self.cr.set_source(g)
        self.cr.fill()

    def border(self, x, y, w, h, sides, r):
        if w <= 0 or h <= 0:
            return
        cr = self.cr
        if self.pixels:
            a, b = math.floor(x + 0.5), math.floor(y + 0.5)
            w, h = math.floor(x + w + 0.5) - a, math.floor(y + h + 0.5) - b
            x, y = a, b
            sides = [(max(1.0, float(math.floor(s[0]))) if s[0] else 0.0, *s[1:]) for s in sides]
        on = [s for s in sides if s[0] and s[1] not in (None, "none", "hidden")]
        if not on:
            return
        if all(s[1] == "solid" for s in on):
            (tw, _, tc), (rw, _, rc), (bw, _, bc), (lw, _, lc) = [
                s if s[1] == "solid" else (0.0, None, s[2]) for s in sides]
            ix, iy, iw, ih = x + lw, y + tw, max(0.0, w - lw - rw), max(0.0, h - tw - bw)
            if not r and all(s[2] == on[0][2] for s in on):
                cr.new_path()
                for a, b, c, d in ((x, y, w, tw), (x, iy + ih, w, bw), (x, iy, lw, ih), (ix + iw, iy, rw, ih)):
                    if c > 0 and d > 0:
                        cr.rectangle(a, b, c, d)
                cr.set_source_rgba(*on[0][2])
                cr.fill()
                return
            cr.save()
            cr.set_fill_rule(1)                         # what lies between the outer and the inner edge
            if all(s[2] == on[0][2] for s in on):
                self._ring(x, y, w, h, ix, iy, iw, ih, r, (tw, rw, bw, lw))
                cr.set_source_rgba(*on[0][2])
                cr.fill()
                cr.restore()
                return
            # each side ends where it meets its neighbours, at a slant
            for pts, c, sw in (
                    (((x, y), (x + w, y), (ix + iw, iy), (ix, iy)), tc, tw),
                    (((x + w, y), (x + w, y + h), (ix + iw, iy + ih), (ix + iw, iy)), rc, rw),
                    (((x + w, y + h), (x, y + h), (ix, iy + ih), (ix + iw, iy + ih)), bc, bw),
                    (((x, y + h), (x, y), (ix, iy), (ix, iy + ih)), lc, lw)):
                if not sw:
                    continue
                cr.save()
                cr.new_path()
                if r:                                   # the curve reaches further in than the straight part
                    mx, my = x + w / 2, y + h / 2
                    cr.move_to(*pts[0])
                    cr.line_to(*pts[1])
                    cr.line_to(mx, my)
                    cr.close_path()
                    cr.clip()
                    self._ring(x, y, w, h, ix, iy, iw, ih, r, (tw, rw, bw, lw))
                else:
                    cr.move_to(*pts[0])
                    for p in pts[1:]:
                        cr.line_to(*p)
                    cr.close_path()
                cr.set_source_rgba(*c)
                cr.fill()
                cr.restore()
            cr.restore()
            return
        cr.save()
        if r:
            self._path(x, y, w, h, r)
            cr.clip()
        _straight(self, x, y, w, h, sides)
        cr.restore()

    def _ring(self, x, y, w, h, ix, iy, iw, ih, r, widths):
        """The outer edge of a border and its inner edge, whose corners are rounder or flatter."""
        cr = self.cr
        self._path(x, y, w, h, r)
        if iw <= 0 or ih <= 0:
            return
        tw, rw, bw, lw = widths
        a, b, c, d = r or (0, 0, 0, 0)
        tl, tr = (max(0.0, a - lw), max(0.0, a - tw)), (max(0.0, b - rw), max(0.0, b - tw))
        br, bl = (max(0.0, c - rw), max(0.0, c - bw)), (max(0.0, d - lw), max(0.0, d - bw))
        k = 0.4477
        x1, y1 = ix + iw, iy + ih
        cr.move_to(ix + tl[0], iy)
        cr.line_to(x1 - tr[0], iy)
        cr.curve_to(x1 - tr[0] * k, iy, x1, iy + tr[1] * k, x1, iy + tr[1])
        cr.line_to(x1, y1 - br[1])
        cr.curve_to(x1, y1 - br[1] * k, x1 - br[0] * k, y1, x1 - br[0], y1)
        cr.line_to(ix + bl[0], y1)
        cr.curve_to(ix + bl[0] * k, y1, ix, y1 - bl[1] * k, ix, y1 - bl[1])
        cr.line_to(ix, iy + tl[1])
        cr.curve_to(ix, iy + tl[1] * k, ix + tl[0] * k, iy, ix + tl[0], iy)
        cr.close_path()

    def begin_clip(self, x, y, w, h, r):
        self.cr.save()
        self.path(x, y, w, h, r)
        self.cr.clip()

    def end_clip(self):
        self.cr.restore()

    def begin_faint(self, v, x, y, w, h):
        self.cr.push_group()
        self._faint = getattr(self, "_faint", []) + [v]

    def end_faint(self):
        self.cr.pop_group_to_source()
        self.cr.paint_with_alpha(self._faint.pop())

    def picture(self, pic, x, y, w, h, r):
        surface = self.page.surface(pic)
        if surface is None:
            return
        import cairo
        cr = self.cr
        cr.save()
        if r:
            self.path(x, y, w, h, r)
            cr.clip()
        cr.translate(x, y)
        cr.scale(w / surface.get_width(), h / surface.get_height())
        cr.set_source_surface(surface, 0, 0)
        cr.get_source().set_filter(cairo.FILTER_GOOD)
        cr.get_source().set_extend(cairo.EXTEND_PAD)
        cr.rectangle(0, 0, surface.get_width(), surface.get_height())
        cr.fill()
        cr.restore()

    def text(self, lay, x, y, c):
        cr = self.cr
        cr.set_source_rgba(*c)
        cr.move_to(x, y)
        PangoCairo.update_layout(cr, lay)
        PangoCairo.show_layout(cr, lay)

    def piece(self, box, p, x, y, s):
        if not self.whole:
            self.text(p.lay, x + p.x, y + p.y, s.color)
            return
        rows = p.lines()
        if y + rows[0][0] >= self.top - 0.5 and y + rows[-1][1] <= self.bottom + 0.5:
            self.text(p.lay, x + p.x, y + p.y, s.color)
        else:
            cr = self.cr
            for top, bottom, base, _a, _b, left, _r, ln in rows:
                if y + top >= self.top - 0.5 and y + top < self.bottom - 0.5:
                    cr.set_source_rgba(*s.color)
                    cr.move_to(x + left, y + base)
                    PangoCairo.show_layout_line(cr, ln)
        if self.links:
            self._links(box, p, x, y)

    def _links(self, box, p, x, y):
        """Addresses in a PDF can be clicked."""
        for a, b, st in box.runs:
            if not st.href or a >= p.end or b <= p.start:
                continue
            for left, right, top, bottom, _base, _f, _l in stretches(box, max(a, p.start), min(b, p.end)):
                if y + top >= self.top - 0.5 and y + top < self.bottom - 0.5:
                    self.link(st.href, x + left, y + top, right - left, bottom - top)

    def link(self, href, x, y, w, h):
        if w <= 0 or h <= 0 or isinstance(href, Switch):
            return
        uri = href.replace("\\", "%5C").replace("'", "%27")
        if not uri.isascii() or not uri.isprintable():
            from urllib.parse import quote
            uri = quote(uri, safe="%/:=&?~#+!$,;@()*[]|")
        # cairo wants the corner in the page's own measure
        x0, y0 = self.cr.user_to_device(x, y)
        x1, y1 = self.cr.user_to_device(x + w, y + h)
        self.page.pdf_links.append((uri, x0, y0, x1 - x0, y1 - y0))
