"""The message renderer for Windows: reading mail, laying it out, drawing it and keeping it harmless.

    python3 -m unittest tests.test_htmlview -v
    python3 tests/test_htmlview.py --draw /some/folder [width]     pictures of all sample mails

Needs no screen. Nothing here goes to the internet.
"""
import base64
import io
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import cairo                                                      # noqa: E402
import gi                                                         # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo                       # noqa: E402

from dadsfam_mail.winsupport import printing                      # noqa: E402
from dadsfam_mail.winsupport.html import css, dom                 # noqa: E402
from dadsfam_mail.winsupport.html import pictures as pics         # noqa: E402
from dadsfam_mail.winsupport.html.layout import TooSlow           # noqa: E402
from dadsfam_mail.winsupport.html.page import Page, context_for, links_in     # noqa: E402
from dadsfam_mail.winsupport.html.paint import Paper              # noqa: E402

SAMPLES = HERE / "samples"


# ---------------------------------------------------------------- pictures for the sample mails
def _scene(w, h, sky, ground, sun=None, kind="png"):
    s = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    c = cairo.Context(s)
    g = cairo.LinearGradient(0, 0, 0, h)
    g.add_color_stop_rgb(0, *sky[0])
    g.add_color_stop_rgb(1, *sky[1])
    c.set_source(g)
    c.paint()
    if sun:
        c.arc(w * .72, h * .38, h * .12, 0, 7)
        c.set_source_rgb(*sun)
        c.fill()
    for i, col in enumerate(ground):
        base = h * (.62 + .13 * i)
        c.move_to(0, h)
        for x in range(0, w + 9, 8):
            c.line_to(x, base + math.sin(x / w * (5 + 2 * i) + i * 2) * h * .06)
        c.line_to(w, h)
        c.close_path()
        c.set_source_rgb(*col)
        c.fill()
    return _file(s, kind)


def _file(s, kind="png"):
    out = io.BytesIO()
    s.write_to_png(out)
    if kind == "png":
        return out.getvalue()
    from gi.repository import GdkPixbuf
    ld = GdkPixbuf.PixbufLoader.new_with_type("png")
    ld.write(out.getvalue())
    ld.close()
    return ld.get_pixbuf().save_to_bufferv("jpeg", ["quality"], ["88"])[1]


def _badge(size, colour, shape):
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    c = cairo.Context(s)
    c.scale(size, size)
    c.set_source_rgb(*colour)
    if shape == "round":
        c.arc(.5, .5, .48, 0, 7)
    elif shape == "square":
        c.rectangle(.08, .08, .84, .84)
    else:
        for i in range(10):
            r = .48 if i % 2 == 0 else .22
            a = i * math.pi / 5 - math.pi / 2
            c.line_to(.5 + r * math.cos(a), .5 + r * math.sin(a))
    c.fill()
    c.set_source_rgba(1, 1, 1, .9)
    c.arc(.5, .5, .13, 0, 7)
    c.fill()
    return _file(s)


def _logo():
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, 392, 120)
    c = cairo.Context(s)
    c.set_source_rgb(.18, .49, .2)
    c.arc(60, 60, 44, 0, 7)
    c.fill()
    for i, w in enumerate((230, 150)):
        c.rectangle(130, 32 + i * 34, w, 20)
        c.fill()
    return _file(s)


_PICTURES = None


def pictures():
    """{content id: file} for every cid: picture the samples use."""
    global _PICTURES
    if _PICTURES is None:
        dusk, day = ((.35, .25, .45), (.98, .72, .45)), ((.45, .68, .9), (.88, .94, .98))
        _PICTURES = {
            "hero": _scene(1200, 560, dusk, [(.45, .25, .2), (.3, .16, .14), (.2, .1, .1)], (1, .9, .6), "jpeg"),
            "rusks": _scene(500, 330, ((.9, .82, .68), (.97, .93, .84)), [(.8, .6, .35), (.65, .42, .2)]),
            "tree": _scene(500, 330, day, [(.6, .7, .35), (.35, .5, .2)], (1, .97, .8), "jpeg"),
            "garden": _scene(528, 350, day, [(.4, .62, .3), (.25, .45, .2), (.4, .28, .18)]),
            "banner": _scene(1200, 400, ((.2, .35, .75), (.6, .75, .95)), [(.25, .45, .4), (.15, .3, .3)], (1, 1, .9)),
            "photo": _scene(640, 400, dusk, [(.25, .3, .4), (.12, .15, .25)], (1, .85, .7), "jpeg"),
            "dog": _scene(1024, 768, day, [(.75, .6, .4), (.55, .4, .25)], None, "jpeg"),
            "logo": _logo(),
            "icon1": _badge(96, (.2, .36, .8), "round"), "icon2": _badge(96, (.85, .25, .5), "square"),
            "icon3": _badge(96, (.95, .6, .1), "star"), "receipt": _badge(144, (.39, .35, .98), "square"),
            "card": _scene(56, 36, ((.1, .15, .4), (.2, .3, .7)), [(.9, .6, .1)]),
            "shirt": _badge(120, (.82, .74, .6), "star"), "hat": _badge(120, (.9, .78, .45), "round"),
            "portrait": _badge(192, (.45, .35, .3), "round"), "parcel": _badge(112, (.72, .52, .3), "square")}
    return _PICTURES


def pango(font="Cantarell", size=16):
    """Letters set as on screen, without a screen."""
    c = PangoCairo.FontMap.get_default().create_context()
    d = Pango.FontDescription.new()
    d.set_family(font)
    d.set_absolute_size(size * Pango.SCALE)
    c.set_font_description(d)
    PangoCairo.context_set_resolution(c, 96)
    o = cairo.FontOptions()
    o.set_hint_style(cairo.HINT_STYLE_NONE)
    o.set_hint_metrics(cairo.HINT_METRICS_OFF)
    PangoCairo.context_set_font_options(c, o)
    c.set_round_glyph_positions(False)
    return c


_fonts = None


def fonts():
    global _fonts
    if _fonts is None:
        _fonts = context_for(pango())
    return _fonts


def setUpModule():
    """A mistake of our own shows people the plain words of their mail. Here it has to be seen."""
    def loud(*_a, **_k):
        raise
    quiet = mock.patch("traceback.print_exc", side_effect=loud)
    quiet.start()
    unittest.addModuleCleanup(quiet.stop)


def page(source=None, width=600, **kw):
    """A message, read and laid out."""
    p = Page(source, **kw).read(width)
    p.fit(fonts(), width)
    return p


def draw(p):
    """The whole page as a picture."""
    w, h = math.ceil(p.width), max(1, min(20_000, math.ceil(p.height)))
    s = cairo.ImageSurface(cairo.FORMAT_RGB24, w, h)
    c = cairo.Context(s)
    c.set_source_rgba(*p.paper)
    c.paint()
    pen = Paper(c, p, pixels=True)
    pen.top, pen.bottom = 0, h
    pen.draw(p.root, 0.0, 0.0)
    s.flush()
    return s


def pixel(s, x, y):
    at = int(y) * s.get_stride() + int(x) * 4
    b, g, r = bytes(s.get_data()[at:at + 3])
    return "#%02x%02x%02x" % (r, g, b)


def where(p, words):
    """(x, y, w, h) of the first place these words are."""
    n, a, b = p.find(words)[0]
    return p.rects((n, a), (n, b))[0]


def tree(source):
    return " ".join(t.strip() for t in dom.dump(dom.parse(source).body))


def look(source, words, width=600):
    """The style of the paragraph part with these words."""
    p = page(source, width)
    n, a, _b = p.find(words)[0]
    return next(st for lo, hi, st in p.lines[n].runs if lo <= a < hi)


# ================================================================ reading
class Reading(unittest.TestCase):
    def test_unclosed_cells_and_rows(self):
        self.assertEqual(tree("<table><tr><td>a<td>b<tr><td>c</table>d"),
                         "table tbody tr td 'a' td 'b' tr td 'c' 'd'")

    def test_text_loose_in_a_table_comes_before_it(self):
        self.assertEqual(tree("<table>loose<tr><td>a</td></tr></table>"), "'loose' table tbody tr td 'a'")

    def test_table_in_a_paragraph_and_crossed_tags(self):
        self.assertEqual(tree("<b>a<i>b</b>c</i>d"), "b 'a' i 'b' i 'c' 'd'")
        self.assertIn("table", tree("<p>a<table><tr><td>b</table>"))

    def test_outlook_parts_are_left_out(self):
        t = page("<!--[if mso]><p>only Word</p><![endif]--><!--[if !mso]><!--><p>everybody</p><!--<![endif]-->"
                 "<![if !vml]><p>also</p><![endif]><o:p>&nbsp;</o:p><xml><w:x>settings</w:x></xml>").plain()
        self.assertEqual(t.split(), ["everybody", "also"])

    def test_signs(self):
        self.assertEqual(page("caf&eacute; &euro;5 &#x1F389; &lt;b&gt; &nosuch; a&b").plain(),
                         "café €5 \U0001f389 <b> &nosuch; a&b")
        self.assertEqual(dom.attr_text("?a=1&copy=2&amp;b=3"), "?a=1&copy=2&b=3")

    def test_hidden_parts(self):
        t = page("<title>T</title><style>p{}</style><script>bad()</script><div style='display:none'>preview</div>"
                 "<div style='max-height:0;overflow:hidden'>preview 2</div><span style='font-size:0'>preview 3</span>"
                 "<template>x</template><p>Hello</p><!-- remark -->").plain()
        self.assertEqual(t, "Hello")

    def test_endless_mail_is_cut_and_says_so(self):
        p = page("<p>word</p>" * 60_000)
        self.assertTrue(p.cut)
        self.assertIn("the rest of it isn't shown", p.plain()[-100:])


# ================================================================ colours, rules and inheritance
class Looks(unittest.TestCase):
    def test_colours_in_every_notation(self):
        red = (1.0, 0.0, 0.0, 1.0)
        for t in ("red", "#f00", "#ff0000", "#FF0000FF", "rgb(255,0,0)", "rgb(255 0 0)", "rgb(100%, 0%, 0%)",
                  "rgba(255,0,0,1)", "rgb(255 0 0 / 100%)", "hsl(0, 100%, 50%)", "hsl(0deg 100% 50%)", "hwb(0 0% 0%)"):
            got = css.colour(t)
            self.assertTrue(got and all(abs(a - b) < .01 for a, b in zip(got, red)), (t, got))
        self.assertEqual(css.colour("rgba(0,0,0,.5)")[3], 0.5)
        self.assertIsNone(css.colour("nonsense"))
        self.assertEqual(css.old_colour("ff0000"), red)

    def test_rules(self):
        h = """<style>p{color:#111111} .a{color:#222222} p.a b{color:#333333} #i{color:#444444}
               h1, h2 > i {color:#555555} .c{color:#666666!important} li + li{color:#777777}
               a[href^="https"]{color:#888888} td:nth-child(2){color:#999999} .n:not(.a){color:#aaaaaa}</style>
               <p>one</p><p class=a>two <b>three</b></p><p class=a id=i>four</p><h2><i>five</i></h2>
               <p class=c style="color:#000000">six</p><ul><li>seven</li><li>eight</li></ul>
               <a href="https://example.org">nine</a><table><tr><td>ten</td><td>eleven</td></tr></table><p class=n>twelve</p>"""
        for words, want in (("one", 0x11), ("two", 0x22), ("three", 0x33), ("four", 0x44), ("five", 0x55), ("six", 0x66),
                            ("eight", 0x77), ("nine", 0x88), ("eleven", 0x99), ("twelve", 0xaa)):
            self.assertEqual(round(look(h, words).color[0] * 255), want, words)
        self.assertEqual(look(h, "seven").color, css.colour(css.DAY["text"]))

    def test_the_width_decides(self):
        h = "<style>.s{display:none}@media only screen and (max-width:480px){.s{display:block}.w{display:none}}</style>" \
            "<p class=w>wide</p><p class=s>small</p>"
        p = page(h, 600)
        self.assertEqual(p.plain(), "wide")
        p.fit(fonts(), 400)
        self.assertEqual(p.plain(), "small")
        p.fit(fonts(), 600)
        self.assertEqual(p.plain(), "wide")

    def test_inherited_and_reset(self):
        h = "<div style='color:#0000ff;font-size:20px;text-align:center'>x<table><tr><td>cell <small>small</small></td></tr></table></div>"
        self.assertEqual(look(h, "cell").size, 20)
        self.assertAlmostEqual(look(h, "small").size, 20 / 1.2, 3)
        self.assertEqual(look(h, "cell").color[2], 1)

    def test_font_tags_and_sizes(self):
        self.assertEqual(look("<font size=5 color=red face=Georgia>x</font>", "x").size, 24)
        self.assertEqual(look("<p style='font:italic bold 12pt/20px Arial, sans-serif'>x</p>", "x").size, 16)
        s = look("<h1>x</h1>", "x")
        self.assertEqual((s.size, s.weight), (2 * css.BASE_SIZE, 700))

    def test_own_colours(self):
        p = page("<p>Hi <a href='https://example.org'>you</a></p>", colours={"text": "#eeeeee", "card": "#101020", "accent_text": "#aabbff"})
        self.assertEqual(p.paper, css.colour("#101020"))
        self.assertEqual([st.color for _, _, st in p.lines[0].runs], [css.colour("#eeeeee"), css.colour("#aabbff")])
        self.assertEqual(page("<body bgcolor=#ffeedd>x", colours={"card": "#101020"}).paper, css.colour("#ffeedd"))
        self.assertEqual(page(text="x", dark=True).paper, css.colour(css.NIGHT["card"]))


# ================================================================ where things go
class Fonts(unittest.TestCase):
    def test_every_weight(self):
        """Pango only takes some of them, and mail has 450 and 550 too."""
        for w in (1, 50, 100, 250, 350, 450, 550, 650, 701, 950, 1000):
            p = page(f"<p style='font-weight:{w}'>Hello <b style='font-weight:bolder'>you</b></p>")
            self.assertFalse(p.simple, w)
            got = int(fonts().desc(p.lines[0].runs[0][2]).get_weight())
            self.assertLess(abs(got - w), 100, w)

    def test_only_fonts_that_exist(self):
        cx = fonts()
        cx.names.clear()
        with mock.patch.object(cx, "have", {"georgia", "verdana"}):
            self.assertEqual(cx.family("Nowhere Sans, Georgia, Verdana").split(",")[:2], ["Georgia", "Verdana"])
            self.assertNotIn(" ,", cx.family("Verdana, serif") + cx.family("Georgia, Verdana"))
            self.assertNotIn(", ", cx.family("Verdana, serif") + cx.family("Georgia, Verdana"))
        cx.names.clear()

    def test_windows(self):
        """Pango on Windows only looks where we tell it to, and it doesn't forgive a space after a comma."""
        import importlib.util
        from dadsfam_mail.winsupport.html import layout
        spec = importlib.util.spec_from_file_location("dadsfam_mail.winsupport.html.layout_on_windows", layout.__file__)
        win = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "platform", "win32"):
            spec.loader.exec_module(win)
        cx = win.Context(None)
        cx.have = {"segoe ui", "arial", "times new roman", "consolas", "courier new", "microsoft yahei", "nirmala ui",
                   "sans", "sans-serif", "monospace", "georgia"}
        self.assertEqual(cx.family("Helvetica Neue, Helvetica, sans-serif"), "Arial,Segoe UI,Microsoft YaHei,Nirmala UI")
        self.assertEqual(cx.family("-apple-system, Roboto, Arial"), "Segoe UI,Arial,Microsoft YaHei,Nirmala UI")
        self.assertEqual(cx.family("monospace"), "Consolas,Courier New,Segoe UI,Microsoft YaHei,Nirmala UI")
        self.assertEqual(cx.family("Georgia, serif").split(",")[:2], ["Georgia", "Times New Roman"])


class Boxes(unittest.TestCase):
    def test_centred_column_of_fixed_width(self):
        h = "<body style='margin:0'><table width=400 align=center cellpadding=0 cellspacing=0 bgcolor=#00ff00><tr><td>x</td></tr></table>"
        s = draw(page(h, 600))
        self.assertEqual([pixel(s, x, 5) for x in (99, 101, 498, 501)], ["#ffffff", "#00ff00", "#00ff00", "#ffffff"])

    def test_widths_in_percent_and_pixels(self):
        h = "<body style='margin:0'><table width='100%' cellpadding=0 cellspacing=0><tr><td width=100>a</td>" \
            "<td width='25%'>b</td><td>c</td></tr></table>"
        p = page(h, 800)
        self.assertEqual([round(where(p, w)[0]) for w in "abc"], [0, 100, 300])

    def test_cells_over_several_columns_and_rows(self):
        h = "<body style='margin:0'><table width=300 cellpadding=0 cellspacing=0><tr><td width=100 rowspan=2>a</td>" \
            "<td colspan=2>b</td></tr><tr><td width=100>c</td><td width=100>d</td></tr><tr><td>e</td><td>f</td><td>g</td></tr></table>"
        p = page(h)
        at = {w: where(p, w) for w in "abcdefg"}
        self.assertEqual([round(at[w][0]) for w in "bcdefg"], [100, 100, 200, 0, 100, 200])
        self.assertTrue(at["b"][1] < at["c"][1] == at["d"][1] < at["e"][1])
        self.assertTrue(at["b"][1] < at["a"][1] < at["c"][1])           # in the middle of both rows

    def test_space_in_and_between_cells(self):
        h = "<body style='margin:0'><table cellpadding=10 cellspacing=5><tr><td>a</td><td>b</td></tr></table>"
        p = page(h)
        a, b = where(p, "a"), where(p, "b")
        self.assertEqual(round(a[0]), 15)
        self.assertAlmostEqual(b[0] - a[0] - a[2], 25, delta=1)

    def test_alignment_in_cells(self):
        h = "<body style='margin:0'><table width=300 height=200 cellpadding=0 cellspacing=0><tr>" \
            "<td width=100 align=right valign=top>a</td><td width=100 align=center valign=bottom>b</td><td valign=middle>c</td></tr></table>"
        p = page(h)
        a, b, c = (where(p, w) for w in "abc")
        self.assertAlmostEqual(a[0] + a[2], 100, delta=1)
        self.assertAlmostEqual(b[0] + b[2] / 2, 150, delta=1)
        self.assertLess(a[1], 10)
        self.assertAlmostEqual(b[1] + b[3], 200, delta=8)
        self.assertAlmostEqual(c[1] + c[3] / 2, 100, delta=4)

    def test_button(self):
        h = "<body style='margin:0'><a href='https://example.org/go' style='display:inline-block;background:#cc0000;color:#fff;" \
            "padding:12px 24px;border-radius:6px'>Go</a>"
        p = page(h)
        s = draw(p)
        x, y, w, _ = where(p, "Go")
        self.assertAlmostEqual(x, 24, delta=1)
        self.assertEqual(pixel(s, 12, y), "#cc0000")
        self.assertEqual(pixel(s, 0, 0), "#ffffff")                     # the round corner
        self.assertEqual(p.link_at(5, y), "https://example.org/go")     # the whole button can be clicked
        self.assertIsNone(p.link_at(x + w + 40, y))

    def test_margins_between_paragraphs_overlap(self):
        p = page("<body style='margin:0'><p style='margin:10px 0 30px;line-height:20px'>a</p><p style='margin:20px 0;line-height:20px'>b</p>")
        self.assertAlmostEqual(where(p, "b")[1] - where(p, "a")[1], 50, delta=1)

    def test_floats(self):
        h = "<body style='margin:0'><div style='float:right;width:100px;height:60px;background:#0000ff'>side</div><p style='margin:0'>" + "word " * 80
        p = page(h, 400)
        self.assertAlmostEqual(where(p, "side")[0], 300, delta=1)
        first, last = p.lines[-1].pieces[0], p.lines[-1].pieces[-1]
        self.assertLessEqual(max(r[6] for r in first.lines()), 301)     # beside it the lines are short
        self.assertGreater(max(r[6] for r in last.lines()), 320)        # below it they aren't

    def test_pictures(self):
        img = {"a": pictures()["logo"]}                                 # 392 x 120
        p = page("<body style='margin:0'><img src=cid:a width=196 alt=logo><br><img src='cid:a' style='max-width:50%'>", 300, images=img)
        sizes = [(round(b.w), round(b.h)) for bs in p.users.values() for b in bs]
        self.assertEqual(sizes, [(196, 60), (150, 46)])
        missing = page("<img src='cid:nope' alt='Our shop'> and <img src='https://example.org/x.png' width=80 height=40 alt='Map'>")
        self.assertIn("and", missing.plain())
        self.assertEqual(missing.pictures.wanted, [])

    def test_lists(self):
        p = page("<ol start=3><li>a<li>b<ul><li>c</ul></ol><ol type=A><li>d</ol><ul style='list-style:inside;padding:0'><li>e</ul>")
        self.assertEqual(p.plain().split("\n\n"), ["3. a\n4. b\n◦ c", "A. d", "•  e"])

    def test_wide_mail_makes_the_page_wider(self):
        p = page("<body style='margin:0'><table width=900><tr><td>x</td></tr></table>", 400)
        self.assertEqual(p.width, 900)
        self.assertGreater(p.least(), 500)


    def test_flows_into_a_small_window(self):
        """A newsletter made 600 wide, in a window of 360: full size letters, like on a phone."""
        mail = ("<body style='margin:0'><table width=600 align=center><tr><td style='padding:20px' width=600><h1>The Garden Post</h1>"
                "<p>The rains are here, so this is the month to mulch, feed the lawn and sow a last round of beans.</p>"
                "<div style='width:560px;min-width:560px'>a part of its own</div><img width=560 height=200 alt=Beans></td></tr></table>")
        p = Page(mail).read(360)
        self.assertGreaterEqual(p.fit(fonts(), 360)[0], 600)                             # what it was made for
        self.assertEqual(360, p.fit(fonts(), 360, limit=0.75)[0])
        self.assertTrue(p.flow)
        self.assertGreaterEqual(p.fit(fonts(), 500, limit=0.75)[0], 600)                 # nearly fits: a little smaller is fine
        self.assertFalse(p.flow)
        self.assertEqual(360, p.fit(fonts(), 360, limit=0.75)[0])
        self.assertEqual(700, p.fit(fonts(), 700, limit=0.75)[0])
        self.assertFalse(p.flow)

    def test_words_of_a_picture_that_isnt_shown(self):
        """Also when the sender said how big it is."""
        drawn = []
        p = Page("<img src='https://x.example/a.jpg' width=300 height=120 alt='Our beans'>").read(400)
        p.fit(fonts(), 400)
        s = Paper(cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, 400, 200)), p)
        s.text = lambda lay, *_a, **_k: drawn.append(lay.get_text())
        s.draw(p.root, 0.0, 0.0)
        self.assertIn("Our beans", drawn)

    def test_many_columns_dont_flow(self):
        p = Page("<table border=1 width=1400><tr>" + "".join(f"<td>Column{n}</td>" for n in range(24)) + "</tr></table>").read(360)
        before = p.fit(fonts(), 360)[0]
        self.assertEqual(before, p.fit(fonts(), 360, limit=0.75)[0])
        self.assertFalse(p.flow)
        self.assertEqual(before, p.fit(fonts(), 350, limit=0.75)[0])

    def test_right_to_left(self):
        p = page("<div dir=rtl style='margin:0'>שלום</div><p>Hello</p>", 500)
        x, _, w, _ = where(p, "שלום")
        self.assertGreater(x + w, 470)
        self.assertLess(where(p, "Hello")[0], 30)

    def test_lines_as_high_as_asked(self):
        p = page("<body style='margin:0'><div style='line-height:40px'>a<br>b</div>")
        self.assertEqual(p.height, 80)

    def test_words_on_a_missing_picture_stay_readable(self):
        h = "<table background='https://example.org/night.jpg' width=300><tr><td style='color:#ffffff'>Sale</td></tr></table>"
        p = page(h)
        x, y, w, h = where(p, "Sale")
        dark = pixel(draw(p), x + w + 20, y + 3)
        self.assertLess(int(dark[1:3], 16), 0x80)


# ================================================================ nothing in a mail can do anything
class Safe(unittest.TestCase):
    def test_addresses_that_open(self):
        for good in ("https://example.org/a?b=1&c=2", "http://example.org", "mailto:me@example.org?subject=Hi",
                     "https://example.org:8080/one(two)/three%20four;v=1,2?q=[a]|b'c#part!", "https://[2001:db8::1]/x",
                     "https://me@example.org/", "http://a_b.example.org./"):
            self.assertEqual(css.safe_link(good), good)
        for bad in ("javascript:alert(1)", "java\nscript:alert(1)", " \x01javascript:alert(1)", "data:text/html,x", "file:///etc/passwd",
                    "vbscript:x", "about:blank", "ms-word:x", "/relative", "#top", "", None, "https:", "search-ms:query=x", "\\\\server\\share"):
            self.assertIsNone(css.safe_link(bad), bad)

    def test_addresses_as_browsers_read_them(self):
        """Who checks where a link goes has to see the place the browser will open."""
        for odd, plain in {
                "ht\ntps://exam\tple.org/x": "https://example.org/x",
                "  HTTPS://EXAMPLE.ORG/Case ": "https://example.org/Case",
                "https:/evil.example/x": "https://evil.example/x",
                "https:evil.example": "https://evil.example",
                "https:\\\\evil.example\\a?b\\c": "https://evil.example/a?b%5Cc",
                "https:////evil.example/x": "https://evil.example/x",
                "//example.org/x": "https://example.org/x",
                "https://evil.example\\@bank.example/": "https://evil.example/@bank.example/",
                "https://bank.example@evil.example/": "https://bank.example@evil.example/",
                "https://ev%69l.example/": "https://evil.example/",
                "https://b\u00fccher.example/\u00fc b?\u00e9": "https://xn--bcher-kva.example/%C3%BC%20b?%C3%A9",
                "https://\uff45\uff56\uff49\uff4c\u3002example/": "https://evil.example/",
                "http://2130706433/x": "http://127.0.0.1/x",
                "http://0x7f.1": "http://127.0.0.1",
                "http://0300.0250.1.1/": "http://192.168.1.1/",
                "https://example.org:/x": "https://example.org/x",
                "https://example.org/My File.pdf": "https://example.org/My%20File.pdf",
                'https://example.org/" --run=x "': "https://example.org/%22%20--run=x%20%22",
                "mailto://Me@example.org?subject=Hello there": "mailto:Me@example.org?subject=Hello%20there"}.items():
            self.assertEqual(css.safe_link(odd), plain, odd)
            self.assertEqual(css.safe_link(plain), plain, odd)
            self.assertTrue(plain.isascii())
        for bad in ("https://", "https:///", "https://?x", "https:/#x", "https://ex ample.org/", "https://<b>/", "https://a:b/", "https://a:99999/",
                    "https://...", "https://1.2.3.4.5/", "https://256.1.1.1/", "https://08.1/", "https://[::1", "https://[x]/", "https://a..\u00fc/",
                    "https://" + "\u00fc" * 70 + "/", "https://x;y,z/", "mailto:", "mailto://", "https://%00/", "https://a%2fb/"):
            self.assertIsNone(css.safe_link(bad), bad)

    def test_the_words_of_a_link(self):
        """Two links can go to the same place and say something else, and hidden words are no excuse."""
        p = page("<p><a href='https://evil.example'>evil.example</a> and <a href='https://evil.example'>www.<b>bank</b>.example</a></p>"
                 "<div><a href='https://evil.example'><span style='display:none'>evil.example</span><i style='font-size:1px'>evil.example</i>"
                 "<div>shop</div><img src=cid:none alt='Click here' width=90 height=20></a></div>")
        links = [h for *_, h in p.links()]
        self.assertEqual(p.words_of(links[0]), "evil.example")
        self.assertEqual(p.words_of(links[1]), "www.bank.example")
        self.assertEqual(p.words_of(links[-1]), "shop Click here")
        p = Page(text="See https://example.org/x now").read(600)
        p.fit(fonts(), 600)
        self.assertEqual(p.words_of(p.links()[0][3]), "https://example.org/x")

    def test_bad_links_stay_words(self):
        p = page("<a href='javascript:alert(1)'>one</a> <a href='https://example.org'>two</a> <a href='file:///C:/x.exe'>three</a>")
        self.assertEqual([href for *_, href in p.links()], ["https://example.org"])
        self.assertNotIn("javascript", p.html_between(*p.everything()))

    def test_base_and_refresh_do_nothing(self):
        p = page("<base href='https://evil.example/'><meta http-equiv=refresh content='0;url=https://evil.example'><a href='x'>x</a>"
                 "<form action='https://evil.example'><input type=submit value=Send></form><iframe src='https://evil.example'></iframe>")
        self.assertEqual(p.links(), [])
        self.assertEqual(p.areas, [])
        self.assertEqual(p.pictures.wanted, [])

    REMOTE = ("<img src='https://example.org/a.png' width=9 height=9><table background='https://example.org/b.png'><tr><td>x</table>"
              "<div style=\"background:url('https://example.org/c.png')\">y</div><link rel=stylesheet href='https://example.org/d.css'>"
              "<style>@import 'https://example.org/e.css';@font-face{src:url(https://example.org/f.woff)}</style>")

    def test_nothing_is_fetched_without_permission(self):
        with mock.patch.object(pics.urllib.request, "build_opener", side_effect=AssertionError("went to the internet")), \
                mock.patch("socket.socket.connect", side_effect=AssertionError("went to the internet")):
            p = page(self.REMOTE)
            draw(p)
        self.assertEqual(p.pictures.wanted, [])

    def test_with_permission_only_pictures(self):
        p = page(self.REMOTE, allowed=True)
        self.assertEqual(sorted(w.src[-5:] for w in p.pictures.wanted)[0], "a.png")
        self.assertFalse([w.src for w in p.pictures.wanted if not w.src.endswith(".png")])

    def test_home_networks_are_out_of_reach(self):
        for bad in ("http://localhost/x", "http://127.0.0.1/x", "http://192.168.1.1/reboot", "http://10.0.0.1/", "http://[::1]/x", "http://2130706433/",
                    "http://0x7f.1/", "http://router/", "http://nas.local/x", "http://box.lan/x", "ftp://example.org/x", "file:///x", "https://user:pass@example.org/"):
            self.assertFalse(pics.web_address(bad), bad)
        self.assertTrue(pics.web_address("https://images.example.org/a.png"))

    def test_whose_address_it_is(self):
        for a in ("127.0.0.1", "::1", "192.168.1.1", "10.1.2.3", "172.20.0.1", "169.254.1.1", "fe80::1%eth0", "fd00::1",
                  "::ffff:192.168.1.1", "0.0.0.0", "100.100.1.1"):
            self.assertTrue(pics._at_home(a), a)
        for a in ("93.184.216.34", "2606:4700::1111", "::ffff:93.184.216.34", "172.32.0.1", "198.18.0.5"):
            self.assertFalse(pics._at_home(a), a)

    def test_fetching(self):
        """From a little server on this computer, which has to pretend to be far away."""
        import http.server
        import threading
        logo, asked = pictures()["logo"], []

        class Shop(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append((self.path, dict(self.headers)))
                if self.path == "/away":
                    self.send_response(302)
                    self.send_header("Location", "http://192.168.1.1/reboot")
                    self.end_headers()
                    return
                self.send_response(200 if self.path != "/gone" else 404)
                self.send_header("Content-Type", "text/html" if self.path == "/page" else "image/png")
                self.end_headers()
                self.wfile.write(logo if self.path != "/endless" else b"x" * 500_000)

            def log_message(self, *_):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), Shop)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        real = pics.web_address
        base = f"http://127.0.0.1:{srv.server_port}"
        with mock.patch.dict(os.environ, {"no_proxy": "*"}), \
                mock.patch.object(pics, "web_address", side_effect=lambda u: u.startswith(base) or real(u)):
            self.assertIsNone(pics.fetch(base + "/a.png"))                 # the name may be fine, the place isn't
            self.assertEqual(asked, [])                                     # and it never heard from us
            with mock.patch.object(pics, "_at_home", return_value=False):
                self.assertEqual(pics.fetch(base + "/a b.png"), logo)
                self.assertEqual(asked[0][0], "/a%20b.png")
                self.assertFalse({k.lower() for k in asked[0][1]} & {"cookie", "referer", "from", "authorization"})
                for path in ("/away", "/gone", "/page"):
                    self.assertIsNone(pics.fetch(base + path), path)
                with mock.patch.object(pics, "MAX_BYTES", 100_000):
                    self.assertIsNone(pics.fetch(base + "/endless"))

    def test_addresses_in_plain_text(self):
        t = "See https://example.org/a_(b)., www.example.org/x! or mail me@example.org; not http:// or a@b"
        self.assertEqual([h for *_, h in links_in(t)], ["https://example.org/a_(b)", "http://www.example.org/x", "mailto:me@example.org"])


# ================================================================ a mail can't freeze or crash the app
class Limits(unittest.TestCase):
    ATTACKS = {
        "deep blocks": lambda: "<div>" * 100_000 + "x",
        "deep tables": lambda: "<table><tr><td>" * 20_000 + "x",
        "deep spans": lambda: "<span style='padding:1px'>" * 60_000 + "x",
        "wide cells": lambda: "<table>" + "<tr><td colspan=99999 rowspan=99999>x" * 2000,
        "one word": lambda: "x" * 1_500_000,
        "spaces": lambda: "<pre>" + " " * 1_500_000,
        "hard spaces": lambda: "&nbsp;" * 300_000,
        "lines": lambda: "<pre>" + "x\n" * 200_000,
        "pictures": lambda: "<img src=cid:a alt=x width=9 height=9>" * 25_000,
        "rules": lambda: "<style>" + "".join(f"div .a{i} *,b > i{i}{{color:red}}" for i in range(20_000)) + "</style>" + "<b><i>x</i></b>" * 9000,
        "media": lambda: "<style>" + "".join(f"@media(max-width:{i}px){{p{{color:red}}}}" for i in range(9000)) + "</style>" + "<p>x" * 900,
        "brackets": lambda: "<p style='background:" + "(" * 300_000 + "'>x",
        "quotes": lambda: "<style>" + "a{b:\"" * 60_000 + "</style>x",
        "vars": lambda: "<style>:root{" + "".join(f"--a{i}:var(--a{i + 1})var(--a{i + 1});" for i in range(40)) + "}p{color:var(--a0)}</style><p>x",
        "digits": lambda: "&#" + "9" * 500_000 + ";<table width=" + "9" * 500_000 + "><tr><td>x",
        "open tags": lambda: "<" * 1_000_000 + "x",
        "huge sizes": lambda: "<div style='width:99999999999999px;height:1e99px;font-size:1e9px;margin:-1e9px'>x</div>",
    }

    def test_attacks(self):
        for name, make in self.ATTACKS.items():
            with self.subTest(name):
                source = make()
                start = time.monotonic()
                p = page(source, 700)
                p.fit(fonts(), 400)
                draw(p)
                p.plain(), p.find("x"), p.stops()
                self.assertLess(time.monotonic() - start, 45)       # about 2 to 8 seconds on a quiet computer

    def test_cut_off_anywhere(self):
        for f in sorted(SAMPLES.glob("*.html")):
            text = f.read_text(encoding="utf-8")
            for k in range(1, 12):
                p = page(text[:len(text) * k // 12], 500, images=pictures())
                self.assertFalse(p.simple, (f.name, k))
                draw(p)

    def test_endless_words(self):
        """Pango needs four times as long for a word that is twice as long, so they are cut. Nobody sees it in a copy."""
        word = "A" * 2500
        p = page(f"<p>Start {word} end.</p><p>Next</p>")
        self.assertEqual([len(b.text) for b in p.lines], [1006, 1000, 505, 4])
        self.assertEqual(p.plain(), f"Start {word} end.\n\nNext")
        self.assertEqual(p.html_between(*p.everything()).count("<p>"), 2)
        p = page("<p>" + f"<b>{'x' * 700}</b>" * 5 + " end</p>")         # also when it's spread over many elements
        self.assertEqual([len(b.text) for b in p.lines], [1000, 1000, 1000, 504])
        self.assertEqual(p.plain(), "x" * 3500 + " end")
        words = "word " * 1000 + "\u6211\u4eec" * 1000                     # here is a place for a new line everywhere
        self.assertEqual(len(page(f"<p>{words}</p>").lines), 1)

    def test_attacks_on_addresses(self):
        """Nothing somebody writes as an address may take long or cause an error."""
        nasty = ["\u00e9." * 4000, "\u00e9" * 4000, "%C3%A9." * 1100, "1." * 4000, "0x" * 4000, "9" * 7990, "0" * 7990, "%31" * 2600, "a@" * 4000,
                 "@" * 7990, ":" * 7990, "/" * 7990, "\\" * 7990, "[" * 7990, "[" + ":" * 7990 + "]", "." * 7990, "%" * 7990, "%25" * 2600,
                 " \u00e9" * 4000, "\ud800" * 4000, "\u202e.\u200b" * 2000, "\u3002" * 4000, "\0" * 4000, "a" * 63 + "." + "b" * 7900, "?" * 7990,
                 "xn--" * 2000, "xn--a.example", "xn--\u00e9.example", "\U0001f642.example", "a\u0301" * 60, "\ufdfa" * 14]
        for n in nasty:
            for start in ("https://", "https:", "//", "mailto:", "https://example.org/", "https://example.org/?", "https://x@"):
                t = time.perf_counter()
                got = css.safe_link(start + n)
                self.assertLess(time.perf_counter() - t, 0.05, start + n[:20])
                if got is not None:
                    self.assertTrue(got.startswith(("https://", "mailto:")) and got.isascii() and got.isprintable(), got[:80])
                    self.assertEqual(css.safe_link(got) or got, got)
        self.assertIsNone(css.safe_link("https://example.org/" + "x" * 9000))              # better no link than half of one
        t = time.perf_counter()
        p = page("".join(f"<a href='https://{n[:2400]}{i}'>x</a> <a href='https://example.org/{i}{n[:2400]}'>y</a> "
                         for i in range(150) for n in nasty if "\0" not in n))
        self.assertTrue(p.plain().startswith("x y"))
        p.html_between(*p.everything())
        for _n, _a, _b, link in p.links()[:200]:
            p.words_of(link)
        self.assertLess(time.perf_counter() - t, 12)

    def test_too_slow_becomes_plain_words(self):
        p = Page("<p>One <a href='https://example.org'>two</a></p><table><tr><td>three</td></tr></table>" * 100).read(600)
        with mock.patch.object(type(fonts()), "check", side_effect=[TooSlow()] + [None] * 100_000):
            p.fit(fonts(), 600)
        self.assertTrue(p.simple)
        self.assertEqual(p.plain().split(), ["One", "two", "three"] * 100)
        p = Page(text="x" * 5000)
        with mock.patch.object(type(fonts()), "check", side_effect=[TooSlow()] + [None] * 100_000):
            p.fit(fonts(), 600)
        self.assertIn("isn't shown here", p.plain()[-60:])

    def test_our_own_mistakes_dont_hide_the_words(self):
        from dadsfam_mail.winsupport.html import layout
        with mock.patch.object(layout.Table, "layout", side_effect=ZeroDivisionError("ours")), mock.patch("traceback.print_exc") as told:
            p = page("<p>One</p><table><tr><td>two</td></tr></table>")
        self.assertTrue(told.called)
        self.assertEqual(p.plain().split(), ["One", "two"])


# ================================================================ choosing, copying and finding words
class Words(unittest.TestCase):
    H = "<h2>Title</h2><p>Some <b>bold</b> words and a <a href='https://example.org/?a=1&amp;b=2'>link</a>.</p><ul><li>one</li><li>two</li></ul>" \
        "<table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table><p>Last&nbsp;line<br>and more</p>"

    def test_plain(self):
        self.assertEqual(page(self.H).plain(), "Title\n\nSome bold words and a link.\n\n• one\n• two\n\na\tb\nc\td\n\nLast line\nand more")

    def test_copy_with_looks(self):
        p = page(self.H)
        self.assertEqual(p.html_between((1, 5), (1, 14)), "<html><body><b>bold</b> word</body></html>")
        whole = p.html_between(*p.everything())
        self.assertIn('<a href="https://example.org/?a=1&amp;b=2">link</a>', whole)
        self.assertNotIn("\u200b", whole)

    def test_word_and_line(self):
        p = page(self.H)
        self.assertEqual(p.text_between(*p.word((1, 6))), "bold")
        self.assertEqual(p.text_between(*p.paragraph((1, 6))), "Some bold words and a link.")
        n = len(p.lines) - 1
        self.assertEqual(p.text_between(*p.paragraph((n, 2))), "Last line")
        self.assertEqual(page("<p>don't e-mail me@example.org</p>").word((0, 1)), ((0, 0), (0, 5)))

    def test_a_place_and_back(self):
        p = page(self.H)
        for n, b in enumerate(p.lines):
            x, top, bottom = p.caret((n, 1))
            self.assertEqual(p.spot(x + .3, (top + bottom) / 2), (n, 1))

    def test_steps(self):
        p = page("<p>a\u00e9\U0001f389b</p><p>c</p>")
        at, seen = (0, 0), []
        for _ in range(6):
            at = p.step(at, 1)
            seen.append(at)
        self.assertEqual(seen, [(0, 1), (0, 3), (0, 7), (0, 8), (1, 0), (1, 1)])
        self.assertEqual(p.step((1, 0), -1), (0, 8))
        self.assertEqual(page("<p>one two</p>").step((0, 0), 1, "word"), (0, 3))

    def test_find(self):
        p = page("<p>Caf\u00e9 cafe CAFE ca<b>fe</b> ca\u00adfe</p><p>ca<br>fe</p>")
        self.assertEqual(len(p.find("cafe")), 5)
        self.assertEqual(len(p.find("ca fe")), 1)
        self.assertEqual(p.find("  "), [])
        self.assertEqual(p.find("nothing"), [])

    def test_plain_text(self):
        p = page(text="Hi\r\n\r\n> quoted https://example.org/x.\n\tindented   three\nשלום\n")
        self.assertEqual(p.plain(), "Hi\n\n> quoted https://example.org/x.\n\tindented   three\nשלום")
        self.assertEqual([h for *_, h in p.links()], ["https://example.org/x"])
        x, _, w, _ = where(p, "שלום")
        self.assertGreater(x + w, 560)                                  # its own reading direction

    def test_windows_clipboard(self):
        from dadsfam_mail.winsupport.htmlview import windows_html
        data = windows_html("<html><body><p>\u00c9\u00e9n</p></body></html>")
        at = {k: int(v) for k, v in re.findall(rb"(\w+):(\d{10})", data)}
        self.assertEqual(data[at[b"StartFragment"]:at[b"EndFragment"]].decode(), "<p>\u00c9\u00e9n</p>")
        self.assertTrue(data[at[b"StartHTML"]:].startswith(b"<html>"))
        self.assertEqual(at[b"EndHTML"], len(data))


# ================================================================ parts that open and close
class Folding(unittest.TestCase):
    def test_details(self):
        p = page("<details><summary>More</summary><p>Hidden</p>loose</details><details open><summary>Less</summary>Seen</details>")
        self.assertEqual(p.plain(), "▶ More\n▼ Less\nSeen")
        links = p.links()
        self.assertTrue(all(isinstance(h, css.Switch) for *_, h in links))
        self.assertNotIn("switch", p.html_between(*p.everything()))
        p.toggle(links[0][3])
        p.fit(fonts(), 600)
        self.assertEqual(p.plain().split(), ["▼", "More", "Hidden", "loose", "▼", "Less", "Seen"])
        p.toggle(p.links()[0][3])
        p.fit(fonts(), 600)
        self.assertNotIn("Hidden", p.plain())

    def test_tick_box(self):
        """What build_view_html in mime.py makes to fold the copy of older messages."""
        h = ("<style>#o:not(:checked)~* .gmail_quote,#o:not(:checked)~.gmail_quote{display:none!important}#o{display:none}"
             "#o:checked~* .b{display:none}.b{display:inline-block;padding:5px 14px}</style><input type=checkbox id=o><div>New"
             "<label for=o class=b>Show the older messages</label><div class=gmail_quote>Old</div></div>")
        p = page(h)
        self.assertEqual(p.plain(), "New\nShow the older messages")
        x, y, w, h = where(p, "Show the older")
        link = p.link_at(x + 3, y + 3)
        self.assertIsInstance(link, css.Switch)
        p.toggle(link)
        p.fit(fonts(), 600)
        self.assertEqual(p.plain(), "New\nOld")

    def test_a_switch_is_never_an_address(self):
        p = page("<details><summary><a href='https://example.org'>x</a> y</summary>z</details><label for=nothing>w</label>")
        self.assertEqual([isinstance(h, css.Switch) for *_, h in p.links()], [True, False, True])
        self.assertEqual(p.links()[1][3], "https://example.org")


# ================================================================ paper
class WebP(unittest.TestCase):
    """Made with Pillow: five by three dots without loss, a plain blue one, and a moving one that starts half see-through red."""
    STILL = "UklGRjIAAABXRUJQVlA4TCUAAAAvBIAAEBcwgAKCIv9HExAU+T+agKDI/9GCdyYISMhQbCSi/xGzAA=="
    LOSSY = "UklGRkYAAABXRUJQVlA4IDoAAABQAwCdASooABgAPrVYpk6nJSOiJWgA4BaJZwDMwoAAK/fDcAD+4uC/87WwxBUv/xbSOhUbKgm5OgAA"
    MOVING = ("UklGRvQAAABXRUJQVlA4WAoAAAASAAAAFwAADwAAQU5JTQYAAAAAAAAAAABBTk1GagAAAAAAAAAAABcAAA8AAGQAAAJBTFBICgAAAAEHUMCICERE/wNWUDggQAAAADADAJ0"
              "BKhgAEAA+bSySRaQioZgEAEAGxKALsugH4AAIXwAA/vAb3/+LO7pZ2ff/wpr4kL8SF/4U1/jHAxAAAABBTk1GVgAAAAAAAAAAABcAAA8AAGQAAABWUDggPgAAABQDAJ0BKhgAEAA"
              "+bSySRYMAgAAA2JQBdl0A/AD8AAEUUAD+5mnf/YzH7Rn+gL/+8+Y0St/1c/6A3EPPgAAA")

    def setUp(self):
        from dadsfam_mail.winsupport.html import webp
        self.webp = webp
        if not webp._library():
            self.assertNotEqual(sys.platform, "win32", "libwebpdecoder.dll has to come with the Windows version")
            self.skipTest("no libwebp here")

    def read(self, text):
        return self.webp.rgba(base64.b64decode(text))

    def test_without_loss(self):
        w, h, dots = self.read(self.STILL)
        self.assertEqual((w, h), (5, 3))
        self.assertEqual((dots[:4], dots[4:8], dots[-1]), (b"\0\0\xff\xff", b"\xff\0\0\xff", 0))

    def test_colours(self):
        w, h, dots = self.read(self.LOSSY)
        self.assertEqual((w, h), (40, 24))
        for got, want in zip(dots[2000:2004], (30, 120, 200, 255)):
            self.assertAlmostEqual(got, want, delta=6)

    def test_a_moving_one_shows_its_first_picture(self):
        w, h, dots = self.read(self.MOVING)
        self.assertEqual((w, h), (24, 16))
        for got, want in zip(dots[800:804], (250, 10, 10, 128)):
            self.assertAlmostEqual(got, want, delta=14)

    def test_broken_ones(self):
        whole = base64.b64decode(self.MOVING)
        for n in (0, 4, 12, 20, 40, 90, len(whole) - 30):
            self.webp.rgba(whole[:n])                               # nothing, or a picture; never a crash
        self.assertIsNone(self.webp.rgba(b"RIFF\x10\0\0\0WEBPVP8 \0\0\0\0" + b"x" * 20))


class OnPaper(unittest.TestCase):
    HEADER = [("", "Order 1042 confirmed"), ("From", "Shop <shop@example.org>"), ("To", "Me <me@example.org>"), ("Date", "15 December 2026")]

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dfm-paper-")
        self.addCleanup(shutil.rmtree, self.dir)

    def save(self, name="a.pdf", **kw):
        path = os.path.join(self.dir, name)
        args = dict(html=None, text="", images=pictures(), allow_remote=False, header=self.HEADER)
        args.update(kw)
        return path, printing.save_pdf(path, **args)

    def test_every_sample(self):
        for f in sorted(SAMPLES.glob("*.html")):
            with self.subTest(f.name):
                path, n = self.save(html=f.read_text(encoding="utf-8"))
                data = Path(path).read_bytes()
                self.assertTrue(data.startswith(b"%PDF"))
                self.assertTrue(1 <= n <= 5, n)
                self.assertEqual(os.listdir(self.dir), ["a.pdf"])       # nothing half finished stays behind

    def test_words_links_and_pages(self):
        body = "<p>See <a href='https://example.org/track?a=1&amp;b=2'>your parcel</a>.</p>" + "<p>Paragraph of some length, nothing special.</p>" * 90
        path, n = self.save(html=body)
        self.assertGreater(n, 1)
        if shutil.which("pdftotext"):
            text = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True).stdout
            self.assertEqual(text.count("Paragraph of some length, nothing special."), 90)
            self.assertIn("Order 1042 confirmed", text)
            self.assertIn(f"Page {n} of {n}", text)
            info = subprocess.run(["pdfinfo", path], capture_output=True, text=True).stdout
            self.assertIn("Order 1042 confirmed", info)
            self.assertIn("A4", info)

    def test_no_line_is_cut_in_half(self):
        for html in ("<p style='line-height:23px'>" + "some words " * 3000 + "</p>",
                     "<table border=1>" + "<tr><td>row<br>of<br>three</td><td>b</td></tr>" * 120 + "</table>",
                     "<p>x</p><img src=cid:dog width=500>" * 9):
            job = printing._Message(html, "", pictures(), False, self.HEADER).read()
            job.lay_out(pango(), printing.A4[0] - 85, printing.A4[1] - 85)
            hard, _soft = job.page.stops()
            ends = [bottom for _top, bottom in job.sheets[:-1]]
            self.assertTrue(ends)
            for y in ends:
                self.assertFalse([h for h in hard if h[0] + .5 < y < h[1] - .5], y)
            self.assertEqual([a for a, _ in job.sheets[1:]], ends)      # nothing is left out or printed twice

    def test_plain_text_and_odd_input(self):
        self.assertEqual(self.save(text="Hello\n\nhttps://example.org")[1], 1)
        self.assertEqual(self.save(text="")[1], 1)
        self.assertEqual(self.save(text="x", header=())[1], 1)
        self.assertEqual(self.save(html="<p>x", header=[("From", "a"), ("To", "b")])[1], 1)
        self.assertGreater(self.save(text="line\n" * 400)[1], 4)
        with self.assertRaises(OSError):
            printing.save_pdf(os.path.join(self.dir, "no", "such", "folder", "a.pdf"), None, "x")


# ================================================================ the sample mails
class Samples(unittest.TestCase):
    def test_they_all_show(self):
        for f in sorted(SAMPLES.glob("*.html")):
            for width in (1000, 700, 360):
                with self.subTest(f.name, width=width):
                    p = page(f.read_text(encoding="utf-8"), width, images=pictures())
                    self.assertFalse(p.simple or p.cut)
                    self.assertGreater(len(p.plain()), 100)
                    draw(p)

    def test_quick_enough(self):
        """A mail appears at once, and resizing the window is smooth."""
        page("<p>warm up")
        for f in sorted(SAMPLES.glob("*.html")):
            text = f.read_text(encoding="utf-8")
            p = page(text, 700, images=pictures())
            best = min(self._time(lambda: page(text, 700, images=pictures())) for _ in range(3))
            again = min(self._time(lambda w=w: p.fit(fonts(), w)) for w in (690, 680, 670))
            self.assertLess(best, 0.15, f.name)
            self.assertLess(again, 0.05, f.name)

    @staticmethod
    def _time(fn):
        start = time.perf_counter()
        fn()
        return time.perf_counter() - start


def main():
    if "--draw" not in sys.argv:
        unittest.main()
    rest = sys.argv[sys.argv.index("--draw") + 1:]
    out, width = Path(rest[0]), int(rest[1]) if len(rest) > 1 else 760
    out.mkdir(parents=True, exist_ok=True)
    for f in sorted(SAMPLES.glob("*.html")):
        p = page(f.read_text(encoding="utf-8"), width, images=pictures())
        draw(p).write_to_png(str(out / f"{f.stem}-{width}.png"))
        print(f"{f.stem}: {p.width:.0f} x {p.height:.0f}")


if __name__ == "__main__":
    main()
