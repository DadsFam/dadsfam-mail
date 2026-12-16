"""Bring your mail over from Evolution: pick, connect each mailbox once, done. Evolution itself is only read."""
from gi.repository import Adw, GLib, Gtk

from . import evolution_import as E
from .clean import text_to_html
from .setrows import Part
from .ui_util import css_color_class
from .widgets import Note, art, box, icon, text, toast, tool


def _n(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


class EvolutionImportDialog(Adw.Dialog):
    def __init__(self, app):
        super().__init__(title="Bring over from Evolution", content_width=640, content_height=720, width_request=340, height_request=360)
        self.app = app
        self.picks, self.connected, self.rules_done = {}, set(), False
        self.nav = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_child(self.toasts)
        try:
            self.found = E.find()
        except Exception as e:
            print("evolution:", e)
            self.found = None
        self.nav.add(self._first_page())
        self.connect("closed", self._closed)

    # ------------------------------------------------------------ pieces
    def _page(self, title, groups, button, tag=None, under=None):
        col = box(*groups, vertical=True, gap=16, margin_start=20, margin_end=20, margin_top=2, margin_bottom=20)
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, child=col)
        tv = Adw.ToolbarView(content=sc)
        tv.add_top_bar(Adw.HeaderBar())
        button.set_halign(Gtk.Align.CENTER)
        tv.add_bottom_bar(box(button, under, vertical=True, gap=8, margin_top=10, margin_bottom=14, margin_start=20, margin_end=20))
        return Adw.NavigationPage(title=title, child=tv, tag=tag or title)

    @staticmethod
    def _head(picture, title, words, css=()):
        t, w = text(title, "big-title", xalign=0.5, wrap=True), text(words, "dim", xalign=0.5, wrap=True)
        for x in (t, w):
            x.set_justify(Gtk.Justification.CENTER)
        return box(art(picture, 80, css), t, w, vertical=True, gap=8)

    @staticmethod
    def _list(title, rows):
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lst.add_css_class("boxed-list")
        for r in rows:
            lst.append(r)
        return box(text(title, "section-title") if title else None, lst, vertical=True, gap=7)

    # ------------------------------------------------------------ what I found
    def _first_page(self):
        f = self.found
        if not f or (not f.accounts and not f.rule_count):
            return self._page("Bring over from Evolution", [self._head("search", "I can't find Evolution here", "I looked in the usual places on this computer and found no mailboxes or rules "
                              "of Evolution. If it's on another computer, do this there.")], tool("check", "Close", None, self.close, css=("soft-button", "pill")))
        groups = [self._head("import", "Bring your mail over from Evolution", "Evolution stays exactly as it is. Nothing there is changed or deleted.")]
        have = {a.email.lower(): a for a in self.app.config.accounts}
        rows = []
        for fa in f.accounts:
            a = fa.account
            here = have.get(a.email.lower())
            bits = [a.imap_host] if a.imap_host else []
            bits += ["signs in with Google"] if a.auth == "oauth-google" else ["signs in with Microsoft"] if a.auth == "oauth-microsoft" else []
            bits += ["with its signature"] if a.signature else []
            bits += ["switched off in Evolution"] if not fa.enabled else []
            r = Part.dress(Adw.ActionRow(), a.email, "In DadsFam Mail already" if here else "  ·  ".join(bits))
            if here:
                fa.already = here.id
                r.add_prefix(icon("check-circle", 20, "good-text"))
            else:
                c = Gtk.CheckButton(active=fa.enabled, valign=Gtk.Align.CENTER)
                r.add_prefix(c)
                r.set_activatable_widget(c)
                self.picks[fa.uid] = c
            rows.append(r)
        if rows:
            groups.append(self._list("Mailboxes", rows))
        self.rules_row = None
        if f.rule_count:
            self.rules_row = Part.dress(Adw.SwitchRow(), f"Bring my {_n(f.rule_count, 'rule')} too", "They sort your new mail here, the way they did in Evolution. Rules you have here stay.")
            self.rules_row.set_active(True)
            groups.append(self._list("Rules", [self.rules_row]))
        self.go = tool("import", "Bring it over", None, self._go, css=("primary", "pill"), size=19)
        return self._page("Bring over from Evolution", groups, self.go)

    def _go(self):
        chosen = [fa for fa in self.found.accounts if fa.uid in self.picks and self.picks[fa.uid].get_active()]
        if chosen:
            self.nav.push(self._connect_page(chosen))
        elif self.rules_row is not None and self.rules_row.get_active():
            self._finish()
        else:
            toast(self, "Tick a mailbox first, or switch on the rules")

    # ------------------------------------------------------------ connect each mailbox once
    def _connect_page(self, chosen):
        self.chosen, self.lines = chosen, {}
        rows, notes = [], []
        for fa in chosen:
            dot = box(css="dot", valign=Gtk.Align.CENTER)
            dot.add_css_class(css_color_class(dot, fa.account.color))
            r = Part.dress(Adw.ActionRow(), fa.account.email, "Not connected yet")
            b = tool("plug", "Connect", None, lambda x=fa: self._connect_one(x), css=("solid",), size=16)
            b.set_valign(Gtk.Align.CENTER)
            r.add_suffix(b)
            r.set_activatable_widget(b)
            rows.append(r)
            self.lines[fa.uid] = (r, b)
            notes += [Note("info", "info", "", n) for n in fa.notes]
        self.b_finish = tool("check", "Finish", None, self._finish, css=("primary", "pill"), size=19)
        self.later = text("", ("dim", "small"), xalign=0.5, wrap=True)
        self.later.set_justify(Gtk.Justification.CENTER)
        page = self._page("Connect", [self._head("key", "Now connect them, once", "Evolution keeps your passwords locked away, and I leave them there. So type each password one time. "
                                                 "It's kept safe in your computer's keyring."), self._list("", rows)] + notes, self.b_finish, "connect", self.later)
        self._left()
        return page

    def _left(self):
        n = sum(1 for fa in self.chosen if fa.uid not in self.connected)
        self.later.set_label(f"{_n(n, 'mailbox', 'mailboxes')} not connected yet. You can finish now and add {'it' if n == 1 else 'them'} later; "
                             f"the rules for {'it' if n == 1 else 'them'} stay switched off until then." if n else "")
        self.later.set_visible(bool(n))

    def _connect_one(self, fa):
        from .account_dialog import AccountDialog
        a = fa.account
        if not any(x.id == a.id for x in self.app.config.accounts):
            a.color = self.app.config.next_color()

        def done(saved):
            self.connected.add(fa.uid)
            fa.account = saved
            row, b = self.lines[fa.uid]
            row.set_subtitle("Connected")
            b.set_visible(False)
            row.add_suffix(icon("check-circle", 20, "good-text"))
            self._left()
            if all(x.uid in self.connected for x in self.chosen):
                self.b_finish.grab_focus()
        AccountDialog(self.app, None, done, prefilled=a, note="From Evolution. Press Connect and sign in in your browser." if a.auth.startswith("oauth")
                      else "From Evolution. Type the password once and press Connect.").present(self)

    # ------------------------------------------------------------ done
    def _bring_rules(self):
        """Once. Returns how many, and [(rule, what was left out)]."""
        if self.rules_done or self.rules_row is None or not self.rules_row.get_active():
            return 0, []
        self.rules_done = True
        got = self.found.rules(E.account_map_for(self.found, self.app.config, self.connected))
        rules, added = E.merge_rules(self.app.config.get("rules") or [], [r for _t, r, _n in got if r])
        if added:
            self.app.config.set("rules", rules)
        return added, [(t, n) for t, _r, ns in got for n in ns]

    def _bring_signatures(self):
        """A mailbox that was here already and has no signature gets its Evolution one."""
        n = 0
        for fa in self.found.accounts:
            acc = self.app.config.account(fa.already) if fa.already and fa.account.signature else None
            if acc and not (acc.signature or acc.signature_html).strip():
                acc.signature, acc.signature_html = fa.account.signature, text_to_html(fa.account.signature)
                self.app.config.update_account(acc)
                n += 1
        return n

    def _finish(self):
        added, notes = self._bring_rules()
        sigs = self._bring_signatures() + sum(1 for fa in self.found.accounts if fa.uid in self.connected and fa.account.signature)
        n = len(self.connected)
        parts = ([_n(n, "mailbox", "mailboxes")] if n else []) + ([_n(added, "rule")] if added else []) + ([_n(sigs, "signature")] if sigs else [])
        groups = [self._head("check", "All done", ("I brought over " + ", ".join(parts) + "." if parts else "Everything was here already, so nothing new came over.")
                             + (" The rules sort new mail as it comes in. Evolution still has its own copy." if added else ""), "good")]
        if notes:
            by = {}
            for title, words in notes:
                by.setdefault(title, []).append(words)
            rows = []
            for title, words in list(by.items())[:40]:
                r = Part.dress(Adw.ActionRow(), title, "\n".join(words))
                r.add_prefix(icon("info", 20))
                rows.append(r)
            groups.append(self._list("A few parts of your rules work differently here", rows))
        rules = tool("filter", "See my rules", None, self._see_rules, css=("flat",)) if added else None
        if rules is not None:
            rules.set_halign(Gtk.Align.CENTER)
        self.nav.push(self._page("All done", groups, tool("check", "Done", None, self.close, css=("primary", "pill"), size=19), "done", rules))
        win = self.app.window.get()
        GLib.idle_add(lambda: (win.on_accounts_changed(), False)[1])

    def _see_rules(self):
        self.close()
        self.app.window.get().settings("rules")

    def _closed(self, *_):
        if self.connected and not self.rules_done and self.found:       # mailboxes came over but Finish wasn't pressed
            try:
                self._bring_rules()
            except Exception as e:
                print("evolution rules:", e)
