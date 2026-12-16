"""Adding a mailbox, and changing one. You type your address and password; the servers are found for you."""
import threading

from gi.repository import Adw, Gdk, GLib, Gtk

from . import addresses, certpins, engine, folders as F, keyring, oauth, providers, signin_setup
from .clean import html_to_plain, signature_words, text_to_html
from .config import Account
from .setrows import button
from .ui_util import css_color_class, open_uri
from .widgets import (Item, Note, art, box, busy, empty, icon, menu_button, restyle, text, toast, tool)

SECURITY = (("ssl", "SSL/TLS (best)"), ("starttls", "STARTTLS"))
LOGIN = ("email", "imap_host", "imap_port", "imap_security", "smtp_host", "smtp_port", "smtp_security", "username", "auth", "allow_untrusted")
ROLES = (("sent", "Sent mail"), ("drafts", "Drafts"), ("trash", "Deleted mail"), ("junk", "Junk"), ("archive", "Archive"))


def mark(p, size=38):
    """The provider's letter or picture on its own colour."""
    t = box(css=("provider-mark", "letter"), valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, hexpand=False)
    t.add_css_class(css_color_class(t, p.color))
    inner = text(p.mark, xalign=0.5) if len(p.mark) == 1 else icon(p.mark, int(size * 0.55))
    inner.set_hexpand(True)
    t.append(inner)
    t.set_size_request(size, size)
    return t


class AccountDialog(Adw.Dialog):
    def __init__(self, app, account=None, on_done=None, page=None, prefilled=None, note=""):
        """prefilled: a new mailbox whose details are known already (from Evolution); only the password is left to do."""
        super().__init__(title="Add a mailbox" if account is None else "Mailbox settings", content_width=600, content_height=720,
                         width_request=340, height_request=380)
        self.app, self.on_done = app, on_done
        self.old = account
        self.account = Account.from_dict(dict(vars(account or prefilled))) if account or prefilled else Account(color=app.config.next_color())
        self.provider = providers.BY_KEY.get(self.account.provider, providers.BY_KEY["other"])
        self.signed_in = self.closed = self.kept = False
        self.stop = threading.Event()
        self.fixed = ""
        self.nav = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_child(self.toasts)
        self.connect("closed", self._on_closed)
        if account is not None and page == "signature":
            self.nav.add(self._signature_page(alone=True))
        elif account is not None or prefilled is not None:
            self.nav.add(self._details_page(note))
        else:
            self.nav.add(self._first_page())

    def _on_closed(self, *_):
        self.closed = True
        self.stop.set()
        if self.signed_in and self.old is None and not self.kept:       # you changed your mind
            keyring.clear(self.account.id)
            oauth.forget(self.account.id)

    def _page(self, title, content, bottom=None, start=None):
        tv = Adw.ToolbarView(content=content)
        hb = Adw.HeaderBar()
        if start is not None:
            hb.pack_start(start)
        tv.add_top_bar(hb)
        if bottom is not None:
            tv.add_bottom_bar(bottom)
        return Adw.NavigationPage(title=title, child=tv)

    # ------------------------------------------------------------ the first page: your address, or your provider
    def _first_page(self):
        col = box(vertical=True, gap=10, margin_start=22, margin_end=22, margin_top=2, margin_bottom=24, valign=Gtk.Align.CENTER)
        col.append(art("mailbox", 76))
        head = text("What's your email address?", "big-title", xalign=0.5, wrap=True)
        head.set_justify(Gtk.Justification.CENTER)
        col.append(head)
        self.first = Gtk.Entry(placeholder_text="you@example.com", input_purpose=Gtk.InputPurpose.EMAIL, hexpand=True)
        self.first.connect("activate", lambda *_: self._next())
        self.first.connect("changed", lambda *_: self.first_note.set_visible(False))
        self.b_next = tool("forward", "Next", None, self._next, css=("solid",))
        col.append(box(self.first, self.b_next, gap=8, margin_top=4))
        self.first_note = Note("alert", "warn")
        self.first_note.set_visible(False)
        col.append(self.first_note)
        or_ = text("or pick where your mail is", ("dim", "small"), xalign=0.5)
        or_.set_margin_top(12)
        col.append(or_)
        grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=1, max_children_per_line=2, homogeneous=True,
                           column_spacing=8, row_spacing=8)
        for p in providers.PROVIDERS:
            blurb = text(p.blurb, ("dim", "small"), wrap=True)
            blurb.set_max_width_chars(20)               # so two fit next to each other
            b = Gtk.Button(child=box(mark(p), box(text(p.name, "strong"), blurb, vertical=True, gap=1, hexpand=True, valign=Gtk.Align.CENTER), gap=13))
            b.add_css_class("provider")
            b.connect("clicked", lambda _b, x=p: self._picked(x))
            grid.append(b)
            b.get_parent().set_focusable(False)
        col.append(grid)
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=col)
        self.connect("map", lambda *_: GLib.timeout_add(200, lambda: (self.first.grab_focus(), False)[1]))
        return self._page("Add a mailbox", sc)

    def _say_first(self, words, fix=None):
        empty(self.first_note.side)
        self.first_note.say("", words)
        if fix:
            self.first_note.side.append(button("check", "Yes, change it", lambda: (self.first.set_text(fix), self._next()), css=("solid",), size=15))
        self.first_note.set_visible(True)

    _sure = ""

    def _next(self):
        good, _bad = addresses.parse(self.first.get_text())
        email = good[0][1] if good else ""
        if not email:
            self._say_first("That doesn't look like an email address yet. It has an @ in the middle, like nomsa@example.com.")
            self.first.grab_focus()
            return
        slip = addresses.slip(email)
        if slip and email != self._sure:
            self._sure = email
            self._say_first(f"Did you mean {slip}?", slip)
            return
        if any(a.email.lower() == email.lower() for a in self.app.config.accounts):
            self._say_first("That mailbox is in DadsFam Mail already.")
            return
        self.account.email = email
        self.b_next.set_sensitive(False)
        busy(self.b_next, True)

        def found(got, err):
            if self.closed:
                return
            busy(self.b_next, False)
            self.b_next.set_sensitive(True)
            p, guess = got if not err else (providers.BY_KEY["domain"], None)
            self._take_provider(p)
            if guess:
                self._take_servers(guess)
            self.nav.push(self._details_page())
        self.app.service.helper.submit(lambda: providers.find_out(email), found, prio=1)

    def _picked(self, p):
        self._take_provider(p)
        good, _bad = addresses.parse(self.first.get_text())
        self.account.email = good[0][1] if good else ""
        self.nav.push(self._details_page())

    def _take_provider(self, p):
        self.provider = p
        a = self.account
        a.provider, a.auth, a.save_sent = p.key, p.auth, p.save_sent
        a.imap_host = a.smtp_host = ""
        if p.imap:
            self._take_servers(providers.ServerGuess(p.imap, p.smtp, p.key))

    def _take_servers(self, guess):
        a = self.account
        a.imap_host, a.imap_port, a.imap_security = guess.imap
        a.smtp_host, a.smtp_port, a.smtp_security = guess.smtp
        if guess.username_is_email is False:
            a.username = a.email.split("@")[0]

    # ------------------------------------------------------------ the second page: everything else
    @staticmethod
    def _group(page, title="", words=""):
        g = Adw.PreferencesGroup(title=title, description=words or None)
        page.add(g)
        return g

    @staticmethod
    def _entry(g, title, words="", secret=False, purpose=None):
        r = Adw.PasswordEntryRow() if secret else Adw.EntryRow()
        r.set_use_markup(False)
        r.set_title(title)
        r.set_text(words or "")
        if purpose is not None:
            r.set_input_purpose(purpose)
        g.add(r)
        return r

    def _row(self, title, words="", picture=None, side=None, kind=Adw.ActionRow):
        from .setrows import Part
        r = Part.dress(kind(), title, words)
        if picture:
            r.add_prefix(icon(picture, 20) if isinstance(picture, str) else picture)
        if side is not None:
            side.set_valign(Gtk.Align.CENTER)
            r.add_suffix(side)
        return r

    def _details_page(self, note=""):
        p, a, new = self.provider, self.account, self.old is None
        page = Adw.PreferencesPage()
        self.sheet = page
        g = self._group(page)
        self.trouble = Note("alert", "bad")
        self.trouble.set_visible(False)
        head = box(mark(p, 46), box(text(p.name if new else a.title, "big-title", cut=True), text(a.email or p.blurb, "dim", cut=True, wrap=False), vertical=True, gap=1, hexpand=True, valign=Gtk.Align.CENTER),
                   gap=14, margin_bottom=4)
        g.add(box(head, text(note, "dim", wrap=True) if note else None, self.trouble, vertical=True, gap=12))
        g = self._group(page)
        if not a.display_name:
            known = next((x.display_name for x in self.app.config.accounts if x.display_name), "")
            real = GLib.get_real_name() or ""
            a.display_name = known or (real if " " in real and real != "Unknown" else "")
        self.email = self._entry(g, "Your email address", a.email, purpose=Gtk.InputPurpose.EMAIL)
        self.name = self._entry(g, "Your name, the way people must see it", a.display_name)

        self.ways = self._group(page, "Signing in") if p.key == "gmail" else None
        self.signing = self._group(page, "" if self.ways else "Signing in")
        self._signing_rows = []
        self._fill_signing()

        g = self._group(page, "In the app")
        self.label = self._entry(g, "Short name for this mailbox, like Home or Work", a.label)
        self.colour = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(with_alpha=False, title="A colour for this mailbox"), valign=Gtk.Align.CENTER)
        c = Gdk.RGBA()
        c.parse(a.color)
        self.colour.set_rgba(c)
        g.add(self._row("Colour", "So you see at once which mailbox a message is in", "palette", self.colour))
        if not new:
            self.sig_row = self._row("Signature", signature_words(a.signature_html, a.signature)[:90] or "None yet", "signature", icon("chevron-right", 15, "dim"))
            self.sig_row.set_activatable(True)
            self.sig_row.connect("activated", lambda *_: self.nav.push(self._signature_page()))
            g.add(self.sig_row)
            self._more_addresses(page)
        self._servers(page)
        if not new:
            self._which_folder(page)
            g = self._group(page)
            rm = button("trash", "Remove this mailbox…", self._remove, css=("flat", "danger"))
            rm.set_halign(Gtk.Align.CENTER)
            g.add(rm)

        self.go = tool("check" if not new else "plug", "Save" if not new else "Connect", None, self._connect, css=("primary", "pill"), size=19)
        self.go.set_halign(Gtk.Align.CENTER)
        self._name_button()
        self.status = text("", ("dim", "small"), xalign=0.5, wrap=True)
        self.status.set_visible(False)
        bottom = box(self.go, self.status, vertical=True, gap=7, margin_top=10, margin_bottom=14, margin_start=20, margin_end=20)
        self.name.connect("entry-activated", lambda *_: self.password.grab_focus() if self.password.get_mapped() else self._connect())
        self.email.connect("entry-activated", lambda *_: self.name.grab_focus())

        def start():            # not in a filled box: one key would wipe it
            first = self.go if not new else self.email if not a.email else self.name if not a.display_name else self.password if self.password.get_mapped() else self.go
            first.grab_focus()
            if first is not self.email:
                self.email.select_region(0, 0)
            return False
        GLib.timeout_add(350, start)
        return self._page("Your details" if new else "Mailbox settings", page, bottom)

    # ------------------------------------------------------------ password, or Google's or Microsoft's own page
    def _fill_signing(self):
        p, a, g = self.provider, self.account, self.signing
        for r in self._signing_rows:
            g.remove(r)
        self._signing_rows = rows = []
        self.b_sign = None

        def add(r):
            g.add(r)
            rows.append(r)
            return r
        uses_page = a.auth.startswith("oauth")
        if self.ways is not None and not getattr(self, "way_cards", None):
            self.way_cards = ways = box(gap=10, homogeneous=True)
            first = None
            for auth, title, words in (("oauth-google", "Sign in with Google", "Safest. Needs two codes from Google once."),
                                       ("password", "App password", "Quicker to set up: 16 letters you paste.")):
                b = Gtk.ToggleButton(child=box(text(title, "strong", wrap=True), text(words, ("dim", "small"), wrap=True), vertical=True, gap=3), group=first)
                b.add_css_class("look-card")
                first = first or b
                b.set_active(a.auth == auth)
                b.connect("toggled", lambda b, x=auth: b.get_active() and a.auth != x and self._use(x))
                ways.append(b)
            self.ways.add(ways)
        self.password = Adw.PasswordEntryRow(title=p.password_label + (" (leave it empty to keep the saved one)" if self.old is not None and self.old.auth == "password" else ""))
        self.password.connect("entry-activated", lambda *_: self._connect())
        if not uses_page:
            add(self.password)
            if p.password_help:
                add(self._row("Where do I get that?" if p.key != "domain" else "Good to know", p.password_help, "help",
                              button("external", p.help_url_label, lambda: open_uri(p.help_url, self)) if p.help_url else None))
            return
        ms = a.auth == "oauth-microsoft"
        who = "Microsoft" if ms else "Google"
        cfg = self.app.config
        self.codes = None
        if ms and not cfg.get("microsoft_client_id"):
            row = Adw.EntryRow(title="Application (client) ID from Microsoft")
            row.connect("entry-activated", lambda *_: self._connect())
            self.codes = (add(row),)
            add(signin_setup.microsoft_howto(self))
        elif not ms and not (cfg.get("google_client_id") and oauth.google_secret(cfg)):
            one, two = Adw.EntryRow(title="Client ID (ends in .apps.googleusercontent.com)"), Adw.PasswordEntryRow(title="Client secret")
            signin_setup.watch_google_rows(one, two)
            one.connect("entry-activated", lambda *_: two.grab_focus())
            two.connect("entry-activated", lambda *_: self._connect())
            self.codes = (add(one), add(two))

            def loaded(cid, secret):
                one.set_text(cid)
                two.set_text(secret)
                self._hush()
                self.say("Google's file is in. Now press the button.")
            add(signin_setup.load_file_row(lambda: signin_setup.pick_client_file(self.get_root(), loaded, self._wrong)))
            add(signin_setup.google_howto(self))
        done = self.signed_in or (self.old is not None and self.old.auth == a.auth and self._has_token())
        if self.old is not None:            # a new one has the big button below for this
            self.b_sign = button("external", "Sign in again" if done else "Sign in", self._sign_in, css=("soft-button",))
        add(self._row(f"Signed in with {who}" if done else f"Sign in with {who}", f"Your browser opens on {who}'s own page. Sign in there, then come back here.", "person-check" if done else "person", self.b_sign))

    def _has_token(self):
        try:
            return bool(keyring.lookup(self.account.id, "refresh-token"))
        except keyring.KeyringError:
            return False

    def _use(self, auth):
        self.account.auth = auth
        GLib.idle_add(lambda: (self._fill_signing(), self._name_button(), False)[2])

    def _name_button(self):
        """The big button says what happens when you press it."""
        page = {"oauth-google": "Google", "oauth-microsoft": "Microsoft"}.get(self.account.auth)
        if self.old is not None:
            restyle(self.go, "check", "Save")
        elif page and not self.signed_in:
            restyle(self.go, "external", f"Sign in with {page}")
        else:
            restyle(self.go, "plug", "Connect")

    # ------------------------------------------------------------ other addresses, servers, folders
    def _more_addresses(self, page):
        self.others = self._group(page, "Other addresses", "Addresses whose mail also arrives in this mailbox. You can write from them too.")
        self.other_rows = []
        add = Adw.EntryRow(title="Add an address")
        add.set_show_apply_button(True)

        def put(*_):
            good, bad = addresses.parse(add.get_text())
            if not good or bad:
                toast(self, "That isn't a complete email address")
                return
            for _n, e in good:
                if e.lower() not in [x.lower() for x in self.account.aliases + [self.account.email]]:
                    self.account.aliases = self.account.aliases + [e]
            add.set_text("")
            show()

        def drop(e):
            self.account.aliases = [x for x in self.account.aliases if x != e]
            show()

        def show():
            for r in self.other_rows:
                self.others.remove(r)
            self.other_rows = [self._row(e, "", "at", button("close", "Take away", lambda x=e: drop(x), css=("flat",), size=14)) for e in self.account.aliases]
            for r in self.other_rows:
                self.others.add(r)
        add.connect("apply", put)
        self.others.add(add)
        show()

    def _servers(self, page):
        a = self.account
        g = self._group(page)
        self.adv = fold = Adw.ExpanderRow(title="Mail servers", subtitle="Filled in for you" if a.imap_host else "I look for them when you press Connect")
        fold.add_prefix(icon("server", 20))
        g.add(fold)

        def entry(title, words):
            r = Adw.EntryRow(title=title)
            r.set_text(words or "")
            fold.add_row(r)
            return r

        def number(title, value):
            r = Adw.SpinRow.new_with_range(1, 65535, 1)
            r.set_title(title)
            r.set_value(value)
            fold.add_row(r)
            return r

        def safety(title, value):
            r = Adw.ComboRow(title=title, model=Gtk.StringList.new([w for _k, w in SECURITY]))
            r.set_selected(1 if value in ("starttls", "none") else 0)        # a connection without encryption is never offered
            fold.add_row(r)
            return r
        self.imap_host, self.imap_port, self.imap_sec = entry("Incoming server (IMAP)", a.imap_host), number("Incoming port", a.imap_port), safety("Incoming safety", a.imap_security)
        self.smtp_host, self.smtp_port, self.smtp_sec = entry("Outgoing server (SMTP)", a.smtp_host), number("Outgoing port", a.smtp_port), safety("Outgoing safety", a.smtp_security)
        self.user = entry("User name, when it isn't your email address", a.username)
        self.untrusted = self._row("Accept my server's certificate", "Only for your own hosting server, when its certificate is made out to another name. I remember exactly that one, and stop if it ever changes.", kind=Adw.SwitchRow)
        self.untrusted.set_active(a.allow_untrusted)
        self.save_sent = self._row("Keep a copy of what I send in Sent", "Gmail, Outlook and Yahoo do that by themselves", kind=Adw.SwitchRow)
        self.save_sent.set_active(a.save_sent)
        fold.add_row(self.untrusted)
        fold.add_row(self.save_sent)
        if self.old is None and self.provider.key == "other" and not a.imap_host:
            fold.set_subtitle("Leave them empty, and I look for them")

    def _show_servers(self):
        a = self.account
        self.imap_host.set_text(a.imap_host)
        self.imap_port.set_value(a.imap_port)
        self.imap_sec.set_selected(1 if a.imap_security in ("starttls", "none") else 0)
        self.smtp_host.set_text(a.smtp_host)
        self.smtp_port.set_value(a.smtp_port)
        self.smtp_sec.set_selected(1 if a.smtp_security in ("starttls", "none") else 0)
        self.user.set_text(a.username)
        self.save_sent.set_active(a.save_sent)

    def _which_folder(self, page):
        """For servers that don't say which folder is which, or say it wrong."""
        a = self.account
        all_ = [f for f in self.app.store.folders(a.id) if f["selectable"] and f["special"] != "inbox"]
        self.roles = {}
        if not all_:
            return
        all_.sort(key=lambda f: F.place(f).lower())
        g = self._group(page)
        fold = Adw.ExpanderRow(title="Which folder is which", subtitle="Only when something lands in the wrong place")
        fold.add_prefix(icon("folder", 20))
        g.add(fold)
        for role, words in ROLES:
            now = next((i for i, f in enumerate(all_) if f["special"] == role), None)
            r = self._row(words, kind=Adw.ComboRow)
            r.set_model(Gtk.StringList.new(["I choose for you"] + [" › ".join(F.parts(f)) for f in all_]))
            chosen = (a.folders or {}).get(role)
            at = next((i for i, f in enumerate(all_) if f["path"] == chosen), None)
            r.set_selected(0 if at is None else at + 1)
            if at is None and now is not None:
                r.set_subtitle(f"Now: {' › '.join(F.parts(all_[now]))}")
            fold.add_row(r)
            self.roles[role] = (r, all_)

    # ------------------------------------------------------------ signature
    def _signature_page(self, alone=False):
        from .editor import RichEditor
        a = self.account
        ed = RichEditor(small=True, hint="Your name, phone number, website…")
        ed.add_css_class("sheet")
        ed.set_overflow(Gtk.Overflow.HIDDEN)
        ed.set_vexpand(True)
        ed.set_html(a.signature_html or text_to_html(a.signature))
        others = [x for x in self.app.config.accounts if x.id != a.id and (x.signature_html or x.signature)]

        def save():
            def got(html):
                words = html_to_plain(html).strip()
                a.signature_html = html if words or "<img" in html else ""
                a.signature = words
                if self.old is not None:
                    self.old.signature, self.old.signature_html = a.signature, a.signature_html
                    self.app.config.save()
                    win = self.app.window.window
                    if win is not None and win.dialog is not None:
                        win.dialog.refresh("writing")
                if alone:
                    if self.on_done:
                        self.on_done(a)
                    self.app.window.get().toast("Your signature is saved")
                    self.close()
                else:
                    self.sig_row.set_subtitle(signature_words(a.signature_html, a.signature)[:90] or "None yet")
                    self.nav.pop()
            ed.get_html(got)
        b = tool("check", "Save the signature", None, save, css=("primary", "pill"))
        b.set_halign(Gtk.Align.CENTER)
        col = box(text(f"These lines come under the messages you write from {a.title}.", "dim", wrap=True), ed, vertical=True, gap=12, margin_start=20, margin_end=20, margin_bottom=8)
        if others:
            m = menu_button("copy", "Use the one of another mailbox", None, lambda: [[Item(x.title, "signature", lambda x=x: ed.set_html(x.signature_html or text_to_html(x.signature))) for x in others]], arrow=True)
            m.set_halign(Gtk.Align.START)
            col.append(m)
        page = self._page("Signature", col, box(b, vertical=True, margin_top=8, margin_bottom=14))
        GLib.timeout_add(400, lambda: (ed.focus_text(), False)[1])
        self.sig_editor = ed
        return page

    # ------------------------------------------------------------ connecting
    def say(self, words):
        self.status.set_label(words)
        self.status.set_visible(bool(words))

    def _busy(self, on, words=""):
        self.go.set_sensitive(not on)
        busy(self.go, on)
        self.working = on
        self.say(words)

    working = False

    def _hush(self):
        self.trouble.set_visible(False)

    def _wrong(self, words, where=None, servers=False, title="That didn't work"):
        self._busy(False)
        self.trouble.say(title, str(words))
        self.trouble.set_visible(True)
        self.sheet.scroll_to_top()
        if servers:
            self.adv.set_expanded(True)
        if where is not None:
            where.grab_focus()

    def _collect(self):
        a = self.account
        good, _bad = addresses.parse(self.email.get_text())
        a.email = good[0][1] if good else self.email.get_text().strip()
        a.display_name, a.label = self.name.get_text().strip(), self.label.get_text().strip()
        c = self.colour.get_rgba()
        a.color = "#{:02x}{:02x}{:02x}".format(*(int(round(v * 255)) for v in (c.red, c.green, c.blue)))
        a.imap_host, a.imap_port, a.imap_security = self.imap_host.get_text().strip(), int(self.imap_port.get_value()), SECURITY[self.imap_sec.get_selected()][0]
        a.smtp_host, a.smtp_port, a.smtp_security = self.smtp_host.get_text().strip(), int(self.smtp_port.get_value()), SECURITY[self.smtp_sec.get_selected()][0]
        a.username, a.allow_untrusted, a.save_sent = self.user.get_text().strip(), self.untrusted.get_active(), self.save_sent.get_active()
        for role, (r, all_) in getattr(self, "roles", {}).items():
            i = r.get_selected()
            chosen = dict(a.folders or {})
            chosen.pop(role, None)
            if i:
                chosen[role] = all_[i - 1]["path"]
            a.folders = chosen
        return a

    def _keep_codes(self):
        """The two codes from Google, or the one from Microsoft. Says what's missing."""
        a, cfg = self.account, self.app.config
        if not getattr(self, "codes", None):
            return True
        if a.auth == "oauth-microsoft":
            cid = self.codes[0].get_text().strip().strip("\"'")
            if not cid:
                self._wrong("Paste the Application (client) ID from Microsoft first. “How do I get this?” shows you where it is.", self.codes[0], title="One thing is missing")
                return False
            cfg.set("microsoft_client_id", cid)
            return True
        cid, secret = signin_setup.tidy_pair(self.codes[0].get_text(), self.codes[1].get_text())
        if not signin_setup.looks_like_id(cid):
            self._wrong("Paste the Client ID from Google in the first box, or load Google's file." if not cid else "That Client ID isn't complete. It ends in .apps.googleusercontent.com.", self.codes[0], title="One thing is missing")
            return False
        if not secret:
            self._wrong("Paste the Client secret from Google in the second box.", self.codes[1], title="One thing is missing")
            return False
        try:
            oauth.set_google_app(cfg, cid, secret)
        except Exception as e:
            self._wrong(e)
            return False
        return True

    def _sign_in(self):
        a = self._collect()
        self._hush()
        if not addresses.is_good(a.email):
            self._wrong("Type your email address first.", self.email, title="One thing is missing")
            return
        if not self._keep_codes():
            return
        self._busy(True, "Waiting for you to sign in in your browser…")
        cfg, stop = self.app.config, self.stop

        def work():
            return oauth.interactive_sign_in(a.auth, cfg, a.email, lambda uri: GLib.idle_add(lambda: (open_uri(uri, self), False)[1]), stop=stop)

        def back(tokens, err):
            if self.closed:
                return
            if err:
                self._wrong(err)
                return
            try:
                oauth.remember(a.id, *tokens, f"DadsFam Mail: {a.email}")
            except keyring.KeyringError as e:
                self._wrong(e)
                return
            self.signed_in = True
            if self.b_sign is not None:
                restyle(self.b_sign, "check", "Signed in")
            self._name_button()
            self._busy(False)
            self._connect()
        self._apart(work, back)

    def _apart(self, work, back):
        """On its own thread, because it may take minutes. back(result, error) on the main thread."""
        def run():
            try:
                got, err = work(), None
            except Exception as e:
                got, err = None, e
            GLib.idle_add(lambda: (back(got, err), False)[1])
        threading.Thread(target=run, daemon=True).start()

    def _connect(self):
        if self.working:
            return
        a, old = self._collect(), self.old
        self._hush()
        if not addresses.is_good(a.email):
            self._wrong("That email address isn't complete. It has an @ in the middle, like nomsa@example.com.", self.email, title="One thing is missing")
            return
        slip = addresses.slip(a.email) if old is None else None
        if slip and a.email != self._sure:
            self._sure = a.email
            self._wrong(f"Did you mean {slip}? Change it above, or press the button again to keep it.", self.email, title="Check your address")
            return
        pw, uses_page = self.password.get_text(), a.auth.startswith("oauth")
        if uses_page and not self.signed_in and not (old is not None and old.auth == a.auth and self._has_token()):
            self._sign_in()
            return
        if not uses_page and not pw and (old is None or old.auth != "password"):
            self._wrong(f"Type your {self.provider.password_label.lower()}.", self.password, title="One thing is missing")
            return
        if not a.display_name:
            a.display_name = a.email.split("@")[0].replace(".", " ").title()
        if old is not None and not pw and not self.signed_in and all(getattr(a, k) == getattr(old, k) for k in LOGIN):
            self._saved(again=a.folders != old.folders)          # only its name, colour or such: nothing to try out
            return
        find = not a.imap_host or not a.smtp_host
        self._busy(True, "Looking for your mail server…" if find else "Trying it out…")
        cfg = self.app.config

        def work():
            if find:
                p, guess = providers.find_out(a.email)
                if not guess:
                    raise engine.MailError("I couldn't find the mail server for this address. Type the servers your provider gave you in the boxes under Mail servers.", "detect")
                if p.auth == "oauth-microsoft" and not uses_page:
                    raise engine.MailError(f"This mailbox is at {p.name}. Go back and pick {p.name}, so you can sign in on their own page.", "provider")
                self._take_servers(guess)
                a.save_sent = p.save_sent
                GLib.idle_add(lambda: (self._show_servers(), self.say("Found it. Trying it out…"), False)[2])
            test = None if uses_page else pw or keyring.lookup(a.id, "password")
            was = (a.smtp_host, a.smtp_port, a.smtp_security)
            engine.test_account(a, cfg, test)
            if (a.smtp_host, a.smtp_port, a.smtp_security) != was:
                self.fixed = f"I put your outgoing settings right: {a.smtp_host}, port {a.smtp_port}."
            if self.closed:
                return
            if not uses_page and pw:
                keyring.store(a.id, "password", pw, f"DadsFam Mail: {a.email}")
            if uses_page:
                keyring.clear(a.id, "password")

        def back(_got, err):
            if self.closed:
                return
            if err:
                e = engine.friendly(err, a.imap_host)
                self._wrong(e, servers=e.kind in ("network", "detect", "cert"), where=self.password if e.kind == "auth" and not uses_page else None)
            else:
                self._saved(again=True)
        self._apart(work, back)

    def _saved(self, again):
        a, cfg, win = self.account, self.app.config, self.app.window.get()
        self.kept = True
        self._busy(False)
        if not a.allow_untrusted:
            certpins.clear(a.id)
        if self.old is not None:
            cfg.update_account(a)
            a = cfg.account(a.id) or a
        else:
            cfg.add_account(a)
        if again:
            self.app.service.start_account(a)
        if self.on_done:
            self.on_done(a)
        win.on_accounts_changed(select_account=a.id if self.old is None else None)
        win.toast((f"{a.email} is connected" if self.old is None else "Saved") + (f". {self.fixed}" if self.fixed else ""), timeout=8 if self.fixed else 4)
        self.close()

    def _remove(self):
        from .preferences import remove_account
        remove_account(self.app, self.account, self, self.close)

