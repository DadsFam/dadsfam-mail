"""Windows: carry messages to a folder with the mouse, and keep GTK's own drags from crashing the app.

When a drag is over, GTK on Windows gives back one reference too many (do_drag_drop_response in gdkdrag-win32.c, in
every GTK 4 up to now): a crash, at once or a few drags later. So messages are carried with ordinary mouse events here.
For the drags that GTK starts by itself, such as words picked in a text, steady() puts the missing reference back.
"""
import ctypes

from gi.repository import Gdk, GLib, GObject, Gtk

from ..sidebar import Row
from ..ui_util import translate
from ..widgets import text

EDGE, STEP = 44, 12             # this close to the edge of the folders they scroll along, this far each time


def steady():
    lib = ctypes.CDLL("gobject-2.0-0.dll")
    lib.g_object_ref.argtypes, lib.g_object_ref.restype = [ctypes.c_void_p], ctypes.c_void_p
    GObject.TypeClass.get(Gdk.Drag.__gtype__)           # its signals are only known after this

    def over(drag, *_reason):
        if not getattr(drag, "_steady", False):
            drag._steady = True
            lib.g_object_ref(hash(drag))
        return True                                     # stay for the next drag
    for signal in ("cancel", "dnd-finished"):
        GObject.add_emission_hook(Gdk.Drag, signal, over)


class Layer(Gtk.Overlay):
    """Lies over the main window: the words that travel along with the mouse."""

    def __init__(self, child, sidebar):
        super().__init__(child=child)
        self.sidebar = sidebar
        self.note = text("", "drag-note")
        self.note.set_halign(Gtk.Align.START)
        self.note.set_valign(Gtk.Align.START)
        self.note.set_can_target(False)
        self.note.set_visible(False)
        self.add_overlay(self.note)
        self.keys = self.over = self.esc = None
        self.words, self.at, self.timer, self.by = "", (0, 0), 0, 0

    def begin(self, keys, count):
        self.keys = keys
        self.words = f"Move {count} message{'s' if count != 1 else ''}"
        self.esc = Gtk.ShortcutController(propagation_phase=Gtk.PropagationPhase.CAPTURE, scope=Gtk.ShortcutScope.GLOBAL)
        self.esc.add_shortcut(Gtk.Shortcut.new(Gtk.ShortcutTrigger.parse_string("Escape"),
                                               Gtk.CallbackAction.new(lambda *_: (self.end(False), True)[1])))
        self.get_root().add_controller(self.esc)
        self.note.set_visible(True)

    def move(self, x, y):
        if self.keys is None:
            return
        self.at = (x, y)
        row = self._folder(x, y)
        fits = row is not None and all(k[0] == row.account for k in self.keys)
        if self.over is not None and (self.over is not row or not fits):
            self.over.remove_css_class("drop-here")
            self.over = None
        if fits and self.over is None:
            self.over = row
            row.add_css_class("drop-here")
        self.note.set_label(f"{self.words} to {row.title}" if fits else
                            "Only to a folder of the same mailbox" if row is not None else self.words)
        h = self.note.measure(Gtk.Orientation.VERTICAL, -1)[1]
        self.note.set_margin_start(max(0, int(x) + 14))
        self.note.set_margin_top(max(0, min(int(y) + 12, self.get_height() - h)))
        self._scroll(x, y)

    def end(self, drop):
        """Let go of them: over a folder they go there."""
        keys, row, self.keys, self.over = self.keys, self.over, None, None
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        if self.esc is not None:
            self.get_root().remove_controller(self.esc)
            self.esc = None
        self.note.set_visible(False)
        if row is not None:
            row.remove_css_class("drop-here")
            if drop and keys:
                self.sidebar.emit("dropped", keys, row.account, row.path)

    def _folder(self, x, y):
        w = self.get_child().pick(x, y, Gtk.PickFlags.DEFAULT)
        while w is not None and not isinstance(w, Row):
            w = w.get_parent()
        return w if w is not None and w.takes_mail else None

    # a long list of folders moves along when you wait at its top or bottom
    def _scroll(self, x, y):
        box = self.sidebar.get_ancestor(Gtk.ScrolledWindow)
        p = translate(self, box, x, y) if box is not None and box.get_mapped() else None
        self.by = 0
        if p and 0 <= p[0] <= box.get_width():
            self.by = -STEP if -EDGE < p[1] < EDGE else STEP if -EDGE < box.get_height() - p[1] < EDGE else 0
        if self.by and not self.timer:
            self.timer = GLib.timeout_add(30, self._scroll_on, box.get_vadjustment())

    def _scroll_on(self, adj):
        was = adj.get_value()
        adj.set_value(was + self.by)
        if not self.by or adj.get_value() == was:
            self.timer = 0
            return False
        self.move(*self.at)
        return self.timer != 0


def carry(row):
    """Makes a message row something you can pick up."""
    pull, state = Gtk.GestureDrag(), {"layer": None, "off": False}

    def begin(g, _x, _y):
        device = g.get_device()
        state.update(layer=None, off=device is not None and device.get_source() == Gdk.InputSource.TOUCHSCREEN)   # a finger scrolls

    def update(g, dx, dy):
        layer = state["layer"]
        if state["off"] or row.item is None:
            return
        if layer is None:
            layer = getattr(row.get_root(), "layer", None)
            if layer is None or not row.body.drag_check_threshold(0, 0, int(dx), int(dy)):
                return
            g.set_state(Gtk.EventSequenceState.CLAIMED)
            items = row._dragged()
            layer.begin([tuple(k) for it in items for k in it.keys], sum(it.count for it in items))
            state["layer"] = layer
        x, y = g.get_start_point()[-2:]
        p = translate(row.body, layer, x + dx, y + dy)
        if p:
            layer.move(*p)

    def end(drop):
        layer, state["layer"] = state["layer"], None
        if layer is not None:
            layer.end(drop)
    pull.connect("drag-begin", begin)
    pull.connect("drag-update", update)
    pull.connect("drag-end", lambda *_: end(True))
    pull.connect("cancel", lambda *_: end(False))
    row.body.add_controller(pull)
