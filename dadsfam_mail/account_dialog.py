"""Adding or changing a mailbox: pick a provider, type email and password."""
import threading

from gi.repository import Adw, GLib, Gtk, Gdk, Pango

from . import certpins, engine, keyring, oauth, providers, signin_setup
from .config import Account
from .ui_util import esc, css_color_class, label, open_uri

SECURITY = [("ssl", "SSL/TLS (recommended)"), ("starttls", "STARTTLS")]


def _sec_index(value):
    keys = [s[0] for s in SECURITY]
    if value == "none":
        value = "starttls"  # never offer an unencrypted connection; STARTTLS is the closest safe choice
    return keys.index(value) if value in keys else 0


class AccountDialog(Adw.Dialog):
    def __init__(self, app, account=None, on_done=None, prefilled=None, note=""):
        """prefilled: a new mailbox with its details already known (brought over from Evolution);
        only the password or the sign-in is left to do."""
        super().__init__(title="Add a mailbox" if account is None else "Mailbox settings",
                         content_width=600, content_height=720)
        self.app = app
        self.editing = account is not None
        self.prefilled_note = note
        if prefilled is not None:
            self.account = Account.from_dict(vars(prefilled).copy())
        else:
            self.account = Account.from_dict(vars(account).copy()) if account else Account(color=app.config.next_color())
        self.on_done = on_done
        self.provider = providers.BY_KEY.get(self.account.provider, providers.BY_KEY["other"])
        self.oauth_done = False
        self.busy = False

        self.nav = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(self.nav)
        self.set_child(self.toasts)
        if prefilled is not None:
            self.nav.add(self._details_page())
            # everything else is filled in: the password (or the sign-in) is the one thing left
            if not self.account.auth.startswith("oauth"):
                self.connect("map", lambda *_: GLib.timeout_add(150, lambda: (self.pw_row.grab_focus(), False)[1]))
        elif not self.editing:
            self.nav.add(self._provider_page())
        else:
            self.nav.add(self._details_page())

    # page 1
    def _provider_page(self):
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_start=20, margin_end=20,
                      margin_top=6, margin_bottom=20)
        box.append(label("Where is your mail?", css=("title-2",), xalign=0.5))
        box.append(label("Pick one. You can add as many mailboxes as you like.", css=("dim-label",), xalign=0.5))
        grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=2, min_children_per_line=2,
                           column_spacing=12, row_spacing=12, homogeneous=True)
        for p in providers.PROVIDERS:
            btn = Gtk.Button()
            btn.add_css_class("card")
            btn.add_css_class("provider-card")
            row = Gtk.Box(spacing=14, margin_start=16, margin_end=16, margin_top=14, margin_bottom=14)
            badge = Gtk.Box(halign=Gtk.Align.START, valign=Gtk.Align.CENTER, hexpand=False)
            badge.add_css_class("provider-badge")
            badge.add_css_class(css_color_class(badge, p.color))
            img = Gtk.Image(icon_name=p.icon, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, hexpand=True)
            badge.append(img)
            row.append(badge)
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, hexpand=True, spacing=2)
            col.append(label(p.name, css=("heading",)))
            blurb = label(p.blurb, css=("dim-label", "caption"), wrap=True)
            blurb.set_width_chars(16)
            blurb.set_max_width_chars(28)
            blurb.set_wrap_mode(Pango.WrapMode.WORD)
            col.append(blurb)
            row.append(col)
            btn.set_child(row)
            btn.connect("clicked", self._pick_provider, p)
            grid.append(btn)
        box.append(grid)
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
        sc.set_child(box)
        tv.set_content(sc)
        return Adw.NavigationPage(title="Add a mailbox", child=tv)

    def _pick_provider(self, _btn, p):
        self.provider = p
        self.account.provider = p.key
        self.account.auth = p.auth
        self.account.save_sent = p.save_sent
        if p.imap:
            self.account.imap_host, self.account.imap_port, self.account.imap_security = p.imap
            self.account.smtp_host, self.account.smtp_port, self.account.smtp_security = p.smtp
        else:
            self.account.imap_host = self.account.smtp_host = ""
        self.nav.push(self._details_page())

    # page 2
    def _details_page(self):
        p = self.provider
        a = self.account
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        tv.add_top_bar(hb)
        page = Adw.PreferencesPage()
        tv.set_content(page)

        self.error = Adw.Banner()
        if hasattr(self.error, 'set_use_markup'):
            self.error.set_use_markup(True)
        self.error.set_revealed(False)
        tv.add_top_bar(self.error)

        desc = None if self.editing else "Type your details and press Connect."
        if self.prefilled_note:
            desc = self.prefilled_note
        g = Adw.PreferencesGroup(title=p.name if not self.editing else (a.title or p.name), description=desc)
        page.add(g)
        self.name_row = Adw.EntryRow(title="Your name (people see this)", text=a.display_name)
        self.email_row = Adw.EntryRow(title="Email address", text=a.email)
        self.email_row.set_input_purpose(Gtk.InputPurpose.EMAIL)
        g.add(self.name_row)
        g.add(self.email_row)

        uses_oauth = a.auth.startswith("oauth")
        self.pw_row = Adw.PasswordEntryRow(title=p.password_label)
        g.add(self.pw_row)
        if self.editing and not uses_oauth:
            self.pw_row.set_title(f"{p.password_label} (leave empty to keep the saved one)")
        self.pw_row.set_visible(not uses_oauth)

        self.pw_hint = None
        if p.password_help:
            hg = Adw.PreferencesGroup()
            self.pw_hint = hg
            hg.set_visible(not uses_oauth)
            page.add(hg)
            hint = Adw.ActionRow(title="Good to know", subtitle=p.password_help)
            hint.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
            if p.help_url:
                b = Gtk.Button(label=p.help_url_label, valign=Gtk.Align.CENTER)
                b.add_css_class("pill")
                b.connect("clicked", lambda *_: open_uri(p.help_url, self.get_root()))
                hint.add_suffix(b)
            hg.add(hint)

        if p.key == "gmail":
            sw = Adw.SwitchRow(title="Sign in with Google (recommended)",
                               subtitle="Safest: uses your 2-Step Verification. Turn off only to use an app "
                                        "password instead, which skips 2-Step.")
            sw.set_active(a.auth == "oauth-google")
            sw.connect("notify::active", self._toggle_google)
            g.add(sw)

        self.oauth_group = Adw.PreferencesGroup()
        page.add(self.oauth_group)
        self._build_oauth_group()

        # look
        lg = Adw.PreferencesGroup(title="How it looks")
        page.add(lg)
        self.label_row = Adw.EntryRow(title="Name in the sidebar (optional)", text=a.label)
        lg.add(self.label_row)
        color_row = Adw.ActionRow(title="Colour", subtitle="Helps you tell your mailboxes apart")
        self.color_btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False), valign=Gtk.Align.CENTER)
        rgba = Gdk.RGBA()
        rgba.parse(a.color)
        self.color_btn.set_rgba(rgba)
        color_row.add_suffix(self.color_btn)
        lg.add(color_row)
        sig_row = Adw.ExpanderRow(title="Signature", subtitle="Added under every new message")
        self.sig_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=10, bottom_margin=10,
                                     left_margin=12, right_margin=12, height_request=90)
        self.sig_view.get_buffer().set_text(a.signature or "")
        sig_row.add_row(self.sig_view)
        lg.add(sig_row)

        # advanced
        ag = Adw.PreferencesGroup(title="Advanced",
                                  description="Filled in for you. Only change these if your host told you to.")
        page.add(ag)
        self.adv = Adw.ExpanderRow(title="Server settings")
        ag.add(self.adv)
        self.imap_host = Adw.EntryRow(title="Incoming (IMAP) server", text=a.imap_host)
        self.imap_port = Adw.SpinRow.new_with_range(1, 65535, 1)
        self.imap_port.set_title("Incoming port")
        self.imap_port.set_value(a.imap_port)
        self.imap_sec = self._security_row("Incoming security", a.imap_security)
        self.smtp_host = Adw.EntryRow(title="Outgoing (SMTP) server", text=a.smtp_host)
        self.smtp_port = Adw.SpinRow.new_with_range(1, 65535, 1)
        self.smtp_port.set_title("Outgoing port")
        self.smtp_port.set_value(a.smtp_port)
        self.smtp_sec = self._security_row("Outgoing security", a.smtp_security)
        self.user_row = Adw.EntryRow(title="Username (if not your email address)", text=a.username)
        self.untrusted = Adw.SwitchRow(title="Accept my server's certificate",
                                       subtitle="Only for your own hosting server when its certificate has "
                                                "another name (common on cPanel). DadsFam Mail remembers "
                                                "that certificate and stops if it ever changes.")
        self.untrusted.set_active(a.allow_untrusted)
        self.save_sent = Adw.SwitchRow(title="Keep a copy of sent mail in Sent",
                                       subtitle="Gmail and Outlook do this by themselves")
        self.save_sent.set_active(a.save_sent)
        for r in (self.imap_host, self.imap_port, self.imap_sec, self.smtp_host, self.smtp_port, self.smtp_sec,
                  self.user_row, self.untrusted, self.save_sent):
            self.adv.add_row(r)
        if self.editing or p.key in ("other",):
            self.adv.set_expanded(p.key == "other" and not a.imap_host)

        if self.editing:
            dg = Adw.PreferencesGroup()
            page.add(dg)
            rm = Gtk.Button(label="Remove this mailbox", halign=Gtk.Align.CENTER, margin_top=12)
            rm.add_css_class("destructive-action")
            rm.add_css_class("pill")
            rm.connect("clicked", self._remove)
            dg.add(rm)

        # bottom button
        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=10, margin_bottom=14)
        self.go = Gtk.Button(halign=Gtk.Align.CENTER)
        self.go.add_css_class("big-pill")
        self.go.add_css_class("gradient-pill")
        self.go_content = Adw.ButtonContent(label="Save" if self.editing else "Connect",
                                            icon_name="emblem-ok-symbolic")
        self.go.set_child(self.go_content)
        self.go.connect("clicked", self._connect)
        bottom.append(self.go)
        self.status = label("", css=("dim-label",), xalign=0.5, wrap=True)
        self.status.set_margin_top(8)
        bottom.append(self.status)
        tv.add_bottom_bar(bottom)
        self.email_row.connect("entry-activated", lambda *_: self.pw_row.grab_focus())
        self.pw_row.connect("entry-activated", self._connect)
        return Adw.NavigationPage(title="Mailbox", child=tv)

    def _security_row(self, title, value):
        row = Adw.ComboRow(title=title)
        row.set_model(Gtk.StringList.new([s[1] for s in SECURITY]))
        row.set_selected(_sec_index(value))
        return row

    def _toggle_google(self, sw, *_):
        self.account.auth = "oauth-google" if sw.get_active() else "password"
        self.pw_row.set_visible(not sw.get_active())
        if self.pw_hint is not None:
            self.pw_hint.set_visible(not sw.get_active())
        self._build_oauth_group()

    def _build_oauth_group(self):
        g = self.oauth_group
        for child in list(getattr(self, "_oauth_rows", [])):
            g.remove(child)
        self._oauth_rows = []
        a = self.account
        if not a.auth.startswith("oauth"):
            g.set_visible(False)
            return
        g.set_visible(True)
        ms = a.auth == "oauth-microsoft"
        who = "Microsoft" if ms else "Google"
        if ms and not self.app.config.get("microsoft_client_id"):
            g.set_title("Connect to Microsoft (only once)")
            g.set_description("Paste your Application (client) ID, then press Connect.")
            self.ms_id_row = Adw.EntryRow(title="Application (client) ID")
            g.add(self.ms_id_row)
            self._oauth_rows.append(self.ms_id_row)
            how = signin_setup.microsoft_howto(self)
            g.add(how)
            self._oauth_rows.append(how)
        elif not ms and not self.app.config.get("google_client_id"):
            g.set_title("Connect to Google (only once)")
            g.set_description("Paste the Client ID and Client secret from Google's “OAuth client created” "
                              "box, then press Connect.")
            self.g_id_row = Adw.EntryRow(title="Client ID (ends in .apps.googleusercontent.com)")
            self.g_sec_row = Adw.PasswordEntryRow(title="Client secret")
            signin_setup.watch_google_rows(self.g_id_row, self.g_sec_row)
            self.g_id_row.connect("entry-activated", lambda *_: self.g_sec_row.grab_focus())
            self.g_sec_row.connect("entry-activated", self._connect)
            load = signin_setup.load_file_row(self._load_google_file)
            how = signin_setup.google_howto(self)
            for r in (self.g_id_row, self.g_sec_row, load, how):
                g.add(r)
                self._oauth_rows.append(r)
        else:
            g.set_title(f"Sign in with {who}")
            g.set_description(None)
        row = Adw.ActionRow(title=f"Sign in with {who}",
                            subtitle="Your browser opens. Sign in there, then come back here.")
        row.add_prefix(Gtk.Image(icon_name="system-users-symbolic"))
        self.oauth_btn = Gtk.Button(label="Sign in" if not self.oauth_done else "Signed in ✓",
                                    valign=Gtk.Align.CENTER)
        self.oauth_btn.add_css_class("suggested-action")
        self.oauth_btn.add_css_class("pill")
        self.oauth_btn.connect("clicked", self._oauth)
        row.add_suffix(self.oauth_btn)
        g.add(row)
        self._oauth_rows.append(row)

    # actions
    def _collect(self):
        a = self.account
        a.display_name = self.name_row.get_text().strip()
        a.email = self.email_row.get_text().strip()
        a.label = self.label_row.get_text().strip()
        rgba = self.color_btn.get_rgba()
        a.color = "#{:02x}{:02x}{:02x}".format(int(rgba.red * 255), int(rgba.green * 255), int(rgba.blue * 255))
        buf = self.sig_view.get_buffer()
        a.signature = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False).strip()
        a.imap_host = self.imap_host.get_text().strip()
        a.imap_port = int(self.imap_port.get_value())
        a.imap_security = SECURITY[self.imap_sec.get_selected()][0]
        a.smtp_host = self.smtp_host.get_text().strip()
        a.smtp_port = int(self.smtp_port.get_value())
        a.smtp_security = SECURITY[self.smtp_sec.get_selected()][0]
        a.username = self.user_row.get_text().strip()
        a.allow_untrusted = self.untrusted.get_active()
        a.save_sent = self.save_sent.get_active()
        return a

    def _fill_servers(self, guess):
        a = self.account
        a.imap_host, a.imap_port, a.imap_security = guess.imap
        a.smtp_host, a.smtp_port, a.smtp_security = guess.smtp
        self.imap_host.set_text(a.imap_host)
        self.imap_port.set_value(a.imap_port)
        self.imap_sec.set_selected(_sec_index(a.imap_security))
        self.smtp_host.set_text(a.smtp_host)
        self.smtp_port.set_value(a.smtp_port)
        self.smtp_sec.set_selected(_sec_index(a.smtp_security))

    def _set_busy(self, busy, text=""):
        self.busy = busy
        self.go.set_sensitive(not busy)
        self.status.set_label(text)
        if busy:
            sp = Gtk.Spinner()
            sp.start()
            self.go.set_child(sp)
        else:
            self.go.set_child(self.go_content)

    def _show_error(self, text, open_advanced=False):
        self.error.set_title(esc(text))
        self.error.set_revealed(True)
        self.status.set_label("")
        if open_advanced:
            self.adv.set_expanded(True)

    def _oauth(self, *_):
        a = self._collect()
        if hasattr(self, "ms_id_row") and self.ms_id_row.get_text().strip():
            self.app.config.set("microsoft_client_id", self.ms_id_row.get_text().strip())
        if a.auth == "oauth-microsoft" and not self.app.config.get("microsoft_client_id"):
            self._show_error("Paste your Microsoft Application (client) ID into the box under "
                             "“Connect to Microsoft” first.")
            self.ms_id_row.grab_focus()
            return
        if a.auth == "oauth-google" and not self.app.config.get("google_client_id"):
            gid, gsec = signin_setup.tidy_pair(self.g_id_row.get_text(), self.g_sec_row.get_text())
            if not signin_setup.looks_like_id(gid):
                self._show_error("Paste the Client ID into the first box under “Connect to Google”, "
                                 "or press Load file." if not gid else
                                 "That Client ID isn't complete. It ends in .apps.googleusercontent.com.")
                self.g_id_row.grab_focus()
                return
            if not gsec:
                self._show_error("Paste the Client secret into the second box under “Connect to Google”.")
                self.g_sec_row.grab_focus()
                return
            try:
                oauth.set_google_app(self.app.config, gid, gsec)
            except Exception as e:
                self._show_error(str(e))
                return
        if not a.email:
            self._show_error("Type your email address first.")
            return
        self._set_busy(True, "Waiting for you to sign in in your browser…")
        self.error.set_revealed(False)
        cfg = self.app.config

        def work():
            try:
                tokens = oauth.interactive_sign_in(a.auth, cfg, a.email,
                                                   lambda uri: GLib.idle_add(lambda: (open_uri(uri), False)[1]))
                oauth.remember(a.id, *tokens, f"DadsFam Mail: {a.email}")
                GLib.idle_add(self._oauth_ok)
            except Exception as e:
                msg = str(e)
                GLib.idle_add(lambda: (self._set_busy(False), self._show_error(msg), False)[2])
        threading.Thread(target=work, daemon=True).start()

    def _load_google_file(self):
        def loaded(cid, sec):
            self.g_id_row.set_text(cid)
            self.g_sec_row.set_text(sec)
            self.error.set_revealed(False)
            self.status.set_label("Loaded from Google's file ✓  Press Connect.")
            self.go.grab_focus()

        def failed(msg):
            self._show_error(msg)
        signin_setup.pick_client_file(self.get_root(), loaded, failed)

    def _oauth_ok(self):
        self.oauth_done = True
        self._set_busy(False, "Signed in. Press Connect to finish.")
        self.oauth_btn.set_label("Signed in ✓")
        self._connect()
        return False

    def _connect(self, *_):
        if self.busy:
            return
        a = self._collect()
        self.error.set_revealed(False)
        if "@" not in a.email:
            self._show_error("That email address doesn't look complete.")
            self.email_row.grab_focus()
            return
        pw = self.pw_row.get_text()
        uses_oauth = a.auth.startswith("oauth")
        if uses_oauth and not self.oauth_done and not (self.editing and keyring.lookup(a.id, "refresh-token")):
            self._oauth()
            return
        if not uses_oauth and not pw and not self.editing:
            self._show_error(f"Type your {self.provider.password_label.lower()}.")
            self.pw_row.grab_focus()
            return
        if not a.display_name:
            a.display_name = a.email.split("@")[0].replace(".", " ").title()
        known = providers.provider_for_email(a.email)
        if known and self.provider.key in ("domain", "other") and known.imap:
            self.provider = known
            a.provider = known.key
            a.save_sent = known.save_sent
            if known.auth == "oauth-microsoft" and not uses_oauth:
                self._show_error(f"This is a {known.name} address. Go back and pick {known.name}.")
                return
            self._fill_servers(providers.ServerGuess(known.imap, known.smtp, known.key))
        need_detect = not a.imap_host or not a.smtp_host
        self._set_busy(True, "Finding your mail server…" if need_detect else "Checking your details…")
        cfg = self.app.config

        def work():
            try:
                if need_detect:
                    guess = providers.detect(a.email)
                    if not guess:
                        raise engine.MailError("Couldn't find the mail server for this address. Open Server "
                                               "settings below and type what your host gave you.", "detect")
                    done = threading.Event()
                    GLib.idle_add(lambda: (self._fill_servers(guess), self.status.set_label(
                        "Found it. Checking your details…"), done.set(), False)[3])
                    done.wait(5)
                test_pw = None if uses_oauth else (pw or None)
                if test_pw is None and not uses_oauth:
                    test_pw = keyring.lookup(a.id, "password")
                before = (a.smtp_host, a.smtp_port, a.smtp_security)
                engine.test_account(a, cfg, test_pw)
                if (a.smtp_host, a.smtp_port, a.smtp_security) != before:
                    self.fixed_note = (f"I fixed your outgoing settings: now {a.smtp_host}, "
                                       f"port {a.smtp_port}")
                if not uses_oauth and pw:
                    keyring.store(a.id, "password", pw, f"DadsFam Mail: {a.email}")
                if uses_oauth:
                    keyring.clear(a.id, "password")  # an old app password isn't needed any more
                GLib.idle_add(self._saved)
            except Exception as e:
                err = engine.friendly(e, a.imap_host)
                GLib.idle_add(lambda: (self._set_busy(False), self._show_error(
                    str(err), err.kind in ("network", "detect", "cert")), False)[2])
        threading.Thread(target=work, daemon=True).start()

    def _saved(self):
        self._set_busy(False)
        a = self.account
        if not a.allow_untrusted:
            certpins.clear(a.id)
        if self.editing:
            self.app.config.update_account(a)
        else:
            self.app.config.add_account(a)
        self.app.service.start_account(a)
        if self.on_done:
            self.on_done(a)
        self.app.window.on_accounts_changed(select_account=a.id if not self.editing else None)
        note = getattr(self, "fixed_note", "")
        self.app.window.toast((f"{a.email} is connected ✓" if not self.editing else "Saved ✓")
                              + (f" — {note}" if note else ""), timeout=6 if note else 4)
        self.close()
        return False

    def _remove(self, *_):
        a = self.account
        cfg = self.app.config
        own_rules = [r for r in cfg.get("rules") or [] if r.get("account") == a.id]
        body = ("It disappears from DadsFam Mail on this computer. Your mail stays safe on "
                "the server, and you can add the mailbox again any time.")
        if own_rules:
            body += (f" Its {len(own_rules)} rule{'s' if len(own_rules) != 1 else ''} for only this mailbox "
                     f"{'go' if len(own_rules) != 1 else 'goes'} too.")
        dlg = Adw.AlertDialog(heading=f"Remove {a.email}?", body=body)
        dlg.add_response("cancel", "Keep it")
        dlg.add_response("remove", "Remove")
        dlg.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)

        def resp(d, r):
            if r != "remove":
                return
            self.app.service.stop_account(a.id)
            self.app.config.remove_account(a.id)
            # rules that could only ever run on this mailbox, and its spam-filter note, go with it
            if own_rules:
                cfg.set("rules", [r for r in cfg.get("rules") or [] if r.get("account") != a.id])
            if a.id in (cfg.get("spam_seeded") or []):
                cfg.set("spam_seeded", [x for x in cfg.get("spam_seeded") or [] if x != a.id])
            self.app.store.forget_account(a.id)
            keyring.clear(a.id)
            certpins.clear(a.id)
            oauth.forget(a.id)
            self.app.window.on_accounts_changed()
            self.app.window.toast(f"Removed {a.email}")
            self.close()
        dlg.connect("response", resp)
        dlg.present(self)
