"""Writing, replying and forwarding."""
import json
import os
import re
import time
from email.utils import getaddresses

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import mime
from .editor import RichEditor, html_to_plain, sanitize, text_to_html
from .ui_util import esc, css_color_class, label, long_date
from .widgets import big_button, big_menu, big_toggle, ribbon_box

EMAIL_RE = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+$")


def parse_recipients(text):
    pairs, bad = [], []
    # Python's strict address parser gives up on a stray comma ("a@b.co," or "a,,b"), so tidy first.
    text = re.sub(r"(\s*,\s*)+", ", ", (text or "").replace(";", ",")).strip().strip(",").strip()
    found = getaddresses([text]) if text else []
    if text and not any(addr for _, addr in found):
        found = [x for part in text.split(",") for x in getaddresses([part])]
    for name, addr in found:
        addr = addr.strip()
        if not addr and not name:
            continue
        if not EMAIL_RE.match(addr):
            bad.append(addr or name)
        else:
            pairs.append((name.strip(), addr))
    return pairs, bad


class AddressCompleter:
    """A small suggestion list under an address row."""

    def __init__(self, row, known):
        self.row = row
        self.known = known
        self.pop = Gtk.Popover(autohide=False, has_arrow=False, position=Gtk.PositionType.BOTTOM)
        self.pop.set_parent(row)
        self.list = Gtk.ListBox()
        self.list.add_css_class("navigation-sidebar")
        self.list.connect("row-activated", self._pick)
        self.pop.set_child(self.list)
        row.connect("changed", self._changed)
        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._key)
        row.add_controller(key)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: GLib.timeout_add(150, self._hide))
        row.add_controller(focus)
        self._setting = False

    def _hide(self):
        self.pop.popdown()
        return False

    def _token(self):
        text = self.row.get_text()
        return text.split(",")[-1].strip()

    def _changed(self, *_):
        if self._setting:
            return
        tok = self._token().lower()
        child = self.list.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.list.remove(child)
            child = nxt
        if len(tok) < 2:
            self.pop.popdown()
            return
        hits = [(n, a) for n, a in self.known if tok in a.lower() or tok in (n or "").lower()][:6]
        if not hits:
            self.pop.popdown()
            return
        for n, a in hits:
            r = Gtk.ListBoxRow()
            r.pair = (n, a)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=2, margin_bottom=2)
            box.append(label(n or a, css=("heading",)))
            if n:
                box.append(label(a, css=("dim-label", "caption")))
            r.set_child(box)
            self.list.append(r)
        self.pop.popup()

    def _key(self, ctrl, keyval, code, state):
        from gi.repository import Gdk
        if not self.pop.get_visible():
            return False
        if keyval in (Gdk.KEY_Down, Gdk.KEY_Tab):
            first = self.list.get_row_at_index(0)
            if first:
                self._pick(self.list, first)
                return True
        if keyval == Gdk.KEY_Escape:
            self.pop.popdown()
            return True
        return False

    def _pick(self, lb, row):
        n, a = row.pair
        parts = [p.strip() for p in self.row.get_text().split(",")[:-1] if p.strip()]
        parts.append(mime.fmt_addresses([(n, a)]))
        self._setting = True
        self.row.set_text(", ".join(parts) + ", ")
        self.row.set_position(-1)
        self._setting = False
        self.pop.popdown()


class ComposeWindow(Adw.ApplicationWindow):
    def __init__(self, app, account=None, mode="new", original=None, orig_key=None, mailto=None):
        super().__init__(application=app, default_width=820, default_height=760)
        self.app = app
        self.mode = mode
        from .zoom import attach as _zoom
        _zoom(self, app)
        self.original = original      # ParsedMessage
        self.orig_key = orig_key      # (account, folder, uid)
        self.attachments = []         # file paths
        self.forward_parts = []       # Attachment objects carried over
        self.draft_key = orig_key if mode == "draft" else None
        self.sending = False
        self.dirty = False
        accounts = [a for a in app.config.accounts if a.enabled]
        self.accounts = accounts
        if account is None and orig_key:
            account = app.config.account(orig_key[0])
        account = account or (accounts[0] if accounts else None)

        self.set_title("New message")
        self.toasts = Adw.ToastOverlay()
        tv = Adw.ToolbarView()
        self.toasts.set_child(tv)
        self.set_content(self.toasts)
        hb = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title="New message")
        hb.set_title_widget(self.title)
        self.spinner = Gtk.Spinner()
        hb.pack_end(self.spinner)
        tv.add_top_bar(hb)

        # every action as a big button with its word on it
        bar = ribbon_box(margin_top=4, margin_bottom=6)
        self.send_btn = big_button("mail-send-symbolic", "Send", "Send it now (Ctrl+Enter)",
                                   css=("send-button", "suggested-action"))
        self.send_btn.connect("clicked", lambda *_: self.send())
        bar.append(self.send_btn)
        self.attach_btn = big_button("mail-attachment-symbolic", "Attach files", "Add files to send with it")
        self.attach_btn.connect("clicked", self._pick_files)
        bar.append(self.attach_btn)
        self.picture_btn = big_button("insert-image-symbolic", "Add a picture",
                                      "Put a picture inside the message itself")
        self.picture_btn.connect("clicked", lambda *_: self.editor.pick_picture())
        bar.append(self.picture_btn)
        self.save_btn = big_button("document-save-symbolic", "Save draft",
                                   "Keep it in Drafts and finish it later (Ctrl+S)")
        self.save_btn.connect("clicked", lambda *_: self.save_draft())
        bar.append(self.save_btn)
        self.discard_btn = big_button("user-trash-symbolic", "Discard", "Throw this message away",
                                      css=("destructive-action-hover",))
        self.discard_btn.connect("clicked", lambda *_: self.discard())
        bar.append(self.discard_btn)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.ccbcc_btn = big_toggle("contact-new-symbolic", "Cc and Bcc",
                                    "Show the Cc (copy) and Bcc (hidden copy) lines")
        bar.append(self.ccbcc_btn)
        self.important_btn = big_toggle("starred-symbolic", "Important",
                                        "Mark it as important, so it stands out for the people who get it")
        self.important_btn.connect("toggled", self._touch)
        bar.append(self.important_btn)
        self.receipt_btn = big_toggle("mail-read-symbolic", "Read receipt",
                                      "Ask them to let you know when they've opened it "
                                      "(their mail program may ask them first, or ignore it)")
        self.receipt_btn.connect("toggled", self._touch)
        bar.append(self.receipt_btn)
        self.spell_btn = big_toggle("tools-check-spelling-symbolic", "Spell check",
                                    "Red lines under misspelled words. Right-click a word for suggestions.")
        self.spell_btn.set_active(bool(app.config.get("compose_spellcheck")))
        bar.append(self.spell_btn)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.sig_btn = big_menu("document-edit-symbolic", "Signature", "Add, take out or change your signature",
                                popover=self._signature_popover())
        bar.append(self.sig_btn)
        self.settings_btn = big_button("emblem-system-symbolic", "Mailbox settings",
                                       "Change your name, signature and server settings for this mailbox")
        self.settings_btn.connect("clicked", lambda *_: self._open_settings())
        bar.append(self.settings_btn)
        tv.add_top_bar(bar)

        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        clamp = Adw.Clamp(maximum_size=900, margin_start=14, margin_end=14, margin_top=10, margin_bottom=14)
        scroller.set_child(clamp)
        tv.set_content(scroller)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        clamp.set_child(col)

        fields = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        fields.add_css_class("boxed-list")
        col.append(fields)
        self.from_row = Adw.ComboRow(title="From")
        names = Gtk.StringList()
        for a in accounts:
            names.append(f"{a.display_name or a.title} <{a.email}>")
        self.from_row.set_model(names)
        if account in accounts:
            self.from_row.set_selected(accounts.index(account))
        self.from_row.set_visible(len(accounts) > 1)
        fields.append(self.from_row)
        known = app.store.known_addresses()
        self.to_row = Adw.EntryRow(title="To")
        self.cc_row = Adw.EntryRow(title="Cc")
        self.bcc_row = Adw.EntryRow(title="Bcc (hidden copy)")
        self.subject_row = Adw.EntryRow(title="Subject")
        self.completers = [AddressCompleter(r, known) for r in (self.to_row, self.cc_row, self.bcc_row)]
        ccbtn = Gtk.Button(label="Add Cc / Bcc", valign=Gtk.Align.CENTER)
        ccbtn.add_css_class("pill")
        ccbtn.add_css_class("small-pill")
        ccbtn.connect("clicked", lambda b: self.ccbcc_btn.set_active(True))
        self.ccbtn = ccbtn
        self.to_row.add_suffix(ccbtn)
        self.ccbcc_btn.connect("toggled", lambda b: self._show_ccbcc(b.get_active()))
        self.cc_row.set_visible(False)
        self.bcc_row.set_visible(False)
        for r in (self.to_row, self.cc_row, self.bcc_row, self.subject_row):
            fields.append(r)
            r.connect("changed", self._touch)
        self.subject_row.connect("changed", lambda r: self._retitle())

        # attached files: a heading with the total, a size warning, then one card per file
        self.attach_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        self.attach_box.add_css_class("attach-area")
        head = Gtk.Box(spacing=8)
        head.append(Gtk.Image(icon_name="mail-attachment-symbolic"))
        self.attach_title = label("", css=("heading",))
        head.append(self.attach_title)
        self.attach_box.append(head)
        self.size_warn = label("", css=("size-warning",), wrap=True)
        self.size_warn.set_visible(False)
        self.attach_box.append(self.size_warn)
        self.attach_flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3,
                                       min_children_per_line=1, column_spacing=8, row_spacing=8,
                                       homogeneous=False)
        self.attach_box.append(self.attach_flow)
        col.append(self.attach_box)

        card = Gtk.Box()
        card.add_css_class("card")
        card.add_css_class("editor-card")
        card.set_overflow(Gtk.Overflow.HIDDEN)
        self.editor = RichEditor()
        self.editor.set_hexpand(True)
        self.editor.connect("changed", self._touch)
        self.editor.connect("files-dropped", lambda e, paths: self._add_paths(paths))
        self.editor.connect("notice", lambda e, text: self.toast(text, timeout=6))
        self.editor.set_spellcheck(self.spell_btn.get_active())
        self.spell_btn.connect("toggled", self._spell_toggled)
        if getattr(self.editor, "picture_btn", None):
            self.editor.picture_btn.set_visible(False)   # it's on the big row above already
        if not self.editor.rich:
            self.picture_btn.set_visible(False)
            self.spell_btn.set_visible(False)
        elif not getattr(self.editor, "spell_supported", True):
            self.spell_btn.set_visible(False)
        card.append(self.editor)
        col.append(card)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", lambda t, v, x, y: (self._add_paths([f.get_path() for f in v.get_files()
                                                                    if f.get_path()]), True)[1])
        self.toasts.add_controller(drop)

        key = Gtk.ShortcutController()
        key.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string("<Control>Return"),
                                      action=Gtk.CallbackAction.new(lambda *a: (self.send(), True)[1])))
        key.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string("<Control>s"),
                                      action=Gtk.CallbackAction.new(lambda *a: (self.save_draft(), True)[1])))
        key.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string("Escape"),
                                      action=Gtk.CallbackAction.new(lambda *a: (self.close(), True)[1])))
        self.add_controller(key)
        self.connect("close-request", self._on_close)

        self.started_from_draft = mode == "draft"
        self.saved_at = None
        self._prefill(account, mailto)
        self.dirty = False
        GLib.idle_add(self._focus_first)
        self._autosave_id = GLib.timeout_add_seconds(self.AUTOSAVE_SECONDS, self._autosave)
        self.connect("destroy", lambda *_: GLib.source_remove(self._autosave_id) if self._autosave_id else None)

    AUTOSAVE_SECONDS = 90

    # the big row
    def _show_ccbcc(self, on):
        self.cc_row.set_visible(on or bool(self.cc_row.get_text().strip()))
        self.bcc_row.set_visible(on or bool(self.bcc_row.get_text().strip()))
        self.ccbtn.set_visible(not (self.cc_row.get_visible() and self.bcc_row.get_visible()))
        if on:
            self.cc_row.grab_focus()

    def _spell_toggled(self, btn):
        self.editor.set_spellcheck(btn.get_active())
        self.app.config.set("compose_spellcheck", btn.get_active())

    def _signature_popover(self):
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_start=8, margin_end=8,
                      margin_top=8, margin_bottom=8)
        for text, icon, fn in (("Add my signature", "list-add-symbolic", self.add_signature),
                               ("Take my signature out", "list-remove-symbolic", self.remove_signature),
                               ("Change my signature…", "document-edit-symbolic", self._open_settings)):
            b = Gtk.Button()
            b.set_child(Adw.ButtonContent(icon_name=icon, label=text))
            b.add_css_class("flat")
            b.add_css_class("menu-line")
            b.connect("clicked", lambda _b, f=fn: (pop.popdown(), f()))
            box.append(b)
        pop.set_child(box)
        return pop

    def add_signature(self):
        acc = self.account
        sig = (acc.signature or "").strip() if acc else ""
        if not sig:
            self.toast("This mailbox has no signature yet. Press Mailbox settings to write one.", timeout=6)
            return
        if not self.editor.rich:
            self.editor.text.get_buffer().insert_at_cursor(self._signature(acc))
            return
        if getattr(self.editor, "native", False):
            self.editor.set_signature(self._signature_html(acc))
            self._touch()
            return
        html_sig = json.dumps(self._signature_html(acc))
        # replace the one that's there (it may be another mailbox's), or put it after what you wrote
        self.editor.run_js(
            "var old = document.querySelector('.dfm-sig'); var t = document.createElement('div');"
            f"t.innerHTML = {html_sig}; var sig = t.querySelector('.dfm-sig');"
            "if (old) { old.replaceWith(sig); } else {"
            " var q = document.querySelector('blockquote'); var at = q;"
            " while (at && at.parentNode !== document.body) at = at.parentNode;"
            " if (at && at.previousSibling) at = at.previousSibling;"
            " while (t.firstChild) document.body.insertBefore(t.firstChild, at || null); }")
        self._touch()

    def remove_signature(self):
        if not self.editor.rich:
            buf = self.editor.text.get_buffer()
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            sig = self._signature(self.account)
            if sig and sig in text:
                buf.set_text(text.replace(sig, "", 1))
            return
        if getattr(self.editor, "native", False):
            self.editor.remove_signature()
        else:
            self.editor.run_js("var s = document.querySelector('.dfm-sig'); if (s) s.remove();")
        self._touch()

    def _open_settings(self):
        acc = self.account
        if not acc:
            self.app.window.add_account()
            return
        from .account_dialog import AccountDialog

        def done(*_):
            # a changed name or signature shows straight away
            self.accounts = [a for a in self.app.config.accounts if a.enabled]
        AccountDialog(self.app, acc, done).present(self)

    def discard(self):
        saved = self.draft_key is not None
        dlg = Adw.AlertDialog(heading="Throw this message away?",
                              body=("The copy saved in Drafts goes to the Bin too." if saved
                                    else "What you wrote here is lost."))
        dlg.add_response("cancel", "Keep writing")
        dlg.add_response("discard", "Throw away")
        dlg.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def resp(d, r):
            if r != "discard":
                return
            self._drop_saved_copy()
            self.dirty = False
            self.app.window.toast("Message thrown away")
            self.destroy()
        dlg.connect("response", resp)
        dlg.present(self)

    def _drop_saved_copy(self):
        if self.draft_key:
            aid, folder, uid = self.draft_key
            if uid is not None:
                self.app.service.delete(aid, folder, uid)
            self.draft_key = None

    def _has_content(self):
        return bool(self.to_row.get_text().strip() or self.subject_row.get_text().strip()
                    or self.attachments or self.forward_parts)

    def _autosave(self):
        if self.dirty and not self.sending and self.account and (self._has_content() or self.saved_at):
            self.save_draft(quiet=True)
        return True

    @property
    def account(self):
        if not self.accounts:
            return None
        i = self.from_row.get_selected()
        return self.accounts[i] if 0 <= i < len(self.accounts) else self.accounts[0]

    def _touch(self, *_):
        self.dirty = True
        self._last_edit = time.monotonic()

    def _retitle(self):
        t = self.subject_row.get_text().strip() or "New message"
        self.title.set_title(t)
        self.set_title(t)

    def _focus_first(self):
        if not self.to_row.get_text():
            self.to_row.grab_focus()
        else:
            self.editor.when_loaded(self.editor.focus_start)
        return False

    def _signature(self, account):
        sig = (account.signature or "").strip() if account else ""
        return f"\n\n-- \n{sig}" if sig else ""

    def _signature_html(self, account):
        sig = (account.signature or "").strip() if account else ""
        return f'<div><br></div><div><br></div><div class="dfm-sig">-- <br>{text_to_html(sig)}</div>' if sig else ""

    @staticmethod
    def _quote_html(pm):
        if pm.html:
            inner = sanitize(pm.html, images=False)
        else:
            inner = text_to_html(pm.plain_text().strip())
        return f'<blockquote type="cite">{inner}</blockquote>'

    def _prefill(self, account, mailto):
        pm = self.original
        me = {a.email.lower() for a in self.accounts}
        body = ""
        body_html = ""
        if mailto:
            from urllib.parse import urlparse, parse_qs, unquote
            u = urlparse(mailto)
            self.to_row.set_text(unquote(u.path))
            q = parse_qs(u.query)
            if "subject" in q:
                self.subject_row.set_text(q["subject"][0])
            if "cc" in q:
                self.cc_row.set_text(q["cc"][0])
                self.cc_row.set_visible(True)
            if "body" in q:
                body = q["body"][0]
        if pm and self.mode in ("reply", "reply_all"):
            reply_to = pm.reply_to or pm.from_
            to = [p for p in reply_to]
            cc = []
            if self.mode == "reply_all":
                for p in pm.to + pm.cc:
                    if p[1].lower() not in me and p[1].lower() not in {x[1].lower() for x in to}:
                        cc.append(p)
                # replying to your own sent mail: keep the original recipients
                if all(p[1].lower() in me for p in to):
                    to = [p for p in pm.to if p[1].lower() not in me] or to
            self.to_row.set_text(mime.fmt_addresses(to))
            if cc:
                self.cc_row.set_text(mime.fmt_addresses(cc))
                self.cc_row.set_visible(True)
            subj = pm.subject if pm.subject.lower().startswith("re:") else f"Re: {pm.subject}"
            self.subject_row.set_text(subj)
            body_html = (f"<div><br></div>{self._signature_html(account)}<div><br></div>"
                         f"<div>On {esc(long_date(pm.date))}, {esc(pm.from_name)} wrote:</div>"
                         f"{self._quote_html(pm)}")
            self.mode_title = "Reply"
            # reply from the mailbox the mail came to
            for i, a in enumerate(self.accounts):
                if self.orig_key and a.id == self.orig_key[0]:
                    self.from_row.set_selected(i)
        elif pm and self.mode == "forward":
            subj = pm.subject if pm.subject.lower().startswith(("fwd:", "fw:")) else f"Fwd: {pm.subject}"
            self.subject_row.set_text(subj)
            head = text_to_html(f"---------- Forwarded message ----------\n"
                                f"From: {mime.fmt_addresses(pm.from_)}\nDate: {long_date(pm.date)}\n"
                                f"Subject: {pm.subject}\nTo: {mime.fmt_addresses(pm.to)}")
            inner = sanitize(pm.html, images=False) if pm.html else text_to_html(pm.plain_text().strip())
            body_html = (f"<div><br></div>{self._signature_html(account)}<div><br></div>"
                         f"<div>{head}</div><div><br></div><div>{inner}</div>")
            self.forward_parts = [a for a in pm.attachments if not a.inline]
            for a in self.forward_parts:
                self._add_chip(a.filename, mime.human_size(a.size), forward=a)
        elif pm and self.mode == "draft":
            self.to_row.set_text(mime.fmt_addresses(pm.to))
            if pm.cc:
                self.cc_row.set_text(mime.fmt_addresses(pm.cc))
                self.cc_row.set_visible(True)
            self.subject_row.set_text(pm.subject if pm.subject != "(no subject)" else "")
            body_html = sanitize(mime.cid_to_data(pm, pm.html)) if pm.html else text_to_html(pm.plain_text())
            self.important_btn.set_active(str(pm.msg.get("Importance", "")).lower() == "high"
                                          or str(pm.msg.get("X-Priority", "")).strip().startswith(("1", "2")))
            self.receipt_btn.set_active(bool(pm.msg.get("Disposition-Notification-To")))
            self.forward_parts = [a for a in pm.attachments if not a.inline]
            for a in self.forward_parts:
                self._add_chip(a.filename, mime.human_size(a.size), forward=a)
        elif not body:
            body_html = self._signature_html(account)
        if body and not body_html:
            body_html = text_to_html(body) + self._signature_html(account)
        self.editor.set_html(body_html)
        self._retitle()

    # attachments
    def _pick_files(self, *_):
        dlg = Gtk.FileDialog(title="Attach files")

        def done(d, res):
            try:
                files = d.open_multiple_finish(res)
            except GLib.Error:
                return
            self._add_paths([files.get_item(i).get_path() for i in range(files.get_n_items())])
        dlg.open_multiple(self, None, done)

    def _add_paths(self, paths):
        added = 0
        for path in paths:
            if path and os.path.isfile(path) and path not in self.attachments:
                self.attachments.append(path)
                self._add_chip(os.path.basename(path), mime.human_size(os.path.getsize(path)), path=path)
                added += 1
        if added:
            self.dirty = True
            self.toast(f"Attached {added} file{'s' if added != 1 else ''}")

    SIZE_WARN = 20 * 1024 * 1024

    def _add_chip(self, name, size, path=None, forward=None):
        chip = Gtk.Box(spacing=8)
        chip.add_css_class("card")
        chip.add_css_class("attachment-chip")
        chip.append(Gtk.Image(icon_name="mail-attachment-symbolic"))
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        name_l = label(name, ellipsize=True)
        name_l.set_max_width_chars(28)
        text.append(name_l)
        text.append(label(size, css=("dim-label", "caption")))
        chip.append(text)
        rm = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text=f"Take {name} off this message")
        rm.set_child(Adw.ButtonContent(icon_name="list-remove-symbolic", label="Remove"))
        rm.add_css_class("pill")
        rm.add_css_class("small-pill")
        chip.append(rm)

        def remove(*_):
            if path in self.attachments:
                self.attachments.remove(path)
            if forward in self.forward_parts:
                self.forward_parts.remove(forward)
            self.attach_flow.remove(chip.get_parent())
            self.dirty = True
            self._update_attach_summary()
        rm.connect("clicked", remove)
        self.attach_flow.append(chip)
        self._update_attach_summary()

    def _attach_bytes(self):
        total = 0
        for p in self.attachments:
            try:
                total += os.path.getsize(p)
            except OSError:
                pass
        return total + sum(len(a.data or b"") for a in self.forward_parts)

    def _update_attach_summary(self):
        n = len(self.attachments) + len(self.forward_parts)
        self.attach_box.set_visible(n > 0)
        if not n:
            return
        total = self._attach_bytes()
        self.attach_title.set_text(f"Attached: {n} file{'s' if n != 1 else ''}, {mime.human_size(total)} in all")
        big = total > self.SIZE_WARN
        self.size_warn.set_visible(big)
        if big:
            self.size_warn.set_text("That's big. Many mail servers turn away mail over 20 to 25 MB, so it may "
                                    "not arrive. Sending a download link instead is safer for big files.")

    # sending
    def _build(self, body_html):
        acc = self.account
        to, bad1 = parse_recipients(self.to_row.get_text())
        cc, bad2 = parse_recipients(self.cc_row.get_text())
        bcc, bad3 = parse_recipients(self.bcc_row.get_text())
        bad = bad1 + bad2 + bad3
        if self.editor.rich:
            text = html_to_plain(body_html)
            html_part = body_html
        else:
            text = self.editor.get_plain_now()
            html_part = None
        in_reply_to = refs = None
        if self.original and self.mode in ("reply", "reply_all"):
            in_reply_to = self.original.message_id or None
            refs = self.original.references or None
        msg, rcpts = mime.build_message(acc, to, cc, bcc, self.subject_row.get_text().strip(), text,
                                        self.attachments, in_reply_to, refs, self.forward_parts,
                                        body_html=html_part, important=self.important_btn.get_active(),
                                        read_receipt=self.receipt_btn.get_active())
        return msg, rcpts, to, bad, text

    def send(self):
        if self.sending:
            return
        acc = self.account
        if not acc:
            self.toast("Add a mailbox first.")
            return
        self.editor.get_html(lambda h: self._send_with(acc, h))

    def _send_with(self, acc, body_html):
        msg, rcpts, to, bad, text = self._build(body_html)
        if bad:
            self.toast(f"This address doesn't look right: {bad[0]}")
            self.to_row.grab_focus()
            return
        if not rcpts:
            self.toast("Who is this for? Type an address in To.")
            self.to_row.grab_focus()
            return
        if not self.subject_row.get_text().strip():
            dlg = Adw.AlertDialog(heading="Send without a subject?",
                                  body="People find mail more easily with a subject line.")
            dlg.add_response("cancel", "Add a subject")
            dlg.add_response("send", "Send anyway")
            dlg.set_response_appearance("send", Adw.ResponseAppearance.SUGGESTED)

            def resp(d, r):
                if r == "send":
                    self._really_send(acc, msg, rcpts)
                else:
                    self.subject_row.grab_focus()
            dlg.connect("response", resp)
            dlg.present(self)
            return
        own = re.split(r"\nOn .{0,120} wrote:\n|\n---------- Forwarded message", text)[0]
        if re.search(r"\b(attach(ed|ment)|aangeheg)", own, re.I) and \
                not (self.attachments or self.forward_parts):
            dlg = Adw.AlertDialog(heading="Forgot the attachment?",
                                  body="Your message mentions an attachment, but nothing is attached.")
            dlg.add_response("attach", "Attach a file")
            dlg.add_response("send", "Send anyway")
            dlg.set_response_appearance("attach", Adw.ResponseAppearance.SUGGESTED)

            def resp2(d, r):
                if r == "send":
                    self._really_send(acc, msg, rcpts)
                else:
                    self._pick_files()
            dlg.connect("response", resp2)
            dlg.present(self)
            return
        self._really_send(acc, msg, rcpts)

    def _really_send(self, acc, msg, rcpts):
        self.sending = True
        self.send_btn.set_sensitive(False)
        self.spinner.start()
        replied = (self.orig_key[1], self.orig_key[2]) if self.orig_key and self.mode in ("reply", "reply_all") \
            and self.orig_key[0] == acc.id else None
        draft = (self.draft_key[1], self.draft_key[2]) if self.draft_key and self.draft_key[0] == acc.id \
            and self.draft_key[2] is not None else None

        def done(notes, err):
            self.sending = False
            self.spinner.stop()
            self.send_btn.set_sensitive(True)
            if err:
                self._send_failed(err)
                return
            self.dirty = False
            partly = any(n.startswith("but not to") for n in notes)
            self.app.window.toast("Sent ✓" + (" — " + " ".join(notes) if notes else ""),
                                  timeout=0 if partly else 6 if notes else 4)
            self.destroy()
        self.app.service.send(acc, msg, rcpts, done, replied=replied, draft_to_remove=draft)

    def _send_failed(self, err):
        """A clear box, not a toast that vanishes: what went wrong, the server's own words, and
        the one button that fixes it. The message stays here, ready to send again."""
        text = str(err)
        main, _, said = text.partition("\n\nThe server said: ")
        body = main + "\n\nYour message is still here, so nothing is lost."
        if said:
            body += f"\n\nThe server said: {said}"
        dlg = Adw.AlertDialog(heading="Couldn't send this message", body=body)
        dlg.add_response("close", "OK")
        if getattr(err, "kind", "") in ("smtp_settings", "auth", "network", "cert"):
            dlg.add_response("settings", "Open mailbox settings")
            dlg.set_response_appearance("settings", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("settings")
        dlg.connect("response", lambda d, r: self._open_settings() if r == "settings" else None)
        self.last_send_error = text
        dlg.present(self)

    def save_draft(self, then_close=False, quiet=False):
        acc = self.account
        if not acc:
            if not quiet:
                self.toast("Add a mailbox first.")
            return
        if getattr(self, "_saving", False):
            return
        self._saving = True
        if not quiet:
            self.title.set_subtitle("Saving in Drafts…")
        self.editor.get_html(lambda h: self._save_draft_with(acc, h, then_close, quiet))

    def _save_draft_with(self, acc, body_html, then_close, quiet=False):
        msg, _, _, _, _ = self._build(body_html)
        old = (self.draft_key[1], self.draft_key[2]) if self.draft_key and self.draft_key[0] == acc.id \
            and self.draft_key[2] is not None else None
        was_dirty_at = time.monotonic()
        self._last_edit = getattr(self, "_last_edit", 0)

        def done(res, err):
            self._saving = False
            if err:
                self.title.set_subtitle("")
                if not quiet:
                    self.toast(f"Couldn't save the draft: {err}", timeout=0)
                return
            # remember which copy is ours, so the next save replaces it instead of making another
            if isinstance(res, dict):
                self.draft_key = (acc.id, res.get("folder"), res.get("uid"))
            else:
                self.draft_key = None
            if self._last_edit <= was_dirty_at:
                self.dirty = False
            self.saved_at = time.time()
            self.title.set_subtitle("Saved in Drafts at " + time.strftime("%H:%M"))
            if then_close:
                self.app.window.toast("Saved in Drafts")
                self.destroy()
            elif not quiet:
                self.toast("Saved in Drafts")
        self.app.service.save_draft(acc, msg, done, replace=old)

    def toast(self, text, timeout=4):
        t = Adw.Toast(title=esc(text), timeout=timeout)
        self.toasts.add_toast(t)

    def _on_close(self, *_):
        if not self.dirty or self.sending:
            return False
        dlg = Adw.AlertDialog(heading="Keep this message?",
                              body="You can save it in Drafts and finish it later.")
        dlg.add_response("cancel", "Keep writing")
        dlg.add_response("discard", "Throw away")
        dlg.add_response("save", "Save draft")
        dlg.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("save")

        def resp(d, r):
            if r == "discard":
                if not self.started_from_draft:
                    self._drop_saved_copy()   # a copy the automatic save made goes too
                self.dirty = False
                self.destroy()
            elif r == "save":
                self.save_draft(then_close=True)
        dlg.connect("response", resp)
        dlg.present(self)
        return True
