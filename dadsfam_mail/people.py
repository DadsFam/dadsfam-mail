"""The To, Cc and Bcc lines: people as little tiles, with suggestions while you type."""
from gi.repository import Gdk, GLib, GObject, Gtk

from . import addresses, mime
from .widgets import Avatar, Item, Menu, WrapBox, box, empty, name_it, picture_button, text


class Person(Gtk.Box):
    """One tile. A red one holds something that isn't an address (yet)."""
    __gtype_name__ = "DfmPerson"

    def __init__(self, row, name, addr, good=True):
        super().__init__(spacing=6, valign=Gtk.Align.CENTER, focusable=True, accessible_role=Gtk.AccessibleRole.BUTTON)
        self.row, self.name, self.addr, self.good = row, name, addr, good
        self.add_css_class("person-chip")
        if good:
            self.append(Avatar(24, name, addr))
        else:
            self.add_css_class("wrong")
        self.words = text(name or addr, cut=True)
        self.words.set_max_width_chars(30)
        if not good:
            self.words.set_margin_start(10)
        self.append(self.words)
        x = picture_button("close", f"Take {name or addr} out", lambda: row.take_out(self), size=12)
        x.set_focusable(False)
        x.set_valign(Gtk.Align.CENTER)
        self.append(x)
        self.set_tooltip_text(addr if good else f"“{addr}” isn't a whole email address. Click to change it.")
        name_it(self, f"{name} {addr}".strip() if good else f"{addr}, not a whole address")
        click = Gtk.GestureClick(button=0)
        click.connect("released", lambda g, n, cx, cy: self.open(cx, cy))
        self.add_controller(click)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.add_controller(keys)

    def _key(self, _c, key, _code, _state):
        if key in (Gdk.KEY_BackSpace, Gdk.KEY_Delete, Gdk.KEY_KP_Delete):
            self.row.take_out(self, back=True)
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self.open(20, self.get_height())
        elif key == Gdk.KEY_Left:
            self.row.step(self, -1)
        elif key == Gdk.KEY_Right:
            self.row.step(self, 1)
        else:
            return False
        return True

    def open(self, x, y):
        row = self.row
        if not self.good:
            row.change(self)
            return
        others = [Item(f"Move to {o.title}", "forward", lambda o=o: (row.take_out(self), o.add(self.name, self.addr))) for o in row.others()]

        def copy():
            self.get_display().get_clipboard().set(mime.fmt_address(self.name, self.addr))
        Menu([[self.addr] if self.name else [], [Item("Change", "pencil", lambda: row.change(self)), Item("Copy the address", "copy", copy)], others,
              [Item("Take out", "close", lambda: row.take_out(self)),
               Item("Never suggest this address", "eye-off", lambda: row.store.hide_person(self.addr))]], width=230).open_at(self, x, y)


class PeopleLine(Gtk.Box):
    __gtype_name__ = "DfmPeopleLine"
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
                    "added": (GObject.SignalFlags.RUN_FIRST, None, (object,))}

    def __init__(self, store, title, hint=""):
        super().__init__(spacing=10)
        self.add_css_class("compose-line")
        self.store, self.title, self.lines = store, title, []
        what = text(title, "what")
        what.set_valign(Gtk.Align.START)
        what.set_margin_top(4)
        self.append(what)
        self.wrap = WrapBox(gap=6, row_gap=5, fill_last=True, hexpand=True, valign=Gtk.Align.CENTER)
        self.append(self.wrap)
        self.entry = Gtk.Text(placeholder_text=hint, hexpand=True, width_chars=20)
        name_it(self.entry, title)
        self.wrap.append(self.entry)
        self.side = box(gap=2, valign=Gtk.Align.START)
        self.append(self.side)
        self.hint = hint

        self.pop = Gtk.Popover(autohide=False, has_arrow=False, position=Gtk.PositionType.BOTTOM, halign=Gtk.Align.START, can_focus=False)
        self.pop.set_parent(self.entry)
        self.found = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE, can_focus=False)
        self.found.add_css_class("people-found")
        self.found.connect("row-activated", lambda _l, r: self._pick(r))
        self.pop.set_child(self.found)
        self.entry.connect("destroy", lambda *_: self.pop.unparent())
        self.entry.connect("changed", self._typed)
        self.entry.connect("activate", lambda *_: self.finish())
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.entry.add_controller(keys)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: GLib.timeout_add(140, self._left))
        self.entry.add_controller(focus)
        # a click anywhere on the line puts the cursor in it
        click = Gtk.GestureClick()
        click.connect("pressed", lambda g, n, x, y: self._near(x, y))
        self.wrap.add_controller(click)
        self._quiet = False

    # ------------------------------------------------------------ who's in it
    def tiles(self):
        return [c for c in self.wrap.children() if isinstance(c, Person)]

    def people(self):
        return [(c.name, c.addr) for c in self.tiles() if c.good]

    def wrong(self):
        return [c for c in self.tiles() if not c.good]

    def is_empty(self):
        return not self.tiles() and not self.entry.get_text().strip()

    def others(self):
        return [o for o in self.lines if o is not self]

    def add(self, name, addr, good=True, quiet=False):
        if good and any(c.addr.lower() == addr.lower() for c in self.tiles()):
            return None
        tile = Person(self, name or (self.store.person_name(addr) if good else ""), addr, good)
        self.wrap.append(tile, at=len(self.tiles()))
        self.entry.set_placeholder_text("")
        self._fit()
        if not quiet:
            self.emit("changed")
            if good:
                self.emit("added", tile)
        return tile

    def _fit(self):
        """Only as wide as it must be, so an empty spot to type in doesn't start a new line."""
        n = len(self.entry.get_text())
        self.entry.set_width_chars(min(40, n + 2) if n else (3 if self.tiles() else 20))

    def set_people(self, pairs):
        for t in self.tiles():
            self.wrap.remove(t)
        for n, a in pairs:
            self.add(n, a, good=addresses.is_good(a), quiet=True)

    def take_out(self, tile, back=False):
        at = self.tiles().index(tile) if tile in self.tiles() else 0
        self.wrap.remove(tile)
        if not self.tiles():
            self.entry.set_placeholder_text(self.hint)
        self._fit()
        self.emit("changed")
        rest = self.tiles()
        if back and rest and at:
            rest[at - 1].grab_focus()
        else:
            self.entry.grab_focus()

    def change(self, tile):
        """Back to typing."""
        words = mime.fmt_address(tile.name, tile.addr) if tile.good and tile.name else tile.addr
        self.finish()
        self.take_out(tile)
        self._quiet = True
        self.entry.set_text(words)
        self._quiet = False
        self.entry.set_position(-1)

    def step(self, tile, by):
        row = self.tiles()
        i = row.index(tile) + by
        if i >= len(row):
            self.entry.grab_focus()
        elif i >= 0:
            row[i].grab_focus()

    # ------------------------------------------------------------ typing
    def finish(self):
        """What's typed becomes tiles."""
        words = self.entry.get_text().strip()
        self.pop.popdown()
        if not words:
            return
        good, bad = addresses.parse(words)
        self._quiet = True
        self.entry.set_text("")
        self._quiet = False
        for n, a in good:
            self.add(n, a)
        for b in bad:
            self.add("", b, good=False)

    def _left(self):
        root = self.get_root()
        here = root.get_focus() if root else None
        if here is not self.entry and not (here and here.is_ancestor(self.entry)):
            self.finish()
        return False

    def _near(self, x, y):
        hit = self.wrap.pick(x, y, Gtk.PickFlags.DEFAULT)
        if hit is self.wrap:
            self.entry.grab_focus()

    def _typed(self, *_):
        self._fit()
        if self._quiet:
            return
        self.emit("changed")
        words = self.entry.get_text()
        if any(c in words for c in ",;\n\r") and words.count('"') % 2 == 0:
            head, tail = words, ""
            if words.rstrip()[-1:] not in (",", ";") and "\n" not in words and "\r" not in words:
                at = max(words.rfind(","), words.rfind(";"))
                head, tail = words[:at], words[at + 1:].lstrip()
            good, _bad = addresses.parse(head)
            if good:                                       # ("Mokoena, Thandi <" isn't finished yet, so it stays)
                def swap():
                    self._quiet = True
                    self.entry.set_text(head)
                    self._quiet = False
                    self.finish()
                    self._quiet = True
                    self.entry.set_text(tail)
                    self._quiet = False
                    self.entry.set_position(-1)
                    self._suggest()
                    return False
                GLib.idle_add(swap)
                return
        elif words.endswith(" ") and addresses.is_good(words.strip()):
            GLib.idle_add(lambda: (self.finish(), False)[1])
            return
        self._suggest()

    def _suggest(self):
        words = self.entry.get_text().strip()
        have = {c.addr.lower() for o in self.lines or [self] for c in o.tiles()}
        rows = [p for p in self.store.find_people(words, 12) if p[1].lower() not in have][:6] if len(words) >= 1 else []
        empty(self.found)
        if not rows or (len(rows) == 1 and rows[0][1].lower() == words.lower()):
            self.pop.popdown()
            return
        for name, addr in rows:
            r = Gtk.ListBoxRow(focusable=False)
            r.person = (name, addr)
            who = [text(name or addr, "strong", cut=True)] + ([text(addr, ("small", "dim"), cut=True)] if name else [])
            for w in who:
                w.set_max_width_chars(44)
            r.set_child(box(Avatar(32, name, addr), box(*who, vertical=True, valign=Gtk.Align.CENTER), gap=10))
            self.found.append(r)
        self.found.select_row(self.found.get_row_at_index(0))
        self.pop.popup()

    def _pick(self, row):
        self.pop.popdown()
        self._quiet = True
        self.entry.set_text("")
        self._quiet = False
        self.add(*row.person)
        self.entry.grab_focus()

    def _key(self, _c, key, _code, state):
        up = self.pop.get_visible()
        if up and key in (Gdk.KEY_Down, Gdk.KEY_Up):
            now = self.found.get_selected_row()
            i = (now.get_index() if now else -1) + (1 if key == Gdk.KEY_Down else -1)
            nxt = self.found.get_row_at_index(max(0, i))
            if nxt:
                self.found.select_row(nxt)
            return True
        if up and key == Gdk.KEY_Escape:
            self.pop.popdown()
            return True
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_Tab) and not state & Gdk.ModifierType.CONTROL_MASK:
            words = self.entry.get_text().strip()
            row = self.found.get_selected_row() if up else None
            if row is not None and not addresses.is_good(words):
                self._pick(row)
                return True
            if words:
                self.finish()
                return key != Gdk.KEY_Tab
            return False
        if key == Gdk.KEY_BackSpace and not self.entry.get_text() and self.tiles():
            self.tiles()[-1].grab_focus()
            return True
        if key == Gdk.KEY_Left and self.entry.get_position() == 0 and self.tiles() and not self.entry.get_selection_bounds():
            self.tiles()[-1].grab_focus()
            return True
        return False
