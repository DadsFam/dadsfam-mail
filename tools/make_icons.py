#!/usr/bin/env python3
"""Turns art/glyphs.py into the symbolic icons DadsFam Mail ships.

    python3 tools/make_icons.py            writes dadsfam_mail/resources/icons/.../dfm-*-symbolic.svg
    python3 tools/make_icons.py sheet.svg  draws the whole family on one page, to look at

GTK paints a symbolic icon by filling its shapes in the text colour, and older versions ignore lines altogether.
So every line is turned into the shape of its own outline here, and the soft tint becomes a see-through shape.
"""
import os
import re
import sys
from math import acos, atan2, cos, hypot, pi, radians, sin, sqrt, tan

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "art"))
from glyphs import G  # noqa: E402

OUT = os.path.join(HERE, "..", "dadsfam_mail", "resources", "icons", "hicolor", "scalable", "actions")
WIDTH = 1.85
TINT = 0.18
FLAT = 0.018          # how far a straight piece may be from the real curve, on the 24 x 24 grid
SCALE = 16 / 24


# ---------------------------------------------------------------- reading a path
def flatten(d):
    """A path as a list of (points, closed)."""
    tok = re.findall(r"[MmLlHhVvCcSsQqAaZz]|[-+]?(?:\d*\.\d+|\d+\.?)(?:[eE][-+]?\d+)?", d)
    # flags of an arc may be written without a space ("0 01.5"), which the list above can't split
    out, pts, i, cmd = [], [], 0, None
    x = y = sx = sy = 0.0
    bend = None           # where the last curve was heading

    def num():
        nonlocal i
        v = float(tok[i])
        i += 1
        return v

    def flag():
        nonlocal i
        t = tok[i]
        if t in ("0", "1"):
            i += 1
            return int(t)
        tok[i] = t[1:]
        return int(t[0])

    def end(closed):
        nonlocal pts
        if len(pts) > 1 or (pts and closed):
            clean = [pts[0]]
            for p in pts[1:]:
                if hypot(p[0] - clean[-1][0], p[1] - clean[-1][1]) > 1e-4:
                    clean.append(p)
            if closed and len(clean) > 1 and hypot(clean[0][0] - clean[-1][0], clean[0][1] - clean[-1][1]) < 1e-4:
                clean.pop()
            out.append((clean, closed))
        pts = []

    while i < len(tok):
        if re.match(r"[A-Za-z]", tok[i]):
            cmd = tok[i]
            i += 1
        rel = cmd.islower()
        c = cmd.upper()
        if c == "Z":
            end(True)
            x, y = sx, sy
            continue
        if c == "M":
            end(False)
            nx, ny = num(), num()
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            sx, sy = x, y
            pts = [(x, y)]
            cmd = "l" if rel else "L"
            bend = None
            continue
        if not pts:
            pts = [(x, y)]
        if c == "L":
            nx, ny = num(), num()
            x, y = (x + nx, y + ny) if rel else (nx, ny)
            pts.append((x, y))
        elif c == "H":
            nx = num()
            x = x + nx if rel else nx
            pts.append((x, y))
        elif c == "V":
            ny = num()
            y = y + ny if rel else ny
            pts.append((x, y))
        elif c in "CS":
            v = [num() for _ in range(6 if c == "C" else 4)]
            if rel:
                v = [a + (x if k % 2 == 0 else y) for k, a in enumerate(v)]
            if c == "S":                    # carries on smoothly from the curve before it
                v = ([2 * x - bend[0], 2 * y - bend[1]] if bend else [x, y]) + v
            p0, p1, p2, p3 = (x, y), (v[0], v[1]), (v[2], v[3]), (v[4], v[5])
            size = hypot(p1[0] - p0[0], p1[1] - p0[1]) + hypot(p2[0] - p1[0], p2[1] - p1[1]) \
                + hypot(p3[0] - p2[0], p3[1] - p2[1])
            steps = max(4, int(sqrt(size / FLAT) * 0.9))
            for k in range(1, steps + 1):
                t = k / steps
                a, b, e, f = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
                pts.append((a * p0[0] + b * p1[0] + e * p2[0] + f * p3[0], a * p0[1] + b * p1[1] + e * p2[1] + f * p3[1]))
            x, y = p3
            bend = p2
            continue
        elif c == "A":
            rx, ry, rot = num(), num(), num()
            large, sweep = flag(), flag()
            nx, ny = num(), num()
            nx, ny = (x + nx, y + ny) if rel else (nx, ny)
            pts += arc(x, y, rx, ry, rot, large, sweep, nx, ny)
            x, y = nx, ny
        else:
            raise ValueError(f"can't read {cmd} in {d}")
        bend = None
    end(False)
    return out


def arc(x1, y1, rx, ry, rot, large, sweep, x2, y2):
    if rx == 0 or ry == 0 or (x1 == x2 and y1 == y2):
        return [(x2, y2)]
    ph = radians(rot)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    xp, yp = cos(ph) * dx + sin(ph) * dy, -sin(ph) * dx + cos(ph) * dy
    rx, ry = abs(rx), abs(ry)
    lam = xp * xp / rx / rx + yp * yp / ry / ry
    if lam > 1:
        rx, ry = rx * sqrt(lam), ry * sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * yp * yp - ry * ry * xp * xp
    k = sqrt(max(0, num / (rx * rx * yp * yp + ry * ry * xp * xp)))
    if large == sweep:
        k = -k
    cxp, cyp = k * rx * yp / ry, -k * ry * xp / rx
    cx, cy = cos(ph) * cxp - sin(ph) * cyp + (x1 + x2) / 2, sin(ph) * cxp + cos(ph) * cyp + (y1 + y2) / 2
    a1 = atan2((yp - cyp) / ry, (xp - cxp) / rx)
    a2 = atan2((-yp - cyp) / ry, (-xp - cxp) / rx)
    da = a2 - a1
    if sweep and da < 0:
        da += 2 * pi
    elif not sweep and da > 0:
        da -= 2 * pi
    step = 2 * acos(max(0, 1 - FLAT / max(rx, ry)))
    n = max(2, int(abs(da) / step) + 1)
    pts = []
    for i in range(1, n + 1):
        a = a1 + da * i / n
        ex, ey = rx * cos(a), ry * sin(a)
        pts.append((cos(ph) * ex - sin(ph) * ey + cx, sin(ph) * ex + cos(ph) * ey + cy))
    pts[-1] = (x2, y2)
    return pts


# ---------------------------------------------------------------- a line's own outline
def round_to(cx, cy, r, a1, a2):
    """Points on a circle going from angle a1 to a2 the short way round."""
    da = (a2 - a1 + pi) % (2 * pi) - pi
    step = 2 * acos(max(0, 1 - FLAT / r))
    n = max(1, int(abs(da) / step) + 1)
    return [(cx + r * cos(a1 + da * i / n), cy + r * sin(a1 + da * i / n)) for i in range(n + 1)]


def side(points, closed, r):
    """The edge to the left of a line, r away from it."""
    n = len(points)
    segs = []
    for i in range(n if closed else n - 1):
        a, b = points[i], points[(i + 1) % n]
        length = hypot(b[0] - a[0], b[1] - a[1])
        segs.append((a, b, atan2(b[1] - a[1], b[0] - a[0]), length))
    out = []
    count = len(segs)
    if not closed:
        a, _, ang, _ = segs[0]
        out.append((a[0] + r * cos(ang + pi / 2), a[1] + r * sin(ang + pi / 2)))
    for i in range(count if closed else count - 1):
        s, t = segs[i], segs[(i + 1) % count]
        v = s[1]
        turn = (t[2] - s[2] + pi) % (2 * pi) - pi
        n1, n2 = s[2] + pi / 2, t[2] + pi / 2
        if abs(turn) < 0.35:                                # part of a curve: one point does
            k = r / cos(turn / 2)
            m = s[2] + pi / 2 + turn / 2
            out.append((v[0] + k * cos(m), v[1] + k * sin(m)))
        elif turn < 0:                                      # this is the outside of a corner: round it
            out += round_to(v[0], v[1], r, n1, n2)
        else:                                               # the inside of a corner
            reach = r * tan(min(turn, pi - 0.01) / 2)
            if reach <= min(s[3], t[3]):
                k = r / cos(turn / 2)
                m = s[2] + pi / 2 + turn / 2
                out.append((v[0] + k * cos(m), v[1] + k * sin(m)))
            else:
                out += [(v[0] + r * cos(n1), v[1] + r * sin(n1)), v, (v[0] + r * cos(n2), v[1] + r * sin(n2))]
    if not closed:
        _, b, ang, _ = segs[-1]
        out.append((b[0] + r * cos(ang + pi / 2), b[1] + r * sin(ang + pi / 2)))
    return out


def outline(points, closed, r):
    """The shape a round-ended line of width 2r covers, as closed polygons."""
    if len(points) == 1:
        x, y = points[0]
        return [[(x + r * cos(2 * pi * i / 24), y + r * sin(2 * pi * i / 24)) for i in range(24)]]
    back = list(reversed(points))
    if closed:
        return [side(points, True, r), side([back[-1]] + back[:-1], True, r)]
    out = side(points, False, r)
    ang = atan2(points[-1][1] - points[-2][1], points[-1][0] - points[-2][0])
    out += cap(points[-1], r, ang)
    out += side(back, False, r)
    ang = atan2(points[0][1] - points[1][1], points[0][0] - points[1][0])
    out += cap(points[0], r, ang)
    return [out]


def cap(p, r, ang):
    step = 2 * acos(max(0, 1 - FLAT / r))
    n = max(6, int(pi / step) + 1)
    return [(p[0] + r * cos(ang + pi / 2 - pi * i / n), p[1] + r * sin(ang + pi / 2 - pi * i / n)) for i in range(1, n)]


def num(v):
    s = f"{v * SCALE:.2f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def polygon(points):
    out, last = [], None
    for p in points:
        t = f"{num(p[0])} {num(p[1])}"
        if t != last:
            out.append(t)
            last = t
    return "M" + "L".join(out) + "z"


def shape(d):
    return "".join(polygon(pts) for pts, _closed in flatten(d) if len(pts) > 2)


def lines(d, width=WIDTH):
    return "".join(polygon(poly) for pts, closed in flatten(d) for poly in outline(pts, closed, width / 2))


def parts(name):
    """(path, see-through amount) for each piece of an icon. Lines and solid shapes stay apart, because two shapes in
    one path that run in opposite directions would rub each other out."""
    tint, ink, solid = "", "", []
    for p in G[name]:
        if p[0] == "tint":
            tint += shape(p[1])
        elif p[0] == "line":
            ink += lines(p[1])
        elif p[0] == "fill":
            solid.append(shape(p[1]))
        elif p[0] == "solid":
            if p[2] or p[3]:
                raise ValueError(f"{name}: solid shapes with cut-outs aren't supported here")
            solid.append(shape(p[1]))
            ink += lines(p[1])
    return ([(tint, TINT)] if tint else []) + [(x, 1) for x in solid] + ([(ink, 1)] if ink else [])


def svg(name):
    body = "".join(f'<path d="{d}"' + (f' fill-opacity="{a}"' if a != 1 else "") + ' fill="#222222"/>'
                   for d, a in parts(name))
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 16 16">{body}</svg>\n'


def sheet(path, cols=14):
    cw, ch = 92, 78
    rows = -(-len(G) // cols)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{cols * cw}" height="{rows * ch}" font-family="Noto Sans" '
           f'font-size="9"><rect width="100%" height="100%" fill="#fff"/>']
    for i, name in enumerate(G):
        x, y = (i % cols) * cw, (i // cols) * ch
        for dx, dy, size in ((12, 8, 40), (62, 20, 18)):
            out.append(f'<g transform="translate({x + dx} {y + dy}) scale({size / 16})" fill="#33277a">'
                       + "".join(f'<path d="{d}" fill-opacity="{a}"/>' for d, a in parts(name)) + "</g>")
        out.append(f'<text x="{x + cw / 2}" y="{y + 64}" text-anchor="middle" fill="#555">{name}</text>')
    out.append("</svg>")
    with open(path, "w") as f:
        f.write("".join(out))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sheet(sys.argv[1])
    else:
        os.makedirs(OUT, exist_ok=True)
        total = 0
        for old in os.listdir(OUT):
            if old.startswith("dfm-") and old.endswith("-symbolic.svg"):
                os.remove(os.path.join(OUT, old))
        for name in G:
            text = svg(name)
            total += len(text)
            with open(os.path.join(OUT, f"dfm-{name}-symbolic.svg"), "w") as f:
                f.write(text)
        print(f"{len(G)} icons, {total // 1024} KB")
