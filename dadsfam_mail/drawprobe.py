"""The drawing test (see drawing.py). It runs as a copy of its own, with one way of drawing set
("DadsFam Mail.exe --drawing-probe vulkan"), and draws a small window that nobody sees, with what
the app's own windows have: a title bar drawn by GTK, text, pictures, shadows, an animation, size
changes, a menu, a pop-up as small as a tooltip, and a picture it reads back to check the colours.
It says on its standard output how far it got:

    stage <what it is about to do>
    result main=<renderer> popup=<renderer> small=<renderer> picture=right frames=<n> popframes=<n>

A crash or a freeze shows in how the copy ends and in the last stage it reached; drawing.probe()
reads that. Nothing here touches settings, mail or passwords, and it never takes the keyboard.

For tests, DFM_PROBE_TEST makes it misbehave on purpose, e.g. "vulkan:crash,gl:hang" ("*" for every
way): crash, hang, fail (a mistake in this file), slow (before GTK loads) and pretend (say that the
way worked without drawing anything, for computers that can't draw that way, such as Wine). "crash@loaded" crashes before
GTK has opened anything; a stage is named by the first word of its "stage" line.
"""
import os
import sys
import threading
import time

WINDOWS = sys.platform == "win32"
WANT = {"vulkan": "Vulkan", "gl": "GL"}
GIVE_UP = 120          # seconds: if drawing.py's copy is gone, this one doesn't stay behind

CSS = """
.dfm-probe-card { background: linear-gradient(135deg, #2a7ae2, #8e44ad); border-radius: 12px;
                  box-shadow: 0 2px 6px rgba(0,0,0,0.45); color: white; padding: 6px 10px; }
.dfm-probe-soft { filter: blur(1px); opacity: 0.85; }
popover.dfm-probe-tip > contents { padding: 2px 6px; min-height: 0; box-shadow: none; border-radius: 0; }
"""


def _say(line):
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except (OSError, ValueError, AttributeError):
        pass


class _Test:
    """What DFM_PROBE_TEST asks of this way."""

    def __init__(self, way):
        self.at, self.pretend = {}, False
        for item in os.environ.get("DFM_PROBE_TEST", "").split(","):
            w, _, action = item.strip().partition(":")
            if w not in (way, "*") or not action:
                continue
            action, _, stage = action.partition("@")
            if action == "pretend":
                self.pretend = True
            else:
                self.at[stage or ("start" if action == "slow" else "window")] = action

    def stage(self, name):
        _say("stage " + name)
        action = self.at.get(name.split()[0])
        if action == "crash":
            try:
                sys.stderr.flush()
            except Exception:
                pass
            if WINDOWS:
                import ctypes
                ctypes.c_int.from_address(0).value       # an access violation, like a driver's
            import faulthandler
            faulthandler._sigsegv()
        elif action in ("hang", "slow"):
            while True:
                time.sleep(1)
        elif action == "fail":
            _say("error RuntimeError: asked to fail")
            os._exit(2)


def _give_up_later():
    def wait():
        time.sleep(GIVE_UP)
        os._exit(4)
    threading.Thread(target=wait, daemon=True).start()


# ---------------------------------------------------------------- Windows: hidden, and never in the way
def _win32():
    import ctypes
    from ctypes import wintypes
    user32, dwm = ctypes.windll.user32, ctypes.windll.dwmapi
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    handle = ctypes.CDLL("gtk-4-1.dll").gdk_win32_surface_get_handle
    handle.argtypes, handle.restype = [ctypes.c_void_p], ctypes.c_void_p

    class W:
        @staticmethod
        def hwnd(native):
            surface = native.get_surface()
            return handle(hash(surface)) if surface is not None else None

        @staticmethod
        def hide(hwnd, toplevel):
            """Cloaked: Windows keeps drawing it, but doesn't show it (GTK does the same with its own helper windows)."""
            if not hwnd:
                return
            if toplevel:
                GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW = -20, 0x80, 0x40000
                ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
                user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)   # not on the taskbar
            on = ctypes.c_int(1)
            dwm.DwmSetWindowAttribute(hwnd, 13, ctypes.byref(on), 4)            # DWMWA_CLOAK
            if toplevel:
                user32.ShowWindow(hwnd, 4)                                       # SW_SHOWNOACTIVATE: GTK then won't activate it

        @staticmethod
        def resize(hwnd, w, h):
            user32.SetWindowPos(hwnd, None, 0, 0, w, h, 0x0002 | 0x0004 | 0x0010)   # NOMOVE | NOZORDER | NOACTIVATE
    return W


# ---------------------------------------------------------------- the test
def _run(way, test):
    test.stage("start")
    if WINDOWS:
        import ctypes
        try:
            ctypes.WinDLL("gtk-4-1.dll")     # reading GTK's files from disk is the slow part; it comes before the clock starts
        except OSError:
            pass
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    gi.require_version("Gsk", "4.0")
    gi.require_version("Graphene", "1.0")
    test.stage("loaded")
    if test.pretend:
        name = "Gsk%sRenderer" % WANT[way]
        _say(f"result main={name} popup={name} small={name} picture=right frames=0 popframes=0 pretend=yes")
        return 0
    from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk
    display = Gdk.Display.get_default()
    if display is None:
        raise RuntimeError("no display")
    test.stage("display")
    w32 = _win32() if WINDOWS else None

    css = Gtk.CssProvider()
    text = CSS
    if WINDOWS:
        # what the app loads when Windows draws with the graphics card
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "resources", "fast-win.css"), encoding="utf-8") as f:
                text += f.read()
        except OSError:
            pass
    css.load_from_string(text) if hasattr(css, "load_from_string") else css.load_from_data(text, -1)
    Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    counts = {"main": 0, "pop": 0}

    def drawer(key):
        def draw(area, cr, w, h, *_):
            counts[key] += 1
            t = counts[key]
            cr.set_source_rgb(0.12, 0.42, 0.85)
            cr.rectangle(0, 0, w, h)
            cr.fill()
            cr.set_source_rgba(1, 1, 1, 0.9)
            cr.arc((t * 9) % max(w, 1), h / 2, min(12, h / 2), 0, 6.2832)
            cr.fill()
        return draw

    def animated(key, w, h):
        area = Gtk.DrawingArea(content_width=w, content_height=h)
        area.set_draw_func(drawer(key))
        area.add_tick_callback(lambda a, clock: (a.queue_draw(), True)[1])
        return area

    win = Gtk.Window(title="Drawing test")
    win.set_default_size(420, 300)
    win.set_titlebar(Gtk.HeaderBar())              # drawn by GTK, like the app's own windows
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6,
                  margin_start=6, margin_end=6)
    card = Gtk.Label(label="DadsFam Mail \u2013 drawing test \u2713 \u00c4\u00d6\u00dc \u2709")
    card.add_css_class("dfm-probe-card")
    box.append(card)
    area = animated("main", 160, 60)
    area.set_vexpand(True)
    box.append(area)
    pixels = bytes(v for y in range(64) for x in range(64) for v in ((x * 4) & 255, (y * 4) & 255, 128, 255))
    picture = Gtk.Picture.new_for_paintable(Gdk.MemoryTexture.new(64, 64, Gdk.MemoryFormat.R8G8B8A8, GLib.Bytes.new(pixels), 256))
    picture.add_css_class("dfm-probe-soft")
    box.append(picture)
    button = Gtk.Button(label="Menu")
    box.append(button)
    win.set_child(box)

    menu = Gtk.Popover(autohide=False, has_arrow=True)       # (no autohide: it would take the mouse)
    mbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    for word in ("Reply", "Forward", "Move to\u2026", "Delete"):
        mbox.append(Gtk.Label(label=word, xalign=0))
    mbox.append(animated("pop", 80, 16))
    menu.set_child(mbox)
    menu.set_parent(button)
    small = Gtk.Popover(autohide=False, has_arrow=False)      # as small as a tooltip
    small.add_css_class("dfm-probe-tip")
    tip = Gtk.Label(label="Tip")
    small.set_child(tip)
    small.set_parent(card)

    def hidden(kind, toplevel):
        def realized(native):
            test.stage(kind + " made")             # (its graphics-card surface was made just now)
            if w32:
                try:
                    w32.hide(w32.hwnd(native), toplevel)
                except Exception as e:
                    print("hiding the test window:", repr(e), file=sys.stderr)
        return realized
    win.connect("realize", hidden("window", True))
    menu.connect("realize", hidden("menu", False))
    small.connect("realize", hidden("tip", False))

    loop = GLib.MainLoop()
    out = {}

    def resize(w, h):
        if w32:
            w32.resize(w32.hwnd(win), w, h)
        elif h > 400:
            win.maximize()
        else:
            win.unmaximize()

    def read_back():
        renderer = win.get_renderer()

        def rgba(spec):
            c = Gdk.RGBA()
            c.parse(spec)
            return c

        def rect(x, y, w, h):
            r = Graphene.Rect()
            r.init(x, y, w, h)
            return r
        want = [("#ff0000", (255, 0, 0)), ("#00ff00", (0, 255, 0)), ("#0000ff", (0, 0, 255)), ("#ffffff", (255, 255, 255))]
        node = Gsk.ContainerNode.new([Gsk.ColorNode.new(rgba(spec), rect(16 * i, 0, 16, 16)) for i, (spec, _) in enumerate(want)])
        tex = renderer.render_texture(node, rect(0, 0, 80, 16))
        down = Gdk.TextureDownloader.new(tex)
        down.set_format(Gdk.MemoryFormat.R8G8B8A8)
        data, stride = down.download_bytes()
        px = data.get_data()
        for i, (_, rgb) in enumerate(want + [("", None)]):
            o = 8 * stride + (16 * i + 8) * 4
            got = tuple(px[o:o + 4])
            if rgb is None:                 # the last square was left empty: see-through
                if len(got) < 4 or got[3] > 16:
                    return f"wrong:clear:{got}"
            elif len(got) < 4 or any(abs(a - b) > 16 for a, b in zip(got, rgb + (255,))):
                return f"wrong:{i}:{got}"
        return "right"

    def name(native):
        try:
            r = native.get_renderer()
            return r.__gtype__.name if r is not None else "none"
        except Exception as e:
            return "unknown-" + type(e).__name__

    steps = [
        ("first frames", lambda: None),
        ("resize 640x480", lambda: resize(640, 480)),
        ("resize 300x90", lambda: resize(300, 90)),
        ("resize 900x700", lambda: resize(900, 700)),
        ("popup menu", lambda: menu.popup()),
        ("popup small", lambda: small.popup()),
        ("popup grows", lambda: tip.set_label("A longer tooltip, one line")),
        ("popup shrinks", lambda: tip.set_label("Tip")),
        ("popups close", lambda: (menu.popdown(), small.popdown())),
        ("popup again", lambda: small.popup()),
        ("read back", lambda: out.__setitem__("picture", read_back())),
        ("names", lambda: out.update(main=name(win), popup=name(menu), small=name(small))),
        ("closing", lambda: (small.popdown(), small.unparent(), menu.unparent(), win.destroy())),
    ]
    pos = {"i": 0, "since": 0.0, "frames": 0}

    def next_step():
        try:
            i = pos["i"]
            now = time.monotonic()
            if i > 0:
                # give each step a frame or two to show (but don't wait for ever: that's drawing.py's job)
                waited = now - pos["since"]
                drawn = counts["main"] + counts["pop"] > pos["frames"] or steps[i - 1][0] == "closing"
                if waited < 0.12 or (not drawn and waited < 1.5):
                    return True
            if i >= len(steps):
                loop.quit()
                return False
            label, action = steps[i]
            test.stage(label)
            action()
            pos.update(i=i + 1, since=time.monotonic(), frames=counts["main"] + counts["pop"])
            return True
        except BaseException as e:          # a mistake here is not the driver's: say so and stop
            _say(f"error {type(e).__name__}: {e}"[:400])
            sys.stderr.flush()
            os._exit(2)

    test.stage("showing")                   # (making the window and its graphics-card surface, then showing it)
    win.set_visible(True)                    # (not present(): that would take the keyboard)
    test.stage("shown")
    GLib.timeout_add(30, next_step)
    loop.run()
    # a moment for the windows to go
    end = time.monotonic() + 0.2
    ctx = GLib.MainContext.default()
    while time.monotonic() < end:
        ctx.iteration(False)
        time.sleep(0.01)
    picture_ok = out.get("picture", "none")
    _say(f"result main={out.get('main')} popup={out.get('popup')} small={out.get('small')} picture={picture_ok}"
         f" frames={counts['main']} popframes={counts['pop']}")
    return 0


def main(way):
    if way not in WANT:
        _say(f"error unknown way {way!r}")
        return 2
    try:
        import faulthandler
        faulthandler.enable(file=sys.stderr, all_threads=True)      # where it crashed goes to drawing-test.log
    except Exception:
        pass
    _give_up_later()
    test = _Test(way)
    try:
        code = _run(way, test)
    except BaseException as e:
        _say(f"error {type(e).__name__}: {e}"[:400])
        code = 2
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(code)           # no clean-up: what matters has been said, and leaving can't crash
