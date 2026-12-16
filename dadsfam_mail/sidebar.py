"""The folder column: All inboxes, the folders you pinned, then every mailbox with its folders.
At the bottom one calm line says how things are going."""
import time

from gi.repository import Gdk, GLib, GObject, Gtk

from . import folders as F
from .ui_util import css_color_class, translate
from .widgets import Item, Menu, ask, box, icon, picture_button, set_icon, spinner, text, tool

QUIET = {"sent", "trash", "drafts", "all", "junk"}      # folders whose number isn't news
SEP = "\x1f"
FEW = 6                 # this many other folders or fewer show straight away; more go behind "More folders"
FIND_FROM = 14          # with this many folders there's a box to find one


class Row(Gtk.ListBoxRow):
    def __init__(self, kind, account="", path=""):
        super().__init__()
        self.kind, self.account, self.path = kind, account, path
        self.words = ""
        self.behind = False            # one of the folders behind "More folders"
        self.title, self.takes_mail = "", False
        self.count = None


class Sidebar(Gtk.Box):
    __gsignals__ = {
        "selected": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),      # kind, account, path
        "fix": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "check": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "dropped": (GObject.SignalFlags.RUN_FIRST, None, (object, str, str)),
    }

    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        cfg = app.config
        self.closed = set(cfg.get("sidebar_folders_open") or [])     # (an old name: these are the closed ones)
        self.more_open = set(cfg.get("sidebar_more_open") or [])
        self.find = Gtk.SearchEntry(placeholder_text="Find a folder", margin_start=10, margin_end=10, margin_bottom=4,
                                    visible=False)
        self.find.connect("search-changed", lambda *_: self._refilter())
        self.find.connect("activate", self._open_first)
        self.find.connect("stop-search", lambda e: e.set_text(""))
        self.append(self.find)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("nav-list")
        self.list.update_property([Gtk.AccessibleProperty.LABEL], ["Folders"])
        self.list.connect("row-selected", self._on_selected)
        self.list.connect("row-activated", self._on_activated)
        self.list.set_filter_func(self._filter)
        right = Gtk.GestureClick(button=3)
        right.connect("pressed", self._on_right_click)
        self.list.add_controller(right)
        hold = Gtk.GestureLongPress(touch_only=True)
        hold.connect("pressed", lambda _g, x, y: self._on_right_click(None, 1, x, y))
        self.list.add_controller(hold)
        self.append(self.list)
        self.rows, self.heads, self.mores = {}, {}, {}
        self._later = {}                # mailbox -> folders behind "More folders" that have no row yet
        self._built, self._trouble = {}, {}
        self.current = ("unified", "", "")
        self._quiet = False

    # ------------------------------------------------------------ what's there
    def _accounts(self):
        return [a for a in self.app.config.accounts if a.enabled]

    def _favs(self):
        return [f for f in (self.app.config.get("sidebar_favourites") or []) if SEP in f]

    @staticmethod
    def _shape(folders):
        return tuple(sorted((f["path"], f["special"] or "", bool(f["selectable"])) for f in folders))

    def _extras(self):
        """(something in the Outbox?, reminders waiting)"""
        return bool(self.app.service.outbox_rows()), len(self.app.store.reminders())

    def folders_changed(self, account_id):
        """Only a folder that came, went or got another name needs new rows."""
        if self._built.get(account_id) != self._shape(self.app.store.folders(account_id)):
            self.rebuild()
        else:
            self.update_counts(account_id)

    def extras_changed(self):
        out, back = self._extras()
        if (("outbox", "", "") in self.rows) != out or (("reminders", "", "") in self.rows) != bool(back):
            self.rebuild()
        else:
            self.update_counts()

    def status_changed(self, account_id=None):
        for a in self._accounts():
            if account_id in (None, a.id) and a.id in self.heads:
                self._show_trouble(a.id)

    # ------------------------------------------------------------ building
    def rebuild(self):
        self._quiet = True
        self.list.set_filter_func(None)                # filter once at the end, not for every row
        while (row := self.list.get_row_at_index(0)) is not None:
            self.list.remove(row)
        self.rows, self.heads, self.mores, self._later = {}, {}, {}, {}
        self._built, self._trouble = {}, {}
        store, accounts = self.app.store, self._accounts()
        by = {a.id: store.folders(a.id) for a in accounts}
        out, back = self._extras()
        if len(accounts) > 1:
            self.list.append(self._row("unified", "", "", "All inboxes", "inbox"))
        if back:
            self.list.append(self._row("reminders", "", "", "Reminders", "alarm"))
        if out:
            self.list.append(self._row("outbox", "", "", "Outbox", "outbox"))
        names = {a.id: a for a in accounts}
        favs = []
        for key in self._favs():
            aid, path = key.split(SEP, 1)
            f = next((f for f in by.get(aid, ()) if f["path"] == path), None)
            if f:
                favs.append((names[aid], f))
        if favs:
            self.list.append(self._heading("Favourites"))
            for a, f in favs:
                self.list.append(self._row("fav", a.id, f["path"], F.name(f), F.picture(f), folder=f,
                                           under=a.title if len(accounts) > 1 else "", colour=a.color))
        total = 0
        for a in accounts:
            folders = by[a.id]
            self._built[a.id] = self._shape(folders)
            self.list.append(self._mailbox(a))
            total += len(folders)
            if not folders:
                row = Row("waiting", a.id)
                row.set_selectable(False)
                row.set_activatable(False)
                row.set_child(box(spinner(16), text("Getting your folders…", "dim"), gap=11, margin_top=6, margin_bottom=6))
                self.list.append(row)
                continue
            main, rest = F.ordered(folders)
            for f in main:
                self.list.append(self._row("folder", a.id, f["path"], F.name(f), F.picture(f), folder=f))
            behind = len(rest) > FEW
            if behind:
                self.list.append(self._more(a.id, len(rest)))
                wanted = self.current[:2] == ("folder", a.id) and any(f["path"] == self.current[2] for f, _d in rest)
                if a.id not in self.more_open and not wanted and not self._typed():
                    self._later[a.id] = rest
                    continue
            self._add_rest(a.id, rest, behind)
        self.find.set_visible(total >= FIND_FROM)
        if not self.find.get_visible() and self.find.get_text():
            self.find.set_text("")
        self._quiet = False
        self.list.set_filter_func(self._filter)
        self.status_changed()
        self.update_counts()
        self.select(*self.current)

    def _typed(self):
        return self.find.get_text().strip().lower() if self.find.get_visible() else ""

    def _add_rest(self, account_id, rest, behind, at=None):
        for f, depth in rest:
            row = self._row("folder", account_id, f["path"], F.parts(f)[-1], "folder", folder=f, depth=depth)
            row.behind = behind
            if depth:
                row.set_tooltip_text(F.place(f))
            if not f["selectable"]:
                row.set_selectable(False)
                row.set_activatable(False)
                row.add_css_class("quiet")
            self.list.insert(row, -1 if at is None else at)
            if at is not None:
                at += 1

    def _add_later(self, account_id=None):
        for aid in [account_id] if account_id else list(self._later):
            rest, more = self._later.pop(aid, None), self.mores.get(aid)
            if rest is not None and more is not None:
                was, self._quiet = self._quiet, True
                self._add_rest(aid, rest, True, at=more.get_index() + 1)
                self._quiet = was
                self.update_counts(aid)

    def _heading(self, words):
        row = Row("heading")
        row.set_selectable(False)
        row.set_activatable(False)
        row.set_focusable(False)
        row.add_css_class("heading")
        row.set_child(text(words, "section-title"))
        return row

    def _mailbox(self, a):
        row = Row("mailbox", a.id)
        row.add_css_class("mailbox")
        row.words = a.title.lower()
        dot = box(valign=Gtk.Align.CENTER, css="dot", margin_start=4, margin_end=4)
        dot.add_css_class(css_color_class(dot, a.color))
        words = box(text(a.title, "mailbox-name", cut=True), vertical=True, hexpand=True, valign=Gtk.Align.CENTER)
        if a.email and a.email.lower() != a.title.lower():
            words.append(text(a.email, "mailbox-sub", cut=True))
        row.fix = tool("warning", "Fix", None, lambda: self.emit("fix", a.id), css=("soft-button", "small"))
        row.fix.set_valign(Gtk.Align.CENTER)
        row.fix.set_visible(False)
        row.count = text(css=("count", "new"))
        row.arrow = icon("chevron-down", 14, "dim")
        arrow = box(row.arrow, css="chevron", valign=Gtk.Align.CENTER, tooltip_text="Show or hide this mailbox's folders")
        arrow.set_cursor_from_name("pointer")
        tap = Gtk.GestureClick(button=1)
        tap.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        tap.connect("pressed", lambda g, *_: (g.set_state(Gtk.EventSequenceState.CLAIMED), self.fold(a.id)))
        arrow.add_controller(tap)
        row.set_child(box(dot, words, row.fix, row.count, arrow, gap=8))
        row.set_tooltip_text(a.email)
        self.heads[a.id] = row
        self._arrow(row)
        return row

    def _arrow(self, row):
        set_icon(row.arrow, "chevron-right" if row.account in self.closed else "chevron-down")

    def _show_trouble(self, account_id):
        state, words, _kind = self.app.service.state(account_id)
        row, bad = self.heads[account_id], state == "error"
        row.fix.set_visible(bad)
        if bad:
            row.fix.set_tooltip_text(words)

    def _more(self, account_id, n):
        row = Row("more", account_id)
        row.set_selectable(False)
        row.add_css_class("quiet")
        row.n = n
        row.arrow = icon("chevron-right", 14)
        row.label = text(expand=True)
        row.set_child(box(row.arrow, row.label, gap=13, margin_start=2))
        self.mores[account_id] = row
        self._more_words(row)
        return row

    def _more_words(self, row):
        on = row.account in self.more_open
        set_icon(row.arrow, "chevron-down" if on else "chevron-right")
        row.label.set_label("Fewer folders" if on else f"{row.n} more folders")

    def _row(self, kind, account, path, words, picture, folder=None, depth=0, under="", colour=None):
        row = Row(kind, account, path)
        row.title, row.words = words, words.lower()
        row.special = (folder or {}).get("special") or ("inbox" if kind == "unified" else "")
        inner = box(icon(picture, 18), gap=11)
        if depth:
            inner.add_css_class(f"depth-{depth}")
        if under:
            dot = box(valign=Gtk.Align.CENTER, css="dot")
            dot.add_css_class(css_color_class(dot, colour))
            inner.append(box(text(words, cut=True), box(dot, text(under, "mailbox-sub", cut=True), gap=5), vertical=True,
                             hexpand=True, margin_top=4, margin_bottom=4))
        else:
            inner.append(text(words, cut=True, expand=True))
        row.count = text(css="count")
        inner.append(row.count)
        row.set_child(inner)
        self.rows[(kind, account, path)] = row
        if kind in ("folder", "fav") and folder and folder["selectable"]:
            row.takes_mail = True
            drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
            drop.connect("enter", lambda *_: (row.add_css_class("drop-here"), Gdk.DragAction.MOVE)[1])
            drop.connect("leave", lambda *_: row.remove_css_class("drop-here"))
            drop.connect("drop", self._on_drop, row)
            row.add_controller(drop)
        return row

    def _on_drop(self, _t, value, _x, _y, row):
        from .msglist import parse_drag
        row.remove_css_class("drop-here")
        keys = parse_drag(value)
        if keys:
            self.emit("dropped", keys, row.account, row.path)
        return bool(keys)

    # ------------------------------------------------------------ hiding and finding (no new rows, only a filter)
    def _filter(self, row):
        if not isinstance(row, Row):
            return True
        q = self._typed()
        if q:
            if row.kind == "folder":
                return all(w in row.words or w in row.path.lower() for w in q.split())
            return row.kind == "mailbox"
        if row.kind in ("folder", "more", "waiting") and row.account in self.closed:
            return False
        if row.kind == "folder" and row.behind and row.account not in self.more_open:
            return False
        return True

    def _refilter(self):
        if self._later and self._typed():
            self._add_later()
        self.list.invalidate_filter()
        self.select(*self.current)

    def _open_first(self, *_):
        i = 0
        while (row := self.list.get_row_at_index(i)) is not None:
            if row.kind == "folder" and row.get_selectable() and self._filter(row):
                self.list.select_row(row)
                return
            i += 1

    def fold(self, account_id, show=None):
        if show is None:
            show = account_id in self.closed
        (self.closed.discard if show else self.closed.add)(account_id)
        self.app.config.set("sidebar_folders_open", sorted(self.closed))
        row = self.heads.get(account_id)
        if row is not None:
            self._arrow(row)
        self.update_counts(account_id)
        self._refilter()

    def _toggle_more(self, account_id):
        on = account_id not in self.more_open
        (self.more_open.add if on else self.more_open.discard)(account_id)
        self.app.config.set("sidebar_more_open", sorted(self.more_open))
        if on:
            self._add_later(account_id)
        self._more_words(self.mores[account_id])
        self._refilter()

    # ------------------------------------------------------------ numbers
    @staticmethod
    def _number(label, n, new=False, alert=False):
        words = str(n) if n < 1000 else "999+"
        if label.get_label() != words:
            label.set_label(words)
        if label.get_visible() != (n > 0):
            label.set_visible(n > 0)
        for css, on in (("new", new), ("alert", alert)):
            if label.has_css_class(css) != on:
                (label.add_css_class if on else label.remove_css_class)(css)

    def update_counts(self, account_id=None):
        """One look at the store for each mailbox, not one for each folder."""
        by = {}

        def unread(aid, path):
            if aid not in by:
                by[aid] = {f["path"]: f for f in self.app.store.folders(aid)}
            f = by[aid].get(path)
            return (f["unread"] or 0) if f else 0
        for (kind, aid, path), row in self.rows.items():
            if kind == "unified":
                self._number(row.count, sum(unread(a, p) for a, p in self.app.inbox_pairs()), new=True)
            elif kind == "outbox":
                rows = self.app.service.outbox_rows()
                self._number(row.count, len(rows), alert=any(r["state"] in ("failed", "unsure") for r in rows))
            elif kind == "reminders":
                self._number(row.count, len(self.app.store.reminders()))
            elif not account_id or aid == account_id:
                n = unread(aid, path)
                quiet = row.special in QUIET and not (row.special == "junk" and n)
                self._number(row.count, 0 if quiet else n, new=row.special == "inbox")
        for aid, row in self.heads.items():
            if not account_id or aid == account_id:
                # only while its folders are folded away; otherwise the Inbox row right below says it
                self._number(row.count, unread(aid, self._inbox(aid)) if aid in self.closed else 0, new=True)

    def _inbox(self, account_id):
        return self.app.store.special_folder(account_id, "inbox") or "INBOX"

    # ------------------------------------------------------------ picking
    def select(self, kind, account="", path="", tell=False):
        """Show which folder is open."""
        self.current = (kind, account, path)
        row = self.rows.get(self.current)
        if row is None and kind == "folder" and account in self._later:
            self._add_later(account)
            row = self.rows.get(self.current)
        if kind == "folder" and row is not None and not self._filter(row):
            row = self.rows.get(("fav", account, path)) or (self.heads.get(account) if account in self.closed else None)
        was, self._quiet = self._quiet, not tell
        self.list.select_row(row) if row is not None else self.list.unselect_all()
        self._quiet = was

    def _on_selected(self, _l, row):
        if row is None or self._quiet or not isinstance(row, Row):
            return
        kind, aid, path = row.kind, row.account, row.path
        if kind == "fav":
            kind = "folder"
        if kind == "mailbox":
            kind, path = "folder", self._inbox(aid)
            there = self.rows.get((kind, aid, path))
            if there is not None and self._filter(there):
                self._quiet = True
                self.list.select_row(there)
                self._quiet = False
        if kind in ("unified", "folder", "outbox", "reminders"):
            self.current = (kind, aid, path)
            self.emit("selected", kind, aid, path)

    def _on_activated(self, _l, row):
        if row.kind == "more":
            self._toggle_more(row.account)
        elif row.kind == "mailbox" and row.account in self.closed:
            self.fold(row.account, True)
        elif row.kind in ("unified", "folder", "fav", "outbox", "reminders") and (
                ("folder" if row.kind == "fav" else row.kind), row.account, row.path) == self.current:
            self.emit("selected", *self.current)         # a click on the folder that's open already (after Back)

    # ------------------------------------------------------------ favourites
    def is_favourite(self, account_id, path):
        return f"{account_id}{SEP}{path}" in self._favs()

    def set_favourite(self, account_id, path, on):
        favs, key = self._favs(), f"{account_id}{SEP}{path}"
        if on and key not in favs:
            favs.append(key)
        elif not on and key in favs:
            favs.remove(key)
        self.app.config.set("sidebar_favourites", favs)
        self.rebuild()

    def folder_renamed(self, account_id, old, new):
        """Keep the pins, and the folder that's open, pointing at the right place."""
        f = self.app.store.folder(account_id, new)
        delim = (f or {}).get("delim") or ""

        def moved(path):
            if path == old:
                return new
            return new + path[len(old):] if delim and path.startswith(old + delim) else path
        favs = []
        for key in self._favs():
            aid, path = key.split(SEP, 1)
            favs.append(f"{aid}{SEP}{moved(path)}" if aid == account_id else key)
        self.app.config.set("sidebar_favourites", favs)
        if self.current[:2] == ("folder", account_id):
            self.current = ("folder", account_id, moved(self.current[2]))
        return moved

    # ------------------------------------------------------------ right-click
    def _on_right_click(self, _g, _n, x, y):
        row = self.list.get_row_at_y(int(y))
        if not isinstance(row, Row):
            return
        if row.kind in ("folder", "fav"):
            sections = self.folder_menu(row.account, row.path)
        elif row.kind == "mailbox":
            sections = self.mailbox_menu(row.account)
        else:
            return
        p = translate(self.list, row, x, y) or (0, 0)
        Menu(sections).open_at(row, *p)

    def mailbox_menu(self, aid):
        shut = aid in self.closed
        return [[Item("Check for new mail", "reload", lambda: self.emit("check", aid)),
                 Item("New folder…", "folder-add", lambda: self.make_folder(aid))],
                [Item("Show its folders" if shut else "Hide its folders", "eye" if shut else "eye-off", lambda: self.fold(aid)),
                 Item("Mailbox settings…", "settings", lambda: self.emit("fix", aid))]]

    def folder_menu(self, aid, path):
        svc, win = self.app.service, self.get_root()
        f = self.app.store.folder(aid, path) or {"special": "", "selectable": 1, "path": path, "delim": "", "unread": 0,
                                                 "total": 0}
        fav, own = self.is_favourite(aid, path), not f["special"]
        first = []
        if f["selectable"]:
            first = [Item("Mark everything as read", "check-double", lambda: svc.mark_all_read(aid, path),
                          enabled=bool(f["unread"])),
                     Item("Check this folder now", "reload", lambda: svc.sync_folder(aid, path)),
                     Item("Take out of Favourites" if fav else "Put in Favourites", "star-solid" if fav else "star",
                          lambda: self.set_favourite(aid, path, not fav))]
        second = [Item("New folder in here…" if own else "New folder…", "folder-add",
                       lambda: self.make_folder(aid, path if own else None))]
        if own:
            second.append(Item("Change its name…", "pencil", lambda: self.rename_folder(aid, f)))
        third = []
        if f["special"] in ("junk", "trash"):
            third.append(Item(f"Empty {F.name(f)}…", "broom", lambda: empty_folder(win, self.app, aid, path), danger=True,
                              enabled=bool(f["total"])))
        if own:
            third.append(Item("Delete this folder…", "trash", lambda: self.delete_folder(aid, f), danger=True))
        return [first, second, third]

    def _said(self, words):
        win = self.get_root()
        if hasattr(win, "toast"):
            win.toast(words)

    def make_folder(self, account_id, parent=None, then=None):
        f = self.app.store.folder(account_id, parent) if parent else None
        delim = (f or next(iter(self.app.store.folders(account_id)), {})).get("delim") or ""
        where = f"It goes inside {F.name(f)}." if f else ""

        def go(name):
            def done(path, err):
                self._said(str(err) if err else f"Made the folder {name}")
                if not err:
                    self.more_open.add(account_id)
                    if then:
                        then(path)
            self.app.service.make_folder(account_id, name, parent, done)
        ask_name(self.get_root(), "New folder", where, "", "Make it", go,
                 lambda n: self.app.service.check_folder_name(n, delim))

    def rename_folder(self, account_id, f):
        def go(name):
            self.app.service.rename_folder(account_id, f["path"], name,
                                           lambda _p, err: self._said(str(err) if err else f"It's called {name} now"))
        ask_name(self.get_root(), "Change the folder's name", "", F.parts(f)[-1], "Change it", go,
                 lambda n: self.app.service.check_folder_name(n, f["delim"]))

    def delete_folder(self, account_id, f):
        kids = [x for x in self.app.store.folders(account_id) if f["delim"] and x["path"].startswith(f["path"] + f["delim"])]
        name = F.name(f)
        if kids:
            ask(self.get_root(), f"{name} has folders inside it", "Delete or move those first, then this one can go.",
                [("no", "OK", "")])
            return
        n = f["total"] or 0

        def go(_r):
            if self.current == ("folder", account_id, f["path"]):
                self.select("folder", account_id, self._inbox(account_id), tell=True)
            self.app.service.delete_folder(account_id, f["path"],
                                           lambda _p, err: self._said(str(err) if err else f"Deleted the folder {name}"))
        ask(self.get_root(), f"Delete the folder {name}?",
            f"Its {n} message{'s' if n != 1 else ''} will go to Trash." if n else "It's empty.",
            [("no", "Keep it", ""), ("go", "Delete folder", "danger")], go, start="no")


def empty_folder(win, app, account_id, path, then=None):
    f = app.store.folder(account_id, path)
    if not f:
        return
    n = f["total"] or 0
    account = app.config.account(account_id)

    def go(_r):
        app.service.empty_folder(account_id, path)
        if then:
            then()
    ask(win, f"Empty {F.name(f)}?",
        f"{'This message' if n == 1 else f'All {n} messages'} in {F.name(f)} of {account.title} will be deleted for good. "
        "You can't bring them back.",
        [("no", "Keep them", ""), ("go", f"Empty {F.name(f)}", "danger")], go, start="no")


def ask_name(parent, heading, body, start, button, done, check):
    """Ask for a short name; what's wrong with it shows while you type. done(name)"""
    entry = Gtk.Entry(text=start, activates_default=True, placeholder_text="Name")
    wrong = text(css=("bad-text", "small"), wrap=True, xalign=0.5)
    wrong.set_visible(False)
    d = ask(parent, heading, body, [("no", "Cancel", ""), ("go", button, "go")],
            lambda _r: done(entry.get_text().strip()), start="go", extra=box(entry, wrong, vertical=True, gap=6))

    def look(*_):
        problem = check(entry.get_text())
        d.set_response_enabled("go", problem is None and entry.get_text().strip() != start)
        wrong.set_label(problem or "")
        wrong.set_visible(bool(problem) and bool(entry.get_text().strip()))
    entry.connect("changed", look)
    look()
    GLib.idle_add(lambda: (entry.grab_focus(), False)[1])
    return d


class StatusLine(Gtk.MenuButton):
    """“Up to date”, “No internet”, or which mailbox needs you. Click for the details."""

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.add_css_class("flat")
        self.picture = icon("check-circle", 16)
        self.busy = spinner(16)
        self.face = Gtk.Stack(hhomogeneous=False, valign=Gtk.Align.CENTER)
        self.face.add_named(self.picture, "picture")
        self.face.add_named(self.busy, "busy")
        self.words = text(wrap=True, lines=2, expand=True)
        self.line = box(self.face, self.words, gap=8, css="status-line")
        self.set_child(self.line)
        self.set_direction(Gtk.ArrowType.UP)
        self.set_create_popup_func(lambda b: b.set_popover(self._details()))
        self._asked = 0
        self._busy_since = 0
        self._look = None
        svc = app.service
        for e in ("status", "folders", "messages", "outbox"):
            svc.on(e, lambda *_: self.update())
        self.connect("destroy", lambda *_: None)
        GLib.timeout_add_seconds(1, self._every_second)
        self.update()

    def asked(self):
        """Check mail was pressed: show that something is happening, even when it's done in a blink."""
        self._asked = time.monotonic()
        self.update()

    def _every_second(self):
        if self.get_mapped():
            self.update()
        return True

    def summary(self):
        """(words, picture, look, busy?)"""
        svc = self.app.service
        accounts = [a for a in self.app.config.accounts if a.enabled]
        states = {a.id: svc.state(a.id) for a in accounts}
        bad = [a for a in accounts if states[a.id][0] == "error"]
        out = [r for r in svc.outbox_rows() if r["state"] in ("failed", "unsure")]
        now = time.monotonic()
        working = svc.working()
        self._busy_since = (self._busy_since or now) if working else 0
        if not accounts:
            return "", "mailbox", "", False
        if bad:
            return (f"{bad[0].title} needs your help" if len(bad) == 1 else f"{len(bad)} mailboxes need your help",
                    "warning", "bad", False)
        if out:
            return "A message couldn't be sent", "warning", "bad", False
        if now - self._asked < 0.9 or (working and now - self._busy_since > 1.2):
            return "Checking for new mail…", "reload", "", True
        offline = [a for a in accounts if states[a.id][0] == "offline"]
        if not svc.online or len(offline) == len(accounts):
            return "No internet. You can still read and write.", "wifi-off", "warn", False
        if offline:
            return f"Can't reach {offline[0].title} right now", "cloud-off", "warn", False
        at = svc.checked_at()
        if not at:
            return "Checking for new mail…", "reload", "", True
        return f"Up to date, {time.strftime('%H:%M', time.localtime(at))}", "check-circle", "", False

    def update(self):
        words, picture, look, busy = self.summary()
        if (words, picture, look, busy) == self._look:
            return
        self._look = (words, picture, look, busy)
        self.words.set_label(words)
        self.line.set_tooltip_text(words)
        set_icon(self.picture, picture)
        self.face.set_visible_child_name("busy" if busy else "picture")
        for c in ("warn", "bad"):
            (self.line.add_css_class if c == look else self.line.remove_css_class)(c)

    def _details(self):
        svc, win = self.app.service, self.get_root()
        col = box(vertical=True, gap=10, margin_start=8, margin_end=8, margin_top=8, margin_bottom=8, width_request=320)
        pop = Gtk.Popover()
        col.append(text("How your mailboxes are doing", "strong"))
        for a in self.app.config.accounts:
            state, words, _k = svc.state(a.id)
            b = svc.box(a.id)
            if state == "ok":
                say = "Connected. New mail shows up by itself." if b and b.live else "Connected"
                at = getattr(b, "checked_at", 0)
                if at:
                    say += f" Last looked at {time.strftime('%H:%M', time.localtime(at))}."
            else:
                say = {"off": "Switched off", "new": "Connecting…",
                       "offline": "Can't reach it right now. I'll keep trying."}.get(state, words)
            dot = box(css="dot", valign=Gtk.Align.START, margin_top=6)
            dot.add_css_class(css_color_class(dot, a.color))
            row = box(dot, box(text(a.title, "strong", cut=True), text(say, ("dim", "small"), wrap=True), vertical=True,
                               hexpand=True), gap=10)
            if state == "error":
                row.append(tool(None, "Fix", None, lambda aid=a.id: (pop.popdown(), win.edit_account(aid)),
                                css=("soft-button",)))
            elif state == "offline":
                row.append(tool(None, "Try now", None, lambda aid=a.id: (pop.popdown(), self.asked(), svc.try_again(aid)),
                                css=("soft-button",)))
            if row.get_last_child() is not None:
                row.get_last_child().set_valign(Gtk.Align.CENTER)
            col.append(row)
        pop.set_child(col)
        return pop
