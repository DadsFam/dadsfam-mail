"""Style sheets, style="..." and old-fashioned attributes, turned into one finished Style per element.

Only what mail uses is here. Anything unknown is skipped, the same as a browser does with it.
"""
import math
import re
import sys
import time
from urllib.parse import quote, unquote


# ---------------------------------------------------------------- values
AUTO = "auto"


class Pct(float):
    """A percentage of something that is known only while laying out."""
    __slots__ = ()


class Em(float):
    """Times the element's own letter size."""
    __slots__ = ()


class Factor(float):
    """A line-height without a unit."""
    __slots__ = ()


class Calc:
    """calc(): a percentage, pixels and ems added together."""
    __slots__ = ("pct", "px", "em")

    def __init__(self, pct=0.0, px=0.0, em=0.0):
        self.pct, self.px, self.em = pct, px, em


class _Word(str):
    __slots__ = ()


INHERIT = _Word("inherit")
INITIAL = _Word("initial")
BOLDER, LIGHTER = _Word("bolder"), _Word("lighter")
SMALLER, LARGER = _Word("smaller"), _Word("larger")
CURRENT = _Word("currentcolor")

_UNITS = {"px": 1.0, "pt": 4 / 3, "in": 96.0, "cm": 96 / 2.54, "mm": 96 / 25.4, "pc": 16.0, "q": 96 / 101.6,
          "rem": 16.0}
# A "+" after a quantifier (a++) means: never give back what was read. Without it, a few hundred odd characters in a
# mail could keep the computer busy for minutes. Every pattern here has to be linear.
_NUM = re.compile(r"([+-]?(?:\d++(?:\.\d*+)?|\.\d++)(?:e[+-]?\d{1,2})?)([a-z%]*+)", re.I)
BIG = 20_000.0                 # no length in a mail is bigger than this


def length(text, unitless=False):
    """"12px" -> 12.0, "50%" -> Pct(50), "1.5em" -> Em(1.5), "auto" -> AUTO; None when it isn't a length."""
    if len(text) > 400:
        return None
    t = text.strip().lower()
    if t == "auto":
        return AUTO
    m = _NUM.fullmatch(t)
    if m:
        n = float(m.group(1))
        if n != n or abs(n) > 1e7:
            return None
        unit = m.group(2)
        if unit == "%":
            return Pct(max(-1000.0, min(1000.0, n)))
        if unit in _UNITS:
            return max(-BIG, min(BIG, n * _UNITS[unit]))
        if unit == "em":
            return Em(max(-500.0, min(500.0, n)))
        if unit in ("ex", "ch"):
            return Em(max(-500.0, min(500.0, n * 0.5)))
        if unit in ("vw", "vh", "vmin", "vmax", "dvw", "dvh", "svh", "lvh"):
            return Pct(n) if unit.endswith("w") else None
        if unit == "" and (n == 0 or unitless):
            return max(-BIG, min(BIG, n))
        return None
    if t.startswith(("calc(", "min(", "max(", "clamp(")):
        return _calc(t)
    return None


_CALC = re.compile(r"\s*+(?:((?:\d++(?:\.\d*+)?|\.\d++)(?:%|[a-z]++)?)|([-+*/(),])|(calc|min|max|clamp)(?=\())\s*+")


def _calc(t):
    toks, pos = [], 0
    while pos < len(t) and len(toks) < 60:
        m = _CALC.match(t, pos)
        if not m or m.end() == pos:
            return None
        toks.append(m.group(1) or m.group(2) or m.group(3))
        pos = m.end()
    i = 0

    def atom(depth):
        nonlocal i
        tok = toks[i] if i < len(toks) else None
        if tok is None or depth > 8:
            raise ValueError
        i += 1
        if tok in ("calc", "min", "max", "clamp"):
            i += 1
            args = [add(depth + 1)]
            while i < len(toks) and toks[i] == ",":
                i += 1
                args.append(add(depth + 1))
            if i >= len(toks) or toks[i] != ")":
                raise ValueError
            i += 1
            if tok == "calc":
                return args[0]
            plain = [a for a in args if isinstance(a, Calc) and not a.pct and not a.em]
            if tok == "clamp":
                return args[1] if len(args) == 3 else args[0]
            if len(plain) == len(args):
                return Calc(px=(min if tok == "min" else max)(a.px for a in plain))
            # min(100%, 600px): the percentage is what the space allows, so it is the safe answer
            rest = [a for a in args if a not in plain]
            return rest[0] if tok == "min" else (plain[0] if plain else rest[0])
        if tok == "(":
            v = add(depth + 1)
            if i >= len(toks) or toks[i] != ")":
                raise ValueError
            i += 1
            return v
        if tok in "+-":
            v = atom(depth + 1)
            return v if tok == "+" else scale(v, -1)
        v = length(tok, unitless=False)
        if v is None:
            return float(tok)               # a plain number, for * and /
        if isinstance(v, Pct):
            return Calc(pct=float(v))
        if isinstance(v, Em):
            return Calc(em=float(v))
        return Calc(px=v) if tok != "0" else 0.0

    def scale(v, f):
        return v * f if isinstance(v, float) else Calc(v.pct * f, v.px * f, v.em * f)

    def mul(depth):
        nonlocal i
        v = atom(depth)
        while i < len(toks) and toks[i] in ("*", "/"):
            op = toks[i]
            i += 1
            w = atom(depth)
            if op == "/":
                if not isinstance(w, float) or not w:
                    raise ValueError
                v = scale(v, 1 / w)
            elif isinstance(w, float):
                v = scale(v, w)
            elif isinstance(v, float):
                v = scale(w, v)
            else:
                raise ValueError
        return v

    def add(depth):
        nonlocal i
        v = mul(depth)
        while i < len(toks) and toks[i] in ("+", "-"):
            op = toks[i]
            i += 1
            w = mul(depth)
            v = Calc(px=v) if isinstance(v, float) else v
            w = Calc(px=w) if isinstance(w, float) else w
            f = 1 if op == "+" else -1
            v = Calc(v.pct + f * w.pct, v.px + f * w.px, v.em + f * w.em)
        return v
    try:
        v = add(0)
    except (ValueError, IndexError, RecursionError):
        return None
    if isinstance(v, float):
        return v
    if not v.em:
        if not v.pct:
            return max(-BIG, min(BIG, v.px))
        if not v.px:
            return Pct(v.pct)
    return v


_NAMES = """aliceblue f0f8ff antiquewhite faebd7 aqua 00ffff aquamarine 7fffd4 azure f0ffff beige f5f5dc bisque ffe4c4
black 000000 blanchedalmond ffebcd blue 0000ff blueviolet 8a2be2 brown a52a2a burlywood deb887 cadetblue 5f9ea0
chartreuse 7fff00 chocolate d2691e coral ff7f50 cornflowerblue 6495ed cornsilk fff8dc crimson dc143c cyan 00ffff
darkblue 00008b darkcyan 008b8b darkgoldenrod b8860b darkgray a9a9a9 darkgreen 006400 darkgrey a9a9a9 darkkhaki bdb76b
darkmagenta 8b008b darkolivegreen 556b2f darkorange ff8c00 darkorchid 9932cc darkred 8b0000 darksalmon e9967a
darkseagreen 8fbc8f darkslateblue 483d8b darkslategray 2f4f4f darkslategrey 2f4f4f darkturquoise 00ced1
darkviolet 9400d3 deeppink ff1493 deepskyblue 00bfff dimgray 696969 dimgrey 696969 dodgerblue 1e90ff firebrick b22222
floralwhite fffaf0 forestgreen 228b22 fuchsia ff00ff gainsboro dcdcdc ghostwhite f8f8ff gold ffd700 goldenrod daa520
gray 808080 green 008000 greenyellow adff2f grey 808080 honeydew f0fff0 hotpink ff69b4 indianred cd5c5c indigo 4b0082
ivory fffff0 khaki f0e68c lavender e6e6fa lavenderblush fff0f5 lawngreen 7cfc00 lemonchiffon fffacd lightblue add8e6
lightcoral f08080 lightcyan e0ffff lightgoldenrodyellow fafad2 lightgray d3d3d3 lightgreen 90ee90 lightgrey d3d3d3
lightpink ffb6c1 lightsalmon ffa07a lightseagreen 20b2aa lightskyblue 87cefa lightslategray 778899
lightslategrey 778899 lightsteelblue b0c4de lightyellow ffffe0 lime 00ff00 limegreen 32cd32 linen faf0e6
magenta ff00ff maroon 800000 mediumaquamarine 66cdaa mediumblue 0000cd mediumorchid ba55d3 mediumpurple 9370db
mediumseagreen 3cb371 mediumslateblue 7b68ee mediumspringgreen 00fa9a mediumturquoise 48d1cc mediumvioletred c71585
midnightblue 191970 mintcream f5fffa mistyrose ffe4e1 moccasin ffe4b5 navajowhite ffdead navy 000080 oldlace fdf5e6
olive 808000 olivedrab 6b8e23 orange ffa500 orangered ff4500 orchid da70d6 palegoldenrod eee8aa palegreen 98fb98
paleturquoise afeeee palevioletred db7093 papayawhip ffefd5 peachpuff ffdab9 peru cd853f pink ffc0cb plum dda0dd
powderblue b0e0e6 purple 800080 rebeccapurple 663399 red ff0000 rosybrown bc8f8f royalblue 4169e1 saddlebrown 8b4513
salmon fa8072 sandybrown f4a460 seagreen 2e8b57 seashell fff5ee sienna a0522d silver c0c0c0 skyblue 87ceeb
slateblue 6a5acd slategray 708090 slategrey 708090 snow fffafa springgreen 00ff7f steelblue 4682b4 tan d2b48c
teal 008080 thistle d8bfd8 tomato ff6347 turquoise 40e0d0 violet ee82ee wheat f5deb3 white ffffff whitesmoke f5f5f5
yellow ffff00 yellowgreen 9acd32 windowtext 000000 window ffffff buttontext 000000 buttonface efefef canvas ffffff
canvastext 000000 highlight 3584e4 highlighttext ffffff graytext 808080 infotext 000000 infobackground fbfcc5
linktext 0000ee menutext 000000 menu ffffff threedface efefef threedshadow 808080 activetext ff0000""".split()


def _hex(h):
    return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)) + (1.0,)


COLOURS = {n: _hex(h) for n, h in zip(_NAMES[::2], _NAMES[1::2])}
CLEAR = (0.0, 0.0, 0.0, 0.0)
COLOURS["transparent"] = CLEAR
_HEX = re.compile(r"#([0-9a-f]{3,8})$", re.I)
_FUNC = re.compile(r"(rgba?|hsla?|hwb|oklab|oklch|lab|lch|color)\(([^()]*)\)$", re.I)
_TURN = re.compile(r"([+-]?[\d.]+)(deg|rad|turn|grad)?$")
_colour_cache = {}


def colour(text):
    """Any CSS colour -> (r, g, b, a) from 0 to 1, CURRENT, or None when it isn't one."""
    t = text.strip().lower()
    got = _colour_cache.get(t, 0)
    if got != 0:
        return got
    got = _colour(t)
    if len(_colour_cache) < 4000:
        _colour_cache[t] = got
    return got


def _part(v, top):
    v = v.strip()
    if v == "none":
        return 0.0
    if v.endswith("%"):
        return float(v[:-1]) / 100
    return float(v) / top


def _colour(t):
    if t in COLOURS:
        return COLOURS[t]
    if t == "currentcolor":
        return CURRENT
    m = _HEX.match(t)
    if m:
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) == 6:
            return _hex(h)
        if len(h) == 8:
            return _hex(h)[:3] + (int(h[6:], 16) / 255,)
        return None
    m = _FUNC.match(t)
    if not m:
        return None
    kind = m.group(1)
    parts = [p for p in re.split(r"[\s,/]+", m.group(2).strip()) if p]
    space = parts.pop(0) if kind == "color" and parts else ""
    if len(parts) not in (3, 4):
        return None
    try:
        a = min(1.0, max(0.0, _part(parts[3], 1))) if len(parts) == 4 else 1.0
        if kind.startswith("rgb"):
            return tuple(min(1.0, max(0.0, _part(p, 255))) for p in parts[:3]) + (a,)
        if kind == "color":
            got = [_part(p, 1) for p in parts[:3]]
            return tuple(min(1.0, max(0.0, _curve(v) if space == "srgb-linear" else v)) for v in got) + (a,)
        if kind in ("oklab", "oklch", "lab", "lch"):
            return _seen(kind, parts) + (a,)
        hue = _TURN.match(parts[0])
        h = float(hue.group(1)) * {"rad": 57.29578, "turn": 360, "grad": 0.9}.get(hue.group(2), 1)
        s, li = (min(1.0, max(0.0, float(p.rstrip("%")) / 100)) for p in parts[1:3])
        import colorsys
        if kind == "hwb":
            base = colorsys.hls_to_rgb((h / 360) % 1, 0.5, 1)
            if s + li >= 1:
                return (s / (s + li),) * 3 + (a,)
            return tuple(c * (1 - s - li) + s for c in base) + (a,)
        return tuple(min(1.0, max(0.0, c)) for c in colorsys.hls_to_rgb((h / 360) % 1, li, s)) + (a,)
    except (ValueError, AttributeError, OverflowError):
        return None


def _curve(v):
    """Amount of light -> the number in a colour code."""
    return 12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055


def _seen(kind, parts):
    """lab(), lch(), oklab() and oklch(): colours described by how the eye sees them."""
    ok = kind.startswith("ok")
    li = _part(parts[0], 1) * (1 if ok or not parts[0].endswith("%") else 100)
    top = 0.4 if ok else 125.0
    if kind.endswith("ch"):
        c = _part(parts[1], 1) * ((0.4 if ok else 150.0) if parts[1].endswith("%") else 1)
        hue = _TURN.match(parts[2])
        h = math.radians(float(hue.group(1)) * {"rad": 57.29578, "turn": 360, "grad": 0.9}.get(hue.group(2), 1))
        a, b = c * math.cos(h), c * math.sin(h)
    else:
        a, b = (_part(p, 1) * (top if p.endswith("%") else 1) for p in parts[1:3])
    if ok:
        x, y, z = ((li + 0.3963377774 * a + 0.2158037573 * b) ** 3, (li - 0.1055613458 * a - 0.0638541728 * b) ** 3,
                   (li - 0.0894841775 * a - 1.291485548 * b) ** 3)
        rgb = (4.0767416621 * x - 3.3077115913 * y + 0.2309699292 * z,
               -1.2684380046 * x + 2.6097574011 * y - 0.3413193965 * z,
               -0.0041960863 * x - 0.7034186147 * y + 1.707614701 * z)
    else:
        fy = (li + 16) / 116
        x, y, z = ((f ** 3 if f ** 3 > 216 / 24389 else (116 * f - 16) * 27 / 24389) * w
                   for f, w in ((fy + a / 500, 0.96422), (fy, 1.0), (fy - b / 200, 0.82521)))
        rgb = (3.1338561 * x - 1.6168667 * y - 0.4906146 * z, -0.9787684 * x + 1.9161415 * y + 0.033454 * z,
               0.0719453 * x - 0.2289914 * y + 1.4052427 * z)
    return tuple(min(1.0, max(0.0, _curve(v))) for v in rgb)


def old_colour(text):
    """bgcolor="#FFF", "ffffff", "red": the forgiving rules for colours in attributes."""
    t = text.strip().lower()
    if not t or t == "transparent":
        return None
    if t in COLOURS:
        return COLOURS[t]
    c = colour(t) if t.startswith("#") or "(" in t else None
    if c and c is not CURRENT:
        return c
    if "(" in t:
        return None
    t = t.lstrip("#")[:128]
    t = re.sub(r"[^0-9a-f]", "0", t)
    while not t or len(t) % 3:
        t += "0"
    n = len(t) // 3
    parts = [t[i * n:(i + 1) * n][-8:] for i in range(3)]
    n = len(parts[0])
    while n > 2 and all(p[0] == "0" for p in parts):
        parts = [p[1:] for p in parts]
        n -= 1
    parts = [p[:2].rjust(2, "0") for p in parts]
    return _hex("".join(parts))


# ---------------------------------------------------------------- the finished style
class Style:
    """Everything about how one element looks. What isn't passed on to children has its default here."""
    display = "inline"
    width = height = minw = maxw = minh = maxh = None
    mt = mr = mb = ml = 0.0
    pt = pr = pb = pl = 0.0
    bt = br = bb = bl = 3.0
    st = sr = sb = sl = None
    ct = cr = cb = cl = None
    r1 = r2 = r3 = r4 = 0.0
    bg = None
    bgimg = bgrepeat = bgpos = bgsize = None
    valign = "baseline"
    side = None                 # float
    clear = None
    box = "content"
    opacity = 1.0
    overflow = None
    layout = None
    direction_ = None
    justify = None
    grow = 0.0
    gone = False
    own_under = None
    edges = False               # has a border, padding or background

    def passed_on(self):
        d = self.__dict__.get("_pass")
        if d is None:
            me = self.__dict__
            d = {k: me[k] for k in INHERITED}
            self._pass = d
        return d

    def __repr__(self):
        return "<Style " + " ".join(f"{k}={v!r}" for k, v in self.__dict__.items() if k != "_pass") + ">"


INHERITED = ("color", "family", "size", "kw", "weight", "italic", "lh", "spacing", "align", "transform", "white",
             "rtl", "indent", "marker", "inside", "hidden", "collapse", "gaph", "gapv", "href", "under", "strike",
             "cell_pad", "caps", "symbol")

MONO = "monospace"
# What a message looks like where its sender didn't say: the same as on Linux (build_view_html in mime.py).
BASE_FONT = "Segoe UI, Arial" if sys.platform == "win32" else "Adwaita Sans, Inter, Cantarell, Noto Sans, sans-serif"
BASE_SIZE, BASE_LINE, MARGIN = 15.0, 1.6, 20.0
DAY = {"text": "#1b1b24", "muted": "#5d6070", "card": "#ffffff", "accent_text": "#1a5fd0", "line": "rgba(40,40,70,0.16)"}
NIGHT = {"text": "#f1f1f6", "muted": "#b3b5c4", "card": "#1b1b24", "accent_text": "#9db8ff",
         "line": "rgba(214,212,255,0.16)"}


def look(colours=None, dark=False):
    """{name: (r, g, b, a)} for words, quotes, paper, links and lines. colours: the app's own ones, as CSS."""
    out = {}
    for name, usual in (NIGHT if dark else DAY).items():
        c = colour(str((colours or {}).get(name) or usual))
        out[name] = c if c and c is not CURRENT else colour(usual)
    if out["card"][3] < 1:
        out["card"] = out["card"][:3] + (1.0,)
    return out


def anonymous(parent, display, **more):
    """The style of a box no element asked for, such as the cell around loose things in a table row."""
    s = Style.__new__(Style)
    d = s.__dict__
    d.update(parent.passed_on())
    d["display"] = display
    d["bt"] = d["br"] = d["bb"] = d["bl"] = 0.0
    d.update(more)
    return s


def root_style(rtl=False, ink=None):
    s = Style()
    s.__dict__.update(color=ink or colour(DAY["text"]), family=BASE_FONT, size=BASE_SIZE, kw=False, weight=400,
                      italic=False, lh=Factor(BASE_LINE), spacing=0.0, align="start", transform=None, white="normal", rtl=rtl,
                      indent=0.0, marker="disc", inside=False, hidden=False, collapse=False, gaph=0.0, gapv=0.0,
                      href=None, under=None, strike=None, cell_pad=None, caps=False, symbol=None)
    s.display = "block"
    s.mt = s.mr = s.mb = s.ml = MARGIN
    return s


_FAMILY = re.compile(r"""\s*+(?:"([^"]*+)"|'([^']*+)'|([^,]*+))\s*+(?:,|$)""")
_family_cache = {}


def family(text):
    got = _family_cache.get(text)
    if got is not None:
        return got or None
    out, pos, t = [], 0, text.strip()
    while pos < len(t) and len(out) < 12:
        m = _FAMILY.match(t, pos)
        if not m or m.end() == pos:
            break
        pos = m.end()
        name = next((g for g in m.groups() if g), "").strip().strip("\"'")
        name = re.sub(r"[^\w .+-]", "", name)[:60].strip()
        if name and name.lower() not in ("inherit", "initial"):
            out.append(name)
    got = ", ".join(out)
    if len(_family_cache) < 2000:
        _family_cache[text] = got
    return got or None


SIZES = {"xx-small": 9.0, "x-small": 10.0, "small": 13.0, "medium": 16.0, "large": 18.0, "x-large": 24.0,
         "xx-large": 32.0, "xxx-large": 48.0, "-webkit-xxx-large": 48.0}
FONT_TAG = {1: 10.0, 2: 13.0, 3: 16.0, 4: 18.0, 5: 24.0, 6: 32.0, 7: 48.0}


# ---------------------------------------------------------------- declarations
_GROUP = r"""\((?:[^()"']++|"[^"]*+"|'[^']*+'|\([^()]*+\))*+\)"""                     # (...) with one more inside
_SPLIT = re.compile(r"""(?:[^;"'(]++|"[^"]*+"|'[^']*+'|""" + _GROUP + r"""|["'(])++""")
_WORDS = re.compile(r"""(?:[^\s()"',/]++|""" + _GROUP + r"""|"[^"]*+"|'[^']*+')++|[,/]""")
_COMMENT = re.compile(r"/\*.*?(?:\*/|$)", re.S)
_NOT_SPACE = re.compile(r"\S")
_BORDER_STYLES = {"none", "hidden", "dotted", "dashed", "solid", "double", "groove", "ridge", "inset", "outset"}
_BORDER_WIDTHS = {"thin": 1.0, "medium": 3.0, "thick": 5.0}
_DISPLAY = {"block": "block", "inline": "inline", "inline-block": "inline-block", "inline-table": "inline-table",
            "table": "table", "table-row": "row", "table-cell": "cell", "table-row-group": "section",
            "table-header-group": "head", "table-footer-group": "foot", "table-caption": "caption",
            "table-column": "none", "table-column-group": "none", "list-item": "item", "none": "none",
            "flex": "flex", "inline-flex": "inline-block", "grid": "block", "inline-grid": "inline-block",
            "flow-root": "block", "contents": "inline", "run-in": "block", "-webkit-box": "block",
            "-webkit-inline-box": "inline-block", "-webkit-flex": "flex"}
_ALIGN = {"left": "left", "right": "right", "center": "center", "justify": "justify", "start": "start", "end": "end",
          "-webkit-center": "wcenter", "-webkit-left": "wleft", "-webkit-right": "wright", "middle": "center",
          "-webkit-auto": "start"}
_VALIGN = {"top", "middle", "bottom", "baseline", "sub", "super", "text-top", "text-bottom"}
_SIDES = (("t", "top"), ("r", "right"), ("b", "bottom"), ("l", "left"))
_decl_cache = {}


def declarations(text):
    """"margin:0 auto; color:red" -> ((attribute, value, important), ...)"""
    got = _decl_cache.get(text)
    if got is not None:
        return got
    out = []
    src = text[:200_000]
    if "/*" in src:
        src = _COMMENT.sub(" ", src)
    parts = src.split(";") if not ("(" in src or '"' in src or "'" in src) else _SPLIT.findall(src)
    for part in parts[:400]:
        name, colon, value = part.partition(":")
        if not colon:
            continue
        name = name.strip().lower()
        fn = _READ.get(name)
        if fn is None:
            continue
        value = value.strip()
        important = False
        if "!" in value:
            value, _, bang = value.rpartition("!")
            important = bang.strip().lower() == "important"
            value = value.strip()
        if not value:
            continue
        low = value.lower()
        if low in ("inherit", "initial", "unset", "revert"):
            attrs = _ATTRS.get(name, ())
            for a in attrs:
                word = INHERIT if low == "inherit" or (low == "unset" and a in INHERITED) else INITIAL
                out.append((a, word, important))
            continue
        try:
            pairs = fn(value)
        except (ValueError, IndexError, TypeError):
            continue
        if pairs:
            for a, v in pairs:
                out.append((a, v, important))
    got = tuple(out)
    if len(_decl_cache) < 6000 and len(text) < 2000:
        _decl_cache[text] = got
    return got


def _len(attr, negative=False, auto=False, none=None):
    def read(v):
        n = length(v)
        if n is None:
            return none and v.strip().lower() in none and [(attr, None)]
        if n is AUTO:
            return [(attr, AUTO if auto else None)]
        if not negative and not isinstance(n, Calc) and n < 0:
            return None
        return [(attr, n)]
    return read


def _four(attrs, one):
    def read(v):
        w = [x for x in _WORDS.findall(v) if x not in ",/"]
        if not 1 <= len(w) <= 4:
            return None
        vals = []
        for x in w:
            got = one(x)
            if got is None:
                return None
            vals.append(got)
        t = vals[0]
        r = vals[1] if len(vals) > 1 else t
        b = vals[2] if len(vals) > 2 else t
        le = vals[3] if len(vals) > 3 else r
        return list(zip(attrs, (t, r, b, le)))
    return read


def _pad_one(x):
    n = length(x)
    return None if n is None or n is AUTO or (not isinstance(n, Calc) and n < 0) else n


def _border_width(x):
    x = x.lower()
    if x in _BORDER_WIDTHS:
        return _BORDER_WIDTHS[x]
    n = length(x)
    if n is None or n is AUTO or isinstance(n, (Pct, Calc)) or n < 0:
        return None
    return n


def _border_style(x):
    x = x.lower()
    return x if x in _BORDER_STYLES else None


def _border(sides):
    def read(v):
        w = s = c = None
        for x in _WORDS.findall(v):
            if s is None and _border_style(x):
                s = _border_style(x)
            elif w is None and _border_width(x) is not None:
                w = _border_width(x)
            elif c is None and colour(x) is not None:
                c = colour(x)
            else:
                return None
        out = []
        for k in sides:
            out += [("b" + k, 3.0 if w is None else w), ("s" + k, s), ("c" + k, None if c is CURRENT else c)]
        return out
    return read


def _colour_prop(attr):
    def read(v):
        c = colour(v)
        return None if c is None else [(attr, c)]
    return read


def _border_colour(k):
    def read(v):
        c = colour(v)
        return None if c is None else [("c" + k, None if c is CURRENT else c)]
    return read


_URL = re.compile(r"""url\(\s*+(?:"([^"]*+)"|'([^']*+)'|([^)]*+))\s*+\)""", re.I)
_GRADIENT = re.compile(r"(?:-webkit-|-moz-|-o-)?(repeating-)?(linear|radial|conic)-gradient\((.*)\)$", re.I | re.S)


def image(v):
    """A background picture: ("url", address) or ("linear", angle, stops) / ("radial", stops)."""
    m = _URL.match(v)
    if m:
        u = next((g for g in m.groups() if g), "").strip()
        return ("url", u) if u else None
    m = _GRADIENT.match(v)
    if not m:
        return None
    args, depth, cur = [], 0, ""
    for ch in m.group(3):
        if ch == "," and not depth:
            args.append(cur.strip())
            cur = ""
            continue
        depth += (ch == "(") - (ch == ")")
        cur += ch
    args.append(cur.strip())
    angle = 180.0
    old = v.lower().startswith(("-webkit-", "-moz-", "-o-"))
    first = args[0].lower()
    if m.group(2).lower() == "linear":
        am = re.match(r"([+-]?[\d.]+)(deg|rad|turn|grad)$", first)
        corner = first[3:] if first.startswith("to ") else first
        words = set(corner.split())
        if am:
            angle = float(am.group(1)) * {"rad": 57.29578, "turn": 360, "grad": 0.9, "deg": 1}[am.group(2)]
            if old:
                angle = 90 - angle
            args = args[1:]
        elif words and words <= {"top", "bottom", "left", "right"}:
            x = ("right" in words) - ("left" in words)
            y = ("bottom" in words) - ("top" in words)
            if old:
                x, y = -x, -y
            angle = {(0, -1): 0, (1, -1): 45, (1, 0): 90, (1, 1): 135, (0, 1): 180, (-1, 1): 225, (-1, 0): 270,
                     (-1, -1): 315}.get((x, y), 180)
            args = args[1:]
    elif colour(_WORDS.findall(first)[0] if _WORDS.findall(first) else "") is None:
        args = args[1:]
    stops = []
    for a in args[:24]:
        words = _WORDS.findall(a)
        if not words:
            continue
        c = colour(words[0])
        if c is None or c is CURRENT:
            continue
        pos = length(words[1]) if len(words) > 1 else None
        stops.append((c, float(pos) / 100 if isinstance(pos, Pct) else None))
    if not stops:
        return None
    if len(stops) == 1:
        stops = stops * 2
    stops[0] = (stops[0][0], stops[0][1] if stops[0][1] is not None else 0.0)
    stops[-1] = (stops[-1][0], stops[-1][1] if stops[-1][1] is not None else 1.0)
    i = 1
    while i < len(stops):
        if stops[i][1] is None:
            j = i
            while stops[j][1] is None:
                j += 1
            a, b = stops[i - 1][1], stops[j][1]
            for k in range(i, j):
                stops[k] = (stops[k][0], a + (b - a) * (k - i + 1) / (j - i + 1))
            i = j
        i += 1
    low = 0.0
    for k, (c, p) in enumerate(stops):
        low = min(1.0, max(low, p))
        stops[k] = (c, low)
    if m.group(2).lower() == "linear":
        return ("linear", angle % 360, tuple(stops))
    return ("radial", tuple(stops))


def _background(v):
    # several layers: the last one has the colour; the first picture is the one on top
    layers, depth, cur = [], 0, ""
    for ch in v:
        if ch == "," and not depth:
            layers.append(cur)
            cur = ""
            continue
        depth += (ch == "(") - (ch == ")")
        cur += ch
    layers.append(cur)
    out = {"bg": None, "bgimg": None, "bgrepeat": None, "bgpos": None, "bgsize": None}
    for n, layer in enumerate(layers[:6]):
        pos, size, slash = [], [], False
        for x in _WORDS.findall(layer):
            low = x.lower()
            if x == "/":
                slash = True
                continue
            img = image(x) if "(" in x else None
            if img:
                if out["bgimg"] is None:
                    out["bgimg"] = img
                continue
            c = colour(x)
            if c is not None:
                out["bg"] = c
            elif low in ("repeat", "no-repeat", "repeat-x", "repeat-y"):
                if out["bgrepeat"] is None:
                    out["bgrepeat"] = low
            elif low in ("left", "right", "top", "bottom", "center", "cover", "contain", "auto") \
                    or length(x) is not None:
                (size if slash else pos).append(low)
            elif low in ("scroll", "fixed", "local", "none", "border-box", "padding-box", "content-box", "round",
                         "space"):
                pass
            else:
                return None
        if pos and out["bgpos"] is None:
            out["bgpos"] = tuple(pos[:2])
        if size and out["bgsize"] is None:
            out["bgsize"] = tuple(size[:2])
    return list(out.items())


def _bg_image(v):
    if v.lower() == "none":
        return [("bgimg", None)]
    for x in _WORDS.findall(v):
        got = image(x) if "(" in x else None
        if got:
            return [("bgimg", got)]
    return None


def _size(v):
    low = v.lower()
    if low in SIZES:
        return [("size", _Keyword(SIZES[low]))]
    if low == "smaller":
        return [("size", SMALLER)]
    if low == "larger":
        return [("size", LARGER)]
    n = length(v)
    if n is None or n is AUTO or (not isinstance(n, Calc) and n < 0):
        return None
    return [("size", n)]


class _Keyword(float):
    __slots__ = ()


def _weight(v):
    low = v.lower()
    if low == "bold":
        return [("weight", 700)]
    if low == "normal":
        return [("weight", 400)]
    if low == "bolder":
        return [("weight", BOLDER)]
    if low == "lighter":
        return [("weight", LIGHTER)]
    n = float(low)
    return [("weight", int(n))] if 1 <= n <= 1000 else None


def _line_height(v):
    low = v.lower()
    if low == "normal":
        return [("lh", None)]
    try:
        n = float(low)
        return [("lh", Factor(min(n, 100)))] if n >= 0 else None
    except ValueError:
        pass
    n = length(v)
    if n is None or n is AUTO or (not isinstance(n, Calc) and n < 0):
        return None
    return [("lh", n)]


def _font(v):
    if v.lower() in ("caption", "icon", "menu", "message-box", "small-caption", "status-bar"):
        return None
    words = list(_WORDS.finditer(v))
    out = {"italic": False, "weight": 400, "caps": False, "lh": None}
    i = 0
    while i < len(words):
        x = words[i].group()
        low = x.lower()
        if low in ("italic", "oblique"):
            out["italic"] = True
        elif low in ("bold", "bolder", "lighter") or re.fullmatch(r"[1-9]00", low):
            out["weight"] = dict(_weight(low))["weight"]
        elif low == "small-caps":
            out["caps"] = True
        elif low in ("normal", "condensed", "expanded", "semi-condensed", "semi-expanded"):
            pass
        else:
            break
        i += 1
    if i >= len(words):
        return None
    size = _size(words[i].group())
    if not size:
        return None
    out["size"] = size[0][1]
    i += 1
    if i + 1 < len(words) and words[i].group() == "/":
        lh = _line_height(words[i + 1].group())
        if lh:
            out["lh"] = lh[0][1]
        i += 2
    if i >= len(words):
        return None
    fam = family(v[words[i].start():])
    if not fam:
        return None
    out["family"] = fam
    return list(out.items())


def _decoration(v):
    low = set(v.lower().split())
    if low & {"underline", "line-through", "overline", "none", "blink"}:
        under = "underline" in low
        strike = "line-through" in low
        c = next((colour(x) for x in _WORDS.findall(v) if colour(x) is not None), None)
        return [("own_under", (under, strike, None if c is CURRENT else c))]
    return None


def _list_style(v):
    out = []
    for x in _WORDS.findall(v):
        low = x.lower()
        if low in ("inside", "outside"):
            out.append(("inside", low == "inside"))
        elif low in MARKERS:
            out.append(("marker", low))
    return out


MARKERS = {"none", "disc", "circle", "square", "decimal", "decimal-leading-zero", "lower-alpha", "upper-alpha",
           "lower-latin", "upper-latin", "lower-roman", "upper-roman", "lower-greek"}


def _radius(attr):
    def read(v):
        w = _WORDS.findall(v)
        n = length(w[0]) if w else None
        return None if n is None or n is AUTO or (not isinstance(n, Calc) and n < 0) else [(attr, n)]
    return read


def _choice(attr, table):
    def read(v):
        low = v.lower()
        if isinstance(table, dict):
            return [(attr, table[low])] if low in table else None
        return [(attr, low)] if low in table else None
    return read


def _gap(v):
    w = [_pad_one(x) for x in v.split()]
    if not w or None in w or len(w) > 2:
        return None
    return [("gaph", w[0]), ("gapv", w[-1])]


def _flex(v):
    w = v.lower().split()
    if w[0] in ("none", "initial"):
        return [("grow", 0.0)]
    if w[0] == "auto":
        return [("grow", 1.0)]
    out = [("grow", max(0.0, float(w[0])))]
    n = length(w[-1]) if len(w) > 1 else None
    if n is not None and n is not AUTO and (isinstance(n, Pct) or (type(n) is float and n > 1)) and not w[-1].isdigit():
        out.append(("width", n))
    return out


def _valign(v):
    low = v.lower()
    if low in _VALIGN:
        return [("valign", low)]
    n = length(v)
    return None if n is None or n is AUTO else [("valign", n)]


def _opacity(v):
    n = float(v.rstrip("%")) / (100 if v.endswith("%") else 1)
    return [("opacity", min(1.0, max(0.0, n)))]


def _spacing(v):
    if v.lower() == "normal":
        return [("spacing", 0.0)]
    n = length(v)
    return None if n is None or n is AUTO or isinstance(n, (Pct, Calc)) else [("spacing", n)]


_READ = {
    "color": _colour_prop("color"), "background-color": _colour_prop("bg"), "background": _background,
    "background-image": _bg_image,
    "background-repeat": _choice("bgrepeat", {"repeat", "no-repeat", "repeat-x", "repeat-y"}),
    "background-size": lambda v: [("bgsize", tuple(v.lower().split(",")[0].split()[:2]))],
    "background-position": lambda v: [("bgpos", tuple(v.lower().split(",")[0].split()[:2]))],
    "width": _len("width"), "height": _len("height"), "min-width": _len("minw"), "min-height": _len("minh"),
    "max-width": _len("maxw", none=("none",)), "max-height": _len("maxh", none=("none",)),
    "margin": _four(("mt", "mr", "mb", "ml"), length), "padding": _four(("pt", "pr", "pb", "pl"), _pad_one),
    "border": _border("trbl"),
    "border-width": _four(("bt", "br", "bb", "bl"), _border_width),
    "border-style": _four(("st", "sr", "sb", "sl"), _border_style),
    "border-color": lambda v: [(a, None if c is CURRENT else c) for a, c in
                               (_four(("ct", "cr", "cb", "cl"), colour)(v) or ())],
    "border-radius": lambda v: _four(("r1", "r2", "r3", "r4"), _pad_one)(v.split("/")[0]),
    "-webkit-border-radius": lambda v: _four(("r1", "r2", "r3", "r4"), _pad_one)(v.split("/")[0]),
    "border-top-left-radius": _radius("r1"), "border-top-right-radius": _radius("r2"),
    "border-bottom-right-radius": _radius("r3"), "border-bottom-left-radius": _radius("r4"),
    "font": _font, "font-size": _size, "font-weight": _weight,
    "font-family": lambda v: [("family", family(v))] if family(v) else None,
    "font-style": lambda v: [("italic", v.lower().startswith(("italic", "oblique")))],
    "font-variant": lambda v: [("caps", "small-caps" in v.lower())],
    "line-height": _line_height, "letter-spacing": _spacing,
    "text-align": _choice("align", _ALIGN), "text-decoration": _decoration, "text-decoration-line": _decoration,
    "text-transform": _choice("transform", {"uppercase": "upper", "lowercase": "lower", "capitalize": "title",
                                            "none": None}),
    "text-indent": lambda v: None if length(v.split()[0]) in (None, AUTO) else [("indent", length(v.split()[0]))],
    "white-space": _choice("white", {"normal", "nowrap", "pre", "pre-wrap", "pre-line", "break-spaces"}),
    "display": _choice("display", _DISPLAY), "vertical-align": _valign,
    "float": _choice("side", {"left": "left", "right": "right", "none": None}),
    "clear": _choice("clear", {"left": "left", "right": "right", "both": "both", "none": None}),
    "box-sizing": _choice("box", {"border-box": "border", "content-box": "content"}),
    "opacity": _opacity, "visibility": _choice("hidden", {"visible": False, "hidden": True, "collapse": True}),
    "overflow": _choice("overflow", {"visible": None, "hidden": "hidden", "auto": "auto", "scroll": "auto",
                                     "clip": "hidden"}),
    "list-style": _list_style, "list-style-type": _choice("marker", MARKERS),
    "list-style-position": _choice("inside", {"inside": True, "outside": False}),
    "table-layout": _choice("layout", {"fixed": "fixed", "auto": None}),
    "border-collapse": _choice("collapse", {"collapse": True, "separate": False}), "border-spacing": _gap,
    "direction": _choice("rtl", {"rtl": True, "ltr": False}),
    "flex-direction": _choice("direction_", {"row", "column", "row-reverse", "column-reverse"}),
    "justify-content": lambda v: [("justify", v.lower())],
    "flex-grow": lambda v: [("grow", max(0.0, float(v)))], "flex": _flex,
    "mso-hide": lambda v: [("gone", True)] if v.lower() == "all" else None,
}
for _k, _side in _SIDES:
    _READ["margin-" + _side] = _len("m" + _k, negative=True, auto=True)
    _READ["padding-" + _side] = _len("p" + _k)
    _READ["border-" + _side] = _border(_k)
    _READ[f"border-{_side}-width"] = (lambda k: lambda v: None if _border_width(v) is None
                                      else [("b" + k, _border_width(v))])(_k)
    _READ[f"border-{_side}-style"] = (lambda k: lambda v: None if _border_style(v) is None
                                      else [("s" + k, _border_style(v))])(_k)
    _READ[f"border-{_side}-color"] = _border_colour(_k)

_ATTRS = {"color": ("color",), "background-color": ("bg",), "background": ("bg", "bgimg"), "width": ("width",),
          "height": ("height",), "max-width": ("maxw",), "min-width": ("minw",), "max-height": ("maxh",),
          "min-height": ("minh",), "margin": ("mt", "mr", "mb", "ml"), "padding": ("pt", "pr", "pb", "pl"),
          "border": ("bt", "br", "bb", "bl", "st", "sr", "sb", "sl", "ct", "cr", "cb", "cl"),
          "font-size": ("size",), "font-weight": ("weight",), "font-family": ("family",), "font-style": ("italic",),
          "font": ("size", "weight", "family", "italic", "lh"), "line-height": ("lh",),
          "letter-spacing": ("spacing",), "text-align": ("align",), "text-transform": ("transform",),
          "white-space": ("white",), "display": ("display",), "vertical-align": ("valign",), "float": ("side",),
          "visibility": ("hidden",), "list-style-type": ("marker",), "text-indent": ("indent",),
          "border-collapse": ("collapse",), "text-decoration": ("own_under",)}
_START = None                  # a root style, for "initial"


# ---------------------------------------------------------------- selectors
_SEL = re.compile(r"""(?P<tag>[a-zA-Z][\w-]*+|\*)|\#(?P<id>(?:[\w-]|[^\x00-\x7f]|\\.)++)|\.(?P<cls>(?:[\w-]|[^\x00-\x7f]|\\.)++)
    |\[\s*+(?P<attr>[\w:-]++)\s*+(?:(?P<op>[~|^$*]?=)\s*+(?:"(?P<v1>[^"]*+)"|'(?P<v2>[^']*+)'|(?P<v3>[^\]\s]++))
        \s*+[iIsS]?\s*+)?\]
    |(?P<pe>::[\w-]++(?:\([^)]*+\))?)|:(?P<pc>[\w-]++)(?:\((?P<arg>[^()]*+(?:\([^()]*+\)[^()]*+)*+)\))?
    |\s*+(?P<comb>[>+~])\s*+|(?P<ws>\s++)""", re.X)


class _Compound:
    __slots__ = ("tag", "ids", "classes", "tests", "comb")

    def __init__(self):
        self.tag = None
        self.ids = []
        self.classes = []
        self.tests = []
        self.comb = None             # how it hangs on the part to its left

    def match(self, node):
        if self.tag is not None and node.tag != self.tag:
            return False
        if self.ids and any(node.attrs.get("id") != i for i in self.ids):
            return False
        if self.classes:
            have = node.classes
            if have is None:
                have = node.classes = node.attrs.get("class", "").split()
            for c in self.classes:
                if c not in have:
                    return False
        for t in self.tests:
            if not t(node):
                return False
        return True


def _attr_test(name, op, value):
    name = name.lower()

    def test(node):
        v = node.attrs.get(name)
        if v is None:
            return False
        if op is None:
            return True
        if op == "=":
            return v == value
        if not value:
            return False
        if op == "~=":
            return value in v.split()
        if op == "|=":
            return v == value or v.startswith(value + "-")
        if op == "^=":
            return v.startswith(value)
        if op == "$=":
            return v.endswith(value)
        return value in v
    return test


def _sisters(node):
    """The elements with the same parent, and where this one stands: counted once for all of them."""
    up = node.up
    if up is None:
        return [node], 0
    got = up.elems
    if got is None:
        got = up.elems = [k for k in up.kids if type(k) is not str]
        kinds = {}
        for i, k in enumerate(got):
            n = kinds[k.tag] = kinds.get(k.tag, 0) + 1
            k.place, k.nth = i, n
        up.kinds = kinds
    return got, node.place


def _nth(arg, last=False, same=False):
    a = arg.strip().lower()
    if a == "odd":
        step, start = 2, 1
    elif a == "even":
        step, start = 2, 0
    else:
        m = re.fullmatch(r"([+-]?\d*)n\s*(?:([+-])\s*(\d+))?|([+-]?\d+)", a)
        if not m:
            return None
        if m.group(4):
            step, start = 0, int(m.group(4))
        else:
            s = m.group(1)
            step = int(s + "1") if s in ("", "+", "-") else int(s)
            start = int((m.group(2) or "+") + (m.group(3) or "0"))

    def test(node):
        if node.up is None:
            return False
        all_, n = _sisters(node)
        if same:
            n = node.up.kinds[node.tag] - node.nth if last else node.nth - 1
        elif last:
            n = len(all_) - 1 - n
        n += 1 - start
        return n == 0 if not step else (n % step == 0 and n // step >= 0)
    return test


def _pseudo(name, arg):
    name = name.lower()
    if name in ("link", "any-link"):
        return lambda n: n.tag == "a" and "href" in n.attrs
    if name in ("first-child", "nth-child") and (arg or name == "first-child"):
        return _nth(arg or "1")
    if name in ("last-child", "nth-last-child") and (arg or name == "last-child"):
        return _nth(arg or "1", last=True)
    if name in ("first-of-type", "nth-of-type") and (arg or name == "first-of-type"):
        return _nth(arg or "1", same=True)
    if name in ("last-of-type", "nth-last-of-type") and (arg or name == "last-of-type"):
        return _nth(arg or "1", last=True, same=True)
    if name == "only-child":
        return lambda n: len(_sisters(n)[0]) == 1
    if name == "empty":
        return lambda n: not n.kids
    if name == "root":
        return lambda n: n.up is None
    if name == "checked":
        return lambda n: n.on and n.tag == "input"
    if name in ("not", "is", "where", "matches", "-webkit-any") and arg:
        inner = [selector(s) for s in split_commas(arg)]
        if None in inner or any(len(s[0]) != 1 for s in inner):
            return None
        want = name != "not"
        return lambda n: any(s[0][0].match(n) for s in inner) == want
    return None


def split_commas(text):
    out, depth, cur = [], 0, []
    for ch in text:
        if ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
            continue
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        cur.append(ch)
    out.append("".join(cur))
    return out


def selector(text):
    """One selector -> ([compounds, right to left], specificity), or None when it can't match here."""
    text = text.strip()
    if not text or len(text) > 600:
        return None
    parts, cur, fresh = [], _Compound(), True
    a = b = c = 0
    pos = 0
    while pos < len(text):
        m = _SEL.match(text, pos)
        if not m:
            return None
        pos = m.end()
        if m.group("comb") or m.group("ws"):
            if fresh:
                if m.group("ws"):
                    continue
                return None
            parts.append(cur)
            cur = _Compound()
            cur.comb = m.group("comb") or " "
            fresh = True
            if len(parts) > 12:
                return None
            continue
        fresh = False
        if m.group("tag"):
            if m.group("tag") != "*":
                cur.tag = m.group("tag").lower()
                c += 1
        elif m.group("id"):
            cur.ids.append(m.group("id").replace("\\", ""))
            a += 1
        elif m.group("cls"):
            cur.classes.append(m.group("cls").replace("\\", ""))
            b += 1
        elif m.group("attr"):
            v = next((g for g in m.group("v1", "v2", "v3") if g is not None), None)
            cur.tests.append(_attr_test(m.group("attr"), m.group("op"), v))
            b += 1
        elif m.group("pe"):
            return None
        else:
            t = _pseudo(m.group("pc"), m.group("arg"))
            if t is None:
                return None
            cur.tests.append(t)
            b += 1
    if fresh:
        return None
    parts.append(cur)
    parts.reverse()
    return parts, (a, b, c)


# ---------------------------------------------------------------- media
_FEATURE = re.compile(r"\(\s*+([\w-]++)\s*+(?::([^()]*+))?\)")
_RANGE = re.compile(r"\(\s*+(?:([\d.]++[a-z]++)\s*+(<=?|>=?)\s*+)?width\s*+(?:(<=?|>=?|=)\s*+([\d.]++[a-z]++)\s*+)?\)")


def media_true(text, width, medium="screen"):
    """Does "@media only screen and (max-width: 600px)" hold for this width?"""
    text = text.strip().lower()
    if not text:
        return True
    return any(_query(q.strip(), width, medium) for q in split_commas(text))


def _query(q, width, medium):
    no = False
    if q.startswith("not "):
        no, q = True, q[4:]
    if q.startswith("only "):
        q = q[5:]
    ok = True
    kind = re.match(r"([a-z-]+)", q)
    if kind and kind.group(1) not in ("and",):
        # on paper a mail should look as it does on the screen, and most senders only thought of the screen
        ok = kind.group(1) in ("all", medium) or (medium == "print" and kind.group(1) == "screen" and not no)
    for m in _RANGE.finditer(q):
        for val, op, left in ((m.group(1), m.group(2), True), (m.group(4), m.group(3), False)):
            if val is None:
                continue
            n = length(val)
            n = n * 16 if isinstance(n, Em) else n
            if n is None or n is AUTO:
                return False
            x, y = (n, width) if left else (width, n)
            ok = ok and {"<": x < y, "<=": x <= y, ">": x > y, ">=": x >= y, "=": x == y}[op]
    for name, value in _FEATURE.findall(_RANGE.sub("", q)):
        ok = ok and _feature(name, value.strip(), width)
    return ok != no


def _feature(name, value, width):
    if name in ("min-width", "max-width", "width", "min-device-width", "max-device-width", "device-width"):
        n = length(value) if value else None
        if n is None or n is AUTO or isinstance(n, (Pct, Calc)):
            return name == "width" and not value
        if isinstance(n, Em):
            n = float(n) * 16
        have = max(width, 1280) if "device" in name else width
        return have >= n if name.startswith("min") else have <= n if name.startswith("max") else abs(have - n) < 1
    if name.endswith("device-pixel-ratio") or name.endswith("resolution"):
        m = re.match(r"([\d.]+)", value or "1")
        n = float(m.group(1)) if m else 99
        if value.endswith("dpi"):
            n /= 96
        return n <= 1 if "min-" in name else n >= 1
    if name == "orientation":
        return value == "landscape"
    if name == "prefers-color-scheme":
        return value == "light"
    if name in ("hover", "any-hover"):
        return value != "none"
    if name in ("pointer", "any-pointer"):
        return value in ("", "fine")
    if name == "color":
        return True
    return False


# ---------------------------------------------------------------- sheets
class _Rule:
    __slots__ = ("parts", "spec", "order", "decls", "media", "text")

    def __init__(self, parts, spec, order, decls, media, text=""):
        self.parts, self.spec, self.order, self.decls, self.media, self.text = parts, spec, order, decls, media, text


MAX_RULES = 6000
_AT = re.compile(r"@([\w-]+)")


MAX_MEDIA = 300
_OWN = re.compile(r"(?<![\w-])(--[\w-]++)\s*+:\s*+([^;{}]*+)")


def fill(text, known, depth=0, left=None):
    """Put the values of var(--name, otherwise) in their place. left: how many more we are willing to do."""
    out, pos = [], 0
    left = left if left is not None else [3000]
    while True:
        i = text.find("var(", pos)
        left[0] -= 1
        if i < 0 or depth > 5 or left[0] < 0:
            out.append(text[pos:])
            break
        n, j = 1, i + 4
        while j < len(text) and n:
            n += {"(": 1, ")": -1}.get(text[j], 0)
            j += 1
        name, _, other = text[i + 4:j - 1].partition(",")
        v = known.get(name.strip()) or other.strip()
        if "var(" in v:
            v = fill(v[:2000], known, depth + 1, left)
        out += [text[pos:i], v[:2000]]
        pos = j
    return "".join(out)[:1_000_000]


class Sheets:
    """All style sheets of one mail."""

    def __init__(self, sheets):
        self.rules = []
        self.media = []                 # the different "@media ..." texts, in order
        self._index = {}
        self.own = {}                   # --names and their values; the first one wins, later ones are for the dark
        self.ticks = any(":checked" in t for _, t in sheets)     # a tick box can show and hide things
        for _, text in sheets:
            if "var(" in text or "--" in text:
                for name, v in _OWN.findall(_COMMENT.sub(" ", text[:400_000]))[:2000]:
                    self.own.setdefault(name, v.replace("!important", "").strip())
        for media, text in sheets:
            ids = ()
            if media.strip() and media.strip().lower() not in ("all", "screen"):
                ids = (self._media(media),)
            text = text[:400_000]
            try:
                self._read(fill(text, self.own) if "var(" in text else text, ids, 0)
            except (IndexError, RecursionError):
                pass

    def _media(self, text):
        t = " ".join(text[:2000].split()).lower()
        if t not in self.media:
            if len(self.media) >= MAX_MEDIA:
                return 0                            # whatever this is, it isn't a real mail
            self.media.append(t)
        return self.media.index(t)

    def _read(self, src, media, depth):
        src = _COMMENT.sub(" ", src).replace("<!--", " ").replace("-->", " ").replace("<![CDATA[", " ")
        self._block(src, 0, len(src), media, depth)

    def _block(self, src, pos, end, media, depth):
        brace = -1
        while pos < end and len(self.rules) < MAX_RULES:
            if brace < pos:                              # (kept while it lies ahead: a sheet full of "@a;" took minutes)
                brace = src.find("{", pos, end)
                if brace < 0:
                    return
            semi = src.find(";", pos, brace)
            first = _NOT_SPACE.search(src, pos, brace)
            if semi >= 0 and first is not None and src[first.start()] == "@":       # @import url(x);
                pos = semi + 1
                continue
            head = src[pos:brace].strip()
            close = self._close(src, brace, end)
            if head.startswith("@"):
                m = _AT.match(head)
                kind = m.group(1).lower() if m else ""
                if kind == "media" and depth < 4:
                    self._block(src, brace + 1, close, media + (self._media(head[6:]),), depth + 1)
                elif kind in ("supports", "layer") and depth < 4:
                    if not (kind == "supports" and "not" in head.lower()):
                        self._block(src, brace + 1, close, media, depth + 1)
                pos = close + 1
                continue
            if semi >= 0:
                head = src[src.rfind(";", pos, brace) + 1:brace].strip()
            head = head.lstrip("} \t\r\n")
            text = src[brace + 1:close]
            decls = declarations(text)
            if decls and head:
                for s in split_commas(head)[:200]:
                    got = selector(s)
                    if got:
                        self.rules.append(_Rule(got[0], got[1], len(self.rules), decls, media, text))
            pos = close + 1

    @staticmethod
    def _close(src, brace, end):
        depth, i = 0, brace
        while True:
            a, b = src.find("{", i, end), src.find("}", i, end)
            if b < 0:
                return end
            if 0 <= a < b:
                depth += 1
                i = a + 1
            else:
                depth -= 1
                i = b + 1
                if depth <= 0:
                    return b

    def key(self, width, medium="screen"):
        """Which of the @media parts hold at this width; the look only changes when this does."""
        return tuple(media_true(m, width, medium) for m in self.media)

    def index(self, key):
        got = self._index.get(key)
        if got is None:
            ids, classes, tags, rest = {}, {}, {}, []
            for r in self.rules:
                if r.media and not all(key[i] for i in r.media):
                    continue
                p = r.parts[0]
                if p.ids:
                    ids.setdefault(p.ids[0], []).append(r)
                elif p.classes:
                    classes.setdefault(p.classes[0], []).append(r)
                elif p.tag:
                    tags.setdefault(p.tag, []).append(r)
                else:
                    rest.append(r)
            got = self._index[key] = (ids, classes, tags, rest)
        return got


# ---------------------------------------------------------------- what browsers do by themselves
_B, _I = {"weight": BOLDER}, {"italic": True}
_MONO = {"family": MONO}


def _block(**kw):
    return {"display": "block", **kw}


def _head(size, margin):
    return _block(size=Em(size), weight=700, mt=Em(margin), mb=Em(margin))


UA = {
    "p": _block(mt=Em(1), mb=Em(1)), "h1": _head(2, .67), "h2": _head(1.5, .83), "h3": _head(1.17, 1),
    "h4": _block(weight=700, mt=Em(1.33), mb=Em(1.33)), "h5": _head(.83, 1.67), "h6": _head(.67, 2.33),
    "ul": _block(mt=Em(1), mb=Em(1), pl=40.0, marker="disc", flip=(("pl", "pr"),)),
    "ol": _block(mt=Em(1), mb=Em(1), pl=40.0, marker="decimal", flip=(("pl", "pr"),)),
    "li": {"display": "item"}, "dl": _block(mt=Em(1), mb=Em(1)), "dd": _block(ml=40.0, flip=(("ml", "mr"),)),
    "blockquote": _block(mt=0.0, mb=0.0, mr=0.0, ml=4.0, pl=12.0, bl=3.0, sl="solid",
                         flip=(("pl", "pr"), ("bl", "br"))),         # its colours come from the look
    "figure": _block(mt=Em(1), mb=Em(1), ml=40.0, mr=40.0),
    "pre": _block(mt=Em(1), mb=Em(1), white="pre", family=MONO),
    "hr": _block(mt=Em(.5), mb=Em(.5), ml=AUTO, mr=AUTO, bt=1.0, bb=1.0, bl=1.0, br=1.0, st="inset", sb="inset",
                 sl="inset", sr="inset", color=COLOURS["gray"]),
    "center": _block(align="wcenter"), "address": _block(italic=True),
    "b": _B, "strong": _B, "i": _I, "em": _I, "cite": _I, "var": _I, "dfn": _I,
    "u": {"own_under": (True, False, None)}, "ins": {"own_under": (True, False, None)},
    "s": {"own_under": (False, True, None)}, "strike": {"own_under": (False, True, None)},
    "del": {"own_under": (False, True, None)},
    "small": {"size": SMALLER}, "big": {"size": LARGER}, "sub": {"size": SMALLER, "valign": "sub"},
    "sup": {"size": SMALLER, "valign": "super"}, "code": _MONO, "tt": _MONO, "kbd": _MONO, "samp": _MONO,
    "mark": {"bg": COLOURS["yellow"], "color": COLOURS["black"]},
    "table": {"display": "table", "gaph": 2.0, "gapv": 2.0, "collapse": False, "indent": 0.0, "box": "border"},
    "caption": {"display": "caption", "align": "wcenter"}, "thead": {"display": "head", "valign": "middle"},
    "tbody": {"display": "section", "valign": "middle"}, "tfoot": {"display": "foot", "valign": "middle"},
    "tr": {"display": "row", "valign": INHERIT}, "td": {"display": "cell", "valign": INHERIT},
    "th": {"display": "cell", "valign": INHERIT, "weight": 700, "align": "thead"},
    "fieldset": _block(ml=2.0, mr=2.0, pt=Em(.35), pb=Em(.625), pl=Em(.75), pr=Em(.75), bt=2.0, br=2.0, bb=2.0,
                       bl=2.0, st="solid", sr="solid", sb="solid", sl="solid", ct=COLOURS["silver"],
                       cr=COLOURS["silver"], cb=COLOURS["silver"], cl=COLOURS["silver"]),
    "button": {"display": "inline-block", "size": 13.333, "align": "center", "pt": 1.0, "pb": 1.0, "pl": 6.0,
               "pr": 6.0, "bg": COLOURS["buttonface"], "bt": 1.0, "br": 1.0, "bb": 1.0, "bl": 1.0, "st": "solid",
               "sr": "solid", "sb": "solid", "sl": "solid", "ct": COLOURS["darkgray"], "cr": COLOURS["darkgray"],
               "cb": COLOURS["darkgray"], "cl": COLOURS["darkgray"], "r1": 3.0, "r2": 3.0, "r3": 3.0, "r4": 3.0,
               "color": COLOURS["black"], "box": "border", "weight": 400},
    "img": {"maxw": Pct(100)}, "nobr": {"white": "nowrap"}, "ruby": {}, "rt": {"size": Em(.5)},
}
for _t in ("input", "select", "textarea"):
    UA[_t] = dict(UA["button"], align="start", bg=COLOURS["white"])
for _t in ("html div section article aside header footer main nav hgroup search form figcaption dt legend details "
           "summary optgroup option listing xmp dir menu").split():
    UA[_t] = {"display": "block"}
UA["dir"] = UA["menu"] = UA["ul"]
UA["listing"] = UA["xmp"] = UA["pre"]
UA["summary"] = {"display": "item", "inside": True, "marker": "more"}
_HALIGN = {"left": "wleft", "right": "wright", "center": "wcenter", "middle": "wcenter", "justify": "justify"}


def _dim(v):
    """width="600", "50%", "600px" in an attribute."""
    m = re.match(r"\s*\+?(\d+(?:\.\d*)?|\.\d+)\s*(%?)", v or "")
    if not m:
        return None
    n = float(m.group(1))
    if m.group(2):
        return Pct(min(n, 1000)) if n else None
    return min(n, BIG)


def _int(v, default=None, top=1000):
    m = re.match(r"\s*([+-]?\d{1,6})", v or "")
    return min(top, int(m.group(1))) if m else default


def hints(node, table):
    """What the old attributes ask for (bgcolor, align, width ...). table: the table around a cell."""
    a, tag, h = node.attrs, node.tag, {}
    if not a and tag not in ("td", "th"):
        return h
    get = a.get
    if "dir" in a and get("dir").lower() in ("rtl", "ltr"):
        h["rtl"] = get("dir").lower() == "rtl"
    if tag in ("td", "th", "tr", "tbody", "thead", "tfoot", "table", "caption"):
        if "bgcolor" in a:
            h["bg"] = old_colour(get("bgcolor"))
        if get("background", "").strip():
            h["bgimg"] = ("url", get("background").strip())
    if tag in ("td", "th", "tr", "tbody", "thead", "tfoot"):
        if "align" in a:
            v = _HALIGN.get(get("align").strip().lower())
            if v:
                h["align"] = v
        if "valign" in a:
            v = get("valign").strip().lower()
            v = "middle" if v in ("center", "middle") else v
            if v in ("top", "middle", "bottom", "baseline"):
                h["valign"] = v
        if tag not in ("tr",) and "width" in a:
            w = _dim(get("width"))
            if w:
                h["width"] = w
        if "height" in a:
            w = _dim(get("height"))
            if w:
                h["height"] = w
        if tag in ("td", "th"):
            if "nowrap" in a:
                h["white"] = "nowrap"
            if table is not None:
                ta = table.attrs
                pad = _int(ta.get("cellpadding"))
                h["pt"] = h["pr"] = h["pb"] = h["pl"] = float(max(0, pad)) if pad is not None else 1.0
                edge = _int(ta.get("border"), 0 if ta.get("border") is None else 1)
                rules = ta.get("rules", "").lower()
                sides = {"all": "trbl", "rows": "tb", "cols": "rl"}.get(rules, "" if rules or not edge else "trbl")
                if sides:
                    c = old_colour(ta.get("bordercolor", "")) or (table.style.color if table.style else COLOURS["gray"])
                    for k in sides:
                        h["b" + k], h["s" + k], h["c" + k] = 1.0, "solid" if rules or "bordercolor" in ta else "inset", c
            else:
                h["pt"] = h["pr"] = h["pb"] = h["pl"] = 1.0
    elif tag == "table":
        for k in ("width", "height"):
            if k in a:
                w = _dim(get(k))
                if w:
                    h[k] = w
        v = get("align", "").strip().lower()
        if v == "center":
            h["ml"] = h["mr"] = AUTO
        elif v in ("left", "right"):
            h["side"] = v
        if "cellspacing" in a:
            n = _int(get("cellspacing"))
            if n is not None:
                h["gaph"] = h["gapv"] = float(max(0, n))
        if "border" in a:
            n = _int(get("border"), 1)
            if n > 0:
                c = old_colour(get("bordercolor", "")) or CURRENT
                for k in "trbl":
                    h["b" + k], h["s" + k], h["c" + k] = float(n), "solid" if "bordercolor" in a or "rules" in a else "outset", c
        if get("rules", "").lower() in ("all", "rows", "cols", "groups", "none"):
            h["collapse"] = True
    elif tag == "img":
        for k in ("width", "height"):
            if k in a:
                w = _dim(get(k))
                if w is not None:
                    h[k] = w
        v = get("align", "").strip().lower()
        if v in ("left", "right"):
            h["side"] = v
        elif v in ("middle", "absmiddle", "center"):
            h["valign"] = "middle"
        elif v in ("top", "texttop"):
            h["valign"] = "top"
        for k, ats in (("hspace", ("ml", "mr")), ("vspace", ("mt", "mb"))):
            n = _int(get(k))
            if n:
                for x in ats:
                    h[x] = float(max(0, n))
        n = _int(get("border"))
        if n and n > 0:
            for k in "trbl":
                h["b" + k], h["s" + k] = float(n), "solid"
    elif tag == "font" or tag == "basefont":
        if "color" in a:
            c = old_colour(get("color"))
            if c:
                h["color"] = c
        if "face" in a and family(get("face")):
            h["family"] = family(get("face"))
        if "size" in a:
            t = get("size").strip()
            n = _int(t)
            if n is not None:
                n = 3 + n if t[:1] in "+-" else n
                h["size"] = _Keyword(FONT_TAG[max(1, min(7, n))])
    elif tag == "hr":
        w = _dim(get("width")) if "width" in a else None
        if w:
            h["width"] = w
        v = get("align", "").lower()
        if v == "left":
            h["ml"] = 0.0
        elif v == "right":
            h["mr"] = 0.0
        c = old_colour(get("color")) if "color" in a else None
        if c or "noshade" in a:
            c = c or COLOURS["gray"]
            for k in "trbl":
                h["s" + k], h["c" + k] = "solid", c
        n = _int(get("size"))
        if n is not None:
            if n <= 1:
                h["bb"] = 0.0
                h["sb"] = "none"
            else:
                h["height"] = float(min(n, 200) - 2)
                if c:
                    h["bg"] = c
    elif tag in ("ul", "ol", "li"):
        t = get("type", "").strip()
        v = {"1": "decimal", "a": "lower-alpha", "A": "upper-alpha", "i": "lower-roman", "I": "upper-roman"}.get(
            t, t.lower() if t.lower() in MARKERS else None)
        if v:
            h["marker"] = v
    elif "align" in a and tag in ("div", "p", "h1", "h2", "h3", "h4", "h5", "h6", "caption", "section", "header"):
        v = _HALIGN.get(get("align").strip().lower())
        if v:
            h["align"] = v
    elif tag == "br" and get("clear", "").lower() in ("all", "both", "left", "right"):
        h["clear"] = {"all": "both"}.get(get("clear").lower(), get("clear").lower())
    return h


# ---------------------------------------------------------------- addresses
MAX_ADDRESS = 8000
MAX_NAME = 253                                          # of a website; the internet can't handle longer ones
_WEB = re.compile(r"(https?):[/\\]*+([^/\\?#]*+)([^?#]*+)(.*)", re.I | re.S)
_ODD = re.compile(r"[^\w.~%/:=&?#+!$,;'@()*\[\]|-]++", re.A)
_NUMBER = re.compile(r"(?:.*\.)?(?:\d++|0x[0-9a-f]*+)\.?", re.A)


def safe_link(href):
    """The address when it is one we open (web and e-mail), else None.

    Browsers forgive a lot: https:/x, HTTPS:\\\\x and https://%78 all open https://x. So the address is written out here
    the way a browser will read it. Otherwise whoever checks where a link really goes could be fooled."""
    if not href or len(href) > MAX_ADDRESS:             # half an address would lead somewhere else
        return None
    h = re.sub(r"[\t\n\r]+", "", href).strip("".join(map(chr, range(33))))
    if h[:7].lower() == "mailto:":
        who = _written(h[7:].lstrip("/"))
        return "mailto:" + who if len(who) > 2 else None
    m = _WEB.match("https:" + h if h.startswith("//") else h)
    if not m:
        return None
    kind, place, path, rest = m.groups()
    user, at, place = place.rpartition("@")
    place = _website(place)
    if place is None:
        return None
    return f"{kind.lower()}://{_written(user)}{at}{place}{_written(path.replace(chr(92), '/'))}{_written(rest)}"


def _written(s):
    """Spaces, quotes and foreign letters as %20 and the like."""
    return _ODD.sub(lambda m: quote(m.group(), safe="", errors="replace"), s)


def _website(place):
    """The name of a website, with its port if it has one, or None when no browser would go there."""
    m = re.fullmatch(r"(\[[^\]]*+\]|[^:]*+)(?::([0-9]{0,5}))?", place)
    if not m or int(m.group(2) or 0) > 65535:
        return None
    name, port = m.groups()
    if name[:1] != "[":
        name = unquote(name) if len(name) <= 3 * MAX_NAME else ""
        if len(name) > MAX_NAME:
            return None
        if not name.isascii():
            try:
                name = name.encode("idna").decode()         # also turns letters that only look wide into normal ones
            except UnicodeError:
                return None
        name = name.lower()
        if _NUMBER.fullmatch(name):
            name = _dotted(name)
        if not name or not re.fullmatch(r"[a-z0-9._-]*[a-z0-9][a-z0-9._-]*", name):
            return None
    elif not re.fullmatch(r"\[[0-9a-fA-F:.]{2,45}\]", name):
        return None
    return name.lower() + (f":{int(port)}" if port else "")


def _dotted(name):
    """2130706433, 0x7f.1 and 0177.0.0.1 are all ways to write 127.0.0.1, and browsers know every one of them."""
    parts = name.removesuffix(".").split(".")
    try:
        nums = [int(p, 16) if p[:2] == "0x" and p[2:] else 0 if p == "0x" else int(p, 8 if p[:1] == "0" and p[1:] else 10)
                for p in parts]
    except ValueError:
        return None
    if len(nums) > 4 or any(n > 255 for n in nums[:-1]) or nums[-1] >= 256 ** (5 - len(nums)):
        return None
    n = nums[-1] + sum(v << 24 - 8 * i for i, v in enumerate(nums[:-1]))
    return ".".join(str(n >> k & 255) for k in (24, 16, 8, 0))


class Link(str):
    """An address that knows which <a> it belongs to. Two links can have the same address but not the same words."""
    node = None


# ---------------------------------------------------------------- putting it together
class Switch(str):
    """Stands where an address would be, on the title of <details> and the label of a tick box: a click there shows
    or hides a part of the mail. That is all it can do."""
    node = None


def switch(node):
    s = Switch(f"switch:{id(node)}")
    s.node = node
    return s


class Cascade:
    """Gives every element of a document its finished style for one set of true @media parts."""
    BUDGET = 3_000_000

    def __init__(self, doc, sheets, key, zero_margin=False, seconds=2.5, look=look()):
        self.doc = doc
        self.look = look
        self.quote = dict(UA["blockquote"], cl=look["line"], color=look["muted"])
        self.rule = UA["hr"]
        if sum(look["card"][:3]) < 1.2:         # the usual light and dark edges are too loud on dark paper
            self.rule = dict(UA["hr"], st="solid", ct=look["line"], bb=0.0, bl=0.0, br=0.0)
        self.own = sheets.own
        self.ticks = sheets.ticks
        self.ids, self.classes, self.tags, self.rest = sheets.index(key)
        self.cache = {}
        self.steps = 0
        self.zero_margin = zero_margin
        self.until = time.monotonic() + seconds
        self.var_left = [10000]         # var() put in place in the elements' own styles, for the whole page
        self.tired = False              # too much work: from here on only what the elements say themselves

    def run(self):
        top, body = self.doc.top, self.doc.body
        root = top.style = self._finish(top, root_style(ink=self.look["text"]), {"display": "block", **hints(top, None)},
                                        self.matched(top), top.attrs.get("style", ""))
        a = body.attrs
        extra = hints(body, None)
        if "bgcolor" in a:
            extra["bg"] = old_colour(a["bgcolor"])
        if a.get("background", "").strip():
            extra["bgimg"] = ("url", a["background"].strip())
        if "text" in a and old_colour(a["text"]):
            extra["color"] = old_colour(a["text"])
        for k, sides in (("topmargin", "t"), ("leftmargin", "l"), ("marginwidth", "lr"), ("marginheight", "tb")):
            n = _int(a.get(k))
            if n is not None:
                for s in sides:
                    extra["m" + s] = float(max(0, n))
        self.link = old_colour(a["link"]) if a.get("link") and old_colour(a["link"]) else self.look["accent_text"]
        edge = 0.0 if self.zero_margin else MARGIN
        style = self._finish(body, root, {"display": "block", "mt": edge, "mr": edge, "mb": edge, "ml": edge,
                                          **extra}, self.matched(body), a.get("style", ""))
        style.display = "block"
        body.style = style
        todo = [(body, None)]
        n = 0
        slow = 0 if len(self.rest) + max(map(len, self.tags.values()), default=0) > 300 else 31
        while todo:
            node, table = todo.pop()
            ps = node.style
            if node.tag == "table":
                table = node
            for kid in node.kids:
                if type(kid) is str:
                    continue
                n += 1
                if not n & slow and time.monotonic() > self.until:
                    self.tired = True
                kid.style = self.style(kid, ps, table)
                if kid.style.display != "none" and kid.kids:
                    todo.append((kid, table))
        return style

    # which rules apply
    def matched(self, node):
        a = node.attrs
        got = []
        if self.tired:
            return got
        if a:
            if self.ids and "id" in a:
                for r in self.ids.get(a["id"], ()):
                    if self._match(r.parts, 0, node):
                        got.append(r)
            if "class" in a and self.classes:
                cl = node.classes
                if cl is None:
                    cl = node.classes = a["class"].split()
                for c in cl[:40]:
                    for r in self.classes.get(c, ()):
                        if self._match(r.parts, 0, node):
                            got.append(r)
        for r in self.tags.get(node.tag, ()):
            if self._match(r.parts, 0, node):
                got.append(r)
        for r in self.rest:
            if self._match(r.parts, 0, node):
                got.append(r)
        if len(got) > 1:
            got = list({id(r): r for r in got}.values())
            got.sort(key=lambda r: (r.spec, r.order))
        return got

    def _match(self, parts, i, node):
        self.steps += 1
        if self.steps > self.BUDGET:
            self.tired = True
            return False
        if not parts[i].match(node):
            return False
        if i + 1 == len(parts):
            return True
        comb = parts[i].comb
        up = node.up
        if comb == " ":
            while up is not None:
                if self._match(parts, i + 1, up):
                    return True
                up = up.up
            return False
        if comb == ">":
            return up is not None and self._match(parts, i + 1, up)
        if up is None:
            return False
        all_, n = _sisters(node)
        if comb == "+":
            return n > 0 and self._match(parts, i + 1, all_[n - 1])
        return any(self._match(parts, i + 1, k) for k in reversed(all_[max(0, n - 50):n]))

    # one element
    def style(self, node, parent, table):
        rules = self.matched(node)
        a = node.attrs
        css = a.get("style", "")
        key = (id(parent), node.tag, css, tuple(map(id, rules)),
               tuple(sorted(a.items())) if a else None,
               id(table) if node.tag in ("td", "th") else 0,
               node.up.tag if node.tag in ("ul", "ol") else id(node) if node.tag in ("a", "summary", "label") else None)
        got = self.cache.get(key)
        if got is not None:
            return got
        h = hints(node, table if table is not None and table.tag == "table" else None)
        base = UA.get(node.tag)
        if node.tag in ("ul", "ol"):
            depth, up = 0, node.up
            while up is not None and depth < 3:
                if up.tag in ("ul", "ol"):
                    depth += 1
                up = up.up
            if depth:
                base = dict(base, mt=0.0, mb=0.0)
                if node.tag == "ul":
                    base["marker"] = ("disc", "circle", "square", "square")[depth]
        elif node.tag == "a" and a.get("href", "").strip():
            base = {"color": self.link, "own_under": (True, False, None)}
        elif node.tag == "blockquote":
            base = self.quote
        elif node.tag == "hr":
            base = self.rule
        elif node.tag == "summary" and node.up.on:
            base = dict(base, marker="less")
        if h:
            base = {**base, **h} if base else h
        s = self._finish(node, parent, base, rules, css)
        self.cache[key] = s
        return s

    def _finish(self, node, parent, base, rules, css):
        s = Style.__new__(Style)
        inherited = parent.passed_on()
        d = s.__dict__
        d.update(inherited)
        want = dict(base) if base else {}
        late = None
        for r in rules:
            for a, v, imp in r.decls:
                if imp:
                    late = late or []
                    late.append((a, v))
                else:
                    want[a] = v
        if css:
            if "var(" in css and not self.tired and self.var_left[0] > 0:
                css = fill(css, self.own, left=self.var_left)
            own = declarations(css)
            for a, v, imp in own:
                if not imp:
                    want[a] = v
            if late:
                want.update(late)
            for a, v, imp in own:
                if imp:
                    want[a] = v
        elif late:
            want.update(late)
        if want:
            self._apply(s, d, want, parent)
        tag = node.tag
        if tag == "a":
            href = safe_link(node.attrs.get("href", ""))
            if href:
                d["href"] = Link(href)
                d["href"].node = node
        elif tag == "summary" and node.up.tag == "details":
            d["href"] = switch(node.up)
        elif tag == "label" and self.ticks and node.attrs.get("for") in self.doc.ticks():
            d["href"] = switch(self.doc.ticks()[node.attrs["for"]])
        self._tidy(s, d, parent, tag)
        return s

    def _apply(self, s, d, want, parent):
        # the letter size first: everything in em depends on it
        size = want.pop("size", None)
        fam = want.get("family")
        if size is not None:
            base = parent.size
            t = type(size)
            if size is INHERIT:
                size = base
            elif size is INITIAL:
                size, d["kw"] = 16.0, True
            elif size is SMALLER:
                size = base / 1.2
            elif size is LARGER:
                size = base * 1.2
            elif t is Em:
                size = base * size
            elif t is Pct:
                size = base * size / 100
            elif t is Calc:
                size = size.px + size.em * base + size.pct * base / 100
            else:
                d["kw"] = t is _Keyword             # a size of its own, not one that follows the parent's
            d["size"] = max(0.0, min(float(size), 400.0))
        if d["kw"] and fam and fam is not INHERIT:
            # browsers' own odd rule: plain "monospace" text is 13 pixels where other text is 16
            if fam == MONO and (parent.family != MONO or type(size) is _Keyword):
                d["size"] *= 13 / 16
            elif fam != MONO and parent.family == MONO and type(size) is not _Keyword:
                d["size"] *= 16 / 13
        elif d["kw"] and parent.family == MONO and type(size) is _Keyword:
            d["size"] *= 13 / 16
        em = d["size"]
        for a, v in want.items():
            t = type(v)
            if t is Em:
                v = v * em
            elif t is Calc and v.em:
                v = Calc(v.pct, v.px + v.em * em)
            elif t is _Word:
                if v is INHERIT:
                    v = getattr(parent, a)
                elif v is INITIAL:
                    if a in INHERITED:
                        v = getattr(_start(), a)
                    else:
                        d.pop(a, None)
                        continue
                elif v is BOLDER:
                    w = parent.weight
                    v = 400 if w < 350 else 700 if w < 550 else 900
                elif v is LIGHTER:
                    w = parent.weight
                    v = 100 if w < 550 else 400 if w < 750 else 700
                elif v is CURRENT:
                    v = parent.color if a == "color" else d["color"]
            if a == "lh":
                if type(v) is Pct:
                    v = em * v / 100
                elif type(v) is Calc:
                    v = v.px + v.pct * em / 100
            elif a == "indent" and type(v) in (Pct, Calc):
                v = 0.0
            elif a == "align" and v == "thead":
                v = "center" if parent.align in ("start", "left") else parent.align
            elif a in ("gaph", "gapv") and type(v) in (Pct, Calc):
                v = 0.0
            d[a] = v
        if want.get("bg") is CURRENT:
            d["bg"] = d["color"]
        if d["rtl"] and "flip" in d:
            for a, b in d["flip"]:
                if d.get(a) is want.get(a) and b not in want:
                    d[a], d[b] = 0.0, d[a]
                    if a == "bl":
                        d["sr"], d["cr"], d["sl"] = d["sl"], d["cl"], None
        d.pop("flip", None)
        if "family" in want:
            # Office uses letters of picture fonts as bullets; those letters are swapped for real signs later
            low = d["family"][:9].lower()
            d["symbol"] = "s" if low.startswith("symbol") else "w" if low.startswith("wingdings") else None
            if d["symbol"]:
                d["family"] = parent.family

    def _tidy(self, s, d, parent, tag):
        side = s.side
        disp = s.display
        if s.gone:
            s.display = disp = "none"
        if side and disp in ("inline", "inline-block", "cell", "row", "section", "head", "foot", "caption", "item"):
            if not (tag == "img"):
                s.display = disp = "block"
        elif side and disp == "inline-table":
            s.display = disp = "table"
        # decorations reach into what is inside, but not into boxes that stand on their own
        if disp in ("inline-block", "inline-table", "table") or side:
            d["under"] = d["strike"] = None
        own = s.own_under
        if own:
            c = own[2] or d["color"]
            if own[0]:
                d["under"] = c
            if own[1]:
                d["strike"] = c
        for w, st in (("bt", "st"), ("br", "sr"), ("bb", "sb"), ("bl", "sl")):
            if getattr(s, st) in (None, "none", "hidden"):
                d[w] = 0.0
            else:
                v = float(getattr(s, w))
                d[w] = min(float(math.floor(v)), 200.0) if v >= 1 else 1.0 if v > 0 else 0.0   # crisp lines
        if d["bt"] or d["br"] or d["bb"] or d["bl"] or s.bg or s.bgimg or s.pt or s.pr or s.pb or s.pl:
            d["edges"] = True
        if tag == "table" and d["align"] in ("wcenter", "wright", "wleft"):
            d["align"] = "start"            # align="center" around a table moves the table, not the words in it
        if s.bg is not None and s.bg[3] == 0:
            d["bg"] = None
        # preview lines and other text its sender hid on purpose
        if disp != "none":
            zero = (0.0, 0)
            if (s.maxh in zero and s.maxh is not None or s.height in zero and s.height is not None) \
                    and s.overflow == "hidden" and not (d["bt"] or d["bb"]) and tag not in ("table", "tr", "td", "th"):
                s.display = "none"
            elif s.opacity <= 0.01:
                s.display = "none"


def _start():
    global _START
    if _START is None:
        _START = root_style()
        _START.__dict__.update(size=16.0, kw=True, lh=None)
    return _START
