"""The main window: one bar on top, then your folders, the mail in the open folder, and the message you're reading."""
from gi.repository import Adw, Gdk, GLib, Gtk

from . import APP_NAME, WINDOWS, msglist
from .doing import Doing
from .listpane import ListPane
from .logo import AnimatedLogo
from .msglist import MessageList
from .reader import Reader
from .sidebar import Sidebar, StatusLine
from .ui_util import translate
from .widgets import (Item, Menu, Page, box, busy, menu_button, shortcut, text, toggle, tool)

FOLDERS_MIN, FOLDERS_MAX = 210, 480


class MainWindow(Adw.ApplicationWindow, Doing):
    def __init__(self, app):
        cfg = app.config
        super().__init__(application=app, title=APP_NAME, default_width=max(400, int(cfg.get("window_width") or 1280)),
                         default_height=max(400, int(cfg.get("window_height") or 820)), width_request=360, height_request=420)
        if cfg.get("window_maximized"):
            self.maximize()
        self.app = app
        self.open_key_now = None        # the message on the right
        self.one_pane = False           # only room for the list or the message, not both
        self._reading = False
        self._user_picked = False
        self._fill = 0
        self.dialog = None
        from .zoom import attach as _zoom
        _zoom(self, app)

        self.toasts = Adw.ToastOverlay()
        self.layer = None
        self.pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.toasts.set_child(self.pages)
        self.welcome = None
        self.pages.add_named(self._mail_page(), "mail")
        if msglist.OWN_DRAG:
            from .winsupport.dragging import Layer
            self.layer = Layer(self.toasts, self.sidebar)
        self.set_content(self.layer or self.toasts)
        self._keys()
        self._narrow_windows()
        self.connect("close-request", self._on_close)
        self._layout_save = 0
        self._restoring = True
        for obj, prop in ((self.split, "show-sidebar"), (self.paned, "position"), (self, "default-width"), (self, "default-height"),
                          (self, "maximized")):
            obj.connect(f"notify::{prop}", self._layout_changed)
        svc = app.service
        svc.on("folders", self._on_folders)
        svc.on("messages", self._on_messages)
        svc.on("status", self._on_status)
        svc.on("outbox", self.sidebar.extras_changed)
        svc.on("reminders", self.sidebar.extras_changed)
        svc.on("folder-renamed", self._on_renamed)
        svc.on("error", lambda _aid, words: self.toast(words, timeout=8))
        svc.on("rules-ran", lambda _a, n: n and self.toast(f"Your rules sorted {n} message{'s' if n != 1 else ''}"))
        svc.on("spam-moved", self._on_spam_moved)
        self._first_map = self.connect("map", self._on_first_map)
        self.look_changed()
        self._restore_panes_later()
        self.on_accounts_changed(first=True)

    # ------------------------------------------------------------ the parts
    def _mail_page(self):
        page = Adw.ToolbarView()
        page.add_top_bar(self._top_bar())
        from .updater import Updates
        self.updates = Updates(self)
        page.add_top_bar(self.updates.banner)
        self.help_bar = Adw.Banner(button_label="Fix it")
        self.help_bar.add_css_class("needs-you")
        self.help_bar.connect("button-clicked", lambda *_: self.edit_account(self._needs_help))
        self._needs_help = None
        page.add_top_bar(self.help_bar)
        self.split = Adw.OverlaySplitView()
        self.split.set_sidebar_width_unit(Adw.LengthUnit.PX)
        self.split.set_sidebar(self._folder_column())
        self.listpane = ListPane(self)
        self.msglist = self.listpane.list
        self.listpane.add_css_class("sheet")
        self.listpane.set_overflow(Gtk.Overflow.HIDDEN)
        self.reader = Reader(self.app, self)
        self.reader.add_css_class("sheet")
        self.reader.set_overflow(Gtk.Overflow.HIDDEN)
        self.reader.b_back.connect("clicked", lambda *_: self.back_to_list())
        self.paned = Gtk.Paned(shrink_start_child=False, shrink_end_child=False, resize_start_child=False, wide_handle=False,
                               margin_end=10, margin_bottom=10, margin_top=1)
        self.paned.set_start_child(self.listpane)
        self.paned.set_end_child(self.reader)
        self.split.set_content(self.paned)
        self.split.bind_property("show-sidebar", self.b_folders, "active", 3)         # both ways, and right now
        self.split.connect("notify::show-sidebar", lambda *_: self._edges())
        self.split.connect("notify::collapsed", lambda *_: self._edges())
        page.set_content(self.split)
        return page

    def _top_bar(self):
        bar = Adw.HeaderBar()
        bar.add_css_class("main-header")
        self.b_folders = toggle("sidebar", "Folders", "Show or hide your folders (F9)")
        bar.pack_start(self.b_folders)
        self.brand = box(AnimatedLogo(size=30, float_px=0, glow=False), text(APP_NAME, "brand"), gap=9, margin_start=8)
        bar.pack_start(self.brand)
        self.search = Gtk.SearchEntry(placeholder_text="Search all your mail", hexpand=True,
                                      tooltip_text="Type a name, a word or a subject (Ctrl+F)")
        if hasattr(self.search, "set_search_delay"):
            self.search.set_search_delay(200)
        self.search.add_css_class("main-search")
        self.search.connect("search-changed", lambda e: self.listpane.search(e.get_text()))
        self.search.connect("activate", lambda e: self.listpane.search(e.get_text(), now=True))
        self.search.connect("stop-search", lambda *_: self.stop_search())
        down = Gtk.EventControllerKey()
        down.connect("key-pressed", self._from_search)
        self.search.add_controller(down)
        bar.set_title_widget(Adw.Clamp(child=self.search, maximum_size=660, tightening_threshold=500, hexpand=True, margin_start=12, margin_end=6))
        self.b_menu = menu_button("menu", "Menu", "Rules, settings, help and more", self._main_menu, width=330)
        bar.pack_end(self.b_menu)
        self.b_check = tool("reload", "Check mail", "Look for new mail now (F5)", self.app.refresh)
        bar.pack_end(self.b_check)
        self.worded = [self.b_folders, self.b_menu, self.b_check]
        return bar

    def _folder_column(self):
        self.b_write = tool("pencil", "Write a message", "Write a new message (Ctrl+N)", self.compose, css=("primary", "write"), size=20)
        self.b_write.set_margin_start(10)
        self.b_write.set_margin_end(10)
        self.b_write.set_margin_top(3)
        self.b_write.set_margin_bottom(8)
        self.sidebar = Sidebar(self.app)
        self.sidebar.connect("selected", self._on_folder)
        self.sidebar.connect("fix", lambda _s, aid: self.edit_account(aid))
        self.sidebar.connect("check", lambda _s, aid: (self.checking(), self.app.service.check_account(aid)))
        self.sidebar.connect("dropped", self._on_dropped)
        sc = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sc.set_child(self.sidebar)
        add = tool("plus", "Add a mailbox", None, self.add_account, size=17)
        add.set_hexpand(True)
        foot = box(add, tool("settings", "Settings", "Settings (Ctrl+,)", self.app.preferences, size=17), gap=2,
                   margin_start=10, margin_end=3, margin_top=4)
        self.status = StatusLine(self.app)
        self.status.set_margin_bottom(8)
        col = box(self.b_write, sc, foot, self.status, vertical=True, hexpand=True)
        edge = box(css="drag-edge", tooltip_text="Drag to make the folders wider or narrower")
        edge.set_cursor_from_name("col-resize")
        pull, held = Gtk.GestureDrag(), [0]

        def at(x):
            """Where the pointer is, seen from the part of the window that doesn't move along."""
            p = translate(edge, self.split, x, 0)
            return p[0] if p else 0

        def begin(_g, x, _y):
            held[0] = self.folders_width() - at(x)

        def update(g, dx, _dy):
            ok, x, _y = g.get_start_point()
            self._set_folders_width(held[0] + at(x + dx))
        pull.connect("drag-begin", begin)
        pull.connect("drag-update", update)
        pull.connect("drag-end", lambda *_: self._layout_changed())
        edge.add_controller(pull)
        return box(col, edge)

    # ------------------------------------------------------------ the menu
    def _main_menu(self):
        app = self.app
        yours = ["Your mail", Item("Add a mailbox…", "plus", self.add_account, under="Gmail, Outlook, work mail and more")]
        if not WINDOWS:
            yours.append(Item("Bring over from Evolution…", "import", self.import_evolution, under="Mailboxes, rules and signatures"))
        yours += [Item("Rules", "filter", lambda: self.settings("rules"), under="Sort your mail into folders by itself"),
                  Item("Junk and scams", "shield-check", lambda: self.settings("junk"), under="What gets stopped, and DadsFam Shield")]
        ours = [APP_NAME, Item("Settings", "settings", app.preferences, keys="Ctrl+,", under="Alerts, look, writing and privacy"),
                Item("Check for updates", "download", lambda: self.updates.check_now(), under="Get the newest version"),
                Item("What's new", "sparkle", self.whats_new, under="See what changed in this version"),
                Item("Keyboard shortcuts", "keyboard", app.shortcuts, keys="Ctrl+?", under="Quicker ways to do things"),
                Item("About", "info", app.about, under="Version, licence and website")]
        return [yours, ours, [Item("Quit", "power", app.quit_app, keys="Ctrl+Q", under="Close fully, without checking for new mail")]]

    # ------------------------------------------------------------ keys
    def _keys(self):
        for keys, run in (("<Control>r", lambda: self.do("reply")), ("<Control><Shift>r", lambda: self.do("reply_all")),
                          ("<Control>l", lambda: self.do("forward")), ("<Control>p", lambda: self.do("print")),
                          ("<Control>s", lambda: self.do("save")), ("<Control>f", self.start_search),
                          ("<Control><Shift>f", self.reader.find), ("F9", self._toggle_folders),
                          ("<Alt>Left", self.back_to_list)):
            shortcut(self, keys, run)
        # single keys only where nothing is being typed
        single = (("Delete", lambda: self.do("delete")), ("a", lambda: self.do("archive")), ("u", lambda: self.do("unread")),
                  ("<Shift>u", lambda: self.do("unread")), ("<Shift>i", lambda: self.do("read")), ("s", self._toggle_star),
                  ("exclam", lambda: self.do("junk")), ("j", lambda: self._step(1)), ("k", lambda: self._step(-1)),
                  ("<Control>a", self.msglist.pick_all), ("Escape", self.escape))
        for w, capture in ((self.msglist.view, False), (self.reader.body, True)):
            for keys, run in single:
                if w is self.reader.body and keys == "<Control>a":
                    continue                  # that picks the words of the message
                shortcut(w, keys, run, scope=Gtk.ShortcutScope.LOCAL, capture=capture)

    def _toggle_folders(self):
        self.split.set_show_sidebar(not self.split.get_show_sidebar())

    def _toggle_star(self):
        items = self.msglist.picked()
        keys = self.keys_now()
        rows = [self.app.store.message(*k) for k in keys]
        on = any(r and r["flagged"] for r in rows) if len(items) < 2 else all(it.row["flagged"] for it in items)
        self.do("unstar" if on else "star")

    def _step(self, by):
        items = self.msglist.picked()
        self.msglist.select_index(self.msglist.index_of(items[0].key) + by if items else 0)

    def escape(self):
        if self.reader.stop_finding():
            return
        if self.msglist.picking():
            self.msglist.stop_picking()
        elif self.one_pane and self._reading:
            self.back_to_list()
        elif self.listpane.words:
            self.stop_search()

    # ------------------------------------------------------------ narrow windows
    def _narrow_windows(self):
        def point(width, one):
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(f"max-width: {width}sp"))
            bp.add_setter(self.split, "collapsed", True)
            if one:
                bp.connect("apply", lambda *_: self._set_one_pane(True))
                bp.connect("unapply", lambda *_: self._set_one_pane(False))
            self.add_breakpoint(bp)
        point(920, False)
        point(660, True)

    def _set_one_pane(self, on):
        self.one_pane = on
        for b in self.worded:
            b.face.words.set_visible(not on)
        self.brand.set_visible(not on)
        self.reader.b_back.set_visible(on)
        self._arrange()

    def _arrange(self):
        if self.one_pane:
            picking = self.msglist.picking()
            show = self._reading and not picking
            self.listpane.set_visible(not show)
            self.reader.set_visible(show)
        else:
            self.listpane.set_visible(True)
            self.reader.set_visible(True)
        self.listpane.pick_tools.set_visible(self.one_pane and self.msglist.picking())

    def back_to_list(self):
        if self.one_pane and self._reading:
            self._reading = False
            self.open_key_now = None
            self.reader.clear()
            self.msglist.unselect()
            self._arrange()
            self.msglist.view.grab_focus()

    def _edges(self):
        """The list starts right next to the folders, or a little from the edge when they're hidden."""
        beside = self.split.get_show_sidebar() and not self.split.get_collapsed()
        self.paned.set_margin_start(0 if beside else 10)
        side = self.split.get_sidebar()
        (side.remove_css_class if not self.split.get_collapsed() else side.add_css_class)("over")

    # ------------------------------------------------------------ first start
    def _welcome(self):
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar(show_title=False))
        words = "All your mailboxes in one calm place. Your mail goes straight between this computer and your mail provider, and nowhere else."
        first = tool("plus", "Add your first mailbox", None, self.add_account, css=("primary", "pill"), size=20)
        buttons = [first]
        if not WINDOWS:
            from . import evolution_import
            try:
                evo = evolution_import.find()
            except Exception as e:
                print("evolution:", e)
                evo = None
            if evo and evo.accounts:
                words += "\n\nI found Evolution on this computer, so you can bring everything over."
                buttons.append(tool("import", "Bring my mail over from Evolution",
                                    "Your mailboxes, rules and signatures. Evolution stays as it is.", self.import_evolution,
                                    css=("soft-button", "pill"), size=20))
        page = Page(title="Welcome to DadsFam Mail", words=words, top=AnimatedLogo(size=132), buttons=buttons)
        page.title.add_css_class("huge-title")
        page.words.set_max_width_chars(52)
        tv.set_content(page)
        return tv

    def _on_first_map(self, *_):
        self.disconnect(self._first_map)
        GLib.idle_add(self._fit_on_screen)
        from .whatsnew import maybe_show
        GLib.timeout_add(900, maybe_show, self)
        GLib.timeout_add(1400, self._unfinished)
        self.updates.start()
        GLib.timeout_add_seconds(6, self._check_existing_junk)
        GLib.timeout_add_seconds(25, self._teach_filter)

    def _unfinished(self):
        """Messages that were still being written when the app stopped without warning."""
        rows = self.app.service.unfinished()
        if rows and not self.app.writing:
            from .compose import ComposeWindow

            def reopen():
                for d in rows[:5]:
                    ComposeWindow(self.app, again={"draft": d}).present()
            toast = self.toast("I kept the message you were writing" if len(rows) == 1 else
                               f"I kept the {len(rows)} messages you were writing", "Open it" if len(rows) == 1 else "Open them",
                               reopen, timeout=0)
            toast.connect("dismissed", lambda *_: None)
        return False

    def _check_existing_junk(self):
        """Mark junk that's already in each Inbox (nothing is moved)."""
        for a in self.app.config.accounts:
            if a.enabled:
                self.app.service.check_spam_now(a.id, initial=True)
        return False

    def _teach_filter(self):
        """The first time, let your own junk filter learn from your Junk folders."""
        cfg = self.app.config
        if cfg.get("spam_check"):
            seeded = set(cfg.get("spam_seeded") or [])
            for a in cfg.accounts:
                if a.enabled and a.id not in seeded:
                    def done(_res, err, aid=a.id):
                        if not err:
                            cfg.set("spam_seeded", sorted(set(cfg.get("spam_seeded") or []) | {aid}))
                    self.app.service.seed_spam_filter(a.id, callback=done)
        return False

    # ------------------------------------------------------------ mailboxes came, went or changed
    def on_accounts_changed(self, select_account=None, refresh_prefs_lists=True, first=False):
        accounts = [a for a in self.app.config.accounts if a.enabled]
        if self.app.config.accounts:
            self.pages.set_visible_child_name("mail")
        else:
            if self.welcome is None:
                self.welcome = self._welcome()
                self.pages.add_named(self.welcome, "welcome")
            self.pages.set_visible_child_name("welcome")
        view = self.listpane.view
        if select_account:
            view = ("folder", select_account, "INBOX")
        if view[0] == "folder" and (not self.app.config.account(view[1]) or not self.app.config.account(view[1]).enabled):
            view = ("unified", "", "")
        if len(accounts) == 1 and view[0] == "unified":
            view = ("folder", accounts[0].id, "INBOX")
        if len(accounts) > 1 and view == ("folder", accounts[0].id, "INBOX") and select_account is None and not self._user_picked:
            view = ("unified", "", "")
        self.sidebar.current = view
        self.sidebar.rebuild()
        self._on_status(None)
        self.listpane.view = view
        self._tell_engine(view)
        if first:
            # the window comes up first and the list fills in right after, so opening the app isn't a blank wait
            self._fill = GLib.idle_add(self._fill_first)
        else:
            self._fill_first()
        if self.dialog is not None and hasattr(self.dialog, "on_accounts_changed"):
            self.dialog.on_accounts_changed(lists=refresh_prefs_lists)

    def _fill_first(self):
        self._fill = 0
        self.listpane.reload_now(top=True)
        return False

    def _on_folders(self, account_id):
        self.sidebar.folders_changed(account_id)
        self.app.update_badge()

    def _on_messages(self, account_id, _path):
        key = self.open_key_now
        if key and key[0] == account_id and self.reader.key == key:
            if self.app.store.message(*key) is None and self.reader.pm is not None:
                return                   # it left (another device did that); what you're reading stays on screen
            self.reader.update_conversation(self.app.conversation(key))
            self.reader.refresh_buttons()

    def _on_status(self, _account_id):
        svc = self.app.service
        bad = [(a, svc.state(a.id)) for a in self.app.config.accounts if a.enabled]
        bad = [(a, s) for a, s in bad if s[0] == "error"]
        if bad:
            a, s = bad[0]
            self._needs_help = a.id
            self.help_bar.set_use_markup(False)
            self.help_bar.set_title(f"{a.title}: {s[1]}")
        self.help_bar.set_revealed(bool(bad))
        self.sidebar.status_changed()
        busy(self.b_check, svc.working() and self._checking)
        if not svc.working():
            self._checking = False

    _checking = False

    def checking(self):
        """Somebody asked for a check: show that it's happening."""
        self._checking = True
        busy(self.b_check, True)
        self.status.asked()
        GLib.timeout_add(900, lambda: (self._on_status(None), False)[1])

    def _on_renamed(self, account_id, old, new):
        moved = self.sidebar.folder_renamed(account_id, old, new)
        if self.listpane.view[:2] == ("folder", account_id):
            self.listpane.view = ("folder", account_id, moved(self.listpane.view[2]))
            self._tell_engine(self.listpane.view)
        if self.open_key_now and self.open_key_now[0] == account_id:
            self.open_key_now = (account_id, moved(self.open_key_now[1]), self.open_key_now[2])
            self.reader.key = self.open_key_now
        self.sidebar.rebuild()
        self.listpane.reload_now()

    def title_changed(self, _place, _unread):
        n = self.app.store.unread_count(self.app.inbox_pairs())
        self.set_title(f"{APP_NAME} ({n} unread)" if n else APP_NAME)

    # ------------------------------------------------------------ folders
    def _tell_engine(self, view):
        kind, aid, path = view
        if kind == "folder":
            self.app.service.open_this(aid, path)
        else:
            self.app.service.open_folder = None

    def _on_folder(self, _s, kind, aid, path):
        self._user_picked = True
        self.close_message()
        if self.search.get_text():
            self.listpane.words, self.listpane.found = "", None
            self.search.set_text("")
        self.listpane.show(kind, aid, path)
        self._tell_engine((kind, aid, path))
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)

    def show_folder(self, kind, aid="", path=""):
        self.sidebar.select(kind, aid, path)
        self._on_folder(None, kind, aid, path)

    def _on_dropped(self, _s, keys, aid, path):
        if any(k[0] != aid for k in keys):
            self.toast("Mail can only move between folders of the same mailbox")
        else:
            self.do("move", path, keys=keys)

    def make_folder(self, account_id, then=None):
        self.sidebar.make_folder(account_id, then=then)

    # ------------------------------------------------------------ searching
    def start_search(self):
        if self.one_pane and self._reading:
            self.back_to_list()
        self.search.grab_focus()
        self.search.select_region(0, -1)

    def look_for(self, words):
        self.present()
        self.search.set_text(words)
        self.listpane.search(words, now=True)

    def stop_search(self):
        if self.search.get_text():
            self.search.set_text("")
        self.listpane.stop_search()
        self.msglist.view.grab_focus()

    def _from_search(self, _c, key, _code, _state):
        """Arrow down goes from the search box into the results."""
        if key == Gdk.KEY_Down and len(self.msglist):
            self.msglist.select_index(0, focus=True)
            return True
        return False

    # ------------------------------------------------------------ opening messages
    def open_item(self, item):
        self.open_key(item.key)

    def open_key(self, key, from_list=True, again=False):
        if key == self.open_key_now and not again and self.reader.pm is not None and self.reader.key == key:
            return
        app, svc = self.app, self.app.service
        self.open_key_now = key
        self._reading = True
        self._arrange()
        item = self.msglist.item_for(key) if from_list else None
        row = app.store.message(*key) or (item.row if item else None)
        self.reader.expect(key, row, app.conversation(key))

        def got(pm, err):
            if key != self.open_key_now:
                return
            if err:
                self.reader.failed(key, err)
                return
            self.reader.show(key, pm)
            self.opened(item.keys if item else [key], lambda: self.open_key_now == key)
            self._ready_next(key)
        svc.open_message(*key, got, progress=lambda a, b: self.reader.progress(key, a, b))

    def _ready_next(self, key):
        """Have the messages above and below ready, so going through your mail feels instant."""
        i, n = self.msglist.index_of(key), len(self.msglist)
        if i >= 0 and self.app.config.get("download_ahead"):
            self.app.service.fetch_ahead([self.msglist.model.get_item(j).key for j in (i + 1, i + 2, i - 1) if 0 <= j < n])

    def close_message(self):
        self.open_key_now = None
        self._reading = False
        self.msglist.unselect()
        self.reader.clear()
        self._arrange()

    def select_key(self, key):
        """Show one message, from a notification for instance."""
        aid, path, _uid = key
        if self.listpane.words:
            self.stop_search()
        if not self.listpane.includes(aid, path):
            self.show_folder("folder", aid, path)
        else:
            self.listpane.reload_now()
        i = self.msglist.index_of(key)
        if i >= 0:
            self.msglist.select_index(i)
        if self.open_key_now != key:
            self.open_key(key, from_list=i >= 0)

    def pop_out(self, key):
        from .msgwindow import MessageWindow
        w = MessageWindow(self.app, key)
        w.present()
        return w

    # ------------------------------------------------------------ what doing.py needs
    def keys_now(self):
        """The messages a button is about: the picked ones, or the open conversation."""
        if self.msglist.picking():
            return [k for it in self.msglist.picked() for k in it.keys]
        key = self.open_key_now
        if not key:
            return [k for it in self.msglist.picked() for k in it.keys]
        item = self.msglist.item_for(key)
        return list(item.keys) if item is not None else [key]

    def newest(self, keys):
        if self.msglist.picking():
            return [it.key for it in self.msglist.picked()]
        return super().newest(keys)

    def stop_picking(self):
        self.msglist.stop_picking()

    def gone(self, keys):
        """Messages left this list: on to the next one."""
        keys = set(keys)
        places = [i for i in (self.msglist.index_of(k) for k in keys) if i >= 0]
        picking, was_open = self.msglist.picking(), self.open_key_now in keys
        if picking:
            self.msglist.stop_picking(tell=False)
            self.listpane.head.set_visible_child_name("usual")
        if picking or was_open:
            self.open_key_now = None
        self.listpane.took(keys)
        self.listpane.reload_now()
        if was_open and not picking and places and len(self.msglist) and not self.one_pane and self.app.config.get("after_delete") != "list":
            self.msglist.select_index(min(min(places), len(self.msglist) - 1))
        elif picking or was_open:
            self.close_message()

    def marked(self, keys):
        for k in keys:
            row = self.app.store.message(*k)
            it = self.msglist.item_for(k)
            if row and it is not None:
                rows = [self.app.store.message(*x) for x in it.keys] if it.count > 1 else [row]
                rows = [r for r in rows if r]
                self.msglist.change(k, seen=int(all(r["seen"] for r in rows)), flagged=int(any(r["flagged"] for r in rows)))
        self.reader.refresh_buttons()

    def several(self, items, keys):
        """Called while several messages are being picked (None: not any more)."""
        self._arrange()
        if items is None:
            if not self.open_key_now:
                self.reader.clear()
            return
        self.open_key_now = None
        self.reader.show_several(len(items), keys)

    def quick(self, item, what):
        """The little buttons on a row."""
        if what == "read":
            self.app.service.mark(item.keys if not item.row["seen"] else [item.key], "seen", not item.row["seen"])
            self.marked([item.key])
        elif what == "star":
            on = not item.row["flagged"]
            self.app.service.mark([item.key] if on else item.keys, "flagged", on)
            self.marked([item.key])
        else:
            self.do(what, keys=item.keys)

    def row_menu(self, item, widget, x, y):
        many = self.msglist.picking() and len(self.msglist.picked()) > 1
        r, special = item.row, self.special(item.key)
        junk, draft, sent = special == "junk", special == "drafts", special == "sent"
        n = len(self.msglist.picked())
        keys = self.keys_now()

        def soon(what):
            """The message may still be on its way here."""
            tries = [0]

            def look():
                tries[0] += 1
                if self.reader.pm is not None and self.reader.key == item.key:
                    self.do(what)
                    return False
                return tries[0] < 100 and self.open_key_now == item.key
            if look():
                GLib.timeout_add(100, look)
        first = [] if many else [Item("Keep writing", "pencil", lambda: soon("draft"))] if draft else [
            Item("Reply", "reply", lambda: soon("reply"), keys="Ctrl+R"), Item("Reply all", "reply-all", lambda: soon("reply_all")),
            Item("Forward", "pass-on", lambda: soon("forward"), keys="Ctrl+L"),
            Item("Use it again", "copy", lambda: soon("again")) if sent else None]
        marks = [Item("Mark as unread" if r["seen"] else "Mark as read", "mail" if r["seen"] else "mail-open",
                      lambda: self.do("unread" if r["seen"] else "read"), keys="U" if r["seen"] else ""),
                 Item("Take the star off" if r["flagged"] else "Star", "star-solid" if r["flagged"] else "star", self._toggle_star, keys="S")]
        if not many and not draft and not sent:
            marks.append(Item("Remind me later", "alarm", more=lambda: self.reader._later_menu()))
        away = [Item("Archive", "archive", lambda: self.do("archive"), keys="A") if special != "archive" else None,
                Item("Move to a folder", "folder-move", more=lambda: self.reader._move_menu())
                if len({k[0] for k in keys}) == 1 else None,
                Item("Not junk", "check-circle", lambda: self.do("not_junk")) if junk else
                Item("Junk", "block", lambda: self.do("junk"), keys="!") if not draft and not sent else None,
                Item("Delete", "trash", lambda: self.do("delete"), keys="Del", danger=True)]
        rest = [Item("Open in its own window", "split", lambda: self.pop_out(item.key)) if not many else None,
                Item("Save as a file…" if not many else "Save as files…", "save", lambda: self.do("save"))]
        Menu([[f"{n} picked"] + marks if many else first, [] if many else marks, away, rest], width=262).open_at(widget, x, y)

    def _on_spam_moved(self, account_id, row, ticket=None):
        if self.open_key_now == (account_id, "INBOX", row["uid"]):
            self.close_message()
        who = row["from_name"] or row["from_addr"] or "somebody"

        def undo():
            self.app.service.undo(ticket, lambda _r, err: self.toast(str(err) if err else "Back in your Inbox"))
        self.toast(f"Junk from {who} moved to Junk", "Undo" if ticket else None, undo, timeout=8)

    # ------------------------------------------------------------ other windows and dialogs
    def compose(self, mailto=None, **kw):
        if not self.app.config.accounts:
            self.add_account()
            return None
        from .compose import ComposeWindow
        kind, aid, _p = self.listpane.view
        cfg = self.app.config
        w = ComposeWindow(self.app, account=cfg.account(aid if kind == "folder" else cfg.get("default_from")), mailto=mailto, **kw)
        w.present()
        return w

    def settings(self, page=None):
        from .preferences import Settings
        if self.dialog is not None:
            if page:
                self.dialog.open_page(page)
            return self.dialog
        self.dialog = d = Settings(self.app, page)

        def closed(*_):
            self.dialog = None
        d.connect("closed", closed)
        d.present(self)
        return d

    def add_account(self, on_done=None):
        from .account_dialog import AccountDialog
        AccountDialog(self.app, None, on_done).present(self.get_visible_dialog() or self)

    def edit_account(self, account_id, on_done=None, page=None, parent=None):
        from .account_dialog import AccountDialog
        account = self.app.config.account(account_id)
        if account:
            AccountDialog(self.app, account, on_done, page=page).present(parent or self.get_visible_dialog() or self)

    def import_evolution(self):
        from .evolution_ui import EvolutionImportDialog
        EvolutionImportDialog(self.app).present(self.get_visible_dialog() or self)

    def whats_new(self):
        from .whatsnew import show_whats_new
        show_whats_new(self)

    # ------------------------------------------------------------ how it looks
    def look_changed(self):
        """Something about the look changed in Settings (or day turned into night)."""
        cfg = self.app.config
        MessageList.set_look(cfg.get("show_previews"), cfg.get("show_avatars"), cfg.get("density") == "compact", cfg.get("show_groups"))
        self.msglist.restyle()
        self.reader.look_changed()
        below = cfg.get("reading_pane") == "below"
        want = Gtk.Orientation.VERTICAL if below else Gtk.Orientation.HORIZONTAL
        self.listpane.set_size_request(290, 170 if below else -1)
        self.reader.set_size_request(300, 190 if below else -1)
        if self.paned.get_orientation() != want:
            was, self._restoring = self._restoring, True
            self.paned.set_orientation(want)
            self.paned.set_position(int(cfg.get("paned_position_below") or 320) if below else int(cfg.get("paned_position") or 440))
            self._restoring = was

    # ------------------------------------------------------------ where things are on screen
    def folders_width(self):
        return int(self.split.get_max_sidebar_width())

    def _set_folders_width(self, px):
        px = max(FOLDERS_MIN, min(FOLDERS_MAX, int(px)))
        self.split.set_min_sidebar_width(min(px, self.split.get_max_sidebar_width()))
        self.split.set_max_sidebar_width(px)
        self.split.set_min_sidebar_width(px)

    # The widths can only be put back once the window has its real size. A window that opens maximised is first laid
    # out at its normal size, and a pane can't be wider than the window it's in, so a wide list was squeezed to fit
    # and that squeezed width was then saved. (a 1.4.0 bug)
    def _restore_panes_later(self):
        cfg = self.app.config
        self._want = (int(cfg.get("sidebar_width") or 270), int(cfg.get("paned_position") or 440),
                      int(cfg.get("paned_position_below") or 320))
        self._set_folders_width(self._want[0])
        self._frames, self._last_size = 0, None
        self._restoring = True
        self.add_tick_callback(self._restore_tick)

    def _restore_tick(self, *_):
        """For two seconds, put the saved sizes back each time the window changes size (Windows and some desktops
        show the window at its normal size first). Nothing is saved meanwhile."""
        self._frames += 1
        size = (self.get_width(), self.get_height())
        if size[0] > 0 and size != self._last_size:
            self._last_size = size
            self._put_panes()
        if self._frames < 120:
            return True
        self._put_panes()
        self._want = None
        GLib.timeout_add(400, lambda: (setattr(self, "_restoring", False), False)[1])
        return False

    def _put_panes(self):
        side, across, below = self._want
        self._set_folders_width(side)
        self.paned.set_position(max(170, below) if self.paned.get_orientation() == Gtk.Orientation.VERTICAL else max(290, across))

    def _layout_changed(self, *_):
        if self._restoring or not self.get_mapped():
            return
        if self._layout_save:
            GLib.source_remove(self._layout_save)
        self._layout_save = GLib.timeout_add(700, self.save_layout)

    def save_layout(self):
        """Saved while you drag, not only when the window closes, which a crash or a shutdown may skip."""
        if self._layout_save:
            GLib.source_remove(self._layout_save)
        self._layout_save = 0
        cfg, maxed = self.app.config, self.is_maximized()
        st = cfg.settings
        st["window_maximized"] = maxed
        w, h = self.get_default_size()
        if not maxed and w > 0 and h > 0:
            st["window_width"], st["window_height"] = w, h
        if not self._restoring and not self.one_pane:
            if self.paned.get_orientation() == Gtk.Orientation.VERTICAL:
                st["paned_position_below"] = self.paned.get_position()
            else:
                st["paned_position"] = self.paned.get_position()
            st["sidebar_width"] = self.folders_width()
        if WINDOWS and not maxed:
            try:
                from .winsupport import winpos
                pos = winpos.get_position(self)
                if pos:
                    st["window_x"], st["window_y"] = pos
            except Exception as e:
                print("window position:", e)
        try:
            cfg.save()
        except OSError as e:
            print("save layout:", e)
        return False

    def _fit_on_screen(self):
        """Never open bigger than the screen, or (on Windows) partly off it."""
        try:
            surf = self.get_surface()
            mon = Gdk.Display.get_default().get_monitor_at_surface(surf) if surf else None
            if mon and not self.is_maximized():
                g = mon.get_geometry()
                w, h = self.get_default_size()
                nw, nh = min(w, max(400, g.width - 24)), min(h, max(420, g.height - 72))
                if (nw, nh) != (w, h):
                    self.set_default_size(nw, nh)
        except Exception as e:
            print("fit on screen:", e)
        if WINDOWS:
            try:
                from .winsupport import winpos
                cfg = self.app.config
                if not self.is_maximized() and not cfg.get("window_maximized"):
                    winpos.restore_position(self, cfg.get("window_x"), cfg.get("window_y"))

                def check_edges():
                    try:
                        winpos.fix_offscreen_maximised(self)
                    except Exception as e:
                        print("window edges:", e)
                    return False
                GLib.timeout_add(1500, check_edges)
            except Exception as e:
                print("window position:", e)
        return False

    def _on_close(self, *_):
        self.save_layout()
        if self.app.config.get("run_in_background") and self.app.config.accounts and not self.app.quitting:
            self.set_visible(False)
            self.app.background_note()
            return True
        return False
