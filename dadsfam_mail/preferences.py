"""Preferences: look, checking for mail, mailboxes and sign-in apps."""
from gi.repository import Adw, GLib, Gtk

from . import APP_ID, autostart, oauth, signin_setup
from . import SECRET_STORE, WINDOWS
from . import rules as R
from .sidebar import FOLDER_NAMES
from .rules_ui import RuleDialog, describe as describe_rule
from .ui_util import css_color_class, esc, open_uri


class Preferences(Adw.PreferencesDialog):
    def __init__(self, app):
        super().__init__(title="Settings")
        self.app = app
        # Big and searchable: every page name shows across the top, and the search button finds
        # any setting by a word, so nobody has to scroll around hunting for it.
        self.set_search_enabled(True)
        self.add_css_class("dfm-settings")
        cfg = app.config
        # The main window tells an open Preferences whenever mailboxes change (add, edit, remove,
        # switch on/off), wherever the change came from, so its lists never go stale.
        app.prefs_dialog = self
        self.connect("closed", self._on_closed)

        # Only the first page is made straight away; the others are made the moment you open them
        # (or a moment after the window shows), so Preferences opens without a wait.
        self._lazy_pages = {}
        general = Adw.PreferencesPage(title="General", icon_name="preferences-system-symbolic")
        self.add(general)
        self.appearance_page = self._lazy("Appearance", "dfm-palette-symbolic", self._build_appearance)

        mail = Adw.PreferencesGroup(title="New mail")
        general.add(mail)
        every = Adw.SpinRow.new_with_range(1, 60, 1)
        every.set_title("Check for new mail every")
        every.set_subtitle("minutes")
        every.set_value(cfg.get("check_minutes"))
        every.connect("notify::value", lambda r, *_: (cfg.set("check_minutes", int(r.get_value())),
                                                       app.restart_timer()))
        mail.add(every)
        notif = Adw.SwitchRow(title="Pop-up alerts for new mail", active=cfg.get("notifications"))
        notif.connect("notify::active", lambda r, *_: cfg.set("notifications", r.get_active()))
        mail.add(notif)
        bg = Adw.SwitchRow(title="Keep checking when the window is closed",
                           subtitle="So you still get new-mail alerts. Quit fully from the menu.",
                           active=cfg.get("run_in_background"))
        bg.connect("notify::active", lambda r, *_: cfg.set("run_in_background", r.get_active()))
        mail.add(bg)
        auto = Adw.SwitchRow(title="Start when I log in", active=autostart.is_enabled())
        auto.connect("notify::active", lambda r, *_: (autostart.set_enabled(r.get_active()),
                                                       cfg.set("autostart", r.get_active())))
        mail.add(auto)

        privacy = Adw.PreferencesGroup(title="Privacy")
        general.add(privacy)
        imgs = Adw.ComboRow(title="Pictures from the internet in mail",
                            subtitle="Hiding them stops senders tracking when you read their mail",
                            model=Gtk.StringList.new(["Hide until I ask", "Always show"]))
        imgs.set_selected(1 if cfg.get("remote_images") == "always" else 0)
        imgs.connect("notify::selected", lambda r, *_: cfg.set("remote_images", ["ask", "always"][r.get_selected()]))
        privacy.add(imgs)
        trusted = cfg.get("trusted_senders") or []
        if trusted:
            tr = Adw.ActionRow(title="Senders whose pictures always show", subtitle=f"{len(trusted)} sender(s)")
            clr = Gtk.Button(label="Clear", valign=Gtk.Align.CENTER)
            clr.connect("clicked", lambda b: (cfg.set("trusted_senders", []), tr.set_subtitle("None")))
            tr.add_suffix(clr)
            privacy.add(tr)

        self._updates_group(general)

        # mailboxes
        self.boxes_group = None
        self.boxes_page = self._lazy("Mailboxes", "mail-unread-symbolic", lambda p: self.refresh_accounts())

        # rules and blocking
        self.rules_group = None
        self.block_group = None
        self.share_group = None
        self.rules_page = self._lazy("Rules", "dfm-filter-symbolic", lambda p: self.refresh_rules())

        # spam and DadsFam Shield
        from .shield_prefs import build_spam_page
        self.spam_page = self._lazy("Spam", "dfm-spam-symbolic", lambda p: build_spam_page(self, p))

        # sign-in apps
        self.signin_page = self._lazy("Sign-in apps", "dialog-password-symbolic",
                                      lambda p: (self._google_group(p), self._microsoft_group(p)))

        self.security_page = self._lazy("Security", "security-high-symbolic", self._security_page)
        self.connect("notify::visible-page", lambda *_: self._build(self.get_visible_page()))
        self.connect("map", lambda *_: GLib.timeout_add(120, self._build_rest))

    # new versions from GitHub
    def _updates_group(self, page):
        from . import VERSION
        from .updater import install_kind
        cfg = self.app.config
        g = Adw.PreferencesGroup(title="Updates")
        page.add(g)
        sw = Adw.SwitchRow(title="Look for new versions once a day",
                           subtitle="Only asks DadsFam Mail's page on GitHub which version is newest. "
                                    "Nothing about you or your mail is sent.",
                           active=cfg.get("check_updates"))
        sw.connect("notify::active", lambda r, *_: cfg.set("check_updates", r.get_active()))
        g.add(sw)
        how = {"rpm": "Updates install with one click and your password",
               "arch": "Updates install with one click and your password",
               "windows": "Updates install with one click, no password needed",
               "manual": "New versions open the download page"}[install_kind()]
        row = Adw.ActionRow(title=f"You have version {VERSION}", subtitle=how)
        btn = Gtk.Button(label="Check now", valign=Gtk.Align.CENTER)
        row.add_suffix(btn)
        g.add(row)
        self.update_row, self.update_btn = row, btn

        def done(info, err):
            btn.set_sensitive(True)
            btn.set_label("Check now")
            if err:
                row.set_subtitle(esc(err))
            elif info:
                row.set_subtitle(esc(f"Version {info['version']} is out. Use the bar above your mail to get it."))
            else:
                row.set_subtitle("You have the newest version")

        def check(*_):
            win = self.app.window.get()
            btn.set_sensitive(False)
            btn.set_label("Checking…")
            win.updates.check_now(done=done)
        btn.connect("clicked", check)

    def present(self, parent=None):
        """Open nearly as big as the main window, so the page names sit along the top with words
        and most settings fit without scrolling."""
        w = h = 0
        if parent is not None:
            w, h = parent.get_width(), parent.get_height()
        if w < 200 or h < 200:
            w, h = 1200, 900
        self.set_content_width(int(max(640, min(1200, w * 0.94))))
        self.set_content_height(int(max(520, min(900, h * 0.92))))
        return Adw.PreferencesDialog.present(self, parent)

    # pages made when first needed
    def _lazy(self, title, icon, build):
        page = Adw.PreferencesPage(title=title, icon_name=icon)
        self.add(page)
        self._lazy_pages[page] = build
        return page

    def _build(self, page):
        build = self._lazy_pages.pop(page, None)
        if build:
            build(page)

    def _build_rest(self):
        """Make the remaining pages one at a time while nothing else is happening."""
        if self._lazy_pages:
            self._build(next(iter(self._lazy_pages)))
        if self._lazy_pages:
            GLib.idle_add(self._build_rest, priority=GLib.PRIORITY_LOW)
        return False

    def ensure_built(self):
        while self._lazy_pages:
            self._build(next(iter(self._lazy_pages)))

    # sign-in apps: saved as soon as what you paste looks right, no tiny tick buttons to find
    def _google_group(self, page):
        cfg = self.app.config
        gg = Adw.PreferencesGroup(title="Google (Gmail)",
                                  description="For “Sign in with Google”, which uses your 2-Step "
                                              "Verification. Paste the two codes from Google, or load the file "
                                              "Google gave you. Saved by itself; the secret is kept encrypted "
                                              f"in the {SECRET_STORE}.")
        page.add(gg)
        state = Adw.ActionRow(title="Google sign-in")
        state_icon = Gtk.Image()
        state.add_prefix(state_icon)
        gid = Adw.EntryRow(title="Client ID (ends in .apps.googleusercontent.com)",
                           text=cfg.get("google_client_id") or "")
        gsec = Adw.PasswordEntryRow(title="Client secret", text=oauth.google_secret(cfg))
        pending = [0]

        def show_state():
            ready = signin_setup.looks_like_id(cfg.get("google_client_id")) and bool(oauth.google_secret(cfg))
            state.set_subtitle("Ready ✓  You can add Gmail with Sign in with Google." if ready
                               else "Not set up yet")
            state_icon.set_from_icon_name("emblem-ok-symbolic" if ready else "dialog-information-symbolic")

        def save_now():
            pending[0] = 0
            cid, sec = signin_setup.tidy_pair(gid.get_text(), gsec.get_text())
            if signin_setup.looks_like_id(cid) and sec:
                if cid != (cfg.get("google_client_id") or "") or sec != oauth.google_secret(cfg):
                    try:
                        oauth.set_google_app(cfg, cid, sec)
                        self.add_toast(Adw.Toast(title="Google sign-in saved ✓"))
                    except Exception as e:
                        self.add_toast(Adw.Toast(title=f"Couldn't save: {e}"))
            show_state()
            return False

        def changed(*_):
            if pending[0]:
                GLib.source_remove(pending[0])
            pending[0] = GLib.timeout_add(700, save_now)
        signin_setup.watch_google_rows(gid, gsec, on_change=changed)
        self.google_rows = (gid, gsec)

        def loaded(cid, sec):
            gid.set_text(cid)
            gsec.set_text(sec)
            if pending[0]:
                GLib.source_remove(pending[0])
            save_now()
        load = signin_setup.load_file_row(lambda: signin_setup.pick_client_file(
            self.get_root(), loaded, lambda m: self.add_toast(Adw.Toast(title=m, timeout=8))))
        for r in (state, gid, gsec, load, signin_setup.google_howto(self)):
            gg.add(r)
        show_state()
        self._google_save_now = save_now

    def _microsoft_group(self, page):
        cfg = self.app.config
        ms = Adw.PreferencesGroup(title="Microsoft (Outlook, Hotmail, Microsoft 365)",
                                  description="Microsoft needs your own free app registration before Outlook "
                                              "mail can connect. Paste its Application (client) ID here; it's "
                                              "saved by itself.")
        page.add(ms)
        msid = Adw.EntryRow(title="Application (client) ID", text=cfg.get("microsoft_client_id") or "")
        pending = [0]

        def save_now():
            pending[0] = 0
            val = msid.get_text().strip().strip("\"'")
            if val != (cfg.get("microsoft_client_id") or ""):
                cfg.set("microsoft_client_id", val)
                if val:
                    self.add_toast(Adw.Toast(title="Microsoft sign-in saved ✓"))
            return False

        def changed(*_):
            if pending[0]:
                GLib.source_remove(pending[0])
            pending[0] = GLib.timeout_add(700, save_now)
        msid.connect("changed", changed)
        self._ms_save_now = save_now
        ms.add(msid)
        ms.add(signin_setup.microsoft_howto(self))

    def _security_page(self, sec):
        g = Adw.PreferencesGroup(title="How DadsFam Mail keeps you safe",
                                 description="In plain words: what is protected, and what is up to you.")
        sec.add(g)
        facts = [
            ("emblem-ok-symbolic", "Passwords are encrypted",
             "Mailbox passwords, Google and Microsoft sign-ins and the DadsFam Shield link are kept "
             + ("encrypted in the Windows Credential Manager, which only your Windows account can open. "
                if WINDOWS else
                "encrypted in your system keyring, which unlocks with your computer password. ")
             + "They are never written to a normal file."),
            ("emblem-ok-symbolic", "Every connection is encrypted",
             "Mail is fetched and sent over TLS, and the server's security certificate is checked. "
             "DadsFam Mail never sends a password over an unencrypted connection."),
            ("emblem-ok-symbolic", "2-Step Verification for Gmail and Outlook",
             "“Sign in with Google” and “Sign in with Microsoft” happen on Google's or Microsoft's own page, "
             "with your 2-Step Verification. DadsFam Mail never sees that password. An app password skips "
             "2-Step, so the Google sign-in is the safer choice."),
            ("emblem-ok-symbolic", "Your own server's certificate is remembered",
             "If you turn on “Accept my server's certificate”, DadsFam Mail remembers that exact certificate "
             "and stops if it ever changes, so nobody can slip in between."),
            ("emblem-ok-symbolic", "No tracking",
             "Pictures from the internet stay blocked until you allow them, and scripts in emails never run."),
            ("dialog-warning-symbolic", "Copies of your mail on this computer",
             "For speed, copies of your mail are saved in your private folder, which only your user account "
             "can open. They are not encrypted by DadsFam Mail. To protect them if the computer is stolen, "
             + ("turn on Device encryption or BitLocker in Windows Settings." if WINDOWS else
                "use disk encryption (chosen when installing Fedora or CachyOS).")),
            ("dialog-warning-symbolic", "Email itself travels like a postcard",
             "Between mail servers on the internet, email is usually but not always encrypted, and the "
             "servers can read it. Don't email ID numbers or banking details."),
        ]
        for icon, title, text in facts:
            row = Adw.ActionRow(title=title, subtitle=text)
            row.set_subtitle_lines(0)
            img = Gtk.Image(icon_name=icon)
            img.add_css_class("success" if icon.startswith("emblem") else "warning")
            row.add_prefix(img)
            g.add(row)

    def refresh_accounts(self):
        if self.boxes_page in self._lazy_pages:
            return              # made fresh when it's opened
        if self.boxes_group:
            self.boxes_page.remove(self.boxes_group)
        g = Adw.PreferencesGroup(title="Your mailboxes",
                                 description="Turn a mailbox off to pause it without removing it.")
        add = Gtk.Button(valign=Gtk.Align.CENTER)
        add.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add"))
        add.add_css_class("flat")
        add.connect("clicked", lambda *_: self.app.window.add_account())
        g.set_header_suffix(add)
        for acc in self.app.config.accounts:
            row = Adw.ActionRow(title=acc.title, subtitle=acc.email if acc.label else acc.imap_host)
            dot = Gtk.Box(valign=Gtk.Align.CENTER)
            dot.add_css_class("account-dot")
            dot.add_css_class(css_color_class(dot, acc.color))
            row.add_prefix(dot)
            sw = Gtk.Switch(active=acc.enabled, valign=Gtk.Align.CENTER, tooltip_text="On or off")
            sw.connect("notify::active", self._toggle, acc.id)
            row.add_suffix(sw)
            ed = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text="Change this mailbox's settings")
            ed.set_child(Adw.ButtonContent(icon_name="document-edit-symbolic", label="Settings"))
            ed.add_css_class("flat")
            ed.connect("clicked", lambda _b, a=acc: self.app.window.edit_account(a.id))
            row.add_suffix(ed)
            row.set_activatable_widget(ed)
            g.add(row)
        if not self.app.config.accounts:
            g.add(Adw.ActionRow(title="No mailboxes yet", subtitle="Press Add to connect one"))
        self.boxes_group = g
        self.boxes_page.add(g)

    # Appearance
    def _build_appearance(self, page):
        app, cfg = self.app, self.app.config
        from . import appearance as A

        def changed(key, value, rebuild_list=False):
            cfg.set(key, value)
            app.apply_theme()
            if rebuild_list and app.window.created:
                app.window.get().reload_list()

        def combo(group, title, subtitle, key, choices):
            row = Adw.ComboRow(title=title, model=Gtk.StringList.new([c[1] for c in choices]))
            if subtitle:
                row.set_subtitle(subtitle)
            keys = [c[0] for c in choices]
            cur = cfg.get(key)
            row.set_selected(keys.index(cur) if cur in keys else 0)
            row.connect("notify::selected", lambda r, *_: changed(key, keys[r.get_selected()]))
            group.add(row)
            return row

        def switch(group, title, subtitle, key, rebuild_list=False):
            row = Adw.SwitchRow(title=title, active=bool(cfg.get(key)))
            if subtitle:
                row.set_subtitle(subtitle)
            row.connect("notify::active", lambda r, *_: changed(key, r.get_active(), rebuild_list))
            group.add(row)
            return row

        colours = Adw.PreferencesGroup(title="Colours")
        page.add(colours)
        self.theme_row = combo(colours, "Light or dark", None, "theme",
                               [("system", "Follow my computer"), ("light", "Light"), ("dark", "Dark")])
        acc_row = Adw.ActionRow(title="Colour", subtitle=A.ACCENTS.get(cfg.get("accent") or "", A.ACCENTS[""])[0])
        swatches = Gtk.Box(spacing=6, valign=Gtk.Align.CENTER)
        self.accent_buttons = {}
        group_btn = None
        for key, (name, cols) in A.ACCENTS.items():
            b = Gtk.ToggleButton(tooltip_text=name, valign=Gtk.Align.CENTER)
            b.add_css_class("accent-swatch")
            b.add_css_class(css_color_class(b, cols[1]))
            if group_btn:
                b.set_group(group_btn)
            else:
                group_btn = b
            b.set_active((cfg.get("accent") or "") == key)
            b.connect("toggled", lambda btn, k=key, n=name: btn.get_active() and (
                acc_row.set_subtitle(n), changed("accent", k)))
            self.accent_buttons[key] = b
            swatches.append(b)
        acc_row.add_suffix(swatches)
        colours.add(acc_row)

        layout = Adw.PreferencesGroup(title="Text and layout")
        page.add(layout)
        self.text_row = combo(layout, "Text size", "Also Ctrl + and Ctrl − (or Ctrl and the mouse wheel) in any window. Ctrl 0 puts it back to normal.", "text_size",
                              [(v, n) for v, n in A.TEXT_SIZES])
        self.density_row = combo(layout, "Message list", "Compact fits more messages on the screen", "density",
                                 [("comfortable", "Roomy"), ("compact", "Compact")])
        self.preview_row = switch(layout, "Show a line of each message", "Under the subject in the list",
                                  "show_previews")
        self.avatar_row = switch(layout, "Show sender pictures", "The round picture with their first letter",
                                 "show_avatars")
        conv = Adw.SwitchRow(title="Group replies into conversations",
                             subtitle="Like Gmail: one row per conversation, with the replies inside",
                             active=bool(cfg.get("conversations")))
        conv.connect("notify::active", lambda r, *_: (cfg.set("conversations", r.get_active()),
                                                       app.window.created and app.window.get().reload_list()))
        layout.add(conv)
        self.pane_row = combo(layout, "Reading pane", "Where an opened message shows", "reading_pane",
                              [("right", "On the right"), ("below", "Below the list")])
        self.toolbar_row = combo(layout, "Buttons at the top",
                                 "Words and pictures, or pictures only",
                                 "toolbar_style",
                                 [("auto", "Words when there's room"), ("icons", "Pictures only"),
                                  ("words", "Always words (may use two rows)")])

        smooth = Adw.PreferencesGroup(title="Speed and smoothness")
        page.add(smooth)
        switch(smooth, "Animations", "Turn off for a snappier feel on slower computers", "animations")
        from . import drawing
        if WINDOWS:
            labels = ["Fast (uses the graphics card)", "Safe (slower, for older computers)"]
        else:
            labels = ["Automatic (graphics card)", "Software"]
        draw = Adw.ComboRow(title="Drawing", model=Gtk.StringList.new(labels))
        safe_now = cfg.get("renderer") == "software" or (WINDOWS and drawing.fast_failed())
        draw.set_selected(1 if safe_now else 0)

        def draw_subtitle():
            lazy = getattr(self.app, "window", None)
            main = getattr(lazy, "window", None)
            used = drawing.in_use(main) if main is not None and main.get_realized() else ""
            note = ""
            if WINDOWS and drawing.fast_failed() and cfg.get("renderer") != "software":
                note = "Fast drawing didn't work on this computer, so Safe is in use. "
            elif not WINDOWS:
                note = "Try “Software” if the window flickers. "
            draw.set_subtitle(note + (f"Now drawing with: {used}" if used else ""))
        draw_subtitle()

        def draw_changed(r, *_):
            if r.get_selected() == 1:
                cfg.set("renderer", "software")
            else:
                cfg.set("renderer", "auto")
                drawing.set_choice_fast()
            self.add_toast(Adw.Toast(title="Close and open DadsFam Mail again to use this", timeout=5))
        draw.connect("notify::selected", draw_changed)
        smooth.add(draw)

        reset = Adw.PreferencesGroup()
        page.add(reset)
        rb = Adw.ButtonRow(title="Put the look back to normal") if hasattr(Adw, "ButtonRow") else None
        if rb is None:
            rb = Adw.ActionRow(title="Put the look back to normal", activatable=True)
        rb.connect("activated", lambda *_: self._reset_look())
        reset.add(rb)

    def _reset_look(self):
        from .config import DEFAULT_SETTINGS as D
        cfg = self.app.config
        for k in ("theme", "accent", "text_size", "density", "show_previews", "show_avatars",
                  "reading_pane", "toolbar_style", "animations"):
            cfg.settings[k] = D[k]
        cfg.save()
        self.app.apply_theme()
        # show the normal choices again
        self.theme_row.set_selected(0)
        from .zoom import STEPS as _steps
        self.text_row.set_selected(_steps.index(100))
        self.density_row.set_selected(0)
        self.preview_row.set_active(True)
        self.avatar_row.set_active(True)
        self.pane_row.set_selected(0)
        self.toolbar_row.set_selected(0)
        self.accent_buttons[""].set_active(True)
        self.add_toast(Adw.Toast(title="The normal look is back", timeout=3))

    def _on_closed(self, *_):
        # closing straight after a paste still saves it
        for fn in (getattr(self, "_google_save_now", None), getattr(self, "_ms_save_now", None)):
            if fn:
                try:
                    fn()
                except Exception:
                    pass
        if getattr(self.app, "prefs_dialog", None) is self:
            self.app.prefs_dialog = None

    def on_accounts_changed(self, lists=True):
        """Bring every page that shows mailboxes up to date."""
        if lists:
            self.refresh_accounts()
        self.refresh_rules()  # rule descriptions name mailboxes
        upd = getattr(self, "refresh_spam_page", None)
        if upd:
            upd()

    # rules page
    def refresh_rules(self):
        if self.rules_page in self._lazy_pages:
            return              # made fresh when it's opened
        cfg = self.app.config
        for g in (self.rules_group, self.block_group, self.share_group):
            if g:
                self.rules_page.remove(g)
        g = Adw.PreferencesGroup(title="Rules",
                                 description="Rules sort new mail the moment it arrives, in every mailbox, "
                                             "from the top of this list down.")
        head = Gtk.Box(spacing=6)
        run = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text="Run every rule on your Inboxes now")
        run.set_child(Adw.ButtonContent(icon_name="media-playback-start-symbolic", label="Run now"))
        run.add_css_class("flat")
        run.connect("clicked", self._run_rules)
        head.append(run)
        add = Gtk.Button(valign=Gtk.Align.CENTER)
        add.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="New rule"))
        add.add_css_class("suggested-action")
        add.connect("clicked", lambda *_: RuleDialog(self.app, R.new_rule(), new=True,
                                                     on_saved=self.refresh_rules).present(self))
        head.append(add)
        g.set_header_suffix(head)
        rules = R.upgrade_all(cfg.get("rules") or [])
        for i, rule in enumerate(rules):
            row = Adw.ActionRow(title=esc(rule.get("name") or "Untitled rule"),
                                subtitle=esc(describe_rule(rule, self.app)))
            row.set_subtitle_lines(3)
            if i > 0:
                up = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text="Run this one earlier")
                up.set_child(Adw.ButtonContent(icon_name="go-up-symbolic", label="Move up"))
                up.add_css_class("flat")
                up.connect("clicked", self._rule_up, rule["id"])
                row.add_suffix(up)
            sw = Gtk.Switch(active=rule.get("enabled", True), valign=Gtk.Align.CENTER, tooltip_text="On or off")
            sw.connect("notify::active", self._rule_toggle, rule["id"])
            row.add_suffix(sw)
            ed = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text="Change this rule")
            ed.set_child(Adw.ButtonContent(icon_name="document-edit-symbolic", label="Change"))
            ed.add_css_class("flat")
            ed.connect("clicked", lambda _b, r=rule: RuleDialog(self.app, dict(r),
                                                               on_saved=self.refresh_rules).present(self))
            row.add_suffix(ed)
            rm = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text="Delete this rule")
            rm.set_child(Adw.ButtonContent(icon_name="user-trash-symbolic", label="Delete"))
            rm.add_css_class("flat")
            rm.connect("clicked", self._rule_remove, rule["id"])
            row.add_suffix(rm)
            row.set_activatable_widget(ed)
            g.add(row)
        if not rules:
            g.add(Adw.ActionRow(title="No rules yet",
                                subtitle="Press New rule, or open a message and press Rules → "
                                         "“Make a rule for mail like this”"))
        self.rules_group = g
        self.rules_page.add(g)

        b = Adw.PreferencesGroup(title="Blocked senders",
                                 description="Mail from these goes straight to Junk. Use @example.com to block "
                                             "a whole company.")
        entry = Adw.EntryRow(title="Add an address or @domain")
        entry.set_show_apply_button(True)
        entry.connect("apply", self._block_add)
        b.add(entry)
        for addr in cfg.get("blocked_senders") or []:
            row = Adw.ActionRow(title=esc(addr))
            rm = Gtk.Button(label="Unblock", valign=Gtk.Align.CENTER)
            rm.add_css_class("flat")
            rm.connect("clicked", self._block_remove, addr)
            row.add_suffix(rm)
            b.add(row)
        self.block_group = b
        self.rules_page.add(b)

        sh = Adw.PreferencesGroup(title="Your other computers")
        share = Adw.SwitchRow(title="Same rules on every computer",
                              subtitle="Add the same mailbox on another computer and it gets these rules and "
                                       "blocked senders by itself. They're kept in a hidden folder inside your "
                                       "own mailbox. Only rules and blocked senders, never passwords.")
        share.set_subtitle_lines(4)
        share.set_active(bool(cfg.get("sync_rules")))
        share.connect("notify::active", self._share_toggle)
        sh.add(share)
        self.share_group = sh
        self.rules_page.add(sh)

    def _share_toggle(self, row, _p):
        on = row.get_active()
        self.app.config.set("sync_rules", on)
        if on:
            self.app.service.share_rules_now()
            self.add_toast(Adw.Toast(title="Sharing rules with your other computers"))

    def _rule_up(self, _b, rid):
        rules = R.upgrade_all(self.app.config.get("rules") or [])
        i = next((n for n, r in enumerate(rules) if r["id"] == rid), 0)
        if i > 0:
            rules[i - 1], rules[i] = rules[i], rules[i - 1]
            self.app.config.set("rules", rules)
        self.refresh_rules()

    def _rule_toggle(self, sw, _p, rid):
        rules = [dict(r) for r in self.app.config.get("rules") or []]
        for r in rules:
            if r["id"] == rid:
                r["enabled"] = sw.get_active()
        self.app.config.set("rules", rules)

    def _rule_remove(self, _b, rid):
        self.app.config.set("rules", [r for r in self.app.config.get("rules") or [] if r["id"] != rid])
        self.refresh_rules()

    def _run_rules(self, *_):
        accounts = [a for a in self.app.config.accounts if a.enabled]
        left, moved = [len(accounts)], [0]

        def done(n, err):
            left[0] -= 1
            moved[0] += n or 0
            if left[0] <= 0:
                self.add_toast(Adw.Toast(title=f"Rules done: {moved[0]} message(s) moved"))
        for a in accounts:
            self.app.service.run_rules(a.id, callback=done)
        if not accounts:
            self.add_toast(Adw.Toast(title="Add a mailbox first"))

    def _block_add(self, entry):
        val = R.normalise_block(entry.get_text())
        if not val or ("@" not in val and "." not in val):
            self.add_toast(Adw.Toast(title="Type an email address, or @ and a domain"))
            return
        lst = list(self.app.config.get("blocked_senders") or [])
        if val not in lst:
            lst.append(val)
            self.app.config.set("blocked_senders", lst)
        entry.set_text("")
        self.refresh_rules()

    def _block_remove(self, _b, addr):
        self.app.config.set("blocked_senders", [x for x in self.app.config.get("blocked_senders") or []
                                                if x != addr])
        self.refresh_rules()

    def _toggle(self, sw, _pspec, account_id):
        acc = self.app.config.account(account_id)
        if not acc:
            return
        acc.enabled = sw.get_active()
        self.app.config.update_account(acc)
        if acc.enabled:
            self.app.service.start_account(acc)
        else:
            self.app.service.stop_account(acc.id)
        # don't rebuild the list under the switch that was just flipped
        self.app.window.on_accounts_changed(refresh_prefs_lists=False)
