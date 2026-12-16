"""The parts every window is built from: labelled buttons, people's pictures, menus, notes and friendly pages."""
import weakref

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .appearance import AVATARS


# ---------------------------------------------------------------- words and pictures
def _css(widget, css):
    for c in (css,) if isinstance(css, str) else css:
        if c:
            widget.add_css_class(c)
    return widget


_pictures, _grown = weakref.WeakSet(), [1.0]


def icon(name, size=18, css=(), tip=None):
    """One of the app's own pictures (see art/glyphs.py)."""
    w = _css(Gtk.Image(icon_name=f"dfm-{name}-symbolic", pixel_size=round(size * _grown[0])), css)
    w.size = size
    _pictures.add(w)
    if tip:
        w.set_tooltip_text(tip)
    return w


def grow_pictures(letters):
    """Pictures keep up with bigger letters: a bigger text size, or a screen that Windows shows at 125% or 150%."""
    by = max(1.0, min(1.75, letters))
    if abs(by - _grown[0]) > 0.01:
        _grown[0] = by
        for w in list(_pictures):
            w.set_pixel_size(round(w.size * by))


def set_icon(image, name):
    image.set_from_icon_name(f"dfm-{name}-symbolic")


def text(words="", css=(), xalign=0.0, wrap=False, cut=False, select=False, lines=0, expand=False, markup=False):
    w = _css(Gtk.Label(xalign=xalign, selectable=select, hexpand=expand), css)
    if markup:
        w.set_markup(words)
    else:
        w.set_label(words)
    if wrap:
        w.set_wrap(True)
        w.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if cut:
        w.set_ellipsize(Pango.EllipsizeMode.END)
    if lines:
        w.set_lines(lines)
    return w


def box(*children, vertical=False, gap=0, css=(), **props):
    w = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL, spacing=gap, **props)
    _css(w, css)
    for c in children:
        if c is not None:
            w.append(c)
    return w


def spinner(size=18):
    if hasattr(Adw, "Spinner"):
        return Adw.Spinner(width_request=size, height_request=size, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    w = Gtk.Spinner(width_request=size, height_request=size, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
    w.start()
    return w


def empty(container):
    """Take everything out of a box."""
    c = container.get_first_child()
    while c is not None:
        nxt = c.get_next_sibling()
        container.remove(c)
        c = nxt


def name_it(widget, words):
    """What a screen reader says for a button that only shows a picture."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [words])


# ---------------------------------------------------------------- buttons
class Face(Gtk.Box):
    """What's on a button: a picture with its word next to it or under it."""

    def __init__(self, picture, words, stacked=False, size=18, arrow=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL if stacked else Gtk.Orientation.HORIZONTAL,
                         spacing=3 if stacked else 7, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self.image = icon(picture, 20 if stacked else size) if picture else None
        if self.image is not None:
            self.append(self.image)
        self.words = Gtk.Label(label=words, visible=bool(words))
        self.append(self.words)
        if arrow:
            self.append(icon("chevron-down", 13))


def tool(picture, words, tip=None, run=None, css=("flat",), stacked=False, action=None, size=18):
    """A button with a picture and its word."""
    b = _css(Gtk.Button(tooltip_text=tip or None), css)
    b.face = Face(picture, words, stacked, size)
    b.set_child(b.face)
    b.add_css_class("tool")
    if run:
        b.connect("clicked", lambda *_: run())
    if action:
        b.set_action_name(action)
    return b


def picture_button(picture, tip, run=None, css=("flat", "icon-only"), size=18, action=None):
    """A button with only a picture. The tip says what it does, also to a screen reader."""
    b = tool(picture, "", tip, run, css, action=action, size=size)
    name_it(b, tip)
    return b


def toggle(picture, words, tip=None, css=("flat",), size=18):
    """Like tool(), but it stays pressed."""
    b = _css(Gtk.ToggleButton(tooltip_text=tip or None), css)
    b.face = Face(picture, words, size=size)
    b.set_child(b.face)
    b.add_css_class("tool")
    if not words:
        name_it(b, tip)
    return b


def busy(button, on):
    """A turning wheel in place of the button's picture."""
    f = button.face
    wheel = getattr(f, "wheel", None)
    if on and wheel is None:
        wheel = f.wheel = spinner(f.image.get_pixel_size() if f.image is not None else 18)
        f.prepend(wheel)
    if wheel is not None:
        wheel.set_visible(on)
    if f.image is not None:
        f.image.set_visible(not on)


def restyle(button, picture=None, words=None, tip=None):
    """Change what's on a button."""
    f = button.face
    if picture is not None:
        set_icon(f.image, picture)
    if words is not None and f.words.get_label() != words:
        f.words.set_label(words)
    if tip is not None:
        button.set_tooltip_text(tip)


def menu_button(picture, words, tip, sections, css=("flat",), stacked=False, arrow=False, size=18, width=250):
    """A button that opens a menu. sections(): made fresh every time the menu opens; it may also
    return a ready-made popover."""
    b = _css(Gtk.MenuButton(tooltip_text=tip or None), css)
    b.face = Face(picture, words, stacked, size, arrow)
    b.set_child(b.face)
    b.add_css_class("tool")
    if not words:
        name_it(b, tip)

    def fill(btn):
        made = sections()
        btn.set_popover(made if isinstance(made, Gtk.Popover) else Menu(made, width=width))
    b.set_create_popup_func(fill)
    return b


def line():
    return Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)


class ToolRow(Gtk.Widget):
    """A row of big labelled buttons on one line. When there isn't room for all of them, the least used ones
    move into the "More" menu, so a button never loses its word and the row never becomes two."""
    __gtype_name__ = "DfmToolRow"
    _words = True
    _all = weakref.WeakSet()

    more = None             # a "More" button that's only there when something had to move into it

    def __init__(self, gap=2):
        super().__init__()
        self.gap = gap
        self._kids = []
        self._rank = {}
        self._item = {}
        self._out = []
        self.add_css_class("toolrow")
        ToolRow._all.add(self)
        self._show_words()

    @classmethod
    def set_words(cls, on):
        if on != cls._words:
            cls._words = on
            for r in list(cls._all):
                r._show_words()

    def _show_words(self):
        (self.remove_css_class if ToolRow._words else self.add_css_class)("no-words")
        for k in self._kids:
            face = getattr(k, "face", None)
            if face is not None:
                face.words.set_visible(ToolRow._words)
        self.queue_resize()

    def add(self, widget, rank=0, item=None):
        """rank 0 always stays; higher ones go into the menu first. item(): its line in that menu."""
        self._kids.append(widget)
        self._rank[widget] = rank
        self._item[widget] = item
        widget.set_parent(self)
        face = getattr(widget, "face", None)
        if face is not None:
            face.words.set_visible(ToolRow._words)
        widget.connect("notify::visible", lambda *_: self.queue_resize())
        return widget

    def moved(self):
        """Menu lines for the buttons that have no room now, in their usual order."""
        return [self._item[k]() for k in self._kids if k in self._out and k.get_visible() and self._item[k] and k is not self.more]

    def do_dispose(self):
        for k in self._kids:
            k.unparent()
        self._kids = []

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.CONSTANT_SIZE

    def _shown(self):
        return [k for k in self._kids if k.get_visible()]

    @staticmethod
    def _wide(k):
        return k.measure(Gtk.Orientation.HORIZONTAL, -1)[1]

    def do_measure(self, orientation, _for):
        kids = self._shown()
        if orientation == Gtk.Orientation.VERTICAL:
            h = max((k.measure(orientation, -1)[1] for k in kids), default=0)
            return h, h, -1, -1
        keep = [k for k in kids if not self._rank[k] and not isinstance(k, Gtk.Separator)]
        least = sum(self._wide(k) for k in keep) + self.gap * max(0, len(keep) - 1)
        full = sum(self._wide(k) for k in kids) + self.gap * max(0, len(kids) - 1)
        return least, max(least, full), -1, -1

    def _fit(self, width):
        kids = self._shown()
        wide = {k: self._wide(k) for k in kids}
        out = {self.more} & set(kids)

        def tidy():
            """Dividers only between two buttons."""
            row, last = [], None
            for k in kids:
                if k in out:
                    continue
                if isinstance(k, Gtk.Separator):
                    last = k
                    continue
                if last is not None and row:
                    row.append(last)
                last = None
                row.append(k)
            return row
        row = tidy()
        for k in sorted((k for k in kids if self._rank[k]), key=lambda k: -self._rank[k]):
            if sum(wide[x] for x in row) + self.gap * max(0, len(row) - 1) <= width:
                break
            out.add(k)
            out.discard(self.more)
            row = tidy()
        return row, wide, out

    def do_size_allocate(self, width, height, _base):
        row, wide, out = self._fit(width)
        self._out = [k for k in self._kids if k in out]
        x = 0
        rtl = self.get_direction() == Gtk.TextDirection.RTL
        for k in self._kids:
            if k.get_visible():
                k.set_child_visible(k in row)
        for k in row:
            a = Gdk.Rectangle()
            a.x, a.y, a.width, a.height = (width - x - wide[k]) if rtl else x, 0, wide[k], height
            k.size_allocate(a, -1)
            x += wide[k] + self.gap


class WrapBox(Gtk.Widget):
    """Puts things in a row and goes on to the next line when there's no more room."""
    __gtype_name__ = "DfmWrap"

    def __init__(self, gap=6, row_gap=6, fill_last=False, centre=False, **kw):
        super().__init__(**kw)
        self.gap, self.row_gap, self.fill_last, self.centre = gap, row_gap, fill_last, centre
        self._kids = []

    def append(self, child, at=None):
        if at is None or at >= len(self._kids):
            self._kids.append(child)
            child.set_parent(self)
        else:
            after = self._kids[at - 1] if at > 0 else None
            self._kids.insert(at, child)
            child.insert_after(self, after)
        child.connect("notify::visible", lambda *_: self.queue_resize())
        self.queue_resize()

    def remove(self, child):
        if child in self._kids:
            self._kids.remove(child)
            child.unparent()
            self.queue_resize()

    def children(self):
        return list(self._kids)

    def clear(self):
        for k in self._kids:
            k.unparent()
        self._kids = []
        self.queue_resize()

    def do_dispose(self):
        for k in self._kids:
            k.unparent()
        self._kids = []

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _rows(self, width):
        rows, row, x = [], [], 0
        kids = [k for k in self._kids if k.get_visible()]
        for i, k in enumerate(kids):
            least, want = k.measure(Gtk.Orientation.HORIZONTAL, -1)[:2]
            last = self.fill_last and i == len(kids) - 1
            w = least if last else min(want, max(least, width))
            need = w if not row else x + self.gap + w
            if row and need > width:
                rows.append(row)
                row, need = [], w
            row.append([k, w])
            x = need
        if row:
            if self.fill_last:
                row[-1][1] += max(0, width - x)
            rows.append(row)
        return rows

    @staticmethod
    def _tall(row):
        return max(k.measure(Gtk.Orientation.VERTICAL, w)[1] for k, w in row)

    def do_measure(self, orientation, size):
        kids = [k for k in self._kids if k.get_visible()]
        if not kids:
            return 0, 0, -1, -1
        if orientation == Gtk.Orientation.HORIZONTAL:
            m = [k.measure(orientation, -1)[:2] for k in kids]
            least = max(a for a, _ in m)
            return least, max(least, sum(b for _, b in m) + self.gap * (len(m) - 1)), -1, -1
        rows = self._rows(size if size > 0 else 10 ** 6)
        h = sum(self._tall(r) for r in rows) + self.row_gap * (len(rows) - 1)
        return h, h, -1, -1

    def do_size_allocate(self, width, _height, _base):
        y = 0
        rtl = self.get_direction() == Gtk.TextDirection.RTL
        for row in self._rows(width):
            h = self._tall(row)
            x = max(0, (width - sum(w for _, w in row) - self.gap * (len(row) - 1)) // 2) if self.centre else 0
            for k, w in row:
                a = Gdk.Rectangle()
                a.x, a.y, a.width, a.height = (width - x - w) if rtl else x, y, w, h
                k.size_allocate(a, -1)
                x += w + self.gap
            y += h + self.row_gap


# ---------------------------------------------------------------- people
def initials(name):
    words = [w for w in "".join(c if c.isalnum() else " " for c in (name or "").split("@")[0]).split() if w]
    if not words:
        return "?"
    return (words[0][0] + (words[1][0] if len(words) > 1 else "")).upper()


def tone(who):
    """Which colour somebody gets: always the same one, in every list and window."""
    h = 0
    for ch in (who or "").strip().lower():
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return (h ^ (h >> 15)) % AVATARS


class Avatar(Gtk.Label):
    """Somebody's first letters on their own colour. One label, so a long list stays quick."""

    def __init__(self, size=40, name="", addr=""):
        super().__init__(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, justify=Gtk.Justification.CENTER)
        self.add_css_class("avatar")
        self._tone = self._letters = self._size = None
        self.set_size(size)
        if name or addr:
            self.set_person(name, addr)

    def set_size(self, size):
        if size == self._size:
            return
        if self._size:
            self.remove_css_class(f"s{self._size}")
        self._size = size
        self.add_css_class(f"s{size}")
        self.set_size_request(size, size)

    def set_person(self, name, addr=""):
        letters, colour = initials(name or addr), f"tone-{tone(addr or name)}"
        if letters != self._letters:
            self._letters = letters
            self.set_label(letters)
        if colour != self._tone:
            if self._tone:
                self.remove_css_class(self._tone)
            self._tone = colour
            self.add_css_class(colour)


# ---------------------------------------------------------------- menus
class Item:
    """A line in a menu. more: what opens next: sections, or a function that gives them or a widget."""
    __slots__ = ("text", "icon", "run", "keys", "danger", "enabled", "on", "more", "under")

    def __init__(self, text, icon=None, run=None, keys="", danger=False, enabled=True, on=False, more=None, under=""):
        self.text, self.icon, self.run, self.keys, self.danger = text, icon, run, keys, danger
        self.enabled, self.on, self.more, self.under = enabled, on, more, under


class Menu(Gtk.Popover):
    """A menu with pictures. sections: [[Item, ...], ...]; a string in a section is a heading."""

    def __init__(self, sections, width=250):
        super().__init__(has_arrow=False)
        self._wide = width
        self._n = 0
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT, transition_duration=160,
                               vhomogeneous=False, hhomogeneous=False, interpolate_size=True)
        self.set_child(self.stack)
        self.stack.add_named(self._page(sections), "main")
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

    def _key(self, _c, key, _code, _state):
        root = self.get_root()
        typing = isinstance(root.get_focus() if root else None, (Gtk.Text, Gtk.Entry))
        inside = self.stack.get_visible_child_name() != "main"
        if key in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
            self.child_focus(Gtk.DirectionType.TAB_FORWARD)
            return True
        if key in (Gdk.KEY_Up, Gdk.KEY_KP_Up):
            self.child_focus(Gtk.DirectionType.TAB_BACKWARD)
            return True
        if inside and (key == Gdk.KEY_Escape or (key == Gdk.KEY_Left and not typing)):
            self._back()
            return True
        return False

    def _back(self):
        old = self.stack.get_visible_child()
        self.stack.set_visible_child_name("main")
        GLib.timeout_add(220, lambda: (self.stack.remove(old) if old.get_parent() is self.stack else None, False)[1])

    def _page(self, sections, back=None):
        col = box(vertical=True, css="menu-list", width_request=self._wide)
        if back:
            b = Gtk.Button()
            b.set_child(box(icon("chevron-left", 14), text(back, "strong"), gap=8))
            b.connect("clicked", lambda *_: self._back())
            col.append(b)
            col.append(Gtk.Separator())
        if isinstance(sections, Gtk.Widget):
            col.append(sections)
            return col
        first = True
        for sec in sections:
            sec = [x for x in (sec or []) if x is not None]
            if not any(isinstance(x, Item) for x in sec):
                continue
            if not first:
                col.append(Gtk.Separator())
            first = False
            for x in sec:
                col.append(text(x, "section-title") if isinstance(x, str) else self._line(x))
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, max_content_height=600)
        sc.set_child(col)
        return sc

    def _line(self, it):
        b = Gtk.Button(sensitive=it.enabled)
        row = box(gap=11)
        row.append(icon(it.icon, 17) if it.icon else Gtk.Box(width_request=17))
        if it.under:
            row.append(box(text(it.text), text(it.under, "under", wrap=True), vertical=True, hexpand=True))
        else:
            row.append(text(it.text, cut=True, expand=True))
        if it.keys:
            row.append(text(it.keys, "keys"))
        if it.on:
            row.append(icon("check", 15))
        if it.more is not None:
            row.append(icon("chevron-right", 13))
        b.set_child(row)
        if it.danger:
            b.add_css_class("danger")
        if it.on:
            b.add_css_class("on")
        b.connect("clicked", self._picked, it)
        return b

    def _picked(self, _b, it):
        if it.more is not None:
            more = it.more() if callable(it.more) else it.more
            self._n += 1
            page = self._page(more, back=it.text.rstrip("…"))
            self.stack.add_named(page, f"p{self._n}")
            self.stack.set_visible_child(page)
            first = getattr(more, "start_here", None) if isinstance(more, Gtk.Widget) else None
            if first is not None:
                GLib.idle_add(lambda: (first.grab_focus(), False)[1])
            return
        self.popdown()
        if it.run:
            GLib.idle_add(lambda: (it.run(), False)[1])

    def open_at(self, widget, x, y):
        """As a right-click menu, at the pointer."""
        self.set_parent(widget)
        r = Gdk.Rectangle()
        r.x, r.y, r.width, r.height = int(x), int(y), 1, 1
        self.set_pointing_to(r)
        self.set_position(Gtk.PositionType.BOTTOM)
        self.set_halign(Gtk.Align.START)
        self.connect("closed", lambda p: GLib.idle_add(lambda: (p.unparent() if p.get_parent() else None, False)[1]))
        self.popup()


class Beside(Gtk.Widget):
    """Words with buttons next to them, or under them when there isn't room for both."""
    __gtype_name__ = "DfmBeside"

    def __init__(self, words, side, gap=12, least=230, **kw):
        super().__init__(**kw)
        self.words, self.side, self.gap, self.least = words, side, gap, least
        words.set_parent(self)
        side.set_parent(self)

    def do_dispose(self):
        for w in (self.words, self.side):
            if w.get_parent() is self:
                w.unparent()

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _split(self, width):
        """(width for the words, width for the side, under each other?)"""
        if not self.side.get_visible() or self.side.get_first_child() is None:
            return width, 0, False
        want = self.side.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        dpi = self.get_settings().get_property("gtk-xft-dpi")
        need = min(self.least * max(1.0, dpi / 98304), self.words.measure(Gtk.Orientation.HORIZONTAL, -1)[1])       # (96 dots, times 1024)
        if width - want - self.gap >= need:
            return width - want - self.gap, want, False
        return width, min(width, want), True

    def do_measure(self, way, other):
        a, b = self.words.measure(Gtk.Orientation.HORIZONTAL, -1)[:2], self.side.measure(Gtk.Orientation.HORIZONTAL, -1)[:2]
        has = self.side.get_visible() and self.side.get_first_child() is not None
        if way == Gtk.Orientation.HORIZONTAL:
            return (max(a[0], b[0] if has else 0), a[1] + (self.gap + b[1] if has else 0), -1, -1)
        w, s, under = self._split(other if other > 0 else a[1] + self.gap + b[1])
        h = self.words.measure(Gtk.Orientation.VERTICAL, w)[:2]
        if not s:
            return (h[0], h[1], -1, -1)
        k = self.side.measure(Gtk.Orientation.VERTICAL, s)[:2]
        return ((h[0] + 9 + k[0], h[1] + 9 + k[1], -1, -1) if under else (max(h[0], k[0]), max(h[1], k[1]), -1, -1))

    def do_size_allocate(self, width, height, _base):
        w, s, under = self._split(width)

        def put(child, x, y, cw, ch):
            r = Gdk.Rectangle()
            r.x, r.y, r.width, r.height = int(x), int(y), max(0, int(cw)), max(0, int(ch))
            child.size_allocate(r, -1)
        right = self.get_direction() == Gtk.TextDirection.RTL
        if not s:
            put(self.words, 0, 0, width, height)
            put(self.side, 0, 0, 0, 0) if self.side.get_visible() else None
        elif under:
            h = self.words.measure(Gtk.Orientation.VERTICAL, w)[0]
            put(self.words, 0, 0, w, h)
            put(self.side, width - s if right else 0, h + 9, s, height - h - 9)
        else:
            put(self.words, s + self.gap if right else 0, 0, w, height)
            put(self.side, 0 if right else w + self.gap, 0, s, height)


# ---------------------------------------------------------------- notes, questions and pages
class Note(Gtk.Box):
    """A coloured strip with a picture, a few words and perhaps a button."""

    def __init__(self, picture="info", kind="info", title="", words="", buttons=()):
        super().__init__(spacing=12)
        self.add_css_class("note")
        self._kind = None
        self.image = icon(picture, 20)
        self.image.set_valign(Gtk.Align.START)
        self.append(self.image)
        self.title = text(title, "note-title", wrap=True)
        self.words = text(words, wrap=True)
        self.body = box(self.title, self.words, vertical=True, gap=3, hexpand=True, valign=Gtk.Align.CENTER)
        self.side = box(gap=6, valign=Gtk.Align.CENTER)
        self.append(Beside(self.body, self.side, hexpand=True))
        for b in buttons:
            self.side.append(b)
        self.say(title, words, kind, picture)

    def say(self, title="", words="", kind=None, picture=None):
        self.title.set_label(title)
        self.title.set_visible(bool(title))
        self.words.set_label(words)
        self.words.set_visible(bool(words))
        self.image.set_valign(Gtk.Align.START if title and words else Gtk.Align.CENTER)
        if picture:
            set_icon(self.image, picture)
        if kind and kind != self._kind:
            if self._kind:
                self.remove_css_class(self._kind)
            self._kind = kind
            self.add_css_class(kind)


def slide(child, shown=False):
    r = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN, transition_duration=180, reveal_child=shown)
    r.set_child(child)
    return r


def ask(parent, heading, body, answers, done=None, start=None, extra=None):
    """A question with buttons. answers: [(id, words, look)], look: "" | "go" | "danger". done(id) isn't called
    when the question is closed without an answer, and the id "no" always means that."""
    d = Adw.AlertDialog(heading=heading, body=body)
    for key, words, look in answers:
        d.add_response(key, words)
        if look:
            d.set_response_appearance(key, Adw.ResponseAppearance.SUGGESTED if look == "go"
                                      else Adw.ResponseAppearance.DESTRUCTIVE)
    if start:
        d.set_default_response(start)
    d.set_close_response("no")
    if extra is not None:
        d.set_extra_child(extra)
    d.connect("response", lambda _d, r: r != "no" and done and done(r))
    d.present(parent)
    return d


def art(picture, size=96, css=()):
    """A big picture in a soft circle."""
    w = box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, css="art", hexpand=False, vexpand=False)
    _css(w, css)
    w.set_size_request(size, size)
    w.image = icon(picture, int(size * 0.5))
    w.image.set_hexpand(True)
    w.image.set_vexpand(True)
    w.append(w.image)
    return w


class Page(Gtk.Box):
    """A friendly page in the middle of an empty space: a picture, a line, a bit of help, buttons."""

    def __init__(self, picture=None, title="", words="", buttons=(), top=None, css=(), size=96):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                         margin_start=24, margin_end=24, margin_top=24, margin_bottom=24, vexpand=True, hexpand=True)
        self.art = art(picture or "mail", size, css) if top is None else None
        self.append(top if top is not None else self.art)
        self.title = text(title, "big-title", xalign=0.5, wrap=True)
        self.title.set_margin_top(10)
        self.title.set_justify(Gtk.Justification.CENTER)
        self.append(self.title)
        self.words = text(words, "dim", xalign=0.5, wrap=True)
        self.words.set_justify(Gtk.Justification.CENTER)
        self.words.set_max_width_chars(44)
        self.append(self.words)
        self.buttons = WrapBox(gap=8, row_gap=8, centre=True, halign=Gtk.Align.CENTER, margin_top=10)
        self.append(self.buttons)
        self.say(title, words, buttons=buttons)

    def say(self, title, words="", picture=None, buttons=None, css=None):
        self.title.set_label(title)
        self.words.set_label(words)
        self.words.set_visible(bool(words))
        if picture and self.art is not None:
            set_icon(self.art.image, picture)
        if css is not None and self.art is not None:
            for c in ("good", "warn", "bad"):
                self.art.remove_css_class(c)
            _css(self.art, css)
        if buttons is not None:
            self.buttons.clear()
            for b in buttons:
                self.buttons.append(b)


def roomy(page):
    """A page that scrolls when the window is too low for it, instead of making the window higher."""
    return Gtk.ScrolledWindow(child=page, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, hexpand=True, min_content_height=60)


def toast(window, words, button=None, run=None, timeout=5, high=False):
    """A short message at the bottom of a window. Returns it, so it can be changed or taken away."""
    from .ui_util import esc
    t = Adw.Toast(title=esc(words), timeout=timeout)
    if button:
        t.set_button_label(button)
        t.connect("button-clicked", lambda *_: run and run())
    if high:
        t.set_priority(Adw.ToastPriority.HIGH)
    # “Brought back” and “Saved 3 files” are for right now: a newer message takes their place and doesn't wait in line
    # behind them. One with Undo, or one that says what went wrong, keeps its time.
    for old in getattr(window, "_short_ones", ()):
        old.dismiss()
    window._short_ones = [t] if button == "Show" or 0 < timeout <= 3 and not button else []
    window.toasts.add_toast(t)
    return t


def shortcut(widget, keys, run, scope=Gtk.ShortcutScope.MANAGED, capture=False):
    """run() when these keys are pressed in this window. keys: "<Control>s|Escape"."""
    c = Gtk.ShortcutController(scope=scope)
    if capture:
        c.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    c.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string(keys),
                                action=Gtk.CallbackAction.new(lambda *_: (run(), True)[1])))
    widget.add_controller(c)
    return c
