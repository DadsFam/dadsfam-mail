"""Shared big labelled buttons and the wrapping row that holds them."""
from gi.repository import Adw, Gdk, Gio, GLib, Gtk


def big_button(icon, text, tip=None, css=None):
    """A button with an icon AND a word under or beside it, easy to hit and easy to understand."""
    b = Gtk.Button(tooltip_text=tip or text)
    b.set_child(Adw.ButtonContent(icon_name=icon, label=text))
    b.add_css_class("ribbon-button")
    for c in css or ():
        b.add_css_class(c)
    return b


class WrapBox(Gtk.Widget):
    """Lays its buttons out in a row and wraps onto the next line when there isn't room,
    so every button keeps its word and nothing hides behind a scroll bar."""
    __gtype_name__ = "DfmWrapBox"

    def __init__(self, spacing=4, row_spacing=4, **kw):
        super().__init__(**kw)
        self.spacing, self.row_spacing = spacing, row_spacing
        self._kids = []
        self._last_h = None

    def append(self, child):
        self._kids.append(child)
        child.set_parent(self)
        child.connect("notify::visible", lambda *_: self.queue_resize())

    def do_dispose(self):
        for c in self._kids:
            c.unparent()
        self._kids = []

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def _rows(self, width):
        rows, row, x = [], [], 0
        for c in self._kids:
            if not c.get_visible():
                continue
            w = c.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            h = c.measure(Gtk.Orientation.VERTICAL, w)[1]
            need = w if not row else x + self.spacing + w
            if row and need > width and not isinstance(c, Gtk.Separator):
                rows.append(row)
                row, x = [], 0
                need = w
            if not row and isinstance(c, Gtk.Separator):
                continue                      # no separator at the start of a line
            row.append((c, w, h))
            x = need
        if row:
            rows.append(row)
        return rows

    def _height(self, rows):
        if not rows:
            return 0
        return sum(max(h for _, _, h in r) for r in rows) + self.row_spacing * (len(rows) - 1)

    def do_measure(self, orientation, for_size):
        vis = [c for c in self._kids if c.get_visible()]
        if orientation == Gtk.Orientation.HORIZONTAL:
            mins = [c.measure(orientation, -1)[0] for c in vis if not isinstance(c, Gtk.Separator)]
            nats = [c.measure(orientation, -1)[1] for c in vis]
            return (max(mins) if mins else 0, sum(nats) + self.spacing * max(0, len(nats) - 1), -1, -1)
        width = for_size if for_size > 0 else (self.get_width() or 10 ** 6)
        h = self._height(self._rows(width))
        if for_size <= 0:
            self._free_h = h      # what a parent that doesn't ask "for this width" was told
        return h, h, -1, -1

    def do_size_allocate(self, width, height, baseline):
        rows = self._rows(width)
        y = 0
        placed = set()
        for r in rows:
            rh = max(h for _, _, h in r)
            x = 0
            for c, w, h in r:
                a = Gdk.Rectangle()
                a.x, a.y, a.width, a.height = x, y, w, rh
                c.size_allocate(a, -1)
                placed.add(c)
                x += w + self.spacing
            y += rh + self.row_spacing
        for c in self._kids:                  # a skipped separator gets no space
            if c.get_visible() and c not in placed:
                a = Gdk.Rectangle()
                a.x = a.y = a.width = a.height = 0
                c.size_allocate(a, -1)
        need = self._height(rows)
        if need != getattr(self, "_free_h", need) or need != height:
            if self._last_h != (width, need):
                self._last_h = (width, need)
                GLib.idle_add(lambda: (self.queue_resize(), False)[1])


def _inner_label(widget):
    """The word inside a big button (its Adw.ButtonContent's label), or None."""
    content = widget.get_child() if hasattr(widget, "get_child") else None
    if not isinstance(content, Adw.ButtonContent):
        return None
    stack = [content]
    while stack:
        w = stack.pop()
        if isinstance(w, Gtk.Label):
            return w
        c = w.get_first_child()
        while c:
            stack.append(c)
            c = c.get_next_sibling()
    return None


class RibbonRow(Gtk.Widget):
    """The row of big buttons. It keeps to ONE line: words and pictures when there's room,
    pictures only (the word stays in the tooltip) when it's narrower, and only when even that
    doesn't fit does it wrap onto a second line. Style can be "auto", "icons" or "words"."""
    __gtype_name__ = "DfmRibbonRow"
    style = "auto"            # set for every ribbon from the Appearance settings
    _all = None

    def __init__(self, spacing=4, row_spacing=4, **kw):
        super().__init__(**kw)
        self.spacing, self.row_spacing = spacing, row_spacing
        self._kids = []
        self._compact = False          # words hidden right now
        self._want = None
        self._idle = 0
        self._menu = None              # (MenuButton, Gio.Menu section) that takes buttons with no room
        self._hidden = set()           # buttons moved into that menu right now
        self._want_hidden = set()
        self.set_overflow(Gtk.Overflow.HIDDEN)
        if RibbonRow._all is None:
            import weakref
            RibbonRow._all = weakref.WeakSet()
        RibbonRow._all.add(self)

    @classmethod
    def set_style(cls, style):
        cls.style = style if style in ("auto", "icons", "words") else "auto"
        for r in list(cls._all or ()):
            r.queue_resize()

    def append(self, child):
        self._kids.append(child)
        child.set_parent(self)
        child.connect("notify::visible", lambda *_: self.queue_resize())

    def set_overflow_menu(self, button, section):
        """When there's no room even for pictures, buttons with a rank above 0 (see set_rank) go into
        `section`, a part of `button`'s menu, instead of making a second line."""
        self._menu = (button, section)
        button.connect("notify::active", lambda b, *_: b.get_active() and self._fill_menu())
        self.queue_resize()

    @staticmethod
    def set_rank(child, rank):
        """Higher ranks move into the menu first when space is short; 0 never moves."""
        child.__dict__["_dfm_rank"] = rank

    @staticmethod
    def _rank(c):
        if isinstance(c, Gtk.Separator):
            return 1000
        return c.__dict__.get("_dfm_rank", 0)

    def _fill_menu(self):
        if not self._menu:
            return
        section = self._menu[1]
        section.remove_all()
        for c in self._kids:
            if c not in self._hidden or not c.get_visible() or isinstance(c, Gtk.Separator):
                continue
            lab = _inner_label(c)
            text = lab.get_label() if lab is not None else (c.get_tooltip_text() or "")
            if isinstance(c, Gtk.MenuButton):
                model = c.get_menu_model()
                if model is not None:
                    section.append_submenu(text, model)
            elif isinstance(c, Gtk.Button) and c.get_action_name():
                item = Gio.MenuItem.new(text, c.get_action_name())
                target = c.get_action_target_value()
                if target is not None:
                    item.set_action_and_target_value(c.get_action_name(), target)
                section.append_item(item)

    def do_dispose(self):
        if self._idle:
            GLib.source_remove(self._idle)
            self._idle = 0
        for c in self._kids:
            c.unparent()
        self._kids = []

    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    # sizes of each child with and without its word
    def _sizes(self, c):
        w = c.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
        lab = _inner_label(c)
        if lab is None or isinstance(c, Gtk.Separator):
            return w, w
        key = lab.get_label()
        cache = c.__dict__.setdefault("_dfm_sizes", {})
        stacked = c.has_css_class("stacked")
        if lab.get_visible():
            text = lab.measure(Gtk.Orientation.HORIZONTAL, -1)[1]
            cache[key] = (w, 46 if stacked else max(24, w - text - 6))   # stacked: pictures-only size from the CSS
            return cache[key]
        if key in cache:
            return cache[key][0], w
        text = lab.get_layout().get_pixel_size()[0] if key else 0
        return (max(w, w - 20 + text) if stacked else w + text + 12), w

    def _vis(self):
        return [c for c in self._kids if c.get_visible()]

    WORD_DROP_RANK = 4        # to keep the words, buttons of this rank and above may move into the menu

    def _drop(self, items, idx, width, min_rank):
        """Move ranked buttons (highest first) out of `items` until they fit; tidy dividers.
        items: list of (child, (full, small)); idx: 0 for words, 1 for pictures."""
        hidden = set()
        keep = list(items)
        def width_of(xs):
            return sum(s[idx] for _, s in xs) + self.spacing * max(0, len(xs) - 1)
        order = sorted((c for c, _ in items if min_rank <= self._rank(c) < 1000), key=lambda c: -self._rank(c))
        for c in order:
            if width_of(keep) <= width:
                break
            keep = [(k, s) for k, s in keep if k is not c]
            hidden.add(c)
        tidy = []
        for k, s in keep:
            if isinstance(k, Gtk.Separator) and (not tidy or isinstance(tidy[-1][0], Gtk.Separator) or hidden):
                hidden.add(k)      # dividers go too once anything has moved: the row reads cleaner
                continue
            tidy.append((k, s))
        while tidy and isinstance(tidy[-1][0], Gtk.Separator):
            hidden.add(tidy.pop()[0])
        return tidy, hidden, width_of(tidy) <= width

    def _plan(self, width):
        """(compact?, rows) for this width; each row is a list of (child, width).
        Also sets self._plan_hidden: buttons that go into the overflow menu."""
        kids = self._vis()
        sizes = [self._sizes(c) for c in kids]
        items = list(zip(kids, sizes))
        gaps = self.spacing * max(0, len(kids) - 1)
        full = sum(s[0] for s in sizes) + gaps
        small = sum(s[1] for s in sizes) + gaps
        style = RibbonRow.style
        self._plan_hidden = set()
        slack = 8 if self._compact or self._hidden else 0     # a little room to spare before words come back
        if style != "icons" and full + slack <= width:
            return False, [[(c, s[0]) for c, s in items]]
        if self._menu and style != "icons":
            tidy, hidden, ok = self._drop(items, 0, width - slack, self.WORD_DROP_RANK)
            if ok:
                self._plan_hidden = hidden
                return False, [[(c, s[0]) for c, s in tidy]]
        if style == "words":
            compact = False
        else:
            compact = True
        pick = 1 if compact else 0
        if (small if compact else full) <= width:
            return compact, [[(c, s[pick]) for c, s in items]]
        if self._menu:
            tidy, hidden, ok = self._drop(items, pick, width, 1)
            self._plan_hidden = hidden
            items = tidy
            if ok:
                return compact, [[(c, s[pick]) for c, s in items]]
        # still too wide: wrap onto more lines
        rows, row, x = [], [], 0
        for c, s in items:
            w = s[pick]
            need = w if not row else x + self.spacing + w
            if row and need > width and not isinstance(c, Gtk.Separator):
                rows.append(row)
                row, x, need = [], 0, w
            if not row and isinstance(c, Gtk.Separator):
                continue
            row.append((c, w))
            x = need
        if row:
            rows.append(row)
        return compact, rows

    def _row_h(self, row):
        return max(c.measure(Gtk.Orientation.VERTICAL, w)[1] for c, w in row) if row else 0

    def do_measure(self, orientation, for_size):
        kids = self._vis()
        if orientation == Gtk.Orientation.HORIZONTAL:
            sizes = [self._sizes(c) for c in kids]
            mins = [s[1] for c, s in zip(kids, sizes) if not isinstance(c, Gtk.Separator)]
            nat = sum(s[0] for s in sizes) + self.spacing * max(0, len(sizes) - 1)
            low = max(mins) if mins else 0
            if self._menu:
                fixed = [s[1] for c, s in zip(kids, sizes) if self._rank(c) == 0]
                low = max(low, sum(fixed) + self.spacing * max(0, len(fixed) - 1))
            return (low, nat, -1, -1)
        width = for_size if for_size > 0 else (self.get_width() or 10 ** 6)
        _, rows = self._plan(width)
        h = sum(self._row_h(r) for r in rows) + self.row_spacing * max(0, len(rows) - 1)
        return h, h, -1, -1

    def _apply_compact(self):
        self._idle = 0
        if self._want_hidden != self._hidden:
            self._hidden = set(self._want_hidden)
            for c in self._kids:
                c.set_child_visible(c not in self._hidden)
            self._fill_menu()
            self.queue_resize()
        want = self._want if self._want is not None else self._compact
        changed = want != self._compact
        self._compact = want
        if want:
            self.add_css_class("pictures-only")
        else:
            self.remove_css_class("pictures-only")
        for c in self._kids:
            lab = _inner_label(c)
            if lab is not None and lab.get_visible() == want:      # also catches a button whose word changed
                lab.set_visible(not want)
                changed = True
        if changed:
            self.queue_resize()
        return False

    def _labels_wrong(self):
        for c in self._kids:
            lab = _inner_label(c)
            if lab is not None and lab.get_visible() == self._compact:
                return True
        return False

    def do_size_allocate(self, width, height, baseline):
        compact, rows = self._plan(width)
        hidden = getattr(self, "_plan_hidden", set())
        if compact != self._compact or hidden != self._hidden or self._labels_wrong():
            self._want = compact
            self._want_hidden = set(hidden)
            if not self._idle:
                self._idle = GLib.idle_add(self._apply_compact)
        y, placed = 0, set()
        for r in rows:
            rh = self._row_h(r)
            x = 0
            for c, w in r:
                a = Gdk.Rectangle()
                a.x, a.y, a.width, a.height = x, y, w, rh
                c.size_allocate(a, -1)
                placed.add(c)
                x += w + self.spacing
            y += rh + self.row_spacing
        for c in self._vis():
            if c not in placed:
                a = Gdk.Rectangle()
                a.x = a.y = a.width = a.height = 0
                c.size_allocate(a, -1)


def stack_words(btn):
    """Put the word UNDER the picture (like a big office toolbar), so each button is narrow and
    the words can stay on screen in a smaller window."""
    content = btn.get_child()
    box = content.get_first_child() if isinstance(content, Adw.ButtonContent) else None
    if isinstance(box, Gtk.Box):
        box.set_orientation(Gtk.Orientation.VERTICAL)
        box.set_spacing(3)
        lab = box.get_last_child()
        if isinstance(lab, Gtk.Label):
            lab.set_xalign(0.5)
        btn.add_css_class("stacked")
    return btn


def ribbon_box(margin_top=4, margin_bottom=6):
    box = RibbonRow(margin_start=8, margin_end=8, margin_top=margin_top, margin_bottom=margin_bottom)
    box.add_css_class("ribbon")
    return box


def big_toggle(icon, text, tip=None, css=None):
    """The same as big_button, but it can be on or off. When it's on it is filled in colour and
    shows a tick, so nobody has to guess whether it's switched on."""
    b = Gtk.ToggleButton(tooltip_text=tip or text)
    content = Adw.ButtonContent(icon_name=icon, label=text)
    b.set_child(content)
    b.add_css_class("ribbon-button")
    b.add_css_class("ribbon-toggle")
    for c in css or ():
        b.add_css_class(c)
    tip = tip or text

    def show_state(*_):
        on = b.get_active()
        content.set_icon_name("emblem-ok-symbolic" if on else icon)
        b.set_tooltip_text(f"{text} is ON. Click to turn it off.\n{tip}" if on else
                           f"{text} is off. Click to turn it on.\n{tip}")
    b.connect("toggled", show_state)
    show_state()
    return b


def big_menu(icon, text, tip=None, popover=None, menu_model=None):
    """A labelled button that opens a list of choices."""
    b = Gtk.MenuButton(tooltip_text=tip or text, always_show_arrow=True)
    b.set_child(Adw.ButtonContent(icon_name=icon, label=text))
    b.add_css_class("ribbon-button")
    if popover is not None:
        b.set_popover(popover)
    if menu_model is not None:
        b.set_menu_model(menu_model)
    return b
