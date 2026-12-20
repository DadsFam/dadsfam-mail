"""Settings: a list of pages on the left, the page on the right, and a search box that finds any setting."""
from gi.repository import Adw, Gdk, GLib, GObject, Graphene, Gsk, Gtk

from . import APP_NAME, SECRET_STORE, VERSION, WINDOWS, autostart
from . import appearance as A
from . import drawing, signin_setup
from .clean import FONTS, signature_words, text_to_html
from .setrows import Part, button, search_words
from .ui_util import css_color_class, open_uri
from .widgets import (Item, Page, WrapBox, ask, box, empty, icon, menu_button, name_it, restyle, shortcut, text, toast)
from .zoom import STEPS


class Settings(Adw.Dialog):
    def __init__(self, app, page=None):
        super().__init__(title="Settings", width_request=340, height_request=320)
        self.app = app
        self.parts, self.making = {}, None
        from .rules_ui import fill_rules
        from .shield_prefs import fill_junk
        self.pages = {"boxes": ("Mailboxes", "mailbox", fill_boxes), "reading": ("Reading", "mail-open", fill_reading),
                      "writing": ("Writing", "pencil", fill_writing), "look": ("Look", "palette", fill_look),
                      "alerts": ("Alerts", "bell", fill_alerts), "rules": ("Rules", "filter", fill_rules),
                      "junk": ("Junk and scams", "shield-check", fill_junk), "privacy": ("Privacy", "lock", fill_privacy),
                      "updates": ("Updates", "download", fill_updates)}
        self.toasts = Adw.ToastOverlay()
        self.set_child(self.toasts)
        self.split = Adw.NavigationSplitView(min_sidebar_width=220, max_sidebar_width=250, sidebar_width_fraction=0.26)
        self.toasts.set_child(self.split)

        self.find = Gtk.SearchEntry(placeholder_text="Find a setting", margin_start=12, margin_end=12, margin_bottom=8)
        self.find.connect("search-changed", self._search)
        self.find.connect("stop-search", lambda e: e.set_text("") if e.get_text() else self.close())
        self.find.connect("activate", lambda *_: self._go(self.hits[0]) if self.hits and self.find.get_text().strip() else None)
        self.hits = []
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list.add_css_class("nav-list")
        self.list.add_css_class("settings-nav")
        self.list.update_property([Gtk.AccessibleProperty.LABEL], ["Settings pages"])
        self.rows = {}
        for key, (title, picture, _fill) in self.pages.items():
            tile = box(icon(picture, 17, (), None), css="nav-tile", valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, hexpand=False)
            tile.get_first_child().set_hexpand(True)
            row = Gtk.ListBoxRow(child=box(tile, text(title, cut=True, expand=True), gap=11))
            row.key = key
            self.rows[key] = row
            self.list.append(row)
        self.list.connect("row-selected", lambda _l, r: r is not None and self.open_page(r.key, from_list=True))
        self.list.connect("row-activated", lambda _l, r: (self.open_page(r.key), self.split.set_show_content(True)))
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, child=self.list)
        side = Adw.ToolbarView(content=box(self.find, sc, vertical=True))
        side.add_top_bar(Adw.HeaderBar())
        self.split.set_sidebar(Adw.NavigationPage(title="Settings", child=side))

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120, hhomogeneous=False)
        main = Adw.ToolbarView(content=self.stack)
        main.add_top_bar(Adw.HeaderBar())
        self.content = Adw.NavigationPage(title="Settings", child=main)
        self.split.set_content(self.content)
        small = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 690px"))
        small.add_setter(self.split, "collapsed", True)
        self.add_breakpoint(small)
        shortcut(self, "<Control>f", self.find.grab_focus, scope=Gtk.ShortcutScope.LOCAL)
        self.connect("closed", self._closed)
        self.here = None
        self.open_page(page or "boxes")
        self.split.set_show_content(bool(page))

    def present(self, parent=None):
        """Nearly as big as the window it's in, so most pages fit without scrolling."""
        w, h = (parent.get_width(), parent.get_height()) if parent is not None else (0, 0)
        if w < 200 or h < 200:
            w, h = 1200, 900
        self.set_content_width(int(max(360, min(1040, w * 0.94))))
        self.set_content_height(int(max(420, min(860, h * 0.93))))
        return Adw.Dialog.present(self, parent)

    def toast(self, words, button=None, run=None, timeout=4):
        return toast(self, words, button, run, timeout)

    def _closed(self, *_):
        for p in self.parts.values():          # closing straight after a paste still saves it
            for fn in getattr(p, "on_close", ()):
                try:
                    fn()
                except Exception as e:
                    print("settings:", e)

    # ------------------------------------------------------------ pages
    def part(self, key):
        p = self.parts.get(key)
        if p is None:
            title, _picture, fill = self.pages[key]
            p = self.parts[key] = Part(self, key, title, fill)
            self.stack.add_named(p.page, key)
        return p

    def open_page(self, key, from_list=False):
        if key not in self.pages:
            key = "boxes"
        p = self.part(key)
        self.here = key
        self.stack.set_visible_child(p.page)
        self.content.set_title(p.title)
        if not from_list or self.split.get_collapsed():
            self.split.set_show_content(True)
        if self.list.get_selected_row() is not self.rows[key]:
            self.list.select_row(self.rows[key])
        if self.find.get_text() and from_list:
            self.find.set_text("")

    def refresh(self, *keys):
        for k in keys:
            if k in self.parts:
                self.parts[k].refresh()

    def refresh_rules(self):
        self.refresh("rules")

    def on_accounts_changed(self, lists=True):
        """The main window says so whenever a mailbox was added, changed, removed or switched on or off."""
        self.refresh(*(("boxes",) if lists else ()), "writing", "alerts", "rules")

    # ------------------------------------------------------------ finding a setting
    def _search(self, *_):
        words = search_words(self.find.get_text())
        if not words:
            self.hits = []
            if self.here:
                self.open_page(self.here, from_list=True)
            return
        hits = []
        for key in self.pages:
            p = self.part(key)
            for hay, title, under, row in p.found:
                where = p.title.lower()
                if all(w in hay or w in where for w in words):
                    t = title.lower()
                    score = 0 if t.startswith(words[0]) else 1 if all(w in t for w in words) else 2 if all(w in hay for w in words) else 3
                    hits.append((score, key, title, under, row))
        hits.sort(key=lambda h: h[0])
        self.hits = hits
        old = self.stack.get_child_by_name("found")
        if old is not None:
            self.stack.remove(old)
        if hits:
            page = Adw.PreferencesPage()
            g = Adw.PreferencesGroup()
            page.add(g)
            for hit in hits[:40]:
                _s, key, title, under, _row = hit
                r = Part.dress(Adw.ActionRow(), title, f"In {self.pages[key][0]}" + (f"  ·  {under}" if under else ""))
                r.set_subtitle_lines(2)
                r.add_prefix(icon(self.pages[key][1], 19, "accent-text"))
                r.add_suffix(icon("chevron-right", 15, "dim"))
                r.set_activatable(True)
                r.connect("activated", lambda _r, h=hit: self._go(h))
                g.add(r)
        else:
            page = Page("search", "No setting like that", "Try another word, like “pictures”, “signature” or “colour”.")
        self.stack.add_named(page, "found")
        self.stack.set_visible_child(page)
        self.list.unselect_all()
        self.content.set_title("Found")

    def _go(self, hit):
        _score, key, _title, _under, row = hit
        self.hits = []
        self.find.set_text("")
        self.open_page(key)
        self.show_row(row)

    def show_row(self, row):
        """Scroll to a row and let it light up for a moment."""
        def go():
            up = row.get_parent()
            while up is not None:                     # inside something that's folded away
                if isinstance(up, Adw.ExpanderRow):
                    up.set_expanded(True)
                up = up.get_parent()
            row.grab_focus()
            row.add_css_class("found-row")
            GLib.timeout_add(1800, lambda: (row.remove_css_class("found-row"), False)[1])
            return False
        GLib.timeout_add(180, go)


def _wrapped(*made):
    """Buttons next to each other, or under each other when the window is narrow."""
    w = WrapBox(gap=6, row_gap=6)
    for b in made:
        w.append(b)
    return w


# ---------------------------------------------------------------- mailboxes
def fill_boxes(p):
    app, cfg, win = p.app, p.cfg, p.app.window.get()
    p.group("Your mailboxes", "Switch one off to pause it. Your mail itself stays safe at your mail provider.")
    accounts = cfg.accounts
    for i, acc in enumerate(accounts):
        state, why, _kind = app.service.state(acc.id)
        dot = box(css="dot", valign=Gtk.Align.CENTER)
        dot.add_css_class(css_color_class(dot, acc.color))
        sw = Gtk.Switch(active=acc.enabled, tooltip_text="On, or paused")
        name_it(sw, f"{acc.title} is on")
        sw.connect("notify::active", lambda s, _p, a=acc.id: _switch_box(p, a, s.get_active()))

        def more(a=acc, n=i):
            return [[Item("Change…", "sliders", lambda: win.edit_account(a.id)),
                     Item("Signature…", "signature", lambda: win.edit_account(a.id, page="signature")),
                     Item("Higher in the list", "up", lambda: _move_box(p, a.id, -1), enabled=n > 0),
                     Item("Lower in the list", "down", lambda: _move_box(p, a.id, 1), enabled=n < len(accounts) - 1)],
                    [Item("Remove…", "trash", lambda: remove_account(app, a, p.dialog), danger=True)]]
        change = button("sliders", "Change", lambda a=acc.id: win.edit_account(a), "Password, name, colour and servers", css=("flat",))
        p.dialog.split.bind_property("collapsed", change, "visible", GObject.BindingFlags.SYNC_CREATE | GObject.BindingFlags.INVERT_BOOLEAN)
        row = p.row(acc.title, why if state == "error" else acc.email if acc.label else acc.imap_host, dot,
                    [sw, change, menu_button("more", "More", f"More for {acc.title}", more, css=("flat",), width=220)],
                    run=lambda a=acc.id: win.edit_account(a), also="account address password server imap smtp name signature remove delete order sort first last move")
        if state == "error":
            row.add_prefix(icon("alert", 20, "bad-text"))
    if not accounts:
        p.row("No mailboxes yet", "Press the button below to add your first one.", "mailbox")
    p.buttons(button("plus", "Add a mailbox", win.add_account, css=("solid", "pill")),
              None if WINDOWS else button("import", "Bring over from Evolution", win.import_evolution, css=("soft-button", "pill")))

    p.group("New mail")
    p.pick("Look for new mail", "Most mailboxes also tell me the moment something arrives.", "check_minutes",
           [(m, "Every minute" if m == 1 else f"Every {m} minutes") for m in (1, 2, 3, 5, 10, 15, 30)] + [(60, "Every hour")],
           also="check refresh interval often")
    p.switch("Have new messages ready", "Fetches them in the background, so they open straight away. Switch it off when your internet is limited.",
             "download_ahead", also="download data prefetch")

    p.group("Space on this computer")
    row = p.pick("Keep opened mail here", "", "keep_mail_mb",
                 [(250, "Up to 250 MB"), (500, "Up to 500 MB"), (1000, "Up to 1 GB"), (3000, "Up to 3 GB"), (0, "All of it")],
                 run=lambda v: v and app.service.helper.submit(lambda: app.store.trim_bodies(v * 1024 * 1024), lambda *_: used()),
                 also="disk space storage offline")

    def used():
        from .mime import human_size
        app.service.helper.submit(app.store.bodies_size, lambda got, err: err or row.set_subtitle(
            f"So it opens at once, also without internet. Now using {human_size(got[0])}. The oldest goes first; nothing is deleted at your mail provider."))
    used()

    def clear():
        ask(p.dialog, "Free up the space now?", "The copies of opened messages go from this computer. Your mail stays at your mail provider, "
            "and a message is fetched again when you open it.", [("no", "Keep them", ""), ("go", "Free it up", "go")],
            lambda _r: app.service.helper.submit(app.store.drop_bodies, lambda _x, e: (used(), p.dialog.toast("Couldn't do that now" if e else "Done"))))
    p.row("Free up space now", "Takes away the copies on this computer only", "broom", run=clear, arrow=True, also="clear cache clean")
    signin_setup.fill(p)


def _switch_box(p, account_id, on):
    acc = p.cfg.account(account_id)
    if not acc:
        return
    acc.enabled = on
    p.cfg.update_account(acc)
    if on:
        p.app.service.start_account(acc)
    else:
        p.app.service.stop_account(acc.id)
    p.app.window.get().on_accounts_changed(refresh_prefs_lists=False)      # not the list this switch is in


def _move_box(p, account_id, by):
    if p.cfg.move_account(account_id, by):
        p.app.window.get().on_accounts_changed()


def remove_account(app, acc, parent, done=None):
    from . import certpins, keyring, oauth
    cfg = app.config
    own = [r for r in cfg.get("rules") or [] if r.get("account") == acc.id]
    waiting = [r for r in app.service.outbox_rows() if r["account"] == acc.id]
    words = "It goes away from DadsFam Mail on this computer. Your mail stays at your mail provider, and you can add the mailbox again any time."
    if own:
        words += f"\n\nIts {len(own)} own rule{'s go' if len(own) != 1 else ' goes'} too."
    if waiting:
        words += f"\n\nCareful: {len(waiting)} message{'s' if len(waiting) != 1 else ''} in your Outbox {'have' if len(waiting) != 1 else 'has'}n't gone out yet."

    def go(_r):
        app.service.stop_account(acc.id)
        for r in waiting:
            app.service.cancel_send(r["id"])
        cfg.remove_account(acc.id)
        if own:
            cfg.set("rules", [r for r in cfg.get("rules") or [] if r.get("account") != acc.id])
        if acc.id in (cfg.get("spam_seeded") or []):
            cfg.set("spam_seeded", [x for x in cfg.get("spam_seeded") or [] if x != acc.id])
        app.store.forget_account(acc.id)
        keyring.clear(acc.id)
        certpins.clear(acc.id)
        oauth.forget(acc.id)
        win = app.window.get()
        win.on_accounts_changed()
        win.toast(f"{acc.email} is removed from this computer")
        if done:
            done()
    ask(parent, f"Remove {acc.email}?", words, [("no", "Keep it", ""), ("go", "Remove it", "danger")], go, start="no")


# ---------------------------------------------------------------- reading
def fill_reading(p):
    app, cfg = p.app, p.cfg
    p.group("Opening mail")
    p.pick("An opened message counts as read", "", "mark_read",
           [("now", "Straight away"), ("soon", "After 3 seconds"), ("never", "Only when I say so")], also="unread mark seen")
    p.pick("After I delete, archive or move one", "", "after_delete", [("next", "Open the next message"), ("list", "Go back to the list")],
           also="next message trash junk bin")
    p.switch("Put a conversation together", "One line in the list for a message and all its replies, with the older ones folded above the newest",
             "conversations", run=lambda _on: app.window.get().listpane.reload_now(top=True), also="thread group replies gmail")
    p.group("Pictures in mail")
    pictures(p)

    p.group("Copies of mail")
    folder = p.row("Where saved files go", "", "folder", [button("folder", "Change", lambda: pick_folder(), css=("flat",))], also="download attachments save folder")

    def show():
        from . import files
        folder.set_subtitle(files.last_folder(app))

    def pick_folder():
        from gi.repository import Gio
        from . import files
        d = Gtk.FileDialog(title="Where must saved files go?", initial_folder=Gio.File.new_for_path(files.last_folder(app)))

        def got(d, res):
            try:
                f = d.select_folder_finish(res)
            except GLib.Error:
                return
            if f and f.get_path():
                cfg.set("save_email_folder", f.get_path())
                show()
        d.select_folder(p.dialog.get_root(), None, got)
    show()


def pictures(p):
    cfg = p.cfg
    p.pick("Pictures from the internet", "A hidden picture lets a sender see that you opened their mail, and where you are. So they wait until you say yes.",
           "remote_images", [("ask", "Ask me first"), ("always", "Always show them")], also="images remote tracking privacy block")
    names = sorted(cfg.get("trusted_senders") or [])
    fold = p.fold("Senders whose pictures always show", f"{len(names)} of them" if names else "Nobody yet. Press “Always from them” above a message.", "image",
                  also="trusted")
    fold.set_enable_expansion(bool(names))

    def drop(who, row):
        cfg.set("trusted_senders", [x for x in cfg.get("trusted_senders") or [] if x != who])
        fold.remove(row)
        left = len(cfg.get("trusted_senders") or [])
        fold.set_subtitle(f"{left} of them" if left else "Nobody yet")
    for who in names[:200]:
        row = p.dress(Adw.ActionRow(), who)
        row.add_suffix(button("close", "Take away", lambda w=who, r=row: drop(w, r), css=("flat",), size=14))
        fold.add_row(row)


# ---------------------------------------------------------------- writing
def fill_writing(p):
    from .editor import dictionaries, language_name, spell_languages
    app, cfg, win = p.app, p.cfg, p.app.window.get()
    on = [a for a in cfg.accounts if a.enabled]
    p.group("Sending")
    p.pick("Time to change your mind", "After you press Send, the message waits a moment, so you can still stop it.", "undo_send",
           [(0, "Send at once"), (5, "5 seconds"), (8, "8 seconds"), (15, "15 seconds"), (30, "30 seconds"), (60, "1 minute")], also="undo send delay cancel")
    if len(on) > 1:
        p.pick("Write from", "When no mailbox is open, for instance in All inboxes", "default_from",
               [("", f"{on[0].title} (the first one)")] + [(a.id, a.title) for a in on[1:]], also="default account sender mailbox")
    _web_addresses(p)

    p.group("Your words", "How a new message starts. You can still change it while you write.")
    p.pick("Letters", "", "write_font", [(k, v[0]) for k, v in FONTS.items()], also="font typeface")
    p.pick("Size", "", "write_size", [(13, "Small"), (15, "Normal"), (17, "Big"), (20, "Very big")], also="font text size")
    have = [] if WINDOWS else dictionaries()
    if have:
        p.switch("Underline spelling mistakes", "Right-click a word to see better ones", "compose_spellcheck", also="spell check")
        now = spell_languages()
        fold = p.fold("Languages to check", ", ".join(language_name(x) for x in now), "spellcheck", also="spelling dictionary afrikaans english")

        def tick(code, yes):
            old = [x for x in spell_languages() if x != code]
            cfg.set("spell_languages", (old + [code]) if yes else old)
            fold.set_subtitle(", ".join(language_name(x) for x in spell_languages()))
        for code in have[:60]:
            row = p.dress(Adw.ActionRow(), language_name(code))
            c = Gtk.CheckButton(active=code in now, valign=Gtk.Align.CENTER)
            c.connect("toggled", lambda b, x=code: tick(x, b.get_active()))
            row.add_prefix(c)
            row.set_activatable_widget(c)
            fold.add_row(row)
        fold.add_row(p.dress(Adw.ActionRow(), "Missing a language?", "Install its hunspell dictionary with your software app, then start DadsFam Mail again."))

    p.group("Signatures", "The few lines under your message, like your name and phone number")
    p.switch("Under new messages", "", "signature_on", also="signature")
    p.switch("Under replies and forwards", "", "signature_on_replies", also="signature")
    for a in on:
        p.row(a.title, signature_words(a.signature_html, a.signature)[:90] or "No signature yet", "signature", run=lambda x=a.id: win.edit_account(x, page="signature"), arrow=True, also="signature")

    p.group("Saved replies", "Words you send often, ready to use again while you write", also="template quick text")
    saved = cfg.get("saved_replies") or []
    for r in saved:
        p.row(r["name"], " ".join((r.get("text") or "").split())[:100], "bubble-text",
              [button("trash", "Delete", lambda x=r: _drop_reply(p, x), css=("flat", "danger"))], run=lambda x=r: edit_reply(p, x), also="template canned")
    if not saved:
        p.row("None yet", "For instance your address, your bank details or “Thank you, I'll phone you tomorrow.”", "bubble-text", also="template canned")
    p.buttons(button("plus", "New saved reply", lambda: edit_reply(p)))


def _web_addresses(p):
    """Email addresses on web pages: which program opens them."""
    from . import mailapp
    if not mailapp.can_be_ours():                              # (it runs without being installed)
        return
    use = button("mail", f"Use {APP_NAME}", lambda: press())
    done = icon("check", 20, "good-text")
    row = p.row("Email addresses on web pages", "", "mail", [use, done], also="default browser mail app program website click link mailto standard")
    tries = [0]

    def show():
        ours, name = mailapp.now()
        row.set_subtitle(f"Click one, and {APP_NAME} starts a new message" if ours else
                         f"They open in {name} now" if name else "Click one to start a message to that person")
        use.set_visible(not ours)
        done.set_visible(ours)
        return ours

    def look():                                               # Windows' own settings are open: see what comes of it
        tries[0] -= 1
        return row.get_mapped() and not show() and tries[0] > 0

    def press():
        if mailapp.make_ours():
            p.dialog.toast(f"Email addresses on web pages open in {APP_NAME} now")
        elif WINDOWS:
            p.dialog.toast(f"Windows Settings opens. Press MAILTO there and pick {APP_NAME}.", timeout=12)
            if tries[0] <= 0:
                GLib.timeout_add_seconds(2, look)
            tries[0] = 90
        else:
            p.dialog.toast("Your computer didn't allow that. You can also choose it in its own settings, under Default Apps.", timeout=10)
        show()
    show()


def _drop_reply(p, r):
    was = p.cfg.get("saved_replies") or []
    p.cfg.set("saved_replies", [x for x in was if x is not r and x["name"] != r["name"]])
    p.refresh()

    def back():
        p.cfg.set("saved_replies", was)
        p.refresh()
    p.dialog.toast(f"“{r['name']}” is gone", "Undo", back, timeout=8)


def edit_reply(p, r=None):
    from .editor import RichEditor
    from .clean import own_words, sanitize
    d = Adw.Dialog(title="Saved reply", content_width=620, content_height=500, width_request=340, height_request=360)
    tv = Adw.ToolbarView()
    hb = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
    tv.add_top_bar(hb)
    name = Gtk.Entry(text=(r or {}).get("name", ""), placeholder_text="A name to find it by, like “Bank details”", margin_start=16, margin_end=16)
    ed = RichEditor(small=True, hint="The words…")
    ed.add_css_class("sheet")
    ed.set_overflow(Gtk.Overflow.HIDDEN)
    for side in ("start", "end", "bottom"):
        getattr(ed, f"set_margin_{side}")(16)
    ed.set_vexpand(True)
    tv.set_content(box(name, ed, vertical=True, gap=12))
    d.set_child(tv)
    if r:
        ed.set_html(sanitize(r.get("html") or text_to_html(r.get("text", ""))))

    def save():
        def got(html):
            words = own_words(html)
            if not words.strip():
                ed.focus_text()
                return
            title = name.get_text().strip() or " ".join(words.split())[:30]
            new = {"name": title, "html": html, "text": words, "subject": (r or {}).get("subject", "")}
            out = [new if x["name"] == (r or {}).get("name") else x for x in p.cfg.get("saved_replies") or [] if x["name"] != title or x["name"] == (r or {}).get("name")]
            p.cfg.set("saved_replies", out if new in out else out + [new])
            d.close()
            p.refresh()
        ed.get_html(got)
    no = Gtk.Button(label="Cancel")
    no.connect("clicked", lambda *_: d.close())
    hb.pack_start(no)
    yes = Gtk.Button(label="Save")
    yes.add_css_class("suggested-action")
    yes.connect("clicked", lambda *_: save())
    hb.pack_end(yes)
    d.present(p.dialog)
    name.grab_focus()
    return d


# ---------------------------------------------------------------- look
class LookPicture(Gtk.Widget):
    """A tiny drawing of the app: light, dark, or half and half."""
    __gtype_name__ = "DfmLookPicture"

    def __init__(self, look, accent):
        super().__init__()
        self.look, self.accent = look, accent

    def do_measure(self, way, _other):
        return (64, 148, -1, -1) if way == Gtk.Orientation.HORIZONTAL else (72, 90, -1, -1)

    def do_snapshot(self, sn):
        w, h = self.get_width(), self.get_height()
        whole = Gsk.RoundedRect()
        whole.init_from_rect(Graphene.Rect().init(0, 0, w, h), 9)
        sn.push_rounded_clip(whole)
        self._draw(sn, w, h, self.look == "dark")
        if self.look == "system":
            sn.push_clip(Graphene.Rect().init(w / 2, 0, w / 2, h))
            self._draw(sn, w, h, True)
            sn.pop()
        sn.pop()

    def _draw(self, sn, w, h, dark):
        p = A.palette(self.accent, dark)

        def colour(c):
            r = Gdk.RGBA()
            r.parse(c)
            return r

        def bar(x, y, bw, bh, c, r=2.0):
            rr = Gsk.RoundedRect()
            rr.init_from_rect(Graphene.Rect().init(x, y, bw, bh), r)
            sn.push_rounded_clip(rr)
            if c == "run":
                stops = []
                for at, k in ((0, "a"), (0.6, "b"), (1, "c")):
                    s = Gsk.ColorStop()
                    s.offset, s.color = at, colour(p[k])
                    stops.append(s)
                sn.append_linear_gradient(Graphene.Rect().init(x, y, bw, bh), Graphene.Point().init(x, y), Graphene.Point().init(x + bw, y + bh), stops)
            else:
                sn.append_color(colour(c), Graphene.Rect().init(x, y, bw, bh))
            sn.pop()
        sn.append_color(colour(p["window"]), Graphene.Rect().init(0, 0, w, h))
        left = w * 0.24
        bar(7, 8, left - 11, 9, "run", 4)
        for i in range(4):
            bar(7, 25 + i * 11, (left - 11) * (0.9, 0.7, 0.8, 0.55)[i], 4, p["accent_text"] if i == 0 else A.mix(p["muted"], p["window"], 0.55))
        mid = w * 0.36
        bar(left, 8, mid - 4, h - 16, p["card"], 5)
        bar(left + mid, 8, w - left - mid - 7, h - 16, p["card"], 5)
        for i in range(4):
            y = 16 + i * 16
            bar(left + 5, y, 8, 8, A.avatar_colours(dark)[(0, 3, 8, 5)[i]][0], 4)
            bar(left + 17, y, mid * 0.45, 3, p["text"] if i < 2 else p["muted"])
            bar(left + 17, y + 5, mid * 0.6, 3, A.mix(p["muted"], p["card"], 0.5))
        x = left + mid + 7
        bar(x, 16, (w - x) * 0.5, 5, p["text"])
        for i in range(4):
            bar(x, 29 + i * 9, (w - x - 16) * (1, 0.85, 0.95, 0.5)[i], 3, A.mix(p["muted"], p["card"], 0.55))


def fill_look(p):
    app, cfg = p.app, p.cfg
    changed = lambda *_: app.apply_theme()
    g = p.group("Light or dark")
    cards, first, pictures_ = box(gap=12, homogeneous=True, margin_top=2), None, []
    for key, words in (("system", "Like my computer"), ("light", "Light"), ("dark", "Dark")):
        pic = LookPicture(key, cfg.get("accent"))
        pictures_.append(pic)
        b = Gtk.ToggleButton(child=box(pic, text(words, "strong", xalign=0.5, wrap=True), vertical=True, gap=7), group=first)
        b.add_css_class("look-card")
        first = first or b
        b.set_active((cfg.get("theme") or "system") == key)
        b.connect("toggled", lambda b, k=key: b.get_active() and (cfg.set("theme", k), changed()))
        cards.append(b)
    g.add(cards)
    p.found.append(("light or dark theme night mode day", "Light or dark", "", first))

    p.group("Colour")
    swatches = WrapBox(gap=9, row_gap=9)
    name = A.ACCENTS.get(cfg.get("accent") or "", A.ACCENTS[""])[0]
    row = p.under("Main colour", name, "palette", swatches, also="accent purple blue green pink theme colour")
    first = None
    for key, (title, main, (a, b_, c)) in A.ACCENTS.items():
        b = Gtk.ToggleButton(tooltip_text=title, group=first, valign=Gtk.Align.CENTER)
        name_it(b, title)
        first = first or b
        b.add_css_class("accent-pick")
        b.add_css_class(css_color_class(b, main))
        b.set_active((cfg.get("accent") or "") == key)

        def picked(b, k=key, t=title):
            if b.get_active():
                cfg.set("accent", k)
                row.words.set_label(t)
                changed()
                for pic in pictures_:
                    pic.accent = k
                    pic.queue_draw()
        b.connect("toggled", picked)
        swatches.append(b)

    p.group("Size")
    size = text("", "strong", xalign=0.5)
    size.set_width_chars(6)

    def step(by):
        i = min(range(len(STEPS)), key=lambda i: abs(STEPS[i] - int(cfg.get("text_size") or 100)))
        cfg.set("text_size", 100 if by == 0 else STEPS[max(0, min(len(STEPS) - 1, i + by))])
        changed()
        show()

    def show():
        now = int(cfg.get("text_size") or 100)
        size.set_label(f"{now}%")
        less.set_sensitive(now > STEPS[0])
        more.set_sensitive(now < STEPS[-1])
    less = button("minus", "Smaller", lambda: step(-1))
    more = button("plus", "Bigger", lambda: step(1))
    p.under("Size of the words", "Ctrl and + or − does the same in any window, and Ctrl+0 puts it back to normal.", "text-size",
            _wrapped(less, size, more), also="text font zoom bigger smaller")
    show()
    p.pick("Lines in the lists", "", "density", [("comfortable", "Roomy"), ("compact", "Closer together")], run=changed, also="compact density spacing")

    p.group("What you see")
    p.pick("The message you read", "", "reading_pane", [("right", "Next to the list"), ("below", "Under the list")], run=changed, also="reading pane preview layout")
    p.switch("First words of each message", "Under the subject in the list", "show_previews", run=changed, also="preview snippet")
    p.switch("Round pictures with people's letters", "", "show_avatars", run=changed, also="avatar sender initials")
    p.switch("Headings for each day", "Today, Yesterday, Last week and so on", "show_groups", run=changed, also="groups dates")
    p.pick("Buttons above a message", "", "toolbar_style", [("auto", "Picture with its word"), ("icons", "Only the picture")], run=changed, also="toolbar words icons")

    p.group("Speed")
    p.switch("Movement", "Things slide and fade. Switch it off for a calmer screen or a slow computer.", "animations", run=changed, also="animations motion")
    labels = [("auto", "Fast (graphics card)"), ("software", "Safe (slower)")]
    now = "software" if cfg.get("renderer") == "software" or (WINDOWS and drawing.fast_failed()) else "auto"

    def draw(v):
        cfg.set("renderer", v)
        if v == "auto":
            drawing.set_choice_fast()      # (on Windows the graphics card is tested again at the next start)
        p.dialog.toast(f"Close {APP_NAME} fully and open it again to use this", timeout=6)
    win = app.window.window
    used = drawing.in_use(win) if win is not None and win.get_realized() else ""
    words = "Choose Safe when the window flickers or stays black."
    why = drawing.words() if cfg.get("renderer") != "software" else ""
    if why:
        words = why
    p.pick("Drawing", words + (f" Now: {used}." if used else ""), None, labels, now=now, run=draw, also="renderer graphics gpu flicker black")
    p.buttons(button("undo", "Put the look back to normal", lambda: _normal_look(p), css=("flat",)))


def _normal_look(p):
    from .config import DEFAULT_SETTINGS as D
    keys = ("theme", "accent", "text_size", "density", "show_previews", "show_avatars", "show_groups", "reading_pane", "toolbar_style", "animations")
    was = {k: p.cfg.get(k) for k in keys}

    def put(values):
        p.cfg.set_many(values)
        p.app.apply_theme()
        p.refresh()
    put({k: D[k] for k in keys})
    p.dialog.toast("The normal look is back", "Undo", lambda: put(was), timeout=8)


# ---------------------------------------------------------------- alerts
def fill_alerts(p):
    cfg = p.cfg
    p.group("New mail")
    p.switch("Tell me about new mail", "A small message on your screen, also when the window is closed", "notifications", also="notification popup alert sound")
    p.pick("What it shows", "", "alert_words", [("all", "The sender and the subject"), ("none", "Only that there's new mail")], also="private notification lock screen")
    on = [a for a in cfg.accounts if a.enabled]
    if len(on) > 1:
        fold = p.fold("Which mailboxes", "", "mailbox", also="account notification mute silent")

        def show():
            off = [a.title for a in cfg.accounts if a.enabled and not a.alerts]
            fold.set_subtitle("All of them" if not off else "All, but not " + ", ".join(off) if len(off) < len(on) else "None of them")

        def flip(a, yes):
            a.alerts = yes
            cfg.update_account(a)
            show()
        for a in on:
            r = p.dress(Adw.SwitchRow(), a.title)
            r.set_active(a.alerts)
            r.connect("notify::active", lambda r, _p, a=a: flip(a, r.get_active()))
            fold.add_row(r)
        show()

    p.group("Quiet time", "Your mail still comes in; I just keep still about it.")
    hours = [(h, f"{h:02d}:00") for h in range(24)]
    p.switch("Keep quiet at night", "", "quiet_on", run=lambda on: [r.set_sensitive(on) for r in rows], also="do not disturb quiet hours sleep mute silent")
    rows = [p.pick("From", "", "quiet_from", hours), p.pick("Until", "", "quiet_to", hours)]
    for r in rows:
        r.set_sensitive(bool(cfg.get("quiet_on")))

    p.group("When the window is closed")
    p.switch("Keep looking for new mail", f"So you still get alerts. Pick Quit in the menu to close {APP_NAME} fully.", "run_in_background", also="background tray")

    def start(on):
        autostart.set_enabled(on)
        cfg.set("autostart", on)
    p.switch("Start with the computer", "It starts quietly, without its window", on=autostart.is_enabled(), run=start, also="autostart login boot start up")


# ---------------------------------------------------------------- privacy
def fill_privacy(p):
    p.group("Pictures in mail")
    pictures(p)
    p.group("How your mail is kept safe")
    keep = "in Windows' own password store, which only your Windows account can open" if WINDOWS else "in your computer's keyring, which opens with your own password"
    site = (p.cfg.get("shield_site") or "").replace("https://", "") if p.cfg.get("shield_on") else ""
    straight = ("Your mail goes straight between this computer and your mail provider. DadsFam has no server that sees it, and the app sends no reports about you. "
                "When you add a mailbox, only the part after the @ is looked up in a public list of mail servers.")
    if site:
        straight += f" One thing you chose yourself: your own website {site} also looks at new mail for junk, so parts of it go there."
    disk = "switch on Device encryption or BitLocker in Windows Settings" if WINDOWS else "use disk encryption, which you choose when you install Fedora or CachyOS"
    for title, words, picture, css in (
            ("Nobody in between", straight, "person", "good-text"),
            ("Passwords are locked away", f"They are kept {keep}. They are never written in a normal file.", "key", "good-text"),
            ("Every connection is scrambled", "Mail is fetched and sent over encrypted connections only, and your mail server has to prove who it is.", "lock", "good-text"),
            ("Two-step sign-in works", "Signing in with Google or Microsoft happens on their own page, with your second step. This app never sees that password.", "shield-check", "good-text"),
            ("Your own server is remembered", "If you accept your own server's certificate, exactly that one is remembered. If it ever changes, I stop and tell you.", "server", "good-text"),
            ("Nothing in a mail can run", "Programs, scripts and forms inside a mail are taken out before it's shown.", "shield", "good-text"),
            ("Copies on this computer", f"Your mail is also kept in your own folder here, for speed. It isn't encrypted by this app, so if the computer can be stolen, {disk}.", "storage", "warn-text"),
            ("Email is like a postcard", "On its way between mail servers others may be able to read it. Don't mail ID numbers or banking details.", "mail", "warn-text")):
        p.row(title, words, picture, css=css, also="security safe privacy")


# ---------------------------------------------------------------- updates
def fill_updates(p):
    from .updater import install_kind
    app, win = p.app, p.app.window.get()
    p.group()
    from .logo import AnimatedLogo
    row = p.row(f"{APP_NAME} {VERSION}", "", AnimatedLogo(size=40, float_px=0, glow=False), also="version about")
    b = button("reload", "Check now", lambda: check())
    row.add_suffix(b)

    def check():
        b.set_sensitive(False)
        restyle(b, words="Checking…")

        def done(info, err):
            b.set_sensitive(True)
            restyle(b, words="Check now")
            row.set_subtitle(str(err) if err else f"Version {info['version']} is out. Get it with the bar above your mail." if info else "You have the newest version.")
        win.updates.check_now(done=done)
    p.switch("Look for a new version every day", "It only asks DadsFam Mail's page on GitHub which version is the newest. Nothing about you or your mail is sent.",
             "check_updates", also="automatic update")
    how = {"rpm": "With one click and your computer password", "arch": "With one click and your computer password",
           "windows": "With one click, no password needed"}.get(install_kind(), "The download page opens, and you install it from there")
    p.row("How an update is put in", how, "download", also="install")
    p.group("More")
    p.row("What's new", "What changed in this version", "sparkle", run=win.whats_new, arrow=True)
    p.row("Keyboard shortcuts", "Quicker ways to do things", "keyboard", run=app.shortcuts, arrow=True, also="keys print find search")
    p.row("Say something is wrong, or ask for something", "Opens DadsFam Mail's page on GitHub", "bubble",
          run=lambda: open_uri("https://github.com/DadsFam/dadsfam-mail/issues", p.dialog), arrow=True, also="bug help support problem")
    p.row("About", "Who made it, and the licence. It's free and open source.", "info", run=app.about, arrow=True, also="licence gpl open source")


__all__ = ["Settings", "SECRET_STORE", "empty"]
