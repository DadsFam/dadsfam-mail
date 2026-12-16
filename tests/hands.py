"""Real mouse and keyboard input on the invisible test screen, so a test goes the way a person's hands go.

    h = Hands(rig)
    yield from h.start(win)                     # makes the window fill the screen, so places are known
    yield from h.click(widget)                  # moves there, presses, lets go
    yield from h.type("Hello"); yield from h.key("Control+f")
    yield from h.drag(row, folder)

On Linux the test screen itself (mutter) presses the keys. In the Windows version that's Windows' own SendInput.
"""
import os

from gi.repository import Gdk, Gio, GLib, Graphene, Gtk

BUS, PATH = "org.gnome.Mutter.RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop"
LEFT, RIGHT, MIDDLE = 0x110, 0x111, 0x112
MODS = {"Control": Gdk.KEY_Control_L, "Shift": Gdk.KEY_Shift_L, "Alt": Gdk.KEY_Alt_L}


class Mutter:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.session = self.bus.call_sync(BUS, PATH, BUS, "CreateSession", None, None, 0, 5000, None).unpack()[0]
        self._call("Start")
        self.x = self.y = 0.0
        self._call("NotifyPointerMotionRelative", "(dd)", -9000.0, -9000.0)

    def _call(self, method, sig=None, *args):
        return self.bus.call_sync(BUS, self.session, BUS + ".Session", method, GLib.Variant(sig, args) if sig else None, None, 0, 5000, None)

    def move(self, x, y):
        self._call("NotifyPointerMotionRelative", "(dd)", x - self.x, y - self.y)
        self.x, self.y = x, y

    def button(self, which, down):
        self._call("NotifyPointerButton", "(ib)", which, down)

    def wheel(self, step):
        self._call("NotifyPointerAxisDiscrete", "(ui)", 0, step)

    def key(self, val, down):
        self._call("NotifyKeyboardKeysym", "(ub)", val, down)

    def corner(self, window):
        """Where a window begins on the screen (the tests let it fill the screen)."""
        return 0, 0


class Windows:
    @staticmethod
    def wine():
        """Wine forgets a made-up Ctrl as soon as the mouse moves. (With xdotool and a key that's really held it works.)"""
        import ctypes
        return hasattr(ctypes.WinDLL("ntdll"), "wine_get_version")
    KEYS = {"Control_L": 0xA2, "Shift_L": 0xA0, "Alt_L": 0xA4, "Return": 0x0D, "Escape": 0x1B, "Tab": 0x09, "BackSpace": 0x08, "space": 0x20}
    FAR = {"Delete": 0x2E, "Home": 0x24, "End": 0x23, "Page_Up": 0x21, "Page_Down": 0x22, "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28}

    def __init__(self):
        import ctypes
        from ctypes import wintypes
        self.c = ctypes
        user = self.user = ctypes.WinDLL("user32")
        size = ctypes.c_size_t

        class Mouse(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", size)]

        class Key(ctypes.Structure):
            _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", size)]

        class Either(ctypes.Union):
            _fields_ = [("mouse", Mouse), ("key", Key)]

        class Input(ctypes.Structure):
            _fields_ = [("kind", wintypes.DWORD), ("u", Either)]
        self.Mouse, self.Key, self.Either, self.Input, self.Point = Mouse, Key, Either, Input, wintypes.POINT
        user.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
        user.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user.VkKeyScanW.argtypes, user.VkKeyScanW.restype = [wintypes.WCHAR], ctypes.c_short
        self.special = {Gdk.keyval_from_name(k): (v, 0) for k, v in self.KEYS.items()}
        self.special.update({Gdk.keyval_from_name(k): (v, 1) for k, v in self.FAR.items()})
        self.special.update({Gdk.keyval_from_name(f"F{n}"): (0x6F + n, 0) for n in range(1, 13)})

    def _send(self, what):
        one = self.Input(0, self.Either(mouse=what)) if isinstance(what, self.Mouse) else self.Input(1, self.Either(key=what))
        self.user.SendInput(1, self.c.byref(one), self.c.sizeof(one))

    def move(self, x, y):
        w, h = self.user.GetSystemMetrics(0), self.user.GetSystemMetrics(1)
        self._send(self.Mouse(round(x * 65536 / w) + 1, round(y * 65536 / h) + 1, 0, 0x8001, 0, 0))

    def button(self, which, down):
        self._send(self.Mouse(0, 0, 0, {LEFT: (4, 2), RIGHT: (0x10, 8), MIDDLE: (0x40, 0x20)}[which][down], 0, 0))

    def wheel(self, step):
        self._send(self.Mouse(0, 0, (-120 * step) & 0xFFFFFFFF, 0x800, 0, 0))

    def _press(self, vk, far, down):
        self._send(self.Key(vk, self.user.MapVirtualKeyW(vk, 0), far | (0 if down else 2), 0, 0))

    def key(self, val, down):
        if val in self.special:
            self._press(*self.special[val], down)
            return
        got = self.user.VkKeyScanW(chr(Gdk.keyval_to_unicode(val)))
        assert got != -1, f"no key for {Gdk.keyval_name(val)}"
        vk, shift = got & 0xFF, bool(got & 0x100)
        if shift and down:
            self._press(0x10, 0, True)
        self._press(vk, 0, down)
        if shift and not down:
            self._press(0x10, 0, False)

    def corner(self, window):
        from dadsfam_mail.winsupport.winpos import hwnd_of
        p = self.Point(0, 0)
        self.user.ClientToScreen(hwnd_of(window), self.c.byref(p))
        return p.x, p.y


class Hands:
    def __init__(self, rig):
        self.rig = rig
        self.screen = Windows() if os.name == "nt" else Mutter()
        self.x = self.y = 0.0

    # ------------------------------------------------------------ where things are
    def start(self, win):
        win.maximize()
        self._key(Gdk.KEY_Shift_L, True)             # the first key only wakes the keyboard up
        self._key(Gdk.KEY_Shift_L, False)
        yield 0.8

    def place(self, widget, fx=0.5, fy=0.5):
        """A point of a widget on the screen. Popovers are little windows of their own, hanging on the big one."""
        native = widget.get_native()
        ok, p = widget.compute_point(native, Graphene.Point().init(widget.get_width() * fx, widget.get_height() * fy))
        assert ok, f"{widget} isn't on the screen"
        x, y = p.x, p.y
        while True:
            tx, ty = native.get_surface_transform()
            x, y = x + tx, y + ty
            surface = native.get_surface()
            if not isinstance(surface, Gdk.Popup):
                left, top = self.screen.corner(native)
                return x + left, y + top
            x, y = x + surface.get_position_x(), y + surface.get_position_y()
            parent = surface.get_parent()
            native = Gtk.Native.get_for_surface(parent)
            tx, ty = native.get_surface_transform()
            x, y = x - tx, y - ty

    # ------------------------------------------------------------ mouse
    def move(self, x, y, steps=4):
        x0, y0 = self.x, self.y
        for n in range(1, steps + 1):
            nx, ny = x0 + (x - x0) * n / steps, y0 + (y - y0) * n / steps
            self.screen.move(nx, ny)
            self.x, self.y = nx, ny
            yield 0.016

    def to(self, widget, fx=0.5, fy=0.5, steps=4):
        yield from self.move(*self.place(widget, fx, fy), steps=steps)

    def button(self, down, which=LEFT):
        self.screen.button(which, down)

    def click(self, widget, fx=0.5, fy=0.5, which=LEFT, times=1, wait=0.35):
        yield from self.to(widget, fx, fy)
        yield 0.05
        for _ in range(times):
            self.button(True, which)
            yield 0.04
            self.button(False, which)
            yield 0.05
        yield wait

    def drag(self, widget, target, fx=0.5, fy=0.5, tx=0.5, ty=0.5, wait=0.6, look=None):
        yield from self.to(widget, fx, fy)
        self.button(True)
        yield 0.08
        for dx in (6, 12, 20):
            yield from self.move(self.x + dx - 4, self.y + 3, steps=2)
        yield from self.move(*(self.place(target, tx, ty) if isinstance(target, Gtk.Widget) else target), steps=18)
        yield 0.3
        if look:
            look()
        self.button(False)
        yield wait

    def wheel(self, steps, widget=None):
        if widget is not None:
            yield from self.to(widget)
        for _ in range(abs(steps)):
            self.screen.wheel(1 if steps > 0 else -1)
            yield 0.05
        yield 0.2

    # ------------------------------------------------------------ keys
    def _key(self, val, down):
        self.screen.key(val, down)

    def key(self, name, wait=0.25, times=1):
        """“Return”, “Control+f”, “Control+Shift+a”"""
        *mods, last = name.split("+") if name != "+" else ["+"]
        val = Gdk.keyval_from_name(last) if len(last) > 1 else Gdk.unicode_to_keyval(ord(last))
        for _ in range(times):
            for m in mods:
                self._key(MODS[m], True)
            self._key(val, True)
            yield 0.02
            self._key(val, False)
            for m in reversed(mods):
                self._key(MODS[m], False)
            yield 0.04
        yield wait

    def type(self, words, wait=0.3):
        for ch in words:
            val = Gdk.KEY_Return if ch == "\n" else Gdk.unicode_to_keyval(ord(ch))
            self._key(val, True)
            self._key(val, False)
            yield 0.012
        yield wait
