"""The main window: folders | messages | reader."""
from gi.repository import Adw, Gio, GLib, GObject, Gtk, Gdk

from . import APP_NAME, WINDOWS
from .compose import ComposeWindow
from .msglist import MessageList, parse_drag
from .reader import Reader
from .sidebar import FOLDER_NAMES, Sidebar
from .msgwindow import big_button, ribbon_box
from .widgets import RibbonRow, stack_words
from .ui_util import esc, label


# messages shown at first; scrolling down shows the next lot from this computer, then asks the server
PAGE = 400

class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        cfg = app.config
        super().__init__(application=app, title=APP_NAME,
                         default_width=max(640, int(cfg.get("window_width") or 1280)),
                         default_height=max(480, int(cfg.get("window_height") or 820)),
                         width_request=640, height_request=480)
        if cfg.get("window_maximized"):
            self.maximize()
        self.app = app
        self.view = ("unified", "", "")
        from .zoom import attach as _zoom
        _zoom(self, app)
        self.search_text = ""
        self.server_hits = None
        self.open_key_now = None

        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        self.main_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.toasts.set_child(self.main_stack)
        self.main_stack.add_named(self._welcome(), "welcome")

        # sidebar (in a pane you can drag wider, like the message list)
        self.outer = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, shrink_start_child=False,
                               shrink_end_child=False, resize_start_child=False, wide_handle=False)
        self.outer.add_css_class("folders-pane")
        self.outer.add_css_class("side-split")
        side_tv = Adw.ToolbarView()
        side_tv.add_css_class("sidebar-pane")
        self.side_tv = side_tv
        side_hb = Adw.HeaderBar(show_end_title_buttons=False)
        brand = Gtk.Box(spacing=8)
        from .logo import AnimatedLogo
        brand.append(AnimatedLogo(size=26, float_px=0, glow=False))
        brand.append(label(APP_NAME, css=("brand-title",)))
        side_hb.set_title_widget(brand)
        mb = Gtk.MenuButton(tooltip_text="Rules, spam, settings and more")
        mb.set_child(Adw.ButtonContent(icon_name="open-menu-symbolic", label="Menu"))
        mb.add_css_class("menu-button")
        mb.set_popover(self._main_menu())
        self.menu_btn = mb
        side_hb.pack_end(mb)
        side_tv.add_top_bar(side_hb)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        compose = Gtk.Button(margin_start=12, margin_end=12, margin_top=6, margin_bottom=4)
        compose.set_child(Adw.ButtonContent(icon_name="document-edit-symbolic", label="Write a message"))
        compose.add_css_class("compose-button")
        compose.set_action_name("app.compose")
        compose.set_tooltip_text("New message (Ctrl+N)")
        side.append(compose)
        sc = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.sidebar = Sidebar(app)
        self.sidebar.add_css_class("folder-list")
        self.sidebar.connect("selected", self._on_folder)
        self.sidebar.connect("fix-account", lambda s, aid: self.edit_account(aid))
        sc.set_child(self.sidebar)
        side.append(sc)
        side_tv.set_content(side)
        add_box = Gtk.Box(margin_start=8, margin_end=8, margin_bottom=8, margin_top=4, spacing=4)
        add_btn = Gtk.Button(hexpand=True)
        add_btn.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add a mailbox"))
        add_btn.add_css_class("flat")
        add_btn.set_action_name("app.add-account")
        add_box.append(add_btn)
        set_btn = Gtk.Button(tooltip_text="Settings")
        set_btn.set_child(Adw.ButtonContent(icon_name="emblem-system-symbolic", label="Settings"))
        set_btn.add_css_class("flat")
        set_btn.set_action_name("app.preferences")
        add_box.append(set_btn)
        side_tv.add_bottom_bar(add_box)
        side_tv.set_size_request(190, -1)
        self.outer.set_start_child(side_tv)
        self.outer.set_position(max(190, min(520, int(cfg.get("sidebar_width") or 270))))

        # list
        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, shrink_start_child=False,
                               shrink_end_child=False, resize_start_child=False)
        self.paned.set_position(int(cfg.get("paned_position") or 440))
        list_tv = Adw.ToolbarView()
        list_hb = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        self.side_toggle = Gtk.ToggleButton(tooltip_text="Show or hide the folders (F9)", active=True)
        self.side_toggle.set_child(Adw.ButtonContent(icon_name="sidebar-show-symbolic", label="Folders",
                                                     can_shrink=True))
        self.side_toggle.bind_property("active", side_tv, "visible",
                                       GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE)
        list_hb.pack_start(self.side_toggle)
        self.list_title = Adw.WindowTitle(title="All inboxes")
        self.list_title.add_css_class("list-title")
        list_hb.set_title_widget(self.list_title)
        # Check mail sits top right, always in the same place
        self.refresh_btn = Gtk.Button(tooltip_text="Check for new mail now (F5)", valign=Gtk.Align.CENTER)
        self.refresh_btn.set_child(Adw.ButtonContent(icon_name="view-refresh-symbolic", label="Check mail",
                                                     can_shrink=True))
        self.refresh_btn.add_css_class("check-mail-button")
        self.refresh_btn.set_action_name("app.refresh")
        self.refresh_spin = Gtk.Spinner(margin_start=10, margin_end=10)
        self.refresh_spin.set_visible(False)
        self.refresh_spin.connect("notify::spinning", lambda sp, *_: sp.set_visible(sp.get_spinning()))
        list_hb.pack_end(self.refresh_btn)
        list_hb.pack_end(self.refresh_spin)
        list_tv.add_top_bar(list_hb)

        # a search box that's always there: click and type
        self.search_entry = Gtk.SearchEntry(placeholder_text="Search your mail", hexpand=True)
        self.search_entry.set_tooltip_text("Type to search. Press Enter to search the server too (Ctrl+F)")
        self.search_entry.add_css_class("big-search")
        self.search_entry.connect("search-changed", self._on_search)
        self.search_entry.connect("activate", self._on_search_server)
        self.search_entry.connect("stop-search", lambda *_: self._stop_search())
        # older code and keyboard shortcuts turn searching on and off with this
        self.search_toggle = Gtk.ToggleButton()
        self.search_toggle.connect("toggled", self._search_toggled)
        search_row = Gtk.Box(spacing=6, margin_start=10, margin_end=8, margin_top=6, margin_bottom=2)
        search_row.append(self.search_entry)
        list_tv.add_top_bar(search_row)

        # a row of chips: which mail to show
        tools = Gtk.Box(spacing=6, margin_start=10, margin_end=10, margin_top=4, margin_bottom=6)
        tools.add_css_class("filter-chips")
        chips = Gtk.Box(spacing=4, hexpand=True)
        self.filter_buttons = {}
        self.list_filter = self.app.config.get("list_filter") or "all"
        group = None
        for key_, text, tip in (("all", "All", "Show all mail"), ("unread", "Unread", "Only mail you haven't read"),
                                ("starred", "Starred", "Only mail you starred"),
                                ("attach", "Files", "Only mail with attachments")):
            b = Gtk.ToggleButton(label=text, tooltip_text=tip)
            b.add_css_class("filter-chip")
            if group:
                b.set_group(group)
            else:
                group = b
            b.connect("toggled", self._on_filter, key_)
            self.filter_buttons[key_] = b
            chips.append(b)
        self.filter_buttons.get(self.list_filter, self.filter_buttons["all"]).set_active(True)
        csc = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                 hexpand=True)
        csc.set_child(chips)
        tools.append(csc)
        lbar = RibbonRow(spacing=2, valign=Gtk.Align.CENTER)
        lbar.add_css_class("list-tools")
        self.select_btn = big_button("edit-select-all-symbolic", "Select", "Tick several messages (Ctrl+A picks all)")
        self.select_btn.set_action_name("win.select-all")
        lbar.append(self.select_btn)
        self.allread_btn = big_button("mail-read-symbolic", "All read", "Mark everything in this list as read")
        self.allread_btn.set_action_name("win.mark-all-read")
        lbar.append(self.allread_btn)
        search_row.append(lbar)       # next to the search box, so the chips get their own row
        list_tv.add_top_bar(tools)
        self.acct_banner = Adw.Banner(button_label="Fix")
        if hasattr(self.acct_banner, "set_use_markup"):
            self.acct_banner.set_use_markup(True)
        self.acct_banner.connect("button-clicked", lambda *_: self.edit_account(self._banner_account))
        self._banner_account = None
        list_tv.add_top_bar(self.acct_banner)
        from .updater import Updates
        self.updates = Updates(self)
        list_tv.add_top_bar(self.updates.banner)

        self.list_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.msglist = MessageList()
        self.msglist.connect("open", lambda l, item: self.open_key(item.key))
        self.msglist.connect("pop-out", lambda l, item: self.pop_out(item.key))
        self.msglist.connect("reached-end", self._load_older)
        self.msglist.connect("context", self._context_menu)
        self.msglist.connect("multi", self._on_multi)
        self.msglist.connect("quick", self._on_quick)
        self.list_stack.add_named(self.msglist, "list")
        self.empty_list = Adw.StatusPage(icon_name="dfm-inbox-symbolic", title="Nothing here",
                                         description="No messages in this folder.")
        self.empty_list.add_css_class("compact")
        self.list_stack.add_named(self.empty_list, "empty")
        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, spacing=12)
        sp = Gtk.Spinner(width_request=32, height_request=32, halign=Gtk.Align.CENTER)
        sp.start()
        loading.append(sp)
        loading.append(label("Fetching your mail…", css=("dim-label",), xalign=0.5))
        self.list_stack.add_named(loading, "loading")
        list_tv.set_content(self.list_stack)
        self.paned.set_start_child(list_tv)
        list_tv.set_size_request(280, -1)
        self.list_tv = list_tv

        # reader, with a row of big labelled buttons
        read_tv = Adw.ToolbarView()
        read_hb = Adw.HeaderBar(show_start_title_buttons=False)
        self.read_title = Adw.WindowTitle(title="")
        read_hb.set_title_widget(self.read_title)
        self.edit_draft_btn = Gtk.Button(label="Edit draft")
        self.edit_draft_btn.add_css_class("suggested-action")
        self.edit_draft_btn.set_action_name("win.edit-draft")
        self.edit_draft_btn.set_visible(False)
        read_hb.pack_start(self.edit_draft_btn)
        read_tv.add_top_bar(read_hb)
        self.actions_box = ribbon_box(margin_top=2, margin_bottom=6)
        self.actions_box.add_css_class("ribbon")
        # in a narrow reading pane, the less-used buttons move into More so the words can stay
        self.actions_box.WORD_DROP_RANK = 2

        def act(icon, text, tip, action, css=None):
            b = stack_words(big_button(icon, text, tip, css))
            b.set_action_name(action)
            self.actions_box.append(b)
            return b

        def sep():
            self.actions_box.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_start=4,
                                                  margin_end=4))
        act("mail-reply-sender-symbolic", "Reply", "Reply to the sender (Ctrl+R)", "win.reply")
        rank = RibbonRow.set_rank
        rank(act("mail-reply-all-symbolic", "Reply all", "Reply to everyone (Ctrl+Shift+R)", "win.reply-all"), 3)
        rank(act("mail-forward-symbolic", "Forward", "Forward to someone else (Ctrl+L)", "win.forward"), 2)
        sep()
        act("dfm-archive-symbolic", "Archive", "Put it away in the Archive (A)", "win.archive")
        act("user-trash-symbolic", "Delete", "Move it to the Trash (Delete)", "win.delete")
        self.spam_btn = act("dfm-spam-symbolic", "Junk", "Report spam or a scam and move it to Junk (!)", "win.spam")
        self.notspam_btn = act("emblem-ok-symbolic", "Not junk", "It's real mail: move it back to the Inbox",
                               "win.not-spam")
        self.move_btn = Gtk.MenuButton(tooltip_text="Move it to another folder")
        self.move_btn.set_child(Adw.ButtonContent(icon_name="folder-symbolic", label="Move"))
        self.move_btn.add_css_class("ribbon-button")
        stack_words(self.move_btn)
        # the folder list is read when the menu opens, not on every click in the list
        self._move_for = None
        self.move_btn.set_create_popup_func(self._fill_move_menu)
        self.actions_box.append(self.move_btn)
        rank(self.spam_btn, 4); rank(self.notspam_btn, 4); rank(self.move_btn, 1)
        sep()
        self.unread_btn = act("mail-unread-symbolic", "Mark unread", "Mark it as unread (U)", "win.mark-unread")
        self.star_btn = act("non-starred-symbolic", "Star", "Star it so it's easy to find (S)", "win.star")
        self.save_email_btn = act("document-save-symbolic", "Save", "Save it as a PDF or email file (Ctrl+S)",
                                  "win.save-email")
        rank(self.save_email_btn, 3)
        sep()
        rules_menu = Gio.Menu()
        rules_menu.append("Make a rule for mail like this…", "win.rule-from")
        rules_menu.append("Block this sender", "win.block")
        rules_menu.append("Manage my rules", "win.manage-rules")
        self.rules_btn = Gtk.MenuButton(menu_model=rules_menu, tooltip_text="Sort mail like this automatically")
        self.rules_btn.set_child(Adw.ButtonContent(icon_name="dfm-filter-symbolic", label="Rules"))
        self.rules_btn.add_css_class("ribbon-button")
        stack_words(self.rules_btn)
        self.actions_box.append(self.rules_btn)
        rank(self.unread_btn, 6); rank(self.star_btn, 5); rank(self.rules_btn, 7)
        more = Gio.Menu()
        overflow = Gio.Menu()          # buttons that don't fit in a narrow reading pane come here
        more.append_section(None, overflow)
        s0 = Gio.Menu()
        s0.append("Open in its own window", "win.pop-out")
        s0.append("Save as a file…", "win.save-email")
        s0.append("Print…", "win.print")
        s0.append("Show original message", "win.view-source")
        more.append_section(None, s0)
        self.more_btn = Gtk.MenuButton(menu_model=more, tooltip_text="More things you can do")
        self.more_btn.set_child(Adw.ButtonContent(icon_name="view-more-symbolic", label="More"))
        self.more_btn.add_css_class("ribbon-button")
        stack_words(self.more_btn)
        self.actions_box.append(self.more_btn)
        self.actions_box.set_overflow_menu(self.more_btn, overflow)
        read_tv.add_top_bar(self.actions_box)
        self.reader = Reader(app)
        self.reader.connect("mailto", lambda r, uri: self.compose(mailto=uri))
        self.reader.connect("remote-allowed", self._remote_allowed)
        self.reader.connect("open-other", lambda r, key: self.open_key(key, keep_list=True))
        self.reader.connect("bulk", self._on_bulk)
        self.reader.connect("spam-action", self._on_spam_action)
        read_tv.set_content(self.reader)
        self.paned.set_end_child(read_tv)
        read_tv.set_size_request(300, -1)
        self.read_tv = read_tv
        self.outer.set_end_child(self.paned)
        self.main_stack.add_named(self.outer, "mail")

        self._narrow = False
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 860sp"))
        bp.add_setter(self.side_toggle, "active", False)
        bp.connect("apply", lambda *_: setattr(self, "_narrow", True))
        bp.connect("unapply", lambda *_: setattr(self, "_narrow", False))
        self.add_breakpoint(bp)

        self._install_actions()
        self.connect("close-request", self._on_close)
        # remember sizes as you drag them (not only when the window closes, which a crash,
        # a shutdown or Windows' own "close" may skip)
        self._layout_save = 0
        for obj, prop in ((self.outer, "position"), (self.paned, "position"), (self, "default-width"),
                          (self, "default-height"), (self, "maximized")):
            obj.connect(f"notify::{prop}", self._layout_changed)
        self.apply_reading_pane()
        self.msglist.apply_look(*MessageList.look.values())
        svc = app.service
        svc.on("folders", self._on_folders_changed)
        svc.on("messages", self._on_messages_changed)
        svc.on("status", self._on_status)
        svc.on("error", lambda aid, msg: self.toast(msg))
        svc.on("rules-ran", self._on_rules_ran)
        svc.on("spam-moved", self._on_spam_moved)
        self._reload_pending = False
        self.on_accounts_changed(first=True)

    # the main menu: big rows with a picture, a name and a line saying what each one does
    MENU = (
        ("Your mail", (
            ("list-add-symbolic", "Add a mailbox", "Gmail, Outlook, work mail and more", "app.add-account", "blue", ""),
            ("document-send-symbolic", "Bring over from Evolution", "Mailboxes, rules and signatures",
             "win.import-evolution", "orange", ""),
            ("dfm-filter-symbolic", "Rules", "Sort your mail into folders by itself", "win.manage-rules", "purple", ""),
            ("dfm-spam-symbolic", "Spam and DadsFam Shield", "Stop junk mail and scams", "win.spam-settings", "red", ""),
        )),
        ("DadsFam Mail", (
            ("emblem-system-symbolic", "Settings", "Alerts, look, privacy and updates", "app.preferences", "gray", "Ctrl+,"),
            ("software-update-available-symbolic", "Check for updates", "Get the newest version", "win.check-updates", "green", ""),
            ("starred-symbolic", "What's new", "See what changed in this version", "win.whats-new", "orange", ""),
            ("input-keyboard-symbolic", "Keyboard shortcuts", "Quicker ways to do things", "app.shortcuts", "teal", "Ctrl+?"),
            ("help-about-symbolic", "About DadsFam Mail", "Version, licence and website", "app.about", "pink", ""),
        )),
    )

    def _main_menu(self):
        pop = Gtk.Popover(has_arrow=False)
        pop.add_css_class("main-menu")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, width_request=340)
        self.menu_rows = {}

        def row(icon, title, sub, action, color, keys, css=()):
            b = Gtk.Button(action_name=action, tooltip_text=sub, halign=Gtk.Align.FILL, hexpand=True)
            b.add_css_class("flat")
            b.add_css_class("menu-row")
            for c in css:
                b.add_css_class(c)
            line = Gtk.Box(spacing=12, hexpand=True, halign=Gtk.Align.FILL)
            tile = Gtk.Box(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER)
            tile.add_css_class("menu-tile")
            tile.add_css_class(f"tile-{color}")
            tile.set_hexpand(False)
            tile.append(Gtk.Image(icon_name=icon, pixel_size=18, halign=Gtk.Align.CENTER,
                                  valign=Gtk.Align.CENTER, width_request=36, height_request=36))
            line.append(tile)
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True, valign=Gtk.Align.CENTER)
            for text, cls, ell in ((title, "menu-title", False), (sub, "menu-sub", True)):
                lab = label(text, css=(cls,), ellipsize=ell) if ell else label(text, css=(cls,))
                lab.set_xalign(0)
                lab.set_halign(Gtk.Align.START)
                words.append(lab)
            line.append(words)
            if keys:
                k = label(keys, css=("menu-keys",))
                k.set_valign(Gtk.Align.CENTER)
                line.append(k)
            b.set_child(line)
            b.connect("clicked", lambda *_: pop.popdown())
            self.menu_rows[title] = b
            box.append(b)

        for i, (head, items) in enumerate(self.MENU):
            if i:
                box.append(Gtk.Separator(margin_top=6, margin_bottom=2))
            hl = label(head.upper(), css=("menu-head",))
            hl.set_xalign(0)
            hl.set_halign(Gtk.Align.START)
            box.append(hl)
            for item in items:
                if item[3] == "win.import-evolution" and WINDOWS:
                    continue        # Evolution is a Linux mail app
                row(*item)
        box.append(Gtk.Separator(margin_top=6, margin_bottom=4))
        row("system-shutdown-symbolic", "Quit", "Close DadsFam Mail fully, no more mail checks", "app.quit",
            "dark", "Ctrl+Q", css=("menu-quit",))
        pop.set_child(box)
        return pop

    # welcome
    def _welcome(self):
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        sp = Adw.StatusPage(title="Welcome to DadsFam Mail",
                            description="All your mailboxes in one place. Private, fast and simple.\n"
                                        "Start by adding your first mailbox.")
        from .logo import AnimatedLogo
        icon = AnimatedLogo(size=128, margin_top=24)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, halign=Gtk.Align.CENTER)
        btn = Gtk.Button(halign=Gtk.Align.CENTER)
        btn.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add your first mailbox"))
        btn.add_css_class("big-pill")
        btn.add_css_class("gradient-pill")
        btn.set_action_name("app.add-account")
        box.append(btn)
        if not WINDOWS:
            from . import evolution_import
            try:
                evo = evolution_import.find()
            except Exception:
                evo = None
            if evo and evo.accounts:
                eb = Gtk.Button(halign=Gtk.Align.CENTER)
                eb.set_child(Adw.ButtonContent(icon_name="document-send-symbolic",
                                               label="Bring my mail over from Evolution"))
                eb.add_css_class("big-pill")
                eb.add_css_class("evo-pill")
                eb.set_action_name("win.import-evolution")
                eb.set_tooltip_text("Your mailboxes, rules and signatures from Evolution. Evolution stays as it is.")
                box.append(eb)
                sp.set_description("All your mailboxes in one place. Private, fast and simple.\n"
                                   "I found Evolution on this computer, so you can bring everything over.")
        sp.set_child(box)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, vexpand=True)
        outer.append(icon)
        outer.append(sp)
        tv.set_content(outer)
        return tv

    # actions
    def _install_actions(self):
        for name, fn in (("reply", lambda: self.reply("reply")), ("reply-all", lambda: self.reply("reply_all")),
                         ("forward", lambda: self.reply("forward")), ("archive", self.archive),
                         ("delete", self.delete), ("star", self.toggle_star), ("mark-unread", self.mark_unread),
                         ("mark-read", self.mark_read), ("edit-draft", self.edit_draft),
                         ("search", lambda: (self.search_toggle.set_active(True), self.search_entry.grab_focus())),
                         ("next", lambda: self._step(1)), ("prev", lambda: self._step(-1)),
                         ("spam", self.report_spam), ("not-spam", self.not_spam), ("block", self.block_sender),
                         ("rule-from", self.rule_from_sender), ("print", self.print_message),
                         ("save-email", self.save_email),
                         ("view-source", lambda: self.reader.show_source()),
                         ("select-all", self.select_all), ("escape", self.escape),
                         ("mark-all-read", self.mark_all_read), ("manage-rules", self.manage_rules),
                         ("spam-settings", self.spam_settings), ("whats-new", self.whats_new),
                         ("check-updates", lambda: self.updates.check_now()),
                         ("import-evolution", self.import_evolution),
                         ("pop-out", lambda: self.open_key_now and self.pop_out(self.open_key_now)),
                         ("toggle-folders", lambda: self.side_toggle.set_active(not self.side_toggle.get_active()))):
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, f=fn: f())
            self.add_action(a)
        mv = Gio.SimpleAction.new("move-to", GLib.VariantType.new("s"))
        mv.connect("activate", lambda a, p: self.move_to(p.get_string()))
        self.add_action(mv)
        app = self.app
        app.set_accels_for_action("win.reply", ["<Control>r"])
        app.set_accels_for_action("win.reply-all", ["<Control><Shift>r"])
        app.set_accels_for_action("win.forward", ["<Control>l"])
        app.set_accels_for_action("win.search", ["<Control>f"])
        app.set_accels_for_action("win.print", ["<Control>p"])
        app.set_accels_for_action("win.save-email", ["<Control>s"])
        app.set_accels_for_action("win.toggle-folders", ["F9"])
        # single keys only on the message list, so typing elsewhere is safe
        sc = Gtk.ShortcutController()
        for key, action in (("Delete", "win.delete"), ("a", "win.archive"), ("u", "win.mark-unread"),
                            ("s", "win.star"), ("j", "win.next"), ("k", "win.prev"),
                            ("<Control>a", "win.select-all"), ("Escape", "win.escape"),
                            ("<Shift>i", "win.mark-read"), ("<Shift>u", "win.mark-unread"),
                            ("exclam", "win.spam")):
            sc.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string(key),
                                         action=Gtk.NamedAction.new(action)))
        self.msglist.view.add_controller(sc)
        self._update_actions()
        self._first_map = self.connect("map", self._on_first_map)
        self._restore_panes_later()

    def _on_first_map(self, *_):
        self.disconnect(self._first_map)
        GLib.idle_add(self._fit_on_screen)
        from .whatsnew import maybe_show
        GLib.timeout_add(900, maybe_show, self)
        self.updates.start()
        GLib.timeout_add_seconds(6, self._check_existing_spam)
        GLib.timeout_add_seconds(25, self._auto_seed_spam)

    def _check_existing_spam(self):
        """Mark spam already sitting in each Inbox (nothing is moved)."""
        for a in self.app.config.accounts:
            if a.enabled:
                self.app.service.check_spam_now(a.id, initial=True)
        return False

    def _auto_seed_spam(self):
        """The first time, let your own spam filter learn from your Junk folders."""
        cfg = self.app.config
        if not cfg.get("spam_check"):
            return False
        seeded = set(cfg.get("spam_seeded") or [])
        for a in cfg.accounts:
            if a.enabled and a.id not in seeded:
                def done(res, err, aid=a.id):
                    if not err:
                        cfg.set("spam_seeded", sorted(set(cfg.get("spam_seeded") or []) | {aid}))
                self.app.service.seed_spam_filter(a.id, callback=done)
        return False

    def _update_actions(self):
        has = self.reader.pm is not None and self.open_key_now is not None
        multi = len(self.msglist.selected_items()) > 1 or self.msglist.selecting()
        for n in ("reply", "reply-all", "forward", "edit-draft", "print", "view-source", "block", "rule-from"):
            self.lookup_action(n).set_enabled(has and not multi)
        self.lookup_action("pop-out").set_enabled(self.open_key_now is not None and not multi)
        for n in ("archive", "delete", "star", "mark-unread", "mark-read", "spam", "save-email"):
            self.lookup_action(n).set_enabled(has or bool(self.msglist.selected_items()))
        in_junk = has and self._folder_special(self.open_key_now) == "junk"
        self.lookup_action("not-spam").set_enabled(in_junk)
        self.lookup_action("spam").set_enabled(self.lookup_action("spam").get_enabled() and not in_junk)
        self.spam_btn.set_visible(not in_junk)
        self.notspam_btn.set_visible(in_junk)
        is_draft = has and self._folder_special(self.open_key_now) == "drafts"
        self.edit_draft_btn.set_visible(is_draft)
        row = self.app.store.message(*self.open_key_now) if has else None
        starred = bool(row and row["flagged"])
        self.star_btn.get_child().set_icon_name("starred-symbolic" if starred else "non-starred-symbolic")
        self.star_btn.get_child().set_label("Starred" if starred else "Star")
        unread = bool(row) and not row["seen"]
        self.unread_btn.get_child().set_label("Mark read" if unread else "Mark unread")
        self.unread_btn.get_child().set_icon_name("mail-read-symbolic" if unread else "mail-unread-symbolic")
        self.unread_btn.set_action_name("win.mark-read" if unread else "win.mark-unread")
        items = self.msglist.selected_items()
        acc = self.open_key_now[0] if self.open_key_now else (items[0].key[0] if items else None)
        same = acc and all(it.key[0] == acc for it in items)
        self.move_btn.set_sensitive(bool(acc and same and (has or items)))
        self._move_for = (acc, self.open_key_now[1] if has else None) if acc and same else None
        if hasattr(self, "read_title"):
            self.read_title.set_title("")

    def _folder_special(self, key):
        f = self.app.store.folder(key[0], key[1]) if key else None
        return f["special"] if f else ""

    # account changes
    def on_accounts_changed(self, select_account=None, refresh_prefs_lists=True, first=False):
        accounts = [a for a in self.app.config.accounts if a.enabled]
        self.main_stack.set_visible_child_name("mail" if self.app.config.accounts else "welcome")
        if select_account:
            self.view = ("folder", select_account, "INBOX")
        if self.view[0] == "folder" and not self.app.config.account(self.view[1]):
            self.view = ("unified", "", "")
        if len(accounts) == 1 and self.view[0] == "unified":
            self.view = ("folder", accounts[0].id, "INBOX")
        if len(accounts) > 1 and self.view == ("folder", accounts[0].id, "INBOX") and select_account is None \
                and not getattr(self, "_user_picked", False):
            self.view = ("unified", "", "")
        self.sidebar.current = self.view
        self.sidebar.rebuild()
        self._on_status(None)
        if first:
            # the window comes up first and the list fills in straight after, so opening the app
            # doesn't sit on a blank screen while the first rows are made
            self._first_fill = GLib.idle_add(self._fill_first)
        else:
            self.reload_list(scroll_top=True)
        prefs = getattr(self.app, "prefs_dialog", None)
        if prefs is not None:
            prefs.on_accounts_changed(lists=refresh_prefs_lists)

    def _fill_first(self):
        if getattr(self, "_first_fill", None):
            self._first_fill = None
            self.reload_list(scroll_top=True)
        return False

    def _on_folders_changed(self, account_id):
        if self.sidebar.folders_changed(account_id):
            self.sidebar.rebuild()
        else:
            self.sidebar.update_counts(account_id)
        self._update_title()
        self.app.update_badge()

    def _on_messages_changed(self, account_id, path):
        if self._view_includes(account_id, path):
            if not self._reload_pending:
                self._reload_pending = True
                GLib.timeout_add(120, self._deferred_reload)
        self.refresh_spin.stop()
        self.refresh_btn.set_visible(True)

    def _deferred_reload(self):
        self._reload_pending = False
        self.reload_list()
        return False

    def _on_status(self, account_id):
        bad = [(a, self.app.service.status.get(a.id)) for a in self.app.config.accounts if a.enabled]
        bad = [(a, s) for a, s in bad if s and s[0] == "error"]
        if self.view[0] == "folder":
            bad = [(a, s) for a, s in bad if a.id == self.view[1]] or bad
        if bad:
            a, s = bad[0]
            self._banner_account = a.id
            self.acct_banner.set_title(esc(f"{a.title}: {s[1]}"))
            self.acct_banner.set_revealed(True)
        else:
            self.acct_banner.set_revealed(False)
        if account_id is not None:
            self.sidebar.update_status(account_id)

    # list
    def _view_includes(self, account_id, path):
        kind, acc, p = self.view
        if self.search_text:
            return True
        if kind == "unified":
            return path == "INBOX"
        return acc == account_id and p == path

    def _colors(self):
        return {a.id: a.color for a in self.app.config.accounts}

    def _update_title(self):
        kind, acc, path = self.view
        if kind == "unified":
            title = "All inboxes"
            n = self.app.store.unread_count(self.app.inbox_pairs())
        else:
            a = self.app.config.account(acc)
            f = self.app.store.folder(acc, path)
            title = FOLDER_NAMES.get(f["special"], f["name"]) if f else path
            n = (f or {}).get("unread", 0)
            if a and len([x for x in self.app.config.accounts if x.enabled]) > 1:
                title = f"{title} • {a.title}"
        sub = f"{n} unread" if n else ""
        if self.search_text:
            sub = f"Search: “{self.search_text}”"
        self.list_title.set_title(title)
        self.list_title.set_subtitle(sub)

    # conversations and filters
    def _conversations_on(self):
        return bool(self.app.config.get("conversations"))

    @staticmethod
    def _first_name(r):
        n = (r.get("from_name") or "").strip() or (r.get("from_addr") or "").split("@")[0]
        return n.split()[0] if n else "?"

    def _group(self, rows, sent_view=False):
        groups, order = {}, []
        for r in rows:
            t = r.get("thread") or f"one:{r['folder']}:{r['uid']}"
            k = (r["account"], t)
            if k not in groups:
                groups[k] = []
                order.append(k)
            groups[k].append(r)
        out = []
        for k in order:
            g = groups[k]
            top = dict(g[0])
            if len(g) > 1:
                top["_keys"] = [(x["account"], x["folder"], x["uid"]) for x in g]
                top["seen"] = int(all(x["seen"] for x in g))
                top["flagged"] = int(any(x["flagged"] for x in g))
                top["attach"] = int(any(x["attach"] for x in g))
                top["answered"] = int(any(x["answered"] for x in g))
                if not sent_view:
                    names = []
                    me = {a.email.lower() for a in self.app.config.accounts}
                    for x in reversed(g):
                        n = "me" if (x.get("from_addr") or "").lower() in me else self._first_name(x)
                        if n not in names:
                            names.append(n)
                    top["_people"] = ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
            out.append(top)
        return out

    def _apply_filter(self, rows):
        f = self.list_filter
        if f == "unread":
            return [r for r in rows if not r["seen"]]
        if f == "starred":
            return [r for r in rows if r["flagged"]]
        if f == "attach":
            return [r for r in rows if r["attach"]]
        return rows

    def _on_filter(self, btn, key):
        if not btn.get_active() or not hasattr(self, "msglist"):
            return
        self.list_filter = key
        if self.app.config.get("list_filter") != key:
            self.app.config.set("list_filter", key)
        self.reload_list(scroll_top=True)

    def reload_list(self, scroll_top=False):
        if getattr(self, "_first_fill", None):
            GLib.source_remove(self._first_fill)
            self._first_fill = None
        store = self.app.store
        kind, acc, path = self.view
        sent_view = False
        limit = getattr(self, "list_limit", PAGE)
        if self.search_text:
            rows = store.search(self.search_text, None)  # everywhere
            if self.server_hits:
                have = {(r["account"], r["folder"], r["uid"]) for r in rows}
                for k in self.server_hits:
                    if k not in have:
                        r = store.message(*k)
                        if r:
                            rows.append(r)
                rows.sort(key=lambda r: -r["date"])
            show_acc = True
        elif kind == "unified":
            rows = store.list_unified(self.app.inbox_pairs(), limit=limit)
            show_acc = True
        else:
            rows = store.list_messages(acc, path, limit=limit)
            show_acc = False
            f = store.folder(acc, path)
            if f and f["special"] in ("sent", "drafts"):
                sent_view = True
                for r in rows:
                    r["_sent_view"] = True
        total_rows = len(rows)
        self._list_full = not self.search_text and total_rows >= limit
        if self._conversations_on() and not self.search_text and self.view[0] in ("unified", "folder"):
            if not (kind == "folder" and (store.folder(acc, path) or {}).get("special") == "drafts"):
                rows = self._group(rows, sent_view)
        rows = self._apply_filter(rows)
        keep = [k for it in self.msglist.selected_items() for k in it.keys] if self.msglist.selecting() else None
        self.msglist.set_rows(rows, self._colors(), show_acc, keep_key=self.open_key_now, keep_keys=keep)
        if rows:
            self.list_stack.set_visible_child_name("list")
        else:
            waiting = (kind == "folder" and store.folder(acc, path) and
                       store.folder(acc, path)["uidvalidity"] is None) or \
                      (kind == "unified" and not any(store.folder(a, p) and store.folder(a, p)["uidvalidity"]
                                                     for a, p in self.app.inbox_pairs()))
            filtered = total_rows and self.list_filter != "all"
            if waiting and not self.search_text and self.app.service.workers:
                self.list_stack.set_visible_child_name("loading")
            else:
                if self.search_text:
                    t, d, i = ("No results", "Try other words, or press Enter to search the server.",
                               "system-search-symbolic")
                elif filtered:
                    what = {"unread": "unread", "starred": "starred", "attach": "with attachments"}[self.list_filter]
                    t, d, i = (f"Nothing {what}", "Tap All above to see every message here.", "dfm-filter-symbolic")
                else:
                    t, d, i = "All clear", "No messages here. Enjoy the quiet.", "emblem-ok-symbolic"
                self.empty_list.set_title(t)
                self.empty_list.set_description(d)
                self.empty_list.set_icon_name(i)
                self.list_stack.set_visible_child_name("empty")
        if scroll_top:
            self.msglist.scroll_top()
        self._update_title()

    def _on_folder(self, sidebar, kind, acc, path):
        self._user_picked = True
        self.list_limit = PAGE
        self.view = (kind, acc, path)
        self.search_text = ""
        self.server_hits = None
        if self.search_entry.get_text():
            self.search_entry.set_text("")
        self.reader.clear()
        self.open_key_now = None
        self._update_actions()
        self.reload_list(scroll_top=True)
        if kind == "folder":
            self.app.service.sync_folder(acc, path)
        if self._narrow:
            self.side_toggle.set_active(False)

    def _load_older(self, *_):
        kind, acc, path = self.view
        if self.search_text:
            return
        if getattr(self, "_list_full", False):
            # more is already on this computer: show the next page straight away
            self.list_limit = getattr(self, "list_limit", PAGE) + PAGE
            self.reload_list()
            return
        if kind == "unified":
            for a, p in self.app.inbox_pairs():
                self.app.service.load_older(a, p)
        else:
            self.app.service.load_older(acc, path)

    # search
    def _stop_search(self):
        if self.search_toggle.get_active():
            self.search_toggle.set_active(False)
        else:
            self._search_toggled(self.search_toggle)

    def _search_toggled(self, btn):
        if btn.get_active():
            self.search_entry.grab_focus()
            return
        if self.search_entry.get_text():
            self.search_entry.set_text("")
        if self.search_text:
            self.search_text = ""
            self.server_hits = None
            self.reload_list(scroll_top=True)

    def _on_search(self, entry):
        self.list_limit = PAGE
        self.search_text = entry.get_text().strip()
        self.server_hits = None
        self.reload_list(scroll_top=True)

    def _on_search_server(self, entry):
        text = entry.get_text().strip()
        if not text:
            return
        kind, acc, path = self.view
        pairs = self.app.inbox_pairs() if kind == "unified" else [(acc, path)]
        self.server_hits = []
        self.refresh_btn.set_visible(False)
        self.refresh_spin.start()
        left = [len(pairs)]

        def done(keys, err):
            left[0] -= 1
            if keys:
                self.server_hits.extend(keys)
            if left[0] <= 0:
                self.refresh_spin.stop()
                self.refresh_btn.set_visible(True)
                self.reload_list()
                self.toast(f"Searched the server: {len(self.server_hits)} found")
        for a, p in pairs:
            self.app.service.search_server(a, p, text, done)

    # opening
    def _thread_rows(self, key):
        row = self.app.store.message(*key)
        if not row or not row.get("thread"):
            return []
        skip = {self.app.store.special_folder(key[0], s) for s in ("trash", "junk")}
        skip.discard(None)
        skip.discard(key[1])
        rows = self.app.store.thread_messages(key[0], row["thread"], skip_folders=skip)
        return rows if len(rows) > 1 else []

    def open_key(self, key, force=False, keep_list=False):
        if key == self.open_key_now and not force and self.reader.pm is not None:
            return
        self.open_key_now = key
        self.reader.loading(key)
        self.reader.set_thread(self._thread_rows(key))
        self._update_actions()
        item = None if keep_list else self.msglist.item_for(key)

        def got(raw, err):
            if key != self.open_key_now:
                return
            if err:
                self.reader.show_error(key, str(err))
                return
            self.reader.show(key, raw)
            self._show_spam(key)
            self._update_actions()
            keys = item.keys if item else [key]
            changed = False
            for k in keys:
                row = self.app.store.message(*k)
                if row and not row["seen"]:
                    self.app.service.set_seen(*k, True)
                    changed = True
            if changed:
                self.msglist.refresh_item(key, seen=1)
                self.sidebar.update_counts()
                self._update_title()
                self.app.update_badge()
        self.app.service.fetch_body(*key, got)

    def select_key(self, key):
        """Show a specific message (from a notification)."""
        acc, path, uid = key
        if not self._view_includes(acc, path):
            self.view = ("folder", acc, path)
            self.sidebar.select(*self.view, emit=False)
            self.reload_list()
        i = self.msglist.index_of(key)
        if i >= 0:
            self.msglist.select_index(i)
            it = self.msglist.model.get_item(i)
            if it.key != key:
                self.open_key(key, keep_list=True)
        else:
            self.open_key(key)

    def _step(self, d):
        items = self.msglist.selected_items()
        if not items:
            self.msglist.select_index(0)
            return
        self.msglist.select_index(self.msglist.index_of(items[0].key) + d)

    # several picked
    def _on_multi(self, lst, items):
        if not items:
            if not self.open_key_now:
                self.reader.clear()
            self._update_actions()
            return
        self.open_key_now = None
        n_msgs = sum(it.count for it in items)
        accounts = {it.key[0] for it in items}
        menu = self._move_menu(next(iter(accounts))) if len(accounts) == 1 else None
        self.reader.show_bulk(len(items), n_msgs, menu)
        self._update_actions()

    def _on_bulk(self, reader, action):
        if action == "clear":
            self.escape()
            return
        fn = {"archive": self.archive, "delete": self.delete, "read": self.mark_read, "unread": self.mark_unread,
              "star": lambda: self.set_star(True), "spam": self.report_spam,
              "save": self.save_email}.get(action)
        if fn:
            fn()

    def select_all(self):
        if self.msglist.model.get_n_items():
            self.msglist.select_all()

    def escape(self):
        if self.msglist.selecting():
            self.msglist.clear_selection()
            self.open_key_now = None
            self.reader.clear()
            self._update_actions()
        elif self.search_entry.get_text() or self.search_toggle.get_active():
            self._stop_search()

    def _on_quick(self, lst, item, action):
        keys = item.keys
        if action == "archive":
            self._remove(keys, "archive", items=[item])
        elif action == "delete":
            self._remove(keys, "delete", items=[item])
        elif action == "toggle-read":
            self._set_seen(keys, not item.row["seen"], item=item)
        elif action == "toggle-star":
            on = not item.row["flagged"]
            if on:
                self.app.service.set_flagged(*item.key, True)
            else:
                for k in keys:
                    self.app.service.set_flagged(*k, False)
            self.msglist.refresh_item(item.key, flagged=int(on))
            self._update_actions()

    def _after_remove(self, key):
        i = self.msglist.index_of(key)
        self.open_key_now = None
        self.reader.clear()
        self._update_actions()
        return i

    def _select_after(self, i):
        if i >= 0 and self.msglist.model.get_n_items():
            GLib.idle_add(lambda: (self.msglist.select_index(i), False)[1])

    # message actions
    def _current(self):
        return self.open_key_now

    def _targets(self):
        """(items, keys) that an action should touch: the picked rows, or the open conversation."""
        items = self.msglist.selected_items()
        if len(items) > 1 or (items and self.msglist.selecting()):
            return items, [k for it in items for k in it.keys]
        key = self.open_key_now
        if not key:
            return items, [k for it in items for k in it.keys]
        it = self.msglist.item_for(key)
        if not it:
            for r in self.reader.thread_rows:
                it = self.msglist.item_for((r["account"], r["folder"], r["uid"]))
                if it:
                    break
        if it:
            return [it], list(it.keys)
        return [], [key]

    def reply(self, mode):
        key = self._current()
        if not key or not self.reader.pm:
            return
        ComposeWindow(self.app, mode=mode, original=self.reader.pm, orig_key=key).present()

    def edit_draft(self):
        key = self._current()
        if key and self.reader.pm:
            ComposeWindow(self.app, mode="draft", original=self.reader.pm, orig_key=key).present()

    def compose(self, mailto=None):
        if not self.app.config.accounts:
            self.add_account()
            return
        acc = self.app.config.account(self.view[1]) if self.view[0] == "folder" else None
        ComposeWindow(self.app, account=acc, mailto=mailto).present()

    def _remove(self, keys, how, dest=None, items=None):
        """Archive / delete / move / spam a set of messages, with one Undo for all of them."""
        if not keys:
            return
        first = None
        if items:
            first = min((self.msglist.index_of(it.key) for it in items), default=-1)
        elif self.open_key_now:
            first = self.msglist.index_of(self.open_key_now)
        was_open = self.open_key_now in keys or (items and self.open_key_now and
                                                 any(self.open_key_now in it.keys for it in items))
        undo, gone, done_label = [], 0, ""
        for key in keys:
            if dest is not None and dest == key[1]:
                continue
            msgid = (self.app.store.message(*key) or {}).get("msgid")
            if how == "archive":
                d = self.app.service.archive(*key)
                if d is None:
                    continue
                done_label = "Archived"
            elif how == "delete":
                where = self.app.service.delete(*key)
                if where == "trash":
                    d = self.app.store.special_folder(key[0], "trash")
                    done_label = "Moved to Trash"
                else:
                    d, gone = None, gone + 1
                    done_label = "Deleted for good"
            elif how == "spam":
                d = self.app.store.special_folder(key[0], "junk") or "Junk"
                self.app.service.report_spam(*key)
                done_label = "Moved to Junk"
            else:
                d = dest
                self.app.service.move(*key, dest)
                f = self.app.store.folder(key[0], dest)
                done_label = f"Moved to {FOLDER_NAMES.get(f['special'], f['name']) if f else dest}"
            if d and msgid:
                undo.append((key, d, msgid))
        if not done_label:
            self.toast("This is already the archive." if how == "archive" else "Nothing to move.")
            return
        if self.msglist.selecting():
            self.msglist.clear_selection()
        if was_open or not self.open_key_now or self.reader.stack.get_visible_child_name() == "bulk":
            self.open_key_now = None
            self.reader.clear()
            self._update_actions()
            if first is not None and first >= 0 and how != "quick":
                self._select_after(first)
        n = len(keys)
        text = done_label if n == 1 else f"{done_label}: {n} messages"
        self._undo_toast(text, undo)

    def archive(self):
        items, keys = self._targets()
        self._remove(keys, "archive", items=items)

    def delete(self):
        items, keys = self._targets()
        self._remove(keys, "delete", items=items)

    def move_to(self, dest):
        items, keys = self._targets()
        self._remove(keys, "move", dest=dest, items=items)

    def report_spam(self):
        items, keys = self._targets()
        self._remove(keys, "spam", items=items)

    def not_spam(self):
        key = self._current()
        if not key:
            return
        row = self.app.store.message(*key) or {}
        msgid = row.get("msgid")
        i = self._after_remove(key)
        self.app.service.not_spam(*key)
        self._select_after(i)
        t = Adw.Toast(title="Moved back to the Inbox. Mail like this won't be marked as spam.", timeout=6)
        self.toasts.add_toast(t)

    # spam checks
    def _show_spam(self, key):
        import json
        row = self.app.store.message(*key) or {}
        try:
            verdict = json.loads(row.get("spam") or "{}")
        except ValueError:
            verdict = {}
        self.reader.set_spam(verdict, in_junk=self._folder_special(key) == "junk")

    def _on_spam_action(self, reader, action):
        key = self.open_key_now
        if not key:
            return
        if action == "junk":
            self._remove([key], "spam")
        else:
            self.app.service.mark_safe(*key)
            self.reader.set_spam(None)
            self.toast("Got it. This sender won't be flagged again.")

    def _on_spam_moved(self, account_id, path, row):
        if self.open_key_now == (account_id, path, row["uid"]):
            self.open_key_now = None
            self.reader.clear()
            self._update_actions()
        who = row.get("from_name") or row.get("from_addr") or "someone"
        t = Adw.Toast(title=esc(f"Moved spam from {who} to Junk"), button_label="Undo", timeout=8)
        dest = self.app.store.special_folder(account_id, "junk") or "Junk"

        def undo(*_):
            def back(r, e):
                if e:
                    self.toast(str(e))
                    return
                self.toast("Brought back to the Inbox ✓")
            self.app.service.move_back(account_id, dest, row.get("msgid"), path, callback=back)
            try:
                self.app.service.spam.learn(row, row.get("snippet") or "", "ham", teach_site=False)
            except Exception:
                pass
        t.connect("button-clicked", undo)
        self.toasts.add_toast(t)

    def spam_settings(self):
        from .preferences import Preferences
        p = Preferences(self.app)
        p.set_visible_page(p.spam_page)
        p.present(self)

    def manage_rules(self):
        from .preferences import Preferences
        p = Preferences(self.app)
        p.set_visible_page(p.rules_page)
        p.present(self)

    def whats_new(self):
        from .whatsnew import show_whats_new
        show_whats_new(self)

    def pop_out(self, key):
        from .msgwindow import MessageWindow
        w = MessageWindow(self.app, key)
        w.present()
        return w

    def mark_all_read(self):
        n = 0
        for i in range(self.msglist.model.get_n_items()):
            it = self.msglist.model.get_item(i)
            if not it.row["seen"]:
                for k in it.keys:
                    row = self.app.store.message(*k)
                    if row and not row["seen"]:
                        self.app.service.set_seen(*k, True)
                self.msglist.refresh_item(it.key, seen=1)
                n += 1
        self.sidebar.update_counts()
        self._update_title()
        self.app.update_badge()
        self.toast(f"Marked {n} as read" if n else "Everything here is already read")

    def _undo_toast(self, text, undo):
        if not isinstance(undo, list):          # old call style: (text, key, dest, msgid)
            return
        t = Adw.Toast(title=esc(text), button_label="Undo" if undo else None, timeout=7)
        if undo:
            left = [len(undo)]
            failed = []

            def back(r, e):
                left[0] -= 1
                if e:
                    failed.append(str(e))
                if left[0] == 0:
                    self.toast(failed[0] if failed else "Brought back ✓")

            def run(*_):
                for key, dest, msgid in undo:
                    self.app.service.move_back(key[0], dest, msgid, key[1], callback=back)
            t.connect("button-clicked", run)
        self.toasts.add_toast(t)

    def set_star(self, on):
        items, keys = self._targets()
        if not keys:
            return
        if items and (len(items) > 1 or self.msglist.selecting()):
            for it in items:
                if on:
                    self.app.service.set_flagged(*it.key, True)
                else:
                    for k in it.keys:
                        self.app.service.set_flagged(*k, False)
                self.msglist.refresh_item(it.key, flagged=int(on))
            self.toast(f"Starred {len(items)}" if on else f"Removed star from {len(items)}")
        else:
            key = self._current()
            self.app.service.set_flagged(*key, on)
            it = self.msglist.item_for(key)
            if not on and it:
                for k in it.keys:
                    self.app.service.set_flagged(*k, False)
            self.msglist.refresh_item(key, flagged=int(on))
        self._update_actions()

    def toggle_star(self):
        items, keys = self._targets()
        if len(items) > 1 or self.msglist.selecting():
            self.set_star(not all(it.row["flagged"] for it in items))
            return
        key = self._current()
        row = self.app.store.message(*key) if key else None
        if row:
            self.set_star(not row["flagged"])

    def _set_seen(self, keys, seen, item=None):
        if seen:
            for k in keys:
                self.app.service.set_seen(*k, True)
        else:
            # Gmail-style: a conversation becomes unread through its newest message
            newest = item.key if item else keys[0]
            self.app.service.set_seen(*newest, False)
        if item:
            self.msglist.refresh_item(item.key, seen=int(seen))
        self.sidebar.update_counts()
        self._update_title()
        self.app.update_badge()

    def mark_unread(self):
        items, keys = self._targets()
        if items and (len(items) > 1 or self.msglist.selecting()):
            for it in items:
                self._set_seen(it.keys, False, item=it)
            self.toast(f"Marked {len(items)} as unread")
            return
        key = self._current()
        if not key:
            return
        self.app.service.set_seen(*key, False)
        self.msglist.refresh_item(key, seen=0)
        self.sidebar.update_counts()
        self._update_title()
        self.app.update_badge()
        self.toast("Marked as unread")

    def mark_read(self):
        items, keys = self._targets()
        if items and (len(items) > 1 or self.msglist.selecting()):
            for it in items:
                self._set_seen(it.keys, True, item=it)
            self.toast(f"Marked {len(items)} as read")
            return
        for k in keys:
            self.app.service.set_seen(*k, True)
        for it in items:
            self.msglist.refresh_item(it.key, seen=1)
        if self.open_key_now:
            self.msglist.refresh_item(self.open_key_now, seen=1)
        self.sidebar.update_counts()
        self._update_title()
        self.app.update_badge()

    # spam, blocking, rules
    def block_sender(self):
        pm = self.reader.pm
        key = self._current()
        if not pm or not pm.from_addr or not key:
            return
        addr = pm.from_addr.lower()
        dlg = Adw.AlertDialog(heading="Block this sender?",
                              body=f"Mail from {addr} will go straight to Junk from now on, "
                                   "and this message moves there now. You can unblock them in Settings.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("domain", f"Block all of @{addr.split('@')[-1]}")
        dlg.add_response("block", "Block sender")
        dlg.set_response_appearance("block", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("block")
        dlg.set_close_response("cancel")

        def done(d, res):
            r = d.choose_finish(res)
            if r not in ("block", "domain"):
                return
            entry = addr if r == "block" else "@" + addr.split("@")[-1]
            lst = list(self.app.config.get("blocked_senders") or [])
            if entry not in lst:
                lst.append(entry)
                self.app.config.set("blocked_senders", lst)
            self._remove([key], "spam")
            self.toast(f"Blocked {entry}")
        dlg.choose(self, None, done)

    def rule_from_sender(self):
        pm = self.reader.pm
        key = self._current()
        if not pm or not key:
            return
        from .rules_ui import RuleDialog
        from . import rules as R
        rule = R.new_rule()
        rule["name"] = f"Mail from {pm.from_name or pm.from_addr}"
        rule["conditions"] = [{"field": "from", "op": "contains", "value": (pm.from_addr or "").lower()}]
        rule["account"] = ""
        rd = RuleDialog(self.app, rule, new=True, sample=(key, pm))
        rd.present(self)
        # the sender is filled in and the mailbox picked, so the only thing left is the folder
        GLib.timeout_add(350, lambda: (rd.acts and rd.acts[0].folder.get_mapped()
                                       and not rd.acts[0].folder.get_text() and rd.acts[0].folder.open(), False)[1])

    def _on_rules_ran(self, account_id, n):
        if n:
            self.toast(f"Rules sorted {n} message{'s' if n != 1 else ''}")

    def save_email(self):
        """Save the open message, or the picked ones, as PDF or .eml files (Ctrl+S)."""
        from .saveas import Saver
        multi = len(self.msglist.selected_items()) > 1 or self.msglist.selecting()
        if not multi and self.open_key_now:
            keys = [self.open_key_now]          # the message you're reading, not its whole conversation
        else:
            keys = self._targets()[1]
        if not keys:
            return
        raw = self.reader.raw if self.reader.pm is not None and self.open_key_now in keys else None
        if raw is not None and keys[0] != self.open_key_now:
            keys = [self.open_key_now] + [k for k in keys if k != self.open_key_now]
        self.saver = Saver(self, keys, raw)
        self.saver.run()

    def print_message(self):
        if not self.reader.print_message():
            self.toast("Printing needs the web view, which isn't installed.")

    def _fill_move_menu(self, btn):
        if self._move_for:
            btn.set_menu_model(self._move_menu(*self._move_for))

    def _move_menu(self, account_id, exclude=None):
        move = Gio.Menu()
        for f in sorted(self.app.store.folders(account_id), key=lambda f: f["path"].lower()):
            if f["selectable"] and f["path"] != exclude:
                name = FOLDER_NAMES.get(f["special"], f["path"].split(f["delim"])[-1] if f["delim"] else f["path"])
                move.append(name, Gio.Action.print_detailed_name("win.move-to", GLib.Variant("s", f["path"])))
        return move

    def move_keys_by_drag(self, keys, account_id, dest):
        keys = [tuple(k) for k in keys if k[0] == account_id and k[1] != dest]
        if not keys:
            self.toast("Mail can only move between folders of the same mailbox.")
            return False
        self._remove(keys, "move", dest=dest)
        return True

    def _context_menu(self, lst, item, x, y):
        multi = len(self.msglist.selected_items()) > 1 or self.msglist.selecting()
        key = item.key
        if not multi and key != self.open_key_now:
            self.open_key(key)
        menu = Gio.Menu()
        if not multi:
            sec = Gio.Menu()
            sec.append("Reply", "win.reply")
            sec.append("Reply to everyone", "win.reply-all")
            sec.append("Forward", "win.forward")
            menu.append_section(None, sec)
        sec2 = Gio.Menu()
        sec2.append("Mark as unread" if item.row["seen"] else "Mark as read",
                    "win.mark-unread" if item.row["seen"] else "win.mark-read")
        sec2.append("Remove star" if item.row["flagged"] else "Star", "win.star")
        sec2.append("Archive", "win.archive")
        sec2.append("Delete", "win.delete")
        sec2.append("Report spam", "win.spam")
        if not multi:
            sec2.append("Block this sender", "win.block")
        menu.append_section(None, sec2)
        menu.append_submenu("Move to", self._move_menu(key[0], exclude=key[1]))
        sec_s = Gio.Menu()
        sec_s.append("Save as a file…" if not multi else "Save these as files…", "win.save-email")
        menu.append_section(None, sec_s)
        if not multi:
            sec3 = Gio.Menu()
            sec3.append("Open in its own window", "win.pop-out")
            sec3.append("Make a rule for mail like this…", "win.rule-from")
            menu.append_section(None, sec3)
        pop = Gtk.PopoverMenu.new_from_model(menu)
        pop.set_parent(self.msglist.view)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        pop.set_pointing_to(rect)
        pop.set_has_arrow(False)
        pop.connect("closed", lambda p: GLib.idle_add(lambda: (p.unparent(), False)[1]))
        pop.popup()

    def _remote_allowed(self, reader, sender):
        t = Adw.Toast(title=f"Always show pictures from {esc(sender)}?",
                      button_label="Always", timeout=6)

        def yes(*_):
            lst = list(self.app.config.get("trusted_senders") or [])
            if sender not in lst:
                lst.append(sender)
                self.app.config.set("trusted_senders", lst)
            self.toast("Done. You can undo this in Settings.")
        t.connect("button-clicked", yes)
        self.toasts.add_toast(t)

    # accounts
    def add_account(self, on_done=None):
        from .account_dialog import AccountDialog
        AccountDialog(self.app, None, on_done).present(self.get_visible_dialog() or self)

    def import_evolution(self):
        from .evolution_ui import EvolutionImportDialog
        EvolutionImportDialog(self.app).present(self.get_visible_dialog() or self)

    def edit_account(self, account_id, on_done=None):
        from .account_dialog import AccountDialog
        acc = self.app.config.account(account_id)
        if acc:
            AccountDialog(self.app, acc, on_done).present(self.get_visible_dialog() or self)

    # misc
    def show_refreshing(self):
        self.refresh_btn.set_visible(False)
        self.refresh_spin.start()
        GLib.timeout_add_seconds(20, lambda: (self.refresh_spin.stop(), self.refresh_btn.set_visible(True),
                                              False)[2])

    def toast(self, text, timeout=4):
        self.toasts.add_toast(Adw.Toast(title=esc(text), timeout=timeout))

    # where things are on screen
    def apply_reading_pane(self):
        """Reading pane on the right of the list, or below it."""
        below = self.app.config.get("reading_pane") == "below"
        want = Gtk.Orientation.VERTICAL if below else Gtk.Orientation.HORIZONTAL
        if self.paned.get_orientation() == want:
            return
        self._restoring = True
        self.paned.set_orientation(want)
        if below:
            self.list_tv.set_size_request(280, 160)
            self.read_tv.set_size_request(280, 160)
            self.paned.set_position(int(self.app.config.get("paned_position_below") or 320))
        else:
            self.list_tv.set_size_request(280, -1)
            self.read_tv.set_size_request(300, -1)
            self.paned.set_position(int(self.app.config.get("paned_position") or 440))
        self._restoring = False

    # The column widths can only be put back once the window has its real size. A window that opens
    # maximised is first laid out at its normal size, and a pane can't be wider than the window it's in,
    # so a wide message list was squeezed back to fit and that squeezed width was then saved. (1.4.0 bug)
    def _restore_panes_later(self):
        cfg = self.app.config
        self._want_panes = (int(cfg.get("sidebar_width") or 270), int(cfg.get("paned_position") or 440),
                            int(cfg.get("paned_position_below") or 320))
        self._pane_frames, self._pane_last_w = 0, -1
        self._restoring = True
        self.add_tick_callback(self._pane_tick)

    def _pane_tick(self, _w, _clock):
        """For the first two seconds, put the saved widths back each time the window changes size
        (Windows and some desktops show the window at its normal size first and maximise it a moment
        later). Saving is paused meanwhile, so a squeezed width is never written."""
        self._pane_frames += 1
        width, height = self.get_width(), self.get_height()
        if width > 0 and (width, height) != self._pane_last_w:
            self._pane_last_w = (width, height)
            self._set_panes(*self._want_panes)
        if self._pane_frames < 120:
            return True
        self._set_panes(*self._want_panes)
        self._want_panes = None

        def done():
            self._restoring = False
            return False
        GLib.timeout_add(400, done)       # let the panes settle before watching them again
        return False

    def _set_panes(self, side, across, below):
        self.outer.set_position(max(190, min(520, side)))
        if self.paned.get_orientation() == Gtk.Orientation.VERTICAL:
            self.paned.set_position(max(160, below))
        else:
            self.paned.set_position(max(280, across))

    def _layout_changed(self, *_):
        if getattr(self, "_restoring", False) or not self.get_mapped():
            return
        if self._layout_save:
            GLib.source_remove(self._layout_save)
        self._layout_save = GLib.timeout_add(700, self.save_layout)

    def save_layout(self):
        self._layout_save = 0
        cfg = self.app.config
        st = cfg.settings
        maxed = self.is_maximized()
        st["window_maximized"] = maxed
        w, h = self.get_default_size()
        if not maxed and w > 0 and h > 0:
            st["window_width"], st["window_height"] = w, h
        if getattr(self, "_want_panes", None) is None and not getattr(self, "_restoring", False):
            if self.paned.get_orientation() == Gtk.Orientation.VERTICAL:
                st["paned_position_below"] = self.paned.get_position()
            else:
                st["paned_position"] = self.paned.get_position()
            if self.side_tv.get_visible() and not self._narrow:
                st["sidebar_width"] = self.outer.get_position()
        from . import WINDOWS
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
                nw, nh = min(w, max(640, g.width - 24)), min(h, max(480, g.height - 72))
                if (nw, nh) != (w, h):
                    self.set_default_size(nw, nh)
        except Exception as e:
            print("fit on screen:", e)
        from . import WINDOWS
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
        cfg = self.app.config
        if self._layout_save:
            GLib.source_remove(self._layout_save)
        self.save_layout()
        if cfg.get("run_in_background") and self.app.config.accounts and not self.app.quitting:
            self.set_visible(False)
            self.app.background_note()
            return True
        return False
