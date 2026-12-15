"""Left column: Favourites (All inboxes and folders you pin), then each mailbox as a card with
its main folders, the rest behind "More folders", and a box to find any folder by typing."""
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, GObject, Pango

from .engine import SPECIAL_ORDER
from . import ui_util
from .ui_util import css_color_class, label

FOLDER_ICONS = {
    "inbox": "dfm-inbox-symbolic", "sent": "mail-send-symbolic", "drafts": "document-edit-symbolic",
    "trash": "user-trash-symbolic", "junk": "dfm-spam-symbolic", "archive": "dfm-archive-symbolic",
    "all": "dfm-archive-symbolic", "starred": "starred-symbolic", "": "folder-symbolic",
}
FOLDER_NAMES = {"inbox": "Inbox", "sent": "Sent", "drafts": "Drafts", "trash": "Trash",
                "junk": "Spam", "archive": "Archive", "all": "All mail", "starred": "Starred"}
NO_BADGE = {"sent", "trash", "drafts", "all"}
SEP = "\x1f"
# with this many other folders or fewer they show straight away; more go behind "More folders"
FEW_FOLDERS = 6
# show the "Find a folder" box once there are this many folders altogether
FIND_FROM = 14


class SidebarRow(Gtk.ListBoxRow):
    def __init__(self, kind, account=None, path=None):
        super().__init__()
        self.kind, self.account, self.path = kind, account, path
        self.badge = None
        self.name = ""
        self.extra = False          # one of the folders behind "More folders"
        self.folder_special = ""


class Sidebar(Gtk.Box):
    __gsignals__ = {
        "selected": (GObject.SignalFlags.RUN_FIRST, None, (str, str, str)),  # kind, account, path
        "fix-account": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        cfg = app.config
        self.collapsed = set(cfg.get("sidebar_folders_open") or [])
        self.more_open = set(cfg.get("sidebar_more_open") or [])
        self.find = Gtk.SearchEntry(placeholder_text="Find a folder", margin_start=10, margin_end=10,
                                    margin_bottom=4)
        self.find.add_css_class("folder-find")
        self.find.connect("search-changed", lambda *_: self._refilter())
        self.find.connect("activate", self._find_pick)
        self.find.connect("stop-search", lambda e: e.set_text(""))
        self.find.set_visible(False)
        self.append(self.find)
        self.list = Gtk.ListBox()
        self.list.add_css_class("navigation-sidebar")
        self.list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list.connect("row-selected", self._on_selected)
        self.list.connect("row-activated", self._on_activated)
        self.list.set_filter_func(self._filter)
        right = Gtk.GestureClick(button=3)
        right.connect("pressed", self._on_right_click)
        self.list.add_controller(right)
        self.append(self.list)
        self.rows = {}
        self.headers = {}
        self.more_rows = {}
        self._lazy = {}                 # account id -> folders behind "More folders" not made yet
        self._built, self._errors, self._err_text = {}, {}, {}
        self.current = ("unified", "", "")
        self._muting = False

    # what's there
    def _favs(self):
        return [f for f in (self.app.config.get("sidebar_favourites") or []) if SEP in f]

    def folders_changed(self, account_id):
        """True when this mailbox's folder list differs from what the sidebar was built with."""
        now = tuple(sorted((f["path"], f["special"] or "", bool(f["selectable"]))
                           for f in self.app.store.folders(account_id)))
        return self._built.get(account_id) != now

    def update_status(self, account_id):
        """Rebuild only when the mailbox's Fix button has to appear or go."""
        st = self.app.service.status.get(account_id)
        err = bool(st and st[0] == "error")
        if self._errors.get(account_id) != err or (err and self._err_text.get(account_id) != st[1]):
            self.rebuild()

    # building
    def rebuild(self):
        self._muting = True
        self.list.set_filter_func(None)        # filter once at the end, not on every row added
        child = self.list.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.list.remove(child)
            child = nxt
        self.rows, self.headers, self.more_rows = {}, {}, {}
        self._lazy = {}
        store = self.app.store
        accounts = [a for a in self.app.config.accounts if a.enabled]
        self._built, self._errors, self._err_text = {}, {}, {}
        by_acc = {}
        for acc in accounts:
            st = self.app.service.status.get(acc.id)
            self._errors[acc.id] = bool(st and st[0] == "error")
            self._err_text[acc.id] = st[1] if st else ""
            folders = store.folders(acc.id)
            by_acc[acc.id] = folders
            self._built[acc.id] = tuple(sorted((f["path"], f["special"] or "", bool(f["selectable"]))
                                               for f in folders))

        # Favourites
        favs = []
        names = {a.id: a for a in accounts}
        for key in self._favs():
            aid, path = key.split(SEP, 1)
            f = next((f for f in by_acc.get(aid, []) if f["path"] == path), None)
            if aid in names and f:
                favs.append((names[aid], f))
        if len(accounts) > 1 or favs:
            self.list.append(self._section("Favourites"))
        if len(accounts) > 1:
            self.list.append(self._folder_row("unified", "", "", "All inboxes", "dfm-inbox-symbolic", 0))
        for acc, f in favs:
            name = FOLDER_NAMES.get(f["special"], self._short_name(f))
            row = self._folder_row("fav", acc.id, f["path"], name,
                                   FOLDER_ICONS.get(f["special"] or "", FOLDER_ICONS[""]), 0, f, acc)
            self.list.append(row)

        # mailboxes
        if accounts:
            self.list.append(self._section("Mailboxes" if len(accounts) > 1 else "Mailbox"))
        total = 0
        for acc in accounts:
            self.list.append(self._account_row(acc, by_acc[acc.id]))
            folders = by_acc[acc.id]
            total += len(folders)
            if not folders:
                ph = SidebarRow("placeholder", acc.id)
                ph.set_selectable(False)
                ph.set_activatable(False)
                spin = Gtk.Box(spacing=8, margin_start=12, margin_top=4, margin_bottom=4)
                sp = Gtk.Spinner()
                sp.start()
                spin.append(sp)
                spin.append(label("Loading folders…", css=("dim-label",)))
                ph.set_child(spin)
                self.list.append(ph)
                continue
            order = lambda f: SPECIAL_ORDER.index(f["special"]) if f["special"] in SPECIAL_ORDER else 99
            specials, others, seen = [], [], set()
            for f in sorted(folders, key=order):
                if f["special"] and f["special"] not in seen and f["selectable"]:
                    seen.add(f["special"])
                    specials.append(f)
                else:
                    others.append(f)
            others.sort(key=lambda f: f["path"].lower())
            for f in specials:
                name = FOLDER_NAMES.get(f["special"], f["name"])
                self.list.append(self._folder_row("folder", acc.id, f["path"], name,
                                                  FOLDER_ICONS.get(f["special"]), 0, f))
            behind = len(others) > FEW_FOLDERS
            if behind:
                self.list.append(self._more_row(acc.id, len(others)))
                want = (self.current[0] == "folder" and self.current[1] == acc.id
                        and any(f["path"] == self.current[2] for f in others))
                if acc.id not in self.more_open and not want and not self._query():
                    # the folders behind "More folders" are made when they're first shown
                    self._lazy[acc.id] = others
                    continue
            self._add_others(acc.id, others, behind)
        self.find.set_visible(total >= FIND_FROM)
        if not self.find.get_visible() and self.find.get_text():
            self.find.set_text("")
        self._muting = False
        self.list.set_filter_func(self._filter)
        self.select(*self.current, emit=False)

    def _query(self):
        return self.find.get_text().strip() if self.find.get_visible() else ""

    def _add_others(self, account_id, others, behind, at=None):
        for f in others:
            path, delim = f["path"], f["delim"]
            parts = path.split(delim) if delim else [path]
            if parts and parts[0].upper() == "INBOX" and len(parts) > 1:
                parts = parts[1:]
            depth = min(len(parts) - 1, 3)
            row = self._folder_row("folder", account_id, path, parts[-1], FOLDER_ICONS[""], depth, f)
            row.extra = behind
            if len(parts) > 1:
                row.set_tooltip_text(" › ".join(parts))
            if not f["selectable"]:
                row.set_selectable(False)
                row.set_activatable(False)
            if at is None:
                self.list.append(row)
            else:
                self.list.insert(row, at)
                at += 1

    def _build_lazy(self, account_id=None):
        """Make the rows behind "More folders" (all mailboxes, or one)."""
        for aid in [account_id] if account_id else list(self._lazy):
            others = self._lazy.pop(aid, None)
            more = self.more_rows.get(aid)
            if others is None or more is None:
                continue
            muting, self._muting = self._muting, True
            self._add_others(aid, others, True, at=more.get_index() + 1)
            self._muting = muting

    @staticmethod
    def _short_name(f):
        path, delim = f["path"], f["delim"]
        return path.split(delim)[-1] if delim else path

    def _section(self, text):
        row = SidebarRow("section")
        row.set_selectable(False)
        row.set_activatable(False)
        row.set_can_focus(False)
        row.add_css_class("sidebar-section")
        row.set_child(label(text.upper(), css=("sidebar-section-title",)))
        return row

    def _account_row(self, acc, folders):
        row = SidebarRow("account", acc.id)
        row.add_css_class("account-card")
        row.name = acc.title
        box = Gtk.Box(spacing=10)
        av = Adw.Avatar(size=30, text=acc.title, show_initials=True, valign=Gtk.Align.CENTER)
        av.add_css_class("account-avatar")
        av.add_css_class(css_color_class(av, acc.color))
        box.append(av)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True)
        title = label(acc.title, css=("account-header",), ellipsize=True)
        words.append(title)
        if acc.email and acc.email.lower() != acc.title.lower():
            words.append(label(acc.email, css=("account-email",), ellipsize=True))
        box.append(words)
        state = self.app.service.status.get(acc.id)
        if state and state[0] == "error":
            warn = Gtk.Button(valign=Gtk.Align.CENTER)
            warn.set_child(Adw.ButtonContent(icon_name="dialog-warning-symbolic", label="Fix"))
            warn.add_css_class("flat")
            warn.add_css_class("warning")
            warn.set_tooltip_text(state[1] + "\n\nClick to fix")
            warn.connect("clicked", lambda *_: self.emit("fix-account", acc.id))
            box.append(warn)
        badge = label("", css=("unread-badge",), xalign=0.5)
        badge.set_valign(Gtk.Align.CENTER)
        badge.set_visible(False)
        box.append(badge)
        row.badge = badge
        # An arrow like the old sidebar had (not a button): click it to show or hide the folders.
        chev = Gtk.Image(icon_name="pan-end-symbolic" if acc.id in self.collapsed else "pan-down-symbolic",
                         valign=Gtk.Align.CENTER, tooltip_text="Show or hide this mailbox's folders")
        chev.add_css_class("account-chevron")
        chev.set_cursor_from_name("pointer")
        tap = Gtk.GestureClick(button=1)
        tap.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        def _tap(g, n, x, y, aid=acc.id):
            g.set_state(Gtk.EventSequenceState.CLAIMED)
            self.toggle_account(aid)
        tap.connect("pressed", _tap)
        chev.add_controller(tap)
        box.append(chev)
        row.chevron = chev
        row.set_child(box)
        row.set_tooltip_text(f"{acc.email}\nClick to open this mailbox's Inbox")
        self.headers[acc.id] = row
        self._set_account_badge(row, folders)
        return row

    def _more_row(self, account_id, n):
        row = SidebarRow("more", account_id)
        row.set_selectable(False)
        row.add_css_class("more-folders")
        box = Gtk.Box(spacing=10)
        icon = Gtk.Image(icon_name="pan-down-symbolic" if account_id in self.more_open else "pan-end-symbolic")
        box.append(icon)
        lbl = label("", css=("dim-label",), ellipsize=True)
        lbl.set_hexpand(True)
        box.append(lbl)
        row.set_child(box)
        row.icon, row.lbl, row.n = icon, lbl, n
        self._sync_more(row)
        self.more_rows[account_id] = row
        return row

    def _sync_more(self, row):
        shown = row.account in self.more_open
        row.icon.set_from_icon_name("pan-down-symbolic" if shown else "pan-end-symbolic")
        row.lbl.set_label("Fewer folders" if shown else f"More folders ({row.n})")

    def _folder_row(self, kind, account, path, name, icon, depth, folder=None, fav_acc=None):
        row = SidebarRow(kind, account, path)
        row.name = name
        box = Gtk.Box(spacing=10)
        if depth:
            box.add_css_class(f"folder-row-depth-{depth}")
        if kind == "fav" and fav_acc is not None:
            dot = Gtk.Box(valign=Gtk.Align.CENTER)
            dot.add_css_class("account-dot")
            dot.add_css_class(css_color_class(dot, fav_acc.color))
            box.append(dot)
        box.append(Gtk.Image(icon_name=icon))
        if kind == "fav" and fav_acc is not None:
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
            words.append(Gtk.Label(label=name, xalign=0, ellipsize=Pango.EllipsizeMode.END))
            words.append(label(fav_acc.title, css=("account-email",), ellipsize=True))
            box.append(words)
        else:
            box.append(Gtk.Label(label=name, xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END))
        badge = label("", css=("unread-badge",), xalign=0.5)
        badge.set_valign(Gtk.Align.CENTER)
        box.append(badge)
        row.badge = badge
        row.folder_special = folder["special"] if folder else "inbox"
        row.set_child(box)
        self.rows[(kind, account, path)] = row
        self._set_badge(row, folder)
        if kind in ("folder", "fav") and (folder is None or folder["selectable"]):
            drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.MOVE)
            drop.connect("enter", lambda *_: (row.add_css_class("drop-hover"), Gdk.DragAction.MOVE)[1])
            drop.connect("leave", lambda *_: row.remove_css_class("drop-hover"))
            drop.connect("drop", self._on_drop, row)
            row.add_controller(drop)
        return row

    # showing and hiding (no rebuild: the list just filters)
    def _filter(self, row):
        if not isinstance(row, SidebarRow):
            return True
        q = self.find.get_text().strip().lower() if self.find.get_visible() else ""
        if q:
            if row.kind in ("folder", "fav"):
                return row.kind == "folder" and all(w in row.name.lower() or w in (row.path or "").lower()
                                                    for w in q.split())
            return row.kind == "account"
        if row.kind == "folder":
            if row.account in self.collapsed:
                return False
            if row.extra and row.account not in self.more_open:
                return False
            return True
        if row.kind in ("more", "placeholder"):
            return row.account not in self.collapsed
        return True

    def _refilter(self):
        if self._lazy and self._query():
            self._build_lazy()
        self.list.invalidate_filter()
        self.select(*self.current, emit=False)

    def _find_pick(self, *_):
        """Enter in "Find a folder" opens the first folder that matches."""
        row = self.list.get_first_child()
        while row:
            if isinstance(row, SidebarRow) and row.kind == "folder" and row.get_child_visible() \
                    and row.get_selectable() and self._filter(row):
                self.list.select_row(row)
                return
            row = row.get_next_sibling()

    def toggle_account(self, account_id, show=None):
        hidden = account_id in self.collapsed
        if show is None:
            show = hidden
        if show:
            self.collapsed.discard(account_id)
        else:
            self.collapsed.add(account_id)
        self.app.config.set("sidebar_folders_open", sorted(self.collapsed))
        head = self.headers.get(account_id)
        if head is not None:
            head.chevron.set_from_icon_name("pan-down-symbolic" if show else "pan-end-symbolic")
        self._refilter()

    def toggle_more(self, account_id):
        if account_id in self.more_open:
            self.more_open.discard(account_id)
        else:
            self.more_open.add(account_id)
        self.app.config.set("sidebar_more_open", sorted(self.more_open))
        if account_id in self.more_open:
            self._build_lazy(account_id)
        row = self.more_rows.get(account_id)
        if row is not None:
            self._sync_more(row)
        self._refilter()

    # favourites
    def is_favourite(self, account_id, path):
        return f"{account_id}{SEP}{path}" in self._favs()

    def set_favourite(self, account_id, path, on):
        favs = self._favs()
        key = f"{account_id}{SEP}{path}"
        if on and key not in favs:
            favs.append(key)
        elif not on and key in favs:
            favs.remove(key)
        self.app.config.set("sidebar_favourites", favs)
        self.rebuild()

    # drag and drop
    def _on_drop(self, target, value, x, y, row):
        from .msglist import parse_drag
        row.remove_css_class("drop-hover")
        keys = parse_drag(value)
        if not keys:
            return False
        return self.app.window.get().move_keys_by_drag(keys, row.account, row.path)

    # unread numbers
    def _set_badge(self, row, folder):
        if row.kind == "unified":
            n = self.app.store.unread_count(self.app.inbox_pairs())
        else:
            n = (folder or {}).get("unread", 0) or 0
            if (folder or {}).get("special") in NO_BADGE:
                n = 0
        self._badge_text(row.badge, n)

    @staticmethod
    def _badge_text(badge, n):
        text = str(n) if n < 1000 else "999+"
        if badge.get_label() != text:
            badge.set_label(text)
        if badge.get_visible() != (n > 0):
            badge.set_visible(n > 0)

    def _set_account_badge(self, row, folders):
        inbox = next((f for f in folders if f["special"] == "inbox"), None)
        self._badge_text(row.badge, (inbox or {}).get("unread", 0) or 0)

    def update_counts(self, account_id=None):
        """Refresh the unread numbers: one look at the cache per mailbox, not one per folder."""
        by_acc = {}

        def folders(aid):
            if aid not in by_acc:
                by_acc[aid] = {f["path"]: f for f in self.app.store.folders(aid)}
            return by_acc[aid]
        for (kind, account, path), row in self.rows.items():
            if kind in ("folder", "fav"):
                if account_id and account != account_id:
                    continue
                self._set_badge(row, folders(account).get(path))
            else:
                self._set_badge(row, None)
        for aid, head in self.headers.items():
            if account_id and aid != account_id:
                continue
            self._set_account_badge(head, list(folders(aid).values()))

    # picking
    def select(self, kind, account, path, emit=True):
        self.current = (kind, account, path)
        row = self.rows.get((kind, account, path))
        if row is None and kind == "folder" and account in getattr(self, "_lazy", {}):
            self._build_lazy(account)
            row = self.rows.get((kind, account, path))
        if kind == "folder" and row is not None and not self._filter(row):
            fav = self.rows.get(("fav", account, path))
            row = fav if fav is not None else self.headers.get(account) if account in self.collapsed else None
        self._muting = not emit
        if row is not None:
            self.list.select_row(row)
        else:
            self.list.unselect_all()
        self._muting = False

    def _inbox_of(self, account_id):
        return self.app.store.special_folder(account_id, "inbox") or "INBOX"

    def _on_selected(self, lb, row):
        if row is None or self._muting or not isinstance(row, SidebarRow):
            return
        if row.kind in ("unified", "folder"):
            self.current = (row.kind, row.account or "", row.path or "")
            self.emit("selected", row.kind, row.account or "", row.path or "")
        elif row.kind == "fav":
            self.current = ("folder", row.account, row.path)
            self.emit("selected", "folder", row.account, row.path)
        elif row.kind == "account":
            path = self._inbox_of(row.account)
            self.current = ("folder", row.account, path)
            self.emit("selected", "folder", row.account, path)
            inbox = self.rows.get(("folder", row.account, path))
            if inbox is not None and self._filter(inbox):
                self._muting = True
                self.list.select_row(inbox)
                self._muting = False

    def _on_activated(self, lb, row):
        if not isinstance(row, SidebarRow):
            return
        if row.kind == "more":
            self.toggle_more(row.account)
        elif row.kind == "account" and row.account in self.collapsed:
            self.toggle_account(row.account, show=True)

    # right-click
    def _on_right_click(self, gesture, n, x, y):
        row = self.list.get_row_at_y(int(y))
        if not isinstance(row, SidebarRow) or row.kind not in ("folder", "fav", "account"):
            return
        menu = Gio.Menu()
        group = Gio.SimpleActionGroup()

        def add(text, name, fn):
            act = Gio.SimpleAction.new(name, None)
            act.connect("activate", lambda *_: fn())
            group.add_action(act)
            menu.append(text, f"side.{name}")
        win = self.app.window.get()
        if row.kind == "account":
            aid = row.account
            add("Open Inbox", "open", lambda: self.list.select_row(row))
            add("Check for new mail", "check", lambda: self.app.service.sync_account(aid))
            add("Hide folders" if aid not in self.collapsed else "Show folders", "toggle",
                lambda: self.toggle_account(aid))
            add("Mailbox settings…", "settings", lambda: self.emit("fix-account", aid))
        else:
            aid, path = row.account, row.path
            fav = self.is_favourite(aid, path)
            add("Remove from Favourites" if fav else "Add to Favourites", "fav",
                lambda: self.set_favourite(aid, path, not fav))

            def all_read():
                self.select("folder", aid, path)
                GLib.timeout_add(200, lambda: (win.mark_all_read(), False)[1])
            add("Mark all as read", "read", all_read)
            add("Check this folder now", "sync", lambda: self.app.service.sync_folder(aid, path))
        self.insert_action_group("side", group)
        pop = Gtk.PopoverMenu.new_from_model(menu)
        pop.set_parent(row)
        pop.set_has_arrow(False)
        rect = Gdk.Rectangle()
        pt = ui_util.translate(self.list, row, x, y)
        rect.x, rect.y, rect.width, rect.height = int(pt[0]) if pt else 0, int(pt[1]) if pt else 0, 1, 1
        pop.set_pointing_to(rect)
        pop.connect("closed", lambda p: GLib.idle_add(lambda: (p.unparent(), False)[1]))
        pop.popup()
