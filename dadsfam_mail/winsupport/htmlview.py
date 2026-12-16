"""Shows a message on computers without a web engine (our Windows build): formatted mail, plain text, pictures.

The mail is read and laid out by our own small engine in the html folder, and drawn by GTK itself. Nothing
in a mail can run: there are no scripts, no forms that send and no frames. Nothing is fetched from the
internet unless allow_remote is True, and an address only opens when you click it.
"""
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gsk", "4.0")
from gi.repository import Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk  # noqa: E402

from .html.css import Switch  # noqa: E402
from .html.page import MIN_SCALE, Page, context_for  # noqa: E402
from .html.paint import Screen  # noqa: E402

WAIT = 0.03                     # a mail that is read within this time appears at once
BLANK_AFTER = 150               # ms; a slower one leaves the previous mail on screen this long
WINDOW = 9000.0                 # px; of a longer mail only this much is drawn at a time
HARD_TO_READ = 0.75             # mail that would get smaller than this to fit flows into the window instead
LAZY = 0.035                    # s; if laying out takes longer, wait until the window stops changing size
RING = (0.21, 0.52, 0.89, 0.95)     # around the link the Tab key is on

_reader = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mail-reader")


def _rgba(c):
    out = Gdk.RGBA()
    out.red, out.green, out.blue, out.alpha = c
    return out


def windows_html(page):
    """HTML the way Windows programs want it on the clipboard: a list of byte positions goes in front."""
    start, end = b"<html><body>\r\n<!--StartFragment-->", b"<!--EndFragment-->\r\n</body></html>"
    inner = page.encode("utf-8", "replace")
    if inner.startswith(b"<html><body>") and inner.endswith(b"</body></html>"):
        inner = inner[12:-14]
    head = "Version:0.9\r\nStartHTML:{:010d}\r\nEndHTML:{:010d}\r\nStartFragment:{:010d}\r\nEndFragment:{:010d}\r\n"
    first = len(head.format(0, 0, 0, 0))
    a = first + len(start)
    b = a + len(inner)
    return head.format(first, b + len(end), a, b).encode() + start + inner + end


def _rect(x, y, w, h):
    return Graphene.Rect().init(x, y, w, h)


class _Canvas(Gtk.Widget, Gtk.Scrollable):
    """The page itself. It scrolls itself, so only what you can see is ever drawn."""
    __gtype_name__ = "DfmMailCanvas"

    def __init__(self, view):
        self._adj = {}
        self._sig = {}
        self._policy = {"h": Gtk.ScrollablePolicy.MINIMUM, "v": Gtk.ScrollablePolicy.MINIMUM}
        super().__init__(accessible_role=Gtk.AccessibleRole.DOCUMENT)
        self.view = view
        self.page = None
        self.cx = None                  # fonts; made again when the screen's fonts change
        self.zoom = 1.0
        self.letters = 1.0              # the app's own text size: part of dpi already, but it was somebody's choice
        self.scale = 1.0                # zoom, text size of the system and shrink-to-fit together
        self.dpi = 1.0
        self.size = (0, 0)              # the window the page was last laid out for
        self.cost = 0.0                 # how long that took
        self.node = None                # the drawn page
        self.drawn = (0.0, 0.0)         # which part of it is drawn
        self.later = 0
        self.anchor = self.focus = None     # the selection: (paragraph, byte) where it began and where it is now
        self.unit = 1                   # 1 letters, 2 words, 3 paragraphs
        self.column = None              # where Shift+Up and Down started, so short lines don't pull them aside
        self.found = []
        self.found_at = -1
        self.hover = ""
        self.ring = -1                  # the link the Tab key is on
        self.mouse = None
        self.pulling = 0
        self.pressed = None
        self.menu = None
        self.keep = None                # what stays in place when pictures above it arrive
        self.lines = None               # the paragraphs the selection and the found words are in
        self.set_focusable(True)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self._controllers()
        st = Gtk.Settings.get_default()
        if st is not None:
            self._read_dpi(st)
            st.connect("notify::gtk-xft-dpi", lambda s, _p: (self._read_dpi(s), self.relayout()))

    def _read_dpi(self, st):
        d = st.get_property("gtk-xft-dpi")
        self.dpi = max(0.75, min(3.0, d / 1024 / 96)) if d > 0 else 1.0

    # ------------------------------------------------------------ scrolling
    def _put(self, k, adj):
        old = self._adj.get(k)
        if old is not None and self._sig.get(k):
            old.disconnect(self._sig[k])
        adj = adj or Gtk.Adjustment()
        self._adj[k] = adj
        self._sig[k] = adj.connect("value-changed", self._scrolled)

    hadjustment = GObject.Property(type=Gtk.Adjustment, getter=lambda s: s._adj.get("h"),
                                   setter=lambda s, v: s._put("h", v))
    vadjustment = GObject.Property(type=Gtk.Adjustment, getter=lambda s: s._adj.get("v"),
                                   setter=lambda s, v: s._put("v", v))
    hscroll_policy = GObject.Property(type=Gtk.ScrollablePolicy, default=Gtk.ScrollablePolicy.MINIMUM,
                                      getter=lambda s: s._policy["h"],
                                      setter=lambda s, v: s._policy.__setitem__("h", v))
    vscroll_policy = GObject.Property(type=Gtk.ScrollablePolicy, default=Gtk.ScrollablePolicy.MINIMUM,
                                      getter=lambda s: s._policy["v"],
                                      setter=lambda s, v: s._policy.__setitem__("v", v))

    def _scrolled(self, _adj):
        self.queue_draw()
        if self.mouse and not self.pulling:
            self._hovered(*self.mouse)

    def offset(self):
        h, v = self._adj.get("h"), self._adj.get("v")
        return (h.get_value() if h else 0.0), (v.get_value() if v else 0.0)

    def scroll_to(self, x=None, y=None):
        h, v = self._adj.get("h"), self._adj.get("v")
        if x is not None and h:
            h.set_value(max(0.0, min(x, h.get_upper() - h.get_page_size())))
        if y is not None and v:
            v.set_value(max(0.0, min(y, v.get_upper() - v.get_page_size())))

    def show_rect(self, x, y, w, h, margin=40.0):
        """Scroll as little as needed to see this part of the page."""
        k = self.scale
        ox, oy = self.offset()
        pw, ph = self.get_width(), self.get_height()
        margin = min(margin, ph / 4)
        top, bottom, left, right = y * k, (y + h) * k, x * k, (x + w) * k
        ny = top - margin if top < oy + 4 else bottom + margin - ph if bottom > oy + ph - 4 else None
        nx = left - 20 if left < ox else right + 20 - pw if right > ox + pw else None
        self.scroll_to(nx, ny)

    # ------------------------------------------------------------ size
    def do_measure(self, orientation, for_size):
        return (120, 600, -1, -1) if orientation == Gtk.Orientation.HORIZONTAL else (60, 400, -1, -1)

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def do_size_allocate(self, width, height, _baseline):
        if self.page is not None and width > 1:
            if self.size[0] != width and self.size[0] and self.cost > LAZY:
                if self.later:
                    GLib.source_remove(self.later)
                self.later = GLib.timeout_add(90, self._now)
            elif self.size[0] != width or not self.size[0]:
                self.fit(width)
        self._bounds(width, height)
        if self.menu is not None:
            self.menu.present()

    def _now(self):
        self.later = 0
        self.fit(self.get_width())
        self._bounds(self.get_width(), self.get_height())
        self.queue_draw()
        return False

    def relayout(self):
        """The page changed; lay it out again for the window as it is."""
        self.size = (0, 0)
        self.node = None
        self.queue_allocate()
        self.queue_draw()

    def _bounds(self, width, height):
        h, v = self._adj.get("h"), self._adj.get("v")
        if h is None or v is None:
            return
        pw, ph = (self.page.width * self.scale, self.page.height * self.scale) if self.page is not None \
            and self.size[0] else (width, height)
        if pw < width + 1:
            pw = width
        for a, upper, size, step in ((h, pw, width, 40.0), (v, ph, height, 48.0)):
            upper = max(upper, size)
            a.configure(max(0.0, min(a.get_value(), upper - size)), 0.0, upper, step, size * 0.9, size)
        if self.keep is not None:
            n, dy = self.keep
            self.keep = None
            if n < len(self.page.at):
                v.set_value(self.page.at[n][1] * self.scale - dy)

    def fit(self, width):
        """Lay the page out for a window this wide."""
        page = self.page
        if page is None or width < 2:
            return
        if self.cx is None:
            self.cx = context_for(self.get_pango_context())
        start = time.monotonic()
        z = self.zoom * self.dpi
        room = width / z
        big = max(1.0, self.zoom, self.letters)
        w, _h = page.fit(self.cx, room, limit=HARD_TO_READ if big < 1.05 else 0.98)
        if page.lines is not self.lines:
            # another window size can bring other words (some mail hides parts on phones): the old places are gone
            if self.lines is not None and (self.anchor or self.found or self.ring >= 0):
                self.anchor = self.focus = self.pressed = self.keep = None
                self.ring = -1
                at, n = self.found_at, len(self.found)
                self.found = page.find(self.view.words) if n else []
                self.found_at = min(at, len(self.found) - 1) if at >= 0 else -1
            self.lines = page.lines
            self.update_property([Gtk.AccessibleProperty.LABEL], [page.plain()[:30_000]])
        shrink = 1.0
        if w > room + 0.5:
            # wide mail gets smaller to fit; when you picked bigger letters it doesn't
            shrink = max(MIN_SCALE, min(1.0, room * big / w))
        self.scale = z * shrink
        self.cost = time.monotonic() - start
        first = not self.size[0]
        self.size = (width, self.get_height())
        self.node = None
        if first:
            self.view._laid_out()

    # ------------------------------------------------------------ drawing
    def _visible(self):
        k = self.scale or 1.0
        _x, y = self.offset()
        return y / k, (y + self.get_height()) / k

    def do_snapshot(self, snap):
        w, h = self.get_width(), self.get_height()
        page = self.page
        paper = page.paper if page is not None else self.view.empty
        snap.append_color(_rgba(paper), _rect(0, 0, w, h))
        if page is None or not self.size[0] or not page.root:
            return
        x, y = self.offset()
        k = self.scale
        top, bottom = self._visible()
        if self.node is None or (page.height > WINDOW and (top < self.drawn[0] or bottom > self.drawn[1])):
            self._draw(top, bottom)
        snap.push_clip(_rect(0, 0, w, h))
        snap.save()
        snap.translate(Graphene.Point().init(-round(x), -round(y)))
        snap.scale(k, k)
        if self.node:
            snap.append_node(self.node)
        self._draw_ring(snap)
        snap.restore()
        snap.pop()

    def _draw(self, top, bottom):
        page = self.page
        inner = Gtk.Snapshot()
        native = self.get_native()
        surface = native.get_surface() if native else None
        device = surface.get_scale() if surface is not None else float(self.get_scale_factor())
        p = Screen(inner, page, self.scale * device)
        if page.height > WINDOW:
            room = max(1500.0, WINDOW - (bottom - top)) / 2
            self.drawn = (max(0.0, top - room), bottom + room)
            if self.drawn[0] <= 0:
                self.drawn = (-1.0, self.drawn[1])
            if self.drawn[1] >= page.height:
                self.drawn = (self.drawn[0], 1e12)
            p.top, p.bottom = self.drawn
        else:
            self.drawn = (-1e12, 1e12)
        p.marks = self._marks()
        try:
            p.draw(page.root, 0.0, 0.0)
        except Exception as e:              # a mistake of ours must not keep anybody from reading their mail
            if page.html:
                if not isinstance(e, RecursionError):
                    traceback.print_exc()
                page.give_up()
                GLib.idle_add(lambda: (self.page is page and self.relayout(), False)[1])
        self.node = inner.to_node() or False

    def _marks(self):
        """What the painter should put a colour behind: the found words and the selection."""
        out = {}
        for i, (n, a, b) in enumerate(self.found):
            out.setdefault(n, []).append((a, b, "now" if i == self.found_at else "found"))
        sel = self.selection()
        if sel:
            (n0, i0), (n1, i1) = sel
            lines = self.page.lines
            for n in range(n0, n1 + 1):
                lo, hi = i0 if n == n0 else 0, i1 if n == n1 else len(lines[n].data)
                if lo < hi:
                    out.setdefault(n, []).append((lo, hi, "chosen"))
        return out

    def _draw_ring(self, snap):
        if self.ring < 0 or not self.is_focus():
            return
        links = self.links()
        if self.ring < len(links):
            blue = _rgba(RING)
            for x, y, w, h in links[self.ring][1]:
                r = Gsk.RoundedRect()
                r.init_from_rect(_rect(x - 2, y - 1, w + 4, h + 2), 4)
                snap.append_border(r, [2.0] * 4, [blue] * 4)

    def do_unroot(self):
        self._close_menu()
        if self.pulling:
            GLib.source_remove(self.pulling)
            self.pulling = 0
        Gtk.Widget.do_unroot(self)

    def do_system_setting_changed(self, setting):
        if setting in (Gtk.SystemSetting.DPI, Gtk.SystemSetting.FONT_NAME, Gtk.SystemSetting.FONT_CONFIG):
            self.cx = None
            if self.page is not None and self.page.root is not None:
                self.page.forget()
                self.relayout()
        Gtk.Widget.do_system_setting_changed(self, setting)

    # ------------------------------------------------------------ the selection
    def selection(self):
        if self.anchor is None or self.focus is None or self.anchor == self.focus:
            return None
        return (self.anchor, self.focus) if self.anchor < self.focus else (self.focus, self.anchor)

    def select(self, anchor, focus):
        if (anchor, focus) != (self.anchor, self.focus):
            self.anchor, self.focus = anchor, focus
            self.repaint()

    def repaint(self):
        self.node = None
        self.queue_draw()

    def _spot(self, x, y):
        ox, oy = self.offset()
        return self.page.spot((x + ox) / self.scale, (y + oy) / self.scale)

    def _extend(self, x, y):
        """The mouse moved with the button down."""
        spot = self._spot(x, y)
        if spot is None or self.pressed is None:
            return
        a0, a1 = self.pressed
        if self.unit == 1:
            self.select(a0, spot)
            return
        b0, b1 = self.page.word(spot) if self.unit == 2 else self.page.paragraph(spot)
        if b0 < a0:
            self.select(a1, b0)
        else:
            self.select(a0, max(a1, b1))

    def _pull(self):
        """Keep scrolling while the mouse is held outside the window."""
        if self.pressed is None or self.mouse is None:
            self.pulling = 0
            return False
        x, y = self.mouse
        h = self.get_height()
        over = y if y < 0 else y - h if y > h else 0
        if not over:
            self.pulling = 0
            return False
        self.scroll_to(None, self.offset()[1] + max(-60, min(60, over * 0.5)))
        self._extend(x, max(0, min(h, y)))
        return True

    # ------------------------------------------------------------ mouse, touch and keys
    def _controllers(self):
        click = Gtk.GestureClick(button=1)
        click.connect("pressed", self._pressed)
        click.connect("released", self._released)
        drag = Gtk.GestureDrag(button=1)
        drag.connect("drag-begin", self._drag_begin)
        drag.connect("drag-update", self._drag_update)
        drag.connect("drag-end", lambda *_: self._drag_end())
        drag.connect("cancel", lambda *_: self._drag_end())
        self.add_controller(click)
        self.add_controller(drag)
        drag.group(click)
        right = Gtk.GestureClick(button=3)
        right.connect("pressed", self._right)
        self.add_controller(right)
        hold = Gtk.GestureLongPress(touch_only=True)
        hold.connect("pressed", self._held)
        self.add_controller(hold)
        move = Gtk.EventControllerMotion()
        move.connect("motion", lambda _c, x, y: self._hovered(x, y))
        move.connect("leave", lambda _c: self._left())
        self.add_controller(move)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda _c: self._set_ring(-1))
        self.add_controller(focus)

    def _link_at(self, x, y):
        if self.page is None or not self.size[0] or not self.page.at and not self.page.areas:
            return None
        ox, oy = self.offset()
        return self.page.link_at((x + ox) / self.scale, (y + oy) / self.scale)

    def _pressed(self, gesture, n, x, y):
        self.grab_focus()
        self._set_ring(-1)
        if self.page is None or not self.size[0]:
            return
        spot = self._spot(x, y)
        if spot is None:
            return
        self.unit = (n - 1) % 3 + 1
        self.column = None
        shift = gesture.get_current_event_state() & Gdk.ModifierType.SHIFT_MASK
        if shift and n == 1 and self.anchor is not None:
            self.pressed = (self.anchor, self.anchor)
            self.select(self.anchor, spot)
            return
        if self.unit == 1:
            self.pressed = (spot, spot)
            self.select(spot, spot)
        else:
            self.pressed = self.page.word(spot) if self.unit == 2 else self.page.paragraph(spot)
            self.select(*self.pressed)

    def _released(self, _gesture, n, x, y):
        link = self._link_at(x, y)
        if n == 1 and link and not self.selection():
            self._follow(link)
        self._drag_end()

    def _follow(self, link):
        """Somebody clicked a link, or pressed Enter on it."""
        if not isinstance(link, Switch):
            self.view.link_words = self.page.words_of(link)
            self.view.emit("link", link)
            return
        ring = self.ring
        self.page.toggle(link)                          # "Show the older messages", and the like
        self.relayout()
        self.fit(self.get_width())
        if ring >= 0:
            self._set_ring(min(ring, len(self.links()) - 1))

    def _drag_begin(self, gesture, _x, _y):
        dev = gesture.get_device()
        if dev is not None and dev.get_source() == Gdk.InputSource.TOUCHSCREEN:
            gesture.set_state(Gtk.EventSequenceState.DENIED)        # a finger scrolls

    def _drag_update(self, gesture, dx, dy):
        ok, x, y = gesture.get_start_point()
        if not ok or self.pressed is None:
            return
        if abs(dx) + abs(dy) < 5 and not self.selection():
            return
        self.mouse = (x + dx, y + dy)
        h = self.get_height()
        self._extend(x + dx, max(0, min(h, y + dy)))
        if not 0 <= y + dy <= h and not self.pulling:
            self.pulling = GLib.timeout_add(30, self._pull)

    def _drag_end(self):
        self.pressed = None
        if self.selection() and Gdk.Display.get_default() is not None:
            text = self.view.get_selected()
            if text:
                self.get_primary_clipboard().set(text)

    def _hovered(self, x, y):
        self.mouse = (x, y)
        if self.pressed is not None:
            return
        link = self._link_at(x, y) or ""
        on_text = False
        if not link and self.page is not None and self.page.at:
            ox, oy = self.offset()
            on_text = self.page.line_at((x + ox) / self.scale, (y + oy) / self.scale)[1]
        self.set_cursor_from_name("pointer" if link else "text" if on_text else None)
        self._set_hover(link)

    def _left(self):
        self.mouse = None
        self._set_hover("")

    def _set_hover(self, link):
        link = "" if isinstance(link, Switch) else link
        if link != self.hover:
            self.hover = link
            self.view.emit("hover-link", link)

    def _held(self, _gesture, x, y):
        spot = self._spot(x, y) if self.page is not None and self.size[0] else None
        if spot is not None:
            self.select(*self.page.word(spot))
        self._menu(x, y)

    def _right(self, _gesture, _n, x, y):
        self.grab_focus()
        self._menu(x, y)

    def _menu(self, x, y, link=None):
        link = link or self._link_at(x, y)
        link = None if isinstance(link, Switch) else link
        self.view.link_words = self.page.words_of(link) if link else ""
        if self.view.emit("menu", x, y, link or "", bool(self.selection())):
            return                                      # the app shows its own
        model = Gio.Menu()
        acts = Gio.SimpleActionGroup()

        def add(label, name, fn, on=True):
            a = Gio.SimpleAction.new(name, None)
            a.set_enabled(on)
            a.connect("activate", lambda *_: fn())
            acts.add_action(a)
            part.append(label, "mail." + name)
        part = Gio.Menu()
        add("Copy", "copy", self.view.copy, bool(self.selection()))
        if link:
            mail = link.lower().startswith("mailto:")
            what = unquote(link[7:].split("?")[0]) if mail else link
            add("Copy email address" if mail else "Copy link address", "copy-link",
                lambda: self.get_clipboard().set(what))
        model.append_section(None, part)
        part = Gio.Menu()
        add("Select all", "select-all", self.view.select_all, self.page is not None)
        model.append_section(None, part)
        self._close_menu()
        self.insert_action_group("mail", acts)
        self.menu = Gtk.PopoverMenu.new_from_model(model)
        self.menu.set_has_arrow(False)
        self.menu.set_halign(Gtk.Align.START)
        self.menu.set_parent(self)
        r = Gdk.Rectangle()
        r.x, r.y, r.width, r.height = int(x), int(y), 1, 1
        self.menu.set_pointing_to(r)
        self.menu.connect("closed", lambda m: GLib.idle_add(self._close_menu, m))
        self.menu.popup()

    def _close_menu(self, which=None):
        if self.menu is not None and which in (None, self.menu):
            m, self.menu = self.menu, None
            m.unparent()
        return False

    def links(self):
        """[(address, rectangles)] of every link, for the Tab key."""
        page = self.page
        out = []
        for n, a, b, href in page.links():
            rects = [r for r in page.rects((n, a), (n, b)) if r[2] > 3]
            if rects:
                out.append((href, rects))
        for x, y, w, h, href in page.areas:
            if not any(o[0] == href and any(x - 1 <= r[0] <= x + w and y - 1 <= r[1] <= y + h for r in o[1]) for o in out):
                out.append((href, [(x, y, w, h)]))
        out.sort(key=lambda o: (round(o[1][0][1]), o[1][0][0]))
        return out

    def _set_ring(self, n):
        if n != self.ring:
            self.ring = n
            self.queue_draw()

    def _tab(self, way):
        if self.page is None or not self.size[0]:
            return False
        links = self.links()
        if self.ring < 0:
            top, bottom = self._visible()
            seen = [i for i, (_h, r) in enumerate(links) if r[0][1] + r[0][3] > top]
            n = (seen[0] if seen else 0) if way > 0 else len(links) - 1
        else:
            n = self.ring + way
        if not 0 <= n < len(links):
            self._set_ring(-1)
            return False                                # on to the next widget
        self._set_ring(n)
        self.show_rect(*links[n][1][0])
        return True

    def _key(self, _c, val, _code, state):
        ctrl = bool(state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.META_MASK))
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        if state & Gdk.ModifierType.ALT_MASK:
            return False
        K = Gdk
        if val in (K.KEY_Tab, K.KEY_KP_Tab, K.KEY_ISO_Left_Tab):
            return not ctrl and self._tab(-1 if shift or val == K.KEY_ISO_Left_Tab else 1)
        low = chr(K.keyval_to_unicode(val) or 1).lower()
        if ctrl and low == "a":
            self.view.select_all()
            return True
        if ctrl and (low == "c" or val == K.KEY_Insert):
            self.view.copy()
            return True
        if val in (K.KEY_Return, K.KEY_KP_Enter) and self.ring >= 0:
            links = self.links()
            if self.ring < len(links):
                self._follow(links[self.ring][0])
            return True
        if val == K.KEY_Escape and (self.selection() or self.ring >= 0):
            self._set_ring(-1)
            self.select(None, None)
            return True
        if val == K.KEY_Menu or (shift and val == K.KEY_F10):
            x, y, link = 20.0, 20.0, None
            links = self.links() if self.ring >= 0 else []
            if 0 <= self.ring < len(links):
                link, (r, *_rest) = links[self.ring]
                ox, oy = self.offset()
                x, y = r[0] * self.scale - ox, (r[1] + r[3]) * self.scale - oy
            self._menu(x, y, link)
            return True
        way = {K.KEY_Left: "left", K.KEY_Right: "right", K.KEY_Up: "up", K.KEY_Down: "down", K.KEY_Home: "home",
               K.KEY_End: "end", K.KEY_Page_Up: "pageup", K.KEY_Page_Down: "pagedown", K.KEY_KP_Left: "left",
               K.KEY_KP_Right: "right", K.KEY_KP_Up: "up", K.KEY_KP_Down: "down", K.KEY_KP_Home: "home",
               K.KEY_KP_End: "end", K.KEY_KP_Page_Up: "pageup", K.KEY_KP_Page_Down: "pagedown"}.get(val)
        if way and shift and self.page is not None and self.size[0]:
            return self._move(way, ctrl)
        v, h = self._adj.get("v"), self._adj.get("h")
        if v is None:
            return False
        size = v.get_page_size()
        step = {"up": -56.0, "down": 56.0, "pageup": -size * 0.9, "pagedown": size * 0.9}.get(way)
        if val in (K.KEY_space, K.KEY_KP_Space) and not ctrl:
            step = -size * 0.9 if shift else size * 0.9
        if step is not None:
            if ctrl and way in ("up", "down"):
                return False
            self.scroll_to(None, v.get_value() + step)
            return True
        if way in ("home", "end"):
            self.scroll_to(None, 0.0 if way == "home" else v.get_upper())
            return True
        if way in ("left", "right") and not ctrl and h.get_upper() > h.get_page_size() + 1:
            self.scroll_to(h.get_value() + (40 if way == "right" else -40))
            return True
        return False

    def _move(self, way, ctrl):
        """Shift and the arrow keys make the selection bigger or smaller."""
        page = self.page
        every = page.everything()
        if every is None:
            return False
        if self.focus is None:
            top, _ = self._visible()
            n = next((i for i, (_x, y) in enumerate(page.at) if y + page.lines[i].h > top), 0)
            self.anchor = self.focus = (n, 0)
        at = self.focus
        x, top, bottom = page.caret(at)
        if way in ("up", "down", "pageup", "pagedown"):
            x = self.column = x if self.column is None else self.column
        else:
            self.column = None
        if way in ("left", "right"):
            right = way == "right"
            if page.lines[at[0]].style.rtl:
                right = not right
            at = page.step(at, 1 if right else -1, "word" if ctrl else "letter")
        elif way in ("home", "end") and ctrl:
            at = every[0] if way == "home" else every[1]
        elif way in ("home", "end"):
            for p in page.lines[at[0]].pieces:
                for _t, _b, _base, a, b, _l, _r, _ln in p.lines():
                    if a <= at[1] <= b:
                        at = (at[0], a if way == "home" else b)
                        break
        elif way in ("up", "down"):
            at = page.next_line(at, x, -1 if way == "up" else 1)
        else:
            size = self.get_height() / self.scale * 0.9
            at = page.spot(x, top - size if way == "pageup" else bottom + size) or at
        self.select(self.anchor, at)
        x, top, bottom = page.caret(at)
        self.show_rect(x, top, 1, bottom - top, 10)
        return True


class HtmlView(Gtk.ScrolledWindow):
    """A message. Connect "link" to open addresses; "hover-link" says what the mouse is on.

    Addresses come the way a browser will read them. link_words has what the mail shows for the link that was clicked
    last (or that the menu is for), to warn when a link says one website and goes to another.

    "menu" (x, y, address or "", is something selected) comes before the right-click menu opens: return True to
    show one of your own instead. Its actions are copy(), select_all() and the address."""
    __gtype_name__ = "DfmHtmlView"
    __gsignals__ = {
        "link": (GObject.SignalFlags.RUN_LAST, None, (str,)),
        "hover-link": (GObject.SignalFlags.RUN_LAST, None, (str,)),
        "ready": (GObject.SignalFlags.RUN_LAST, None, ()),
        "menu": (GObject.SignalFlags.RUN_LAST, bool, (float, float, str, bool), GObject.signal_accumulator_true_handled),
    }

    def __init__(self):
        super().__init__(hexpand=True, vexpand=True)
        self.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.empty = (1.0, 1.0, 1.0, 1.0)
        self.canvas = _Canvas(self)
        self.set_child(self.canvas)
        self.turn = 0                   # goes up with every message, so late answers of older ones are dropped
        self.job = None
        self.blank = 0
        self.arrived = []
        self.batch = 0
        self.words = ""                 # what is searched for
        self.link_words = ""

    # ------------------------------------------------------------ showing
    def show_html(self, html, images=None, allow_remote=False, colours=None):
        """Show formatted mail, on white paper. images: {content id: bytes} of pictures inside the mail.

        colours: {"text", "muted", "card", "accent_text", "line": CSS colours} for words, quotes, paper, links and
        lines that the sender gave no colour. Leave it out for anything that was designed for white paper."""
        page = Page(html or "", images=dict(images or {}), allowed=bool(allow_remote), colours=colours)
        self._open(page, page.paper)

    def show_text(self, text, dark=False, colours=None):
        """Show plain text. Web and mail addresses in it can be clicked. colours: as above, instead of our own."""
        page = Page(text=text or "", dark=dark, colours=colours)
        self._open(page, page.paper)

    def clear(self):
        self._drop()
        self._put(None)

    def _drop(self):
        self.turn += 1
        self.job = None
        if self.blank:
            GLib.source_remove(self.blank)
            self.blank = 0
        if self.batch:
            GLib.source_remove(self.batch)
            self.batch = 0
        self.arrived = []
        if self.canvas.page is not None:
            self.canvas.page.pictures.stop()

    def _open(self, page, empty):
        self._drop()
        turn = self.turn
        z = self.canvas.zoom * self.canvas.dpi
        width = (self.canvas.get_width() or 760) / z
        done = threading.Event()
        self.empty = empty

        def work():
            try:
                page.read(width)
            finally:
                done.set()
                GLib.idle_add(self._read, turn)
        self.job = (page, done)
        _reader.submit(work)
        if done.wait(WAIT):
            self._read(turn)
        else:
            self.blank = GLib.timeout_add(BLANK_AFTER, self._blank, turn)

    def _blank(self, turn):
        self.blank = 0
        if turn == self.turn and self.job is not None:
            self._put(None)
        return False

    def _read(self, turn):
        """The worker is done with the message."""
        if turn == self.turn and self.job is not None:
            page, self.job = self.job[0], None
            if self.blank:
                GLib.source_remove(self.blank)
                self.blank = 0
            if page.root is None:                       # something went wrong while reading: show the words
                page.give_up()
            self._put(page)
        return False

    def _put(self, page):
        c = self.canvas
        c.page = page
        c.anchor = c.focus = c.pressed = None
        c.found, c.found_at, c.ring, c.keep, c.lines = [], -1, -1, None, None
        c._set_hover("")
        c._close_menu()
        c.relayout()
        for k in ("h", "v"):
            if c._adj.get(k):
                c._adj[k].set_value(0)
        if page is None:
            c.update_property([Gtk.AccessibleProperty.LABEL], [""])

    def _laid_out(self):
        """Called by the canvas after the first layout of a message (and after each change of its own)."""
        page = self.canvas.page
        if page is None:
            return
        if page.pictures.wanted:
            turn = self.turn
            page.pictures.start(lambda pic: self._picture(turn, pic))
        if not getattr(page, "told", False):
            page.told = True
            GLib.idle_add(self._tell, self.turn)

    def _tell(self, turn):
        if turn == self.turn:
            self.emit("ready")
        return False

    def _picture(self, turn, pic):
        if turn == self.turn:
            self.arrived.append(pic)
            if not self.batch:
                self.batch = GLib.timeout_add(70, self._pictures)
        return False

    def _pictures(self):
        """Pictures came in. What you are reading stays where it is."""
        self.batch = 0
        got, self.arrived = self.arrived, []
        c = self.canvas
        page = c.page
        if page is None or not got:
            return False
        if page.pictures_changed(got) and c.size[0]:
            y = c.offset()[1]
            if y > 4:
                for n, (_x, top) in enumerate(page.at):
                    if top * c.scale >= y:
                        c.keep = (n, top * c.scale - y)
                        break
            c.relayout()
        else:
            c.node = None
            c.queue_draw()
        return False

    def _finish(self):
        """Wait for a message that is still being read; for callers that need its text now."""
        if self.job is not None:
            self.job[1].wait(8)
            self._read(self.turn)
        c = self.canvas
        if c.page is not None and not c.size[0]:
            c.fit(c.get_width() or 760)
        return c.page

    # ------------------------------------------------------------ text
    def get_plain(self):
        """All the words of the message."""
        page = self._finish()
        return page.plain() if page is not None else ""

    def get_selected(self):
        sel = self.canvas.selection()
        return self.canvas.page.text_between(*sel) if sel and self.canvas.page is not None else ""

    def select_all(self):
        page = self._finish()
        every = page.everything() if page is not None else None
        if every:
            self.canvas.select(*every)

    def copy(self):
        """Put the selection on the clipboard, with its looks for programs that want them."""
        sel = self.canvas.selection()
        if not sel or self.canvas.page is None:
            return False
        text = self.get_selected()
        rich = self.canvas.page.html_between(*sel)
        kinds = [Gdk.ContentProvider.new_for_bytes("text/html", GLib.Bytes.new(rich.encode())),
                 Gdk.ContentProvider.new_for_value(text)]
        if sys.platform == "win32":                     # the name Word and Outlook look for
            kinds.insert(0, Gdk.ContentProvider.new_for_bytes("application/x.windows.HTML Format",
                                                              GLib.Bytes.new(windows_html(rich))))
        self.canvas.get_clipboard().set_content(Gdk.ContentProvider.new_union(kinds))
        return True

    # ------------------------------------------------------------ zoom and find
    def set_letters(self, size):
        """The text size that was picked in the app (1.5: half as big again). The letters follow that by themselves."""
        self.canvas.letters = max(0.5, min(4.0, float(size)))

    def set_zoom(self, factor):
        """1.0 is the normal size."""
        factor = max(0.4, min(4.0, float(factor)))
        c = self.canvas
        if abs(factor - c.zoom) < 0.001:
            return
        page = c.page
        if page is not None and page.at and c.size[0]:
            y = c.offset()[1]
            for n, (_x, top) in enumerate(page.at):
                if top * c.scale >= y > 0:
                    c.keep = (n, (top * c.scale - y) * factor / c.zoom)
                    break
        c.zoom = factor
        if page is not None:
            c.relayout()

    def get_zoom(self):
        return self.canvas.zoom

    def find(self, text, forward=True):
        """Mark the words and go to the next (or previous) place. Returns (which one, how many)."""
        c = self.canvas
        page = self._finish()
        if page is None or not (text or "").strip():
            self.find_clear()
            return 0, 0
        if text != self.words or not c.found:
            self.words = text
            c.found = page.find(text)
            c.found_at = -1
            if c.found:
                top = c._visible()[0] - 1
                at = [page.rects((n, a), (n, b)) for n, a, b in c.found[:400]]
                seen = [i for i, r in enumerate(at) if r and r[0][1] >= top]
                c.found_at = (seen[0] if seen else 0) if forward else (seen[0] - 1 if seen else -1) % len(c.found)
        else:
            c.found_at = (c.found_at + (1 if forward else -1)) % len(c.found)
        c.repaint()
        if not c.found:
            return 0, 0
        n, a, b = c.found[c.found_at]
        r = page.rects((n, a), (n, b))
        if r:
            c.show_rect(*r[0], margin=120)
        return c.found_at + 1, len(c.found)

    def find_clear(self):
        self.words = ""
        self.canvas.found, self.canvas.found_at = [], -1
        self.canvas.repaint()
