"""Is a mail really on the screen? Each mail here has a block of its own colour, and the test looks for that colour in
what's drawn: in the main window, in a window of its own and (the logo of the signature) while writing. Also whether the
same mail is equally big everywhere, with the normal letters and with bigger ones.

    tests/run-gui.sh tests/gui_shown.py [bare] [zero] [windows] [rounds]

bare: a desktop that doesn't tell programs its settings (no "portals"), like a slim Linux desktop or a virtual machine.
zero: a desktop that does, but leaves out how big its letters are. (The web engine then shows nothing at all by itself.)
windows: with the mail view and the editor for Windows.
"""
import base64
import os
import struct
import sys
import time
import zlib

BARE, LIKE_WINDOWS = "bare" in sys.argv[1:], "windows" in sys.argv[1:] or sys.platform == "win32"
ROUNDS = next((int(a) for a in sys.argv[1:] if a.isdigit()), 1)
if BARE:
    os.environ["GDK_DEBUG"] = "no-portals"

import rig as R  # noqa: E402

R.prepare()
import demo  # noqa: E402


def png(rgb, w, h):
    rows = b"".join(b"\0" + bytes(rgb) * w for _ in range(h))

    def part(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + part(b"IDAT", zlib.compress(rows)) + part(b"IEND", b""))


MAILS, WIDE, LOGO = 16, 900, (29, 111, 92)
home = demo.personal()
colours = {}
for i in range(MAILS):
    rgb = (40 + (i * 37) % 180, 30 + (i * 71) % 200, 60 + (i * 53) % 170)
    home.box("INBOX").add((
        f"From: Person {i} <p{i}@x.example>\r\nTo: nomsa@home.example\r\nSubject: Colour {i}\r\nMessage-ID: <c{i}@x.example>\r\n"
        f"Date: Wed, 16 Dec 2026 0{i % 5}:{i:02d}:00 +0200\r\nMIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
        f"<p>Number {i}</p><div style='background-color:#{bytes(rgb).hex()};width:{WIDE if i % 4 == 3 else 220}px;height:90px'>"
        f"&nbsp;</div><p>{'words and words ' * 40}</p>").encode())
    colours[f"Colour {i}"] = rgb
logo = base64.b64encode(png(LOGO, 90, 60)).decode()
acc = R.account(home, "nomsa@home.example", label="Home", signature="Nomsa",
                signature_html=f"<p>Nomsa</p><img src='data:image/png;base64,{logo}'>")
g = R.Rig(accounts=[acc], settings={"theme": "light"}, size=(1400, 880))
if LIKE_WINDOWS:
    import dadsfam_mail.bodyview as B
    import dadsfam_mail.compose as C
    import dadsfam_mail.editor as E
    import dadsfam_mail.reader as D
    from dadsfam_mail.winsupport.richtext import NativeEditor
    B.HAVE_WEBKIT = E.HAVE_WEBKIT = D.HAVE_WEBKIT = False
    E.RichEditor = NativeEditor
    if hasattr(C, "RichEditor"):
        C.RichEditor = NativeEditor


def block(widget, rgb):
    """(width, height) of the area with this colour inside a widget, or None when it isn't on the screen."""
    from gi.repository import GdkPixbuf, Graphene, Gtk
    native = widget.get_native()
    if native is None or not widget.get_mapped() or native.get_renderer() is None:
        return None
    w, h = widget.get_width(), widget.get_height()
    snap = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(widget).snapshot(snap, w, h)
    node = snap.to_node()
    if node is None:
        return None
    load = GdkPixbuf.PixbufLoader()
    load.write(native.get_renderer().render_texture(node, Graphene.Rect().init(0, 0, w, h)).save_to_png_bytes().get_data())
    load.close()
    pic = load.get_pixbuf()
    dots, stride, n = pic.get_pixels(), pic.get_rowstride(), pic.get_n_channels()
    across, down = [], []
    for y in range(0, pic.get_height(), 5):
        line = [x for x in range(0, pic.get_width(), 3)
                if all(abs(dots[y * stride + x * n + k] - rgb[k]) < 4 for k in range(3))]
        if len(line) > 5:
            across += (line[0], line[-1])
            down.append(y)
    return (max(across) - min(across) + 3, down[-1] - down[0] + 5) if len(down) > 4 else None


def script(r):
    from gi.repository import Gtk
    yield 1.2
    win, store = r.win, r.app.store
    yield lambda: len(win.msglist) >= MAILS
    keys = {m["subject"]: (m["account"], m["folder"], m["uid"]) for m in store.list_messages(acc.id, "INBOX")}
    found, slowest, white = {}, {}, []

    def look(where, name, widget, rgb, size=None):
        """Wait until the colour is there (and, with size, until it's about that wide)."""
        t = time.monotonic()
        while time.monotonic() - t < 6:
            got = block(widget, rgb)
            if got and (size is None or abs(got[0] - size) < 7):
                found[where, name] = got
                slowest[where] = max(slowest.get(where, 0), time.monotonic() - t)
                return
            yield 0.04
        found[where, name] = block(widget, rgb)
        white.append((where, name))

    def stayed_white(where):
        return [n for w, n in white if w == where]

    def pop_out(name):
        before = set(r.app.get_windows())
        win.pop_out(keys[name])
        yield lambda: set(r.app.get_windows()) - before
        w = (set(r.app.get_windows()) - before).pop()
        yield lambda: w.reader.pm is not None
        return w

    print("letters of the screen:", Gtk.Settings.get_default().get_property("gtk-xft-dpi") / 1024)
    check("the app knows how big the letters of the screen are", Gtk.Settings.get_default().get_property("gtk-xft-dpi") > 0)
    for _ in range(ROUNDS):
        for name, rgb in colours.items():
            win.select_key(keys[name])
            yield lambda: win.reader.key == keys[name] and win.reader.pm is not None
            yield from look("main", name, win.reader.body, rgb)
        for name in list(colours)[::3]:
            w = yield from pop_out(name)
            yield from look("own", name, w.reader.body, colours[name])
            w.close()
            yield 0.1
        for n in range(3):
            c = win.compose()
            yield from look("writing", n, c.editor, LOGO)
            c.close()
            yield 0.2
    print("slowest:", {k: round(v, 2) for k, v in slowest.items()})
    check(f"every mail shows in the main window {stayed_white('main')}", not stayed_white("main"))
    check(f"and in a window of its own {stayed_white('own')}", not stayed_white("own"))
    check(f"and the logo of the signature while writing {stayed_white('writing')}", not stayed_white("writing"))
    pairs = [(found["main", n], found["own", n]) for n in list(colours)[::3] if found["main", n] and found["own", n] and int(n.split()[1]) % 4 != 3]
    check(f"a mail is equally big in both {pairs[:2]}", len(pairs) > 2 and all(abs(a[0] - b[0]) < 7 and abs(a[1] - b[1]) < 11 for a, b in pairs))
    check("220 dots are 220 dots", bool(pairs) and all(abs(a[0] - 220 * Gtk.Settings.get_default().get_property("gtk-xft-dpi") / 98304) < 7 for a, _b in pairs))

    # bigger letters, picked while both windows are open
    one = "Colour 0"
    win.select_key(keys[one])
    w = yield from pop_out(one)
    yield from look("main", one, win.reader.body, colours[one])
    yield from look("own", one, w.reader.body, colours[one])
    small = found["main", one]
    for percent in (120, 100):
        r.app.config.set("text_size", percent)
        r.app.apply_theme()
        yield from look("main", one, win.reader.body, colours[one], size=small[0] * percent / 100)
        yield from look("own", one, w.reader.body, colours[one], size=small[0] * percent / 100)
        check(f"letters at {percent} %: both the same, {found['main', one]} and {found['own', one]}",
              all(found[k, one] and abs(found[k, one][0] - small[0] * percent / 100) < 7 for k in ("main", "own")))
    w.close()


check = R.Checks()
if "zero" in sys.argv[1:]:
    from gi.repository import Gtk
    Gtk.init()
    Gtk.Settings.get_default().set_property("gtk-xft-dpi", 0)
sys.exit(check.done(g.run(script)))
