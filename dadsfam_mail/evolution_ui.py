"""The "Bring over from Evolution" window: pick, connect each mailbox once, done."""
from gi.repository import Adw, GLib, Gtk

from . import evolution_import as E
from .ui_util import esc, label


def _plural(n, one, many=None):
    return f"{n} {one if n == 1 else (many or one + 's')}"


class EvolutionImportDialog(Adw.Dialog):
    def __init__(self, app):
        super().__init__(title="Bring over from Evolution", content_width=660, content_height=760)
        self.add_css_class("evo-import")
        self.app = app
        self.found = None
        self.picks = {}            # Evolution uid -> CheckButton
        self.connected = set()     # Evolution uids now in DadsFam Mail
        self.rules_done = False
        self.nav = Adw.NavigationView()
        self.toasts = Adw.ToastOverlay(child=self.nav)
        self.set_child(self.toasts)
        try:
            self.found = E.find()
        except Exception:
            self.found = None
        self.nav.add(self._first_page())
        self.connect("closed", self._closed)

    # ---------- page 1: what I found ----------
    def _page(self, title, content, bottom=None, tag=None):
        tv = Adw.ToolbarView()
        tv.add_top_bar(Adw.HeaderBar())
        tv.set_content(content)
        if bottom is not None:
            tv.add_bottom_bar(bottom)
        return Adw.NavigationPage(title=title, child=tv, tag=tag or title)

    def _big_button(self, text, icon, cb):
        bar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=12, margin_bottom=16,
                      margin_start=24, margin_end=24, spacing=6)
        b = Gtk.Button(halign=Gtk.Align.CENTER)
        b.set_child(Adw.ButtonContent(icon_name=icon, label=text))
        b.add_css_class("big-pill")
        b.add_css_class("gradient-pill")
        b.connect("clicked", cb)
        bar.append(b)
        return bar, b

    def _first_page(self):
        f = self.found
        if not f or (not f.accounts and not f.rule_count):
            sp = Adw.StatusPage(icon_name="mail-unread-symbolic", title="Evolution isn't set up here",
                                description="I looked in the usual places on this computer and found no Evolution "
                                            "mailboxes or rules. If Evolution is on another computer, do this there.")
            bar, _ = self._big_button("Close", "window-close-symbolic", lambda *_: self.close())
            return self._page("Bring over from Evolution", sp, bar)

        page = Adw.PreferencesPage()
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_bottom=6)
        from .logo import AnimatedLogo
        head.append(AnimatedLogo(size=72, halign=Gtk.Align.CENTER))
        t = label("Bring your mail over from Evolution", css=("title-2",), wrap=True, xalign=0.5)
        t.set_justify(Gtk.Justification.CENTER)
        head.append(t)
        sub = label("Evolution stays exactly as it is. Nothing there is changed or deleted.",
                    css=("dim-label",), wrap=True, xalign=0.5)
        sub.set_justify(Gtk.Justification.CENTER)
        head.append(sub)
        hg = Adw.PreferencesGroup()
        hg.add(head)
        page.add(hg)

        have = {a.email.lower(): a for a in self.app.config.accounts}
        if f.accounts:
            g = Adw.PreferencesGroup(title="Mailboxes",
                                     description="Tick the ones to bring over. Server settings and signatures come too.")
            page.add(g)
            for fa in f.accounts:
                a = fa.account
                row = Adw.ActionRow(title=esc(a.email))
                bits = []
                if a.imap_host:
                    bits.append(a.imap_host)
                if a.auth == "oauth-google":
                    bits.append("signs in with Google")
                elif a.auth == "oauth-microsoft":
                    bits.append("signs in with Microsoft")
                if a.signature:
                    bits.append("signature too")
                if not fa.enabled:
                    bits.append("switched off in Evolution")
                here = have.get(a.email.lower())
                if here:
                    fa.already = here.id
                    row.set_subtitle("Already in DadsFam Mail ✓")
                    row.add_prefix(Gtk.Image(icon_name="emblem-ok-symbolic", css_classes=["success"]))
                else:
                    row.set_subtitle(esc(" · ".join(bits)))
                    chk = Gtk.CheckButton(active=fa.enabled, valign=Gtk.Align.CENTER)
                    chk.add_css_class("selection-mode")
                    row.add_prefix(chk)
                    row.set_activatable_widget(chk)
                    self.picks[fa.uid] = chk
                g.add(row)
        n = f.rule_count
        self.rules_row = None
        if n:
            rg = Adw.PreferencesGroup(title="Rules")
            page.add(rg)
            self.rules_row = Adw.SwitchRow(title=f"Bring over my {_plural(n, 'rule')}", active=True,
                                           subtitle="They sort new mail by themselves, like they did in Evolution. "
                                                    "Yours stay; nothing comes over twice.")
            rg.add(self.rules_row)
        bar, self.go = self._big_button("Bring it over", "document-send-symbolic", self._go)
        return self._page("Bring over from Evolution", page, bar)

    def _chosen(self):
        return [fa for fa in self.found.accounts if fa.uid in self.picks and self.picks[fa.uid].get_active()]

    def _go(self, *_):
        chosen = self._chosen()
        if not chosen and not (self.rules_row and self.rules_row.get_active()):
            self.toasts.add_toast(Adw.Toast(title="Tick a mailbox or turn on the rules first."))
            return
        if chosen:
            self.nav.push(self._connect_page(chosen))
        else:
            self._finish()

    # ---------- page 2: connect each mailbox once ----------
    def _connect_page(self, chosen):
        page = Adw.PreferencesPage()
        g = Adw.PreferencesGroup(
            title="Connect each mailbox once",
            description="Evolution keeps your passwords locked away, and I don't take them from there. "
                        "Press Connect and type each password once. It's kept safe in your computer's keyring.")
        page.add(g)
        self.conn_rows = {}
        for fa in chosen:
            row = Adw.ActionRow(title=esc(fa.account.email), subtitle="Not connected yet")
            btn = Gtk.Button(label="Connect", valign=Gtk.Align.CENTER)
            btn.add_css_class("suggested-action")
            btn.add_css_class("pill")
            btn.connect("clicked", lambda _b, x=fa: self._connect_one(x))
            row.add_suffix(btn)
            row.set_activatable_widget(btn)
            g.add(row)
            self.conn_rows[fa.uid] = (row, btn)
            for note in fa.notes:
                nr = Adw.ActionRow(subtitle=esc(note))
                nr.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
                nr.add_css_class("evo-note")
                g.add(nr)
        bar, self.finish_btn = self._big_button("Finish", "emblem-ok-symbolic", lambda *_: self._finish())
        self.later = label("", css=("dim-label",), wrap=True, xalign=0.5)
        self.later.set_justify(Gtk.Justification.CENTER)
        bar.append(self.later)
        self._update_later(chosen)
        self.chosen = chosen
        return self._page("Connect", page, bar, tag="connect")

    def _update_later(self, chosen):
        left = [fa for fa in chosen if fa.uid not in self.connected]
        self.later.set_label("" if not left else
                             f"{_plural(len(left), 'mailbox', 'mailboxes')} not connected yet. You can press Finish "
                             "now; rules for those stay switched off until you add them.")

    def _connect_one(self, fa):
        from .account_dialog import AccountDialog
        a = fa.account
        if not any(x.id == a.id for x in self.app.config.accounts):
            a.color = self.app.config.next_color()
        if a.auth.startswith("oauth"):
            note = "Brought over from Evolution. Press Connect and sign in in your browser."
        else:
            note = "Brought over from Evolution. Type the password once and press Connect."

        def done(saved):
            self.connected.add(fa.uid)
            fa.account = saved
            row, btn = self.conn_rows[fa.uid]
            row.set_subtitle("Connected ✓")
            btn.set_visible(False)
            ok = Gtk.Image(icon_name="emblem-ok-symbolic", valign=Gtk.Align.CENTER)
            ok.add_css_class("success")
            row.add_suffix(ok)
            self._update_later(self.chosen)
            nxt = next((x for x in self.chosen if x.uid not in self.connected), None)
            if nxt is None:
                self.finish_btn.grab_focus()
        AccountDialog(self.app, None, done, prefilled=a, note=note).present(self)

    # ---------- page 3: done ----------
    def _import_rules(self):
        """Bring the rules over (once). Returns (added, [(title, note)])."""
        if self.rules_done or not self.rules_row or not self.rules_row.get_active():
            return 0, []
        self.rules_done = True
        amap = E.account_map_for(self.found, self.app.config, self.connected)
        got = self.found.rules(amap)
        new = [r for _, r, _ in got if r]
        rules, added = E.merge_rules(self.app.config.get("rules") or [], new)
        if added:
            self.app.config.set("rules", rules)
        notes = [(t, n) for t, _, ns in got for n in ns]
        return added, notes

    def _copy_signatures(self):
        """A mailbox already here with no signature gets its Evolution one."""
        n = 0
        for fa in self.found.accounts:
            if fa.already and fa.account.signature:
                acc = self.app.config.account(fa.already)
                if acc and not (acc.signature or "").strip():
                    acc.signature = fa.account.signature
                    self.app.config.update_account(acc)
                    n += 1
        return n

    def _finish(self):
        added, notes = self._import_rules()
        sigs = self._copy_signatures()
        boxes = len(self.connected)
        sig_new = sum(1 for fa in self.found.accounts if fa.uid in self.connected and fa.account.signature)
        parts = []
        if boxes:
            parts.append(_plural(boxes, "mailbox", "mailboxes"))
        if added:
            parts.append(_plural(added, "rule"))
        if sig_new + sigs:
            parts.append(_plural(sig_new + sigs, "signature"))
        page = Adw.PreferencesPage()
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=6)
        tick = Gtk.Image(icon_name="emblem-ok-symbolic", pixel_size=40, halign=Gtk.Align.CENTER)
        tick.add_css_class("evo-done-tick")
        head.append(tick)
        head.append(label("All done", css=("title-1",), xalign=0.5))
        desc = label("Brought over: " + ", ".join(parts) + "." if parts
                     else "Everything was already here, so nothing new came over.",
                     css=("evo-done-text",), wrap=True, xalign=0.5)
        desc.set_justify(Gtk.Justification.CENTER)
        head.append(desc)
        if added:
            more = label("The rules sort new mail as it arrives. Evolution still has its own copy.",
                         css=("dim-label",), wrap=True, xalign=0.5)
            more.set_justify(Gtk.Justification.CENTER)
            head.append(more)
        hg = Adw.PreferencesGroup()
        hg.add(head)
        page.add(hg)
        if notes:
            g = Adw.PreferencesGroup(title="Good to know",
                                     description="A few parts of your Evolution rules work differently here:")
            page.add(g)
            grouped = {}
            for title, note in notes:
                grouped.setdefault(title, []).append(note)
            for title, ns in list(grouped.items())[:40]:
                r = Adw.ActionRow(title=esc(title), subtitle=esc("\n".join(ns)))
                r.set_subtitle_lines(0)
                r.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
                g.add(r)
        bar, b = self._big_button("Done", "emblem-ok-symbolic", lambda *_: self.close())
        if added:
            rb = Gtk.Button(label="See my rules", halign=Gtk.Align.CENTER)
            rb.add_css_class("flat")
            rb.connect("clicked", self._open_rules)
            bar.append(rb)
        self.nav.push(self._page("All done", page, bar, tag="done"))
        win = getattr(self.app, "window", None)
        if win is not None and boxes:
            GLib.idle_add(lambda: (win.on_accounts_changed(), False)[1])

    def _open_rules(self, *_):
        self.close()
        win = getattr(self.app, "window", None)
        if win is not None:
            win.activate_action("win.manage-rules", None)

    def _closed(self, *_):
        # mailboxes were connected but Finish wasn't pressed: still bring the rules for them
        if self.connected and not self.rules_done and self.found:
            try:
                self._import_rules()
            except Exception:
                pass
