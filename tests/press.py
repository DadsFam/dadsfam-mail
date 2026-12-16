"""Press things the way people find them: by the words on them. And remember what was never pressed.

    p = Press(rig, check)
    p.press("Select")                                   # a button in the main window
    yield from p.choose(win.b_menu, "Rules")            # opens the menu and presses that line
    yield from p.right(row, "Move to a folder", "Family")
    ok = yield from p.soon(lambda: ..., 5)              # wait for something, but not for ever

Only the mouse is left out: gui_hands.py does that part. A button that can't be pressed (not there, or greyed out)
is an error, and the message says what there was instead.
"""
import os
import sys

MADE = {}                        # words on a button or menu line -> the files that made one
PRESSED = set()


def _remember(words, deep=2):
    if not words:
        return
    f = sys._getframe(deep)
    while f is not None and f.f_code.co_filename.endswith(("press.py", "widgets.py", "setrows.py")):
        f = f.f_back
    MADE.setdefault(words, set()).add(os.path.basename(f.f_code.co_filename) if f is not None else "?")


def watch():
    """Before the app is loaded: take note of every button and menu line it makes."""
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    import dadsfam_mail.widgets as W

    def wrap(name, words_at, tip_at):
        real = getattr(W, name)

        def made(*a, **kw):
            words = a[words_at] if words_at is not None and len(a) > words_at else ""
            tip = a[tip_at] if len(a) > tip_at else kw.get("tip")
            _remember(words or tip)
            return real(*a, **kw)
        setattr(W, name, made)
    for name, words_at, tip_at in (("tool", 1, 2), ("toggle", 1, 2), ("menu_button", 1, 2)):
        wrap(name, words_at, tip_at)
    real = W.Item.__init__

    def made(self, words, *a, **kw):
        _remember(words)
        real(self, words, *a, **kw)
    W.Item.__init__ = made


def left_out():
    """[(words, files)] of everything that was made but never pressed."""
    return sorted((w, sorted(f)) for w, f in MADE.items() if w not in PRESSED)


class CantPress(AssertionError):
    pass


class Press:
    def __init__(self, rig):
        self.r = rig

    # ------------------------------------------------------------ what it says
    def labels(self, root, all_of_them=False):
        from gi.repository import Gtk
        return [w.get_label() for w in self.r.find(root, lambda w: isinstance(w, Gtk.Label) and w.get_label() and (all_of_them or w.get_mapped()))]

    def says(self, root, words):
        return any(words in x for x in self.labels(root))

    @staticmethod
    def name_of(b):
        """The words on a button, or what its tip says."""
        from gi.repository import Gtk
        words = getattr(getattr(b, "face", None), "words", None)
        if words is not None and words.get_label():
            return words.get_label()
        if isinstance(b, Gtk.Button) and b.get_label():
            return b.get_label()
        stack = [b.get_child()] if hasattr(b, "get_child") and b.get_child() else []
        while stack:
            w = stack.pop(0)
            if isinstance(w, Gtk.Label) and w.get_label():
                return w.get_label()
            c, kids = w.get_first_child(), []
            while c is not None:
                kids.append(c)
                c = c.get_next_sibling()
            stack = kids + stack
        return b.get_tooltip_text() or ""

    def buttons(self, root):
        from gi.repository import Gtk
        return [b for b in self.r.find(root, lambda w: isinstance(w, (Gtk.Button, Gtk.MenuButton)) and w.get_mapped())]

    def button(self, words, root=None):
        """The button with these words on it (or with this tip, when it only shows a picture)."""
        root = root or self.r.win
        for b in self.buttons(root):
            if words in (self.name_of(b), b.get_tooltip_text()):
                return b
        return None

    def press(self, words, root=None):
        b = self.button(words, root)
        if b is None:
            raise CantPress(f"there's no button “{words}”, only {sorted({self.name_of(x) for x in self.buttons(root or self.r.win)})}")
        if not b.is_sensitive():
            raise CantPress(f"“{words}” is greyed out")
        PRESSED.add(words)
        PRESSED.add(self.name_of(b))
        b.emit("clicked")
        return b

    def looks(self, widget):
        """What a part of the window looks like now, to see whether something changed."""
        from gi.repository import Graphene, Gtk
        snap = Gtk.Snapshot()
        w, h = widget.get_width(), widget.get_height()
        Gtk.WidgetPaintable.new(widget).snapshot(snap, w, h)
        node = snap.to_node()
        if node is None:
            return b""
        return widget.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, w, h)).save_to_png_bytes().get_data()

    # ------------------------------------------------------------ waiting
    def soon(self, true, seconds=6):
        """x = yield from p.soon(lambda: ...)   False when it doesn't come true in time"""
        import time
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if true():
                return True
            yield 0.06
        return bool(true())

    def dialog(self, win=None, kind=None, seconds=5):
        """d = yield from p.dialog()   the window-in-a-window that opens"""
        win = win or self.r.win

        def there():
            d = win.get_visible_dialog()
            return d is not None and d.get_mapped() and (kind is None or type(d).__name__ == kind)
        ok = yield from self.soon(there, seconds)
        yield 0.35
        return win.get_visible_dialog() if ok else None

    def shut(self, win=None):
        """Close every window-in-a-window."""
        win = win or self.r.win
        while win.get_visible_dialog() is not None:
            win.get_visible_dialog().force_close()
            yield 0.35

    def answer(self, d, words):
        """Press a button of a question."""
        b = self.button(words, d)
        if b is None or not b.is_sensitive():
            raise CantPress(f"the question “{d.get_heading()}” has no “{words}” to press, only {[self.name_of(x) for x in self.buttons(d)]}")
        PRESSED.add(words)
        b.emit("clicked")
        yield 0.45

    def window(self, kind, not_these=(), seconds=6):
        """w = yield from p.window("ComposeWindow")   a window that just opened"""
        from gi.repository import Gtk

        def found():
            return next((w for w in Gtk.Window.list_toplevels() if type(w).__name__ == kind and w not in not_these and w.get_mapped()), None)
        yield from self.soon(found, seconds)
        yield 0.3
        return found()

    # ------------------------------------------------------------ menus
    def open(self, b):
        """pop = yield from p.open(menu_button)"""
        from gi.repository import Gtk
        if not isinstance(b, Gtk.MenuButton):
            raise CantPress(f"{b} has no menu")
        if not b.is_sensitive():
            raise CantPress(f"the menu “{self.name_of(b)}” is greyed out")
        PRESSED.add(self.name_of(b))
        PRESSED.add(b.get_tooltip_text() or "")
        b.popup()
        yield from self.soon(lambda: b.get_popover() is not None and b.get_popover().get_mapped(), 3)
        yield 0.1
        return b.get_popover()

    def lines(self, pop):
        """What you can pick in the part of a menu that's showing: {words: button}"""
        from gi.repository import Gtk
        page = pop.stack.get_visible_child() if hasattr(pop, "stack") else pop
        return {self.name_of(b): b for b in self.r.find(page, lambda w: isinstance(w, Gtk.Button))}

    def pick(self, pop, *path):
        """Press a line, and the line in the menu behind it ..."""
        from gi.repository import Gtk
        for words in path:
            page = pop.stack.get_visible_child() if hasattr(pop, "stack") else pop
            lines = self.lines(pop)
            b = lines.get(words)
            if b is None:                              # a folder in the folder list
                row = next((x for x in self.r.find(page, lambda w: isinstance(w, Gtk.ListBoxRow)) if words in self.labels(x, True)), None)
                if row is None:
                    raise CantPress(f"there's no “{words}” in this menu, only {list(lines)}")
                row.get_parent().emit("row-activated", row)
            else:
                if not b.is_sensitive():
                    raise CantPress(f"“{words}” is greyed out in this menu")
                PRESSED.add(words)
                b.emit("clicked")
            yield 0.35
        return pop

    def choose(self, b, *path):
        """Open a button's menu and pick from it."""
        if isinstance(b, str):
            there = self.button(b)
            if there is None:
                raise CantPress(f"there's no button “{b}”")
            b = there
        pop = yield from self.open(b)
        yield from self.pick(pop, *path)
        return pop

    def right_menu(self, widget, opens):
        """pop = yield from p.right_menu(widget, lambda: ...)   the menu a right-click opens on a widget"""
        from dadsfam_mail.widgets import Menu
        opens()

        def menu():
            return next((m for m in self.r.find(widget, lambda w: isinstance(w, Menu)) if m.get_mapped()), None)
        yield from self.soon(menu, 3)
        yield 0.1
        pop = menu()
        if pop is None:
            raise CantPress(f"a right-click on {type(widget).__name__} opens no menu")
        return pop

    def close_menu(self, pop):
        pop.popdown()
        yield 0.25

    # ------------------------------------------------------------ the little messages at the bottom
    def toast_button(self, words, root=None):
        return self.button(words, root or self.r.win)

    def told(self, words, root=None, seconds=5):
        """Does it say so somewhere in the window?"""
        ok = yield from self.soon(lambda: self.says(root or self.r.win, words), seconds)
        if not ok:
            print(f"      “{words}” isn't there, but:", self.messages())
        return ok

    def messages(self):
        """The short messages at the bottom of the window, as they are now."""
        out, todo = [], [self.r.win]
        while todo:
            w = todo.pop()
            c = w.get_first_child()
            while c:
                todo.append(c)
                c = c.get_next_sibling()
            if w.get_css_name() == "toast":
                out.append(self.labels(w))
        return out


class Chooser:
    """Stands in for the system's window to pick or save files: it answers with what a test tells it.

        chooser = Chooser(); chooser.answers = ["/some/file"]; ...; chooser.asked[-1].title
    """

    def __init__(self):
        from gi.repository import Gio, GLib, Gtk
        me, self.answers, self.asked = self, [], []

        class Dialog:
            def __init__(self, **kw):
                self.title, self.kw, self.filters = kw.get("title", ""), kw, None

            def set_initial_folder(self, f):
                self.kw["initial_folder"] = f

            def set_filters(self, f):
                self.filters = f

            def _ask(self, done):
                me.asked.append(self)
                self.got = me.answers.pop(0) if me.answers else None
                GLib.idle_add(lambda: (done(self, None), False)[1])

            def open_multiple(self, _parent, _stop, done):
                self._ask(done)

            open = save = select_folder = open_multiple

            def _file(self, _res):
                if self.got is None:
                    raise GLib.Error("closed without picking")
                return Gio.File.new_for_path(str(self.got))
            open_finish = save_finish = select_folder_finish = _file

            def open_multiple_finish(self, _res):
                if self.got is None:
                    raise GLib.Error("closed without picking")
                out = Gio.ListStore.new(Gio.File)
                for x in self.got if isinstance(self.got, (list, tuple)) else [self.got]:
                    out.append(Gio.File.new_for_path(str(x)))
                return out
        Gtk.FileDialog = Dialog


class Opened:
    """Takes the place of opening things in another program: opened.uris and opened.paths say what would have opened."""

    def __init__(self):
        import dadsfam_mail.ui_util as U
        self.uris, self.paths, self.shown = [], [], []
        new = {"open_uri": lambda uri, *_a, **_k: self.uris.append(uri), "open_path": lambda path, *_a, **_k: self.paths.append(path),
               "_show_in_folder": lambda path, *_a, **_k: self.shown.append(path)}
        was = {k: getattr(U, k) for k in new}
        for name, m in list(sys.modules.items()):
            if name.startswith("dadsfam_mail") and m is not None:
                for k, fn in new.items():
                    if getattr(m, k, None) is was[k]:
                        setattr(m, k, fn)
