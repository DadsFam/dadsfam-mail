"""The rows a Settings page is made of. Each one can also be found with the search box."""
from gi.repository import Adw, GLib, Gtk, Pango

from .widgets import WrapBox, box, icon, text, tool


_SMALL = {"the", "a", "an", "my", "your", "on", "up", "in", "of", "to", "for", "and", "with", "mode", "change", "set", "how", "do", "i"}
_SAME = {"color": "colour", "colors": "colour", "e-mail": "mail", "email": "mail", "emails": "mail", "startup": "start", "cancel": "undo",
         "reply": "repl", "replying": "repl", "answer": "repl", "spam": "junk", "bin": "trash"}


def search_words(typed):
    """What somebody typed to find a setting, in the words the settings use: “startup sounds” -> start, sound"""
    out = [_SAME.get(w, w) for w in typed.lower().replace("-", " ").split()]
    out = [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w for w in out]
    return [w for w in out if w not in _SMALL] or out


def whole_words(row, longest=34):
    """A choice row shows its words in full (Adwaita cuts them short when the title is long). The popup gets our own tick."""
    def show(_f, item):
        item.set_child(Gtk.Label(xalign=1))

    def put(_f, item):
        words = item.get_item().get_string()
        lbl = item.get_child()
        lbl.set_label(words)
        lbl.set_ellipsize(Pango.EllipsizeMode.NONE if len(words) <= longest else Pango.EllipsizeMode.END)
    one = Gtk.SignalListItemFactory()
    one.connect("setup", show)
    one.connect("bind", put)

    def line(_f, item):
        item.set_child(box(Gtk.Label(xalign=0, hexpand=True), icon("check", 16, "accent-text"), gap=14))

    def tick(item):
        item.get_child().get_last_child().set_opacity(1 if row.get_selected_item() is item.get_item() else 0)

    def fill(_f, item):
        item.get_child().get_first_child().set_label(item.get_item().get_string())
        item.hook = row.connect("notify::selected-item", lambda *_: tick(item))
        tick(item)

    def clear(_f, item):
        row.disconnect(item.hook)
    many = Gtk.SignalListItemFactory()
    many.connect("setup", line)
    many.connect("bind", fill)
    many.connect("unbind", clear)
    row.set_factory(one)
    row.set_list_factory(many)
    return row


class Part:
    """One page of Settings, put together group by group. fill(part) makes it, also when it has to be made again."""

    def __init__(self, dialog, key, title, fill):
        self.dialog, self.key, self.title, self._fill = dialog, key, title, fill
        self.app, self.cfg = dialog.app, dialog.app.config
        self.page = Adw.PreferencesPage()
        self.groups = []
        self.found = []             # (words to search in, title, words under it, widget)
        self._group_words = ""
        fill(self)

    def refresh(self):
        """Make the page again, without jumping to its top."""
        sc = self._scroller()
        at = sc.get_vadjustment().get_value() if sc else 0
        for g in self.groups:
            self.page.remove(g)
        self.groups, self.found, self._group_words = [], [], ""
        self._fill(self)
        if sc:
            GLib.idle_add(lambda: (sc.get_vadjustment().set_value(at), False)[1])

    def _scroller(self):
        todo = [self.page]
        while todo:
            w = todo.pop(0)
            if isinstance(w, Gtk.ScrolledWindow):
                return w
            c = w.get_first_child()
            while c is not None:
                todo.append(c)
                c = c.get_next_sibling()
        return None

    def group(self, title="", words="", side=None, also=""):
        """also: other words people may look for; they find everything in this group."""
        self._group_words = f"{title} {also}"
        g = Adw.PreferencesGroup(title=GLib.markup_escape_text(title), description=GLib.markup_escape_text(words) or None)
        if side is not None:
            g.set_header_suffix(side)
        self.page.add(g)
        self.groups.append(g)
        return g

    def add(self, row, title="", words="", also=""):
        """A row of any kind. also: other words people may look for."""
        self.groups[-1].add(row)
        if title:
            self.found.append((f"{title} {words} {also} {self._group_words}".lower(), title, words, row))
        return row

    # ------------------------------------------------------------ kinds of rows
    @staticmethod
    def dress(row, title, words=""):
        row.set_use_markup(False)
        row.set_title(title)
        if hasattr(row, "set_subtitle"):
            row.set_subtitle(words or "")
        if hasattr(row, "set_subtitle_lines"):
            row.set_subtitle_lines(0)
        if hasattr(row, "set_title_lines"):
            row.set_title_lines(0)
        return row

    def switch(self, title, words="", key=None, on=None, run=None, also=""):
        row = self.dress(Adw.SwitchRow(), title, words)
        row.set_active(bool(self.cfg.get(key)) if on is None else bool(on))

        def changed(*_):
            if key:
                self.cfg.set(key, row.get_active())
            if run:
                run(row.get_active())
        row.connect("notify::active", changed)
        return self.add(row, title, words, also)

    def pick(self, title, words="", key=None, choices=(), now=None, run=None, also=""):
        """choices: [(value, words)]"""
        row = self.dress(Adw.ComboRow(), title, words)
        row.set_model(Gtk.StringList.new([c[1] for c in choices]))
        whole_words(row)
        values = [c[0] for c in choices]
        now = self.cfg.get(key) if key and now is None else now
        if now not in values and choices and isinstance(now, (int, float)) and not isinstance(now, bool):
            now = min((v for v in values if isinstance(v, (int, float))), key=lambda v: abs(v - now), default=values[0])
        row.set_selected(values.index(now) if now in values else 0)

        def changed(*_):
            v = values[row.get_selected()]
            if key:
                self.cfg.set(key, v)
            if run:
                run(v)
        row.connect("notify::selected", changed)
        row.values = values
        return self.add(row, title, words, also + (" " + " ".join(c[1] for c in choices) if len(choices) < 9 else ""))

    def row(self, title, words="", picture=None, side=(), run=None, css=None, also="", arrow=False):
        """side: what's on its right. run(): the whole row can be pressed."""
        row = self.dress(Adw.ActionRow(), title, words)
        if picture:
            row.add_prefix(icon(picture, 20, css or ()) if isinstance(picture, str) else picture)
        for w in side:
            w.set_valign(Gtk.Align.CENTER)
            row.add_suffix(w)
        if arrow:
            row.add_suffix(icon("chevron-right", 15, "dim"))
        if run:
            row.set_activatable(True)
            row.connect("activated", lambda *_: run())
        return self.add(row, title, words, also)

    def under(self, title, words, picture, child, also=""):
        """A row with something wide: it sits under the words, so it has room in a narrow window too."""
        col = box(text(title, "row-title", wrap=True), text(words, ("dim", "small"), wrap=True) if words else None, child, vertical=True, gap=3, hexpand=True)
        child.set_margin_top(7)
        row = Adw.PreferencesRow(title=title, activatable=False, focusable=False,
                                 child=box(icon(picture, 20), col, gap=12, margin_start=12, margin_end=12, margin_top=11, margin_bottom=12))
        row.words = col.get_first_child().get_next_sibling() if words else None
        return self.add(row, title, words, also)

    def entry(self, title, words="", run=None, apply=False, secret=False, also=""):
        row = Adw.PasswordEntryRow() if secret else Adw.EntryRow()
        row.set_use_markup(False)
        row.set_title(title)
        row.set_text(words or "")
        if apply:
            row.set_show_apply_button(True)
            row.connect("apply", lambda r: run(r))
        elif run:
            row.connect("changed", lambda r: run(r))
        return self.add(row, title, "", also)

    def fold(self, title, words="", picture=None, also=""):
        row = Adw.ExpanderRow()
        row.set_use_markup(False)
        row.set_title(title)
        row.set_subtitle(words)
        if picture:
            row.add_prefix(icon(picture, 20))
        return self.add(row, title, words, also)

    def buttons(self, *made):
        """A line of buttons under the rows."""
        line = WrapBox(gap=8, row_gap=8, centre=True, margin_top=12)
        for b in made:
            if b is not None:
                line.append(b)
        self.groups[-1].add(line)
        return line


def button(picture, words, run, tip=None, css=("soft-button",), size=17):
    b = tool(picture, words, tip, run, css=css, size=size)
    b.set_valign(Gtk.Align.CENTER)
    return b
