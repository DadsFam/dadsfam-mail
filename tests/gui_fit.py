"""Wide mail fits: at several widths, when the window changes, with bigger letters, and narrow mail is left alone."""
import os
import sys
import time

import rig as R

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = sys.argv[1] if len(sys.argv) > 1 else None
if sys.platform == "win32":
    sys.exit("this one is about the web engine; the mail view for Windows has its own in test_htmlview.py")
R.prepare(SRC)

g = R.Rig(SRC, accounts=[], settings={"theme": "light"}, size=(900, 600))
WIDE = "<table width=640 cellpadding=20 bgcolor='#1d6f5c' style='color:#fff'><tr><td><h1>Six hundred and forty</h1><p>Some words that go on for a while, long enough to fill a line or two of this newsletter.</td></tr></table>"
COLUMNS = "<table border=1 width=1400><tr>" + "".join(f"<td>Column{n}</td>" for n in range(16)) + "</tr></table>"
CODE = "<p>Look:</p><pre>" + "words in one long line " * 12 + "</pre>"
PHONE = "<style>@media (max-width:520px){.w{width:100%!important}}</style><table class=w width=600 bgcolor='#884422' style='color:#fff'><tr><td>Made for phones too: at 520 and less it takes the room there is.</td></tr></table>"
SMALL = "<p>Hello, just a few lines.</p><table width=200><tr><td>small</td></tr></table>"
PIC = "<p>With a wide picture</p><img width=1200 height=100 src='data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='>"
def script(r):
    from gi.repository import Gtk

    from dadsfam_mail import bodyview, mime
    check = R.Checks()
    yield 0.6
    w = Gtk.Window(default_width=420, default_height=420, application=r.app)
    body = bodyview.BodyView()
    w.set_child(body); w.present()
    yield 0.5
    told = []
    def measure():
        told.clear()
        st = body.web.get_settings()
        st.set_enable_javascript(True)
        body.web.evaluate_javascript("document.documentElement.scrollWidth + '/' + window.innerWidth", -1, "t", None, None, lambda v, res: told.append([float(x) for x in v.evaluate_javascript_finish(res).to_string().split("/")]))
        st.set_enable_javascript(False)
        return lambda: bool(told)
    def mail(html):
        from email.message import EmailMessage
        m = EmailMessage(); m["From"] = "a@b.example"; m["Subject"] = "x"; m.set_content("x"); m.add_alternative(html, subtype="html")
        return mime.ParsedMessage(m.as_bytes())
    for name, html, width, want in (("wide", WIDE, 420, "flows"), ("wide-560", WIDE, 560, "fits"), ("columns", COLUMNS, 420, "small"), ("phone", PHONE, 420, "one"),
                                    ("small", SMALL, 420, "one"), ("picture", PIC, 420, "one"), ("wide-room", WIDE, 900, "one"), ("phone-560", PHONE, 560, "fits"),
                                    ("code", CODE, 420, "flows")):
        w.set_default_size(width, 420)
        yield 0.3
        t = time.monotonic()
        body.show_message(mail(html))
        yield 0.02
        hidden = body.web.get_opacity()
        yield lambda: body.web.get_opacity() == 1 and body.fit._timer == 0
        took = time.monotonic() - t
        yield 0.35
        yield measure()
        wide, room = told[0]
        z = body.fit.zoom
        flow = body.fit.flow
        ok = {"fits": wide <= room + 1 and 0.75 < z < 1 and not flow, "small": 0.5 <= z < 0.75 and not flow, "one": z == 1 and wide <= room + 1 and not flow,
              "flows": flow and z == 1 and wide <= room + 1}[want]
        check(f"{name} at {width}: needs {wide:.0f} of {room:.0f}, size {z}, hidden first: {hidden == 0}, {took*1000:.0f} ms", ok)
        if OUT:
            r.shot(f"{OUT}/{name}.png", w)
    # the window changes while a wide message is open
    w.set_default_size(420, 420); yield 0.3
    body.show_message(mail(WIDE)); yield 0.8
    seen = [(body.fit.flow, body.fit.zoom)]
    for width in (560, 900, 560, 420):
        w.set_default_size(width, 420)
        yield 0.7
        seen.append((body.fit.flow, body.fit.zoom))
    check(f"it follows the window: {seen}", seen[0] == seen[4] == (True, 1.0) and seen[2] == (False, 1.0)
          and seen[1] == seen[3] and not seen[1][0] and 0.75 < seen[1][1] < 1)
    w.set_default_size(420, 420); yield 0.3
    body.show_message(mail(COLUMNS)); yield 0.8
    small = body.fit.zoom
    body.show_message(mail(SMALL)); yield 0.6
    check("the next message starts at its own size", body.fit.zoom == 1)
    r.app.config.set("text_size", 150); r.app.apply_theme(); yield 0.5
    body.show_message(mail(COLUMNS)); yield 0.8
    check(f"bigger letters stay bigger: {body.fit.zoom * 1.5:.2f} instead of {small}", body.fit.zoom * 1.5 > small * 1.4)
    body.show_message(mail(WIDE)); yield 0.8
    yield measure()
    check(f"and a newsletter flows instead of being cut off: {told[0]}", body.fit.flow and body.fit.zoom == 1 and told[0][0] <= told[0][1] + 1)
    if OUT:
        r.shot(f"{OUT}/letters.png", w)
    check("scripts are off again", not body.web.get_settings().get_enable_javascript() and not body.web.get_settings().get_enable_javascript_markup())
    return check.done(0)
sys.exit(g.run(script) or 0)
