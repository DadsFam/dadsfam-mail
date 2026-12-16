"""Writing a message: new, a reply, passed on, a draft you open again, or one you took back from the Outbox.

Nothing here can get lost. What you type is kept on this computer every few seconds, closing the window keeps it in
Drafts, and a message you send waits in the Outbox for a moment so you can still take it back."""
import dataclasses
import os
import re
import time
import uuid

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

from . import addresses, mime
from .clean import for_mail, html_to_plain, own_words, sanitize, text_to_html, unwrap
from .copies import with_looks
from .editor import RichEditor, light_picture
from .files import tile
from .people import PeopleLine
from .times import sections as time_sections, when_words
from .ui_util import css_color_class, fit_on_screen, long_date, mailto_parts
from .widgets import (Item, Note, ToolRow, WrapBox, ask, box, busy, empty, icon, line, menu_button, name_it, picture_button, restyle, slide,
                      text, toast, tool)

BIG = 20 * 1024 * 1024                # many mail servers refuse more than 20 to 25 MB
PHOTO = {"jpg", "jpeg", "png", "bmp", "webp", "tif", "tiff"}
MENTIONS = re.compile(r"\b(attach(ed|ment|ments|ing)?|enclosed|aangeheg(te)?|aanhegsels?|bylaes?|hierby)\b", re.I)


class File:
    """Something that goes along: a file on this computer, or one that came with another message."""

    def __init__(self, path=None, att=None):
        self.path, self.att = path, att
        self.name = att.filename if att else os.path.basename(path)

    @property
    def size(self):
        if self.att:
            return self.att.size
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    @property
    def is_photo(self):
        return self.name.rsplit(".", 1)[-1].lower() in PHOTO

    def read(self):
        if self.att:
            return self.att.data
        with open(self.path, "rb") as f:
            return f.read()


def build(job, draft=False, paths=True):
    """(message, everybody who gets it) from what _collect() gathered. Runs in the background, so it can take its time."""
    files = job["files"]
    extra = [(x, a) for x, a in job["typed"]] if draft else []
    to = job["to"] + [("", a) for x, a in extra if x == "to"]
    cc = job["cc"] + [("", a) for x, a in extra if x == "cc"]
    bcc = job["bcc"] + [("", a) for x, a in extra if x == "bcc"]
    return mime.build_message(
        job["account"], to, cc, bcc, job["subject"], html_to_plain(for_mail(job["html"])), [f.path for f in files if f.path] if paths else [],
        job["reply"], job["refs"], [f.att for f in files if f.att], body_html=None if job["plain"] and not draft else for_mail(job["html"]),
        important=job["important"], read_receipt=job["receipt"], draft=draft, look=job["look"])


class ComposeWindow(Adw.ApplicationWindow):
    __gtype_name__ = "DfmCompose"

    def __init__(self, app, mode="new", original=None, orig_key=None, account=None, mailto=None, again=None):
        cfg = app.config
        size = cfg.get("compose_size") or [880, 760]
        super().__init__(application=app, title="New message", default_width=max(480, int(size[0])), default_height=max(420, int(size[1])))
        self.app, self.mode, self.original, self.orig_key = app, mode, original, orig_key
        self.draft_id = uuid.uuid4().hex
        self.draft_key = None                 # (account, folder, uid) of the draft this was opened from
        self.answered = None                  # (account, folder, uid) of the message this answers
        self.reply = self.refs = None         # its Message-ID and those before it
        self.files = []
        self.important = self.receipt = self.plain = False
        self.dirty = self.sending = self.done = False
        self.only_copy = again is not None    # back from the Outbox or after a crash: it's nowhere else
        self._timer = 0
        self._html = ""
        self._sure = set()                    # questions you already answered

        self.senders = [(a, e) for a in cfg.accounts if a.enabled for e in [a.email] + list(getattr(a, "aliases", None) or [])]
        acc = account or (cfg.account(orig_key[0]) if orig_key else None)
        self.sender = next((s for s in self.senders if acc is not None and s[0].id == acc.id), self.senders[0] if self.senders else None)
        self._build()
        self.set_size_request(360, 380)
        from .zoom import attach as zoom
        zoom(self, app)
        self._keys()
        self.connect("close-request", self._on_close)
        app.writing.append(self)
        self._fill(mode, original, orig_key, mailto, again)
        self.editor.when_loaded(self._ready)
        self.connect("map", lambda *_: GLib.idle_add(lambda: (fit_on_screen(self), False)[1]))

    # ------------------------------------------------------------ what it looks like
    def _build(self):
        hb = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title="New message")
        hb.set_title_widget(self.title)

        self.b_send = tool("send", "Send", "Send it (Ctrl+Enter)", self.send, css=("primary", "write"), size=19)
        self.b_send.set_valign(Gtk.Align.CENTER)
        self.tools = row = ToolRow()
        row.set_hexpand(True)
        self.b_files = row.add(tool("paperclip", "Attach files", "Files and photos to send with it", self.pick_files, stacked=True))
        row.add(menu_button("clock", "Send later", "Pick when it goes out",
                            lambda: time_sections(self.send_at, self, "Send later", "Send it then", "It goes if this computer is on then"), stacked=True, width=270), 3,
                lambda: Item("Send later", "clock", more=lambda: time_sections(self.send_at, self, "Send later", "Send it then", "It goes if this computer is on then")))
        row.add(menu_button("signature", "Signature", "Put in, take out or change your signature", self._signature_menu, stacked=True), 2,
                lambda: Item("Signature", "signature", more=self._signature_menu))
        row.add(menu_button("bubble-text", "Saved replies", "Words you send often", self._replies_menu, stacked=True, width=280), 4,
                lambda: Item("Saved replies", "bubble-text", more=self._replies_menu))
        row.add(menu_button("menu", "More", "More you can do", self._more_menu, stacked=True, width=290))
        row.add(line())
        row.add(tool("trash", "Throw away", "Throw this message away", self.throw_away, css=("flat", "danger"), stacked=True), 1,
                lambda: Item("Throw away", "trash", self.throw_away, danger=True))
        bar = box(self.b_send, row, gap=8, margin_start=14, margin_end=12, margin_bottom=8)

        # who and what
        store = self.app.store
        self.from_line = box(gap=10, css="compose-line")
        what = text("From", "what")
        self.b_from = menu_button(None, "", "Which mailbox sends it", self._from_menu, arrow=True, width=300)
        self.b_from.face.words.set_ellipsize(3)
        self.from_dot = box(css="dot", valign=Gtk.Align.CENTER)
        self.b_from.face.prepend(self.from_dot)
        self.from_line.append(what)
        self.from_line.append(self.b_from)
        self.to = PeopleLine(store, "To", "A name or an email address")
        self.cc = PeopleLine(store, "Cc", "These people get a copy, and everybody sees that")
        self.bcc = PeopleLine(store, "Bcc", "These people get a copy, and nobody else sees that")
        for x in (self.to, self.cc, self.bcc):
            x.lines = [self.to, self.cc, self.bcc]
            x.connect("changed", self._touched)
            x.connect("changed", self._look_for_slips)
            x.connect("added", self._added)
        self.b_cc = tool(None, "Cc", "Give somebody a copy", lambda: self._show_line(self.cc), css=("link-like",))
        self.b_bcc = tool(None, "Bcc", "Give somebody a copy that nobody else sees", lambda: self._show_line(self.bcc), css=("link-like",))
        self.to.side.append(self.b_cc)
        self.to.side.append(self.b_bcc)
        for x in (self.cc, self.bcc):
            x.set_visible(False)
            x.side.append(picture_button("close", f"Take the {x.title} line away", lambda x=x: self._hide_line(x), size=13))
        self.subject = Gtk.Text(placeholder_text="What is it about?", hexpand=True, valign=Gtk.Align.CENTER)
        self.subject.add_css_class("subject-entry")
        name_it(self.subject, "Subject")
        self.subject.connect("changed", lambda *_: (self._touched(), self._retitle()))
        self.subject.connect("activate", lambda *_: self.editor.focus_text())
        self.flag = box(icon("flag", 14), text("Important", "small"), gap=5, css=("badge", "warn"), valign=Gtk.Align.CENTER)
        self.flag.append(picture_button("close", "Not so important after all", lambda: self._set("important", False), size=11))
        self.flag.set_visible(False)
        subject = box(text("Subject", "what"), self.subject, self.flag, gap=10, css="compose-line")

        self.files_box = WrapBox(gap=8, row_gap=8, margin_start=16, margin_end=16, margin_top=10, margin_bottom=2)
        self.files_slide = slide(self.files_box)
        self.notes = box(vertical=True, margin_start=14, margin_end=14)
        self.big = Note("warning", "warn", buttons=[])
        self.b_smaller = tool("image", "Make the photos smaller", "Still sharp on any screen, and much quicker to send", self.make_smaller, css=("soft-button",))
        self.big.side.append(self.b_smaller)
        self.big_slide = slide(self.big)
        self.slip = Note("help", "info")
        self.slip_slide = slide(self.slip)
        self._typed, self._fine, self._asking = [], set(), None
        for s in (self.slip_slide, self.big_slide):
            s.get_child().set_margin_top(8)
            self.notes.append(s)
        self.editor = RichEditor()
        self.editor.set_vexpand(True)
        self.editor.connect("changed", self._touched)
        self.editor.connect("notice", lambda _e, words: self.toast(words, timeout=8))
        self.editor.set_spellcheck(bool(self.app.config.get("compose_spellcheck")))
        self.plain_note = Note("text-clear", "info", words="This goes out as plain words: no bold, colours or pictures.",
                               buttons=[tool(None, "Use formatting", None, lambda: self._set("plain", False), css=("soft-button",))])
        self.plain_slide = slide(self.plain_note)
        self.plain_note.set_margin_top(8)
        self.notes.append(self.plain_slide)

        self.tail, self.tail_box = "", box(vertical=True, css="tail", visible=False)
        sheet = box(self.from_line, self.to, self.cc, self.bcc, subject, self.files_slide, self.notes, self.editor, self.tail_box, vertical=True,
                    css="sheet", margin_start=12, margin_end=12, margin_bottom=12, vexpand=True)
        sheet.set_overflow(Gtk.Overflow.HIDDEN)
        self.drop_here = box(box(icon("paperclip", 44, "accent-text"), text("Drop it here to send it along", "big-title", xalign=0.5), vertical=True, gap=14,
                                 halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, vexpand=True, hexpand=True),
                             css="drop-here", margin_start=12, margin_end=12, margin_bottom=12, visible=False, can_target=False)
        over = Gtk.Overlay()
        over.set_child(sheet)
        over.add_overlay(self.drop_here)
        tv = Adw.ToolbarView(content=box(bar, over, vertical=True))
        tv.add_top_bar(hb)
        self.toasts = Adw.ToastOverlay(child=tv)
        self.set_content(self.toasts)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drop.connect("enter", lambda *_: (self.drop_here.set_visible(True), Gdk.DragAction.COPY)[1])
        drop.connect("leave", lambda *_: self.drop_here.set_visible(False))
        drop.connect("drop", self._dropped)
        self.toasts.add_controller(drop)
        self._show_sender()

    def _keys(self):
        from .widgets import shortcut
        for keys, run in (("<Control>Return|<Control>KP_Enter", self.send), ("<Control>s", self._save_key), ("<Control>w", self.close)):
            shortcut(self, keys, run, capture=True)
        # from the subject straight on to the message (the buttons in between are one Shift+Tab back)
        shortcut(self.subject, "Tab", self.editor.focus_text, scope=Gtk.ShortcutScope.LOCAL, capture=True)
        if not self.editor.native:
            for k, cmd in (("b", "bold"), ("i", "italic"), ("u", "underline")):
                shortcut(self.editor, f"<Control>{k}", lambda c=cmd: self.editor.exec(c), capture=True)

    # ------------------------------------------------------------ who sends it
    @property
    def account(self):
        return self.sender[0] if self.sender else None

    def _show_sender(self):
        self.from_line.set_visible(len(self.senders) > 1)
        if not self.sender:
            return
        acc, email = self.sender
        self.b_from.face.words.set_label(f"{acc.title}  ·  {email}" if acc.title != email else email)
        self.b_from.face.words.set_visible(True)
        for c in [c for c in self.from_dot.get_css_classes() if c != "dot"]:
            self.from_dot.remove_css_class(c)
        self.from_dot.add_css_class(css_color_class(self.from_dot, acc.color))

    def _from_menu(self):
        return [[Item(a.title if a.title != e else (a.display_name or e), "mailbox", lambda s=(a, e): self._set_sender(s), under=e, on=(a, e) == self.sender)
                 for a, e in self.senders]]

    def _set_sender(self, sender):
        old, self.sender = self.sender, sender
        self._show_sender()
        if old and old[0].id != sender[0].id and not self.no_signature:
            # only when you didn't change it by hand
            self.editor.set_signature(self._signature(sender[0]), only_if=self._signature(old[0]))
        self._touched()

    # ------------------------------------------------------------ what's in it to begin with
    @staticmethod
    def _signature(acc):
        if acc is None:
            return ""
        inner = (getattr(acc, "signature_html", "") or "").strip()
        inner = sanitize(inner) if inner else text_to_html((acc.signature or "").strip(), links=True)
        return f'<div class="dfm-sig">-- <br>{inner}</div>' if inner else ""

    def _fill(self, mode, pm, key, mailto, again):
        sig = self._signature(self.account)
        self.no_signature = not self.app.config.get("signature_on") if mode in ("new", "forward") else not self.app.config.get("signature_on_replies")
        if self.no_signature:
            sig = ""
        gap = "<div><br></div>"
        body = gap + gap + sig if sig else ""
        if again is not None:
            body = self._fill_again(again)
        elif mailto:
            to, f = mailto_parts(mailto)
            self.to.set_people(self._pairs(to))
            for name, x in (("cc", self.cc), ("bcc", self.bcc)):
                if f.get(name):
                    x.set_people(self._pairs(f[name]))
            self.subject.set_text(f.get("subject", ""))
            self.reply = f.get("in-reply-to") or None
            if f.get("body"):
                body = text_to_html(f["body"], links=True) + gap + sig
        elif pm is not None and mode in ("reply", "reply_all"):
            self._fill_reply(pm, key, mode == "reply_all")
            head = f'<div class="dfm-head">On {text_to_html(long_date(pm.date))}, {text_to_html(pm.from_name)} wrote:</div>' if pm.date else \
                f'<div class="dfm-head">{text_to_html(pm.from_name)} wrote:</div>'
            body = gap + (gap + sig if sig else "") + gap + head + f'<blockquote type="cite">{self._copy_of(pm, "none")}</blockquote>'
        elif pm is not None and mode == "forward":
            self.subject.set_text(pm.subject if re.match(r"(fwd?|fw)\s*:", pm.subject, re.I) else f"Fwd: {pm.subject}")
            rows = [("From", mime.fmt_addresses(pm.from_)), ("Date", long_date(pm.date)), ("Subject", pm.subject), ("To", mime.fmt_addresses(pm.to)),
                    ("Cc", mime.fmt_addresses(pm.cc))]
            head = "<br>".join(f"<b>{k}:</b> {text_to_html(v)}" for k, v in rows if v)
            body = (gap + (gap + sig if sig else "") + gap + f'<div class="dfm-forward"><div>---------- Forwarded message ----------<br>{head}</div>'
                    + gap + self._copy_of(pm, "far") + "</div>")
            self.files = [File(att=a) for a in pm.visible_attachments]
            if pm.calendar and not any(f.name.lower().endswith(".ics") for f in self.files):
                self.files.append(File(att=mime.Attachment("invitation.ics", "text/calendar", pm.calendar.encode())))
        elif pm is not None:                          # "draft", or "again": use an old message as a start
            body = self._fill_from(pm)
            if mode == "again":
                self.reply = self.refs = None
            if mode == "draft":
                self.draft_key = key
                if pm.in_reply_to and key:
                    self._find_answered(key[0], pm.in_reply_to)
        self._show_lines()
        self._files_changed(quiet=True)
        self._retitle()
        body = self._keep_design(body)
        self.editor.set_html(body)
        self._html = body

    def _keep_design(self, body):
        """GTK's own text box can't show a designed newsletter. So there, the message you pass on stays whole and sits
        under your own words."""
        self.tail = ""
        mark = '<div class="dfm-forward">'
        if self.editor.native and mark in body and mime.plain_looking(body[body.index(mark):]) is None:
            body, _, rest = body.partition(mark)
            self.tail = mark + rest
            from .winsupport.htmlview import HtmlView
            view = HtmlView()
            view.set_size_request(-1, 170)
            view.show_html(self.tail, {}, False)
            view.set_vexpand(True)
            out = tool("close", "Leave it out", None, self._no_tail, css=("soft-button",), size=14)
            self.tail_box.append(box(text("The message you're passing on", "strong", expand=True), out, gap=8, margin_start=20, margin_end=14,
                                     margin_top=8, margin_bottom=6))
            self.tail_box.append(view)
            self.tail_box.set_visible(True)
        return body

    def _no_tail(self):
        self.tail = ""
        empty(self.tail_box)
        self.tail_box.set_visible(False)
        self._touched()

    @staticmethod
    def _pairs(words):
        good, bad = addresses.parse(words)
        return good + [("", b) for b in bad]

    @staticmethod
    def _copy_of(pm, pictures):
        if pm.html:
            page = with_looks(unwrap(pm.html))
            copy = sanitize(mime.cid_to_data(pm, page) if pictures != "none" else page, pictures)
            return mime.plain_looking(copy) or copy           # (a normal letter follows the light or dark look)
        return text_to_html(pm.plain_text().strip("\n"), links=True)

    def _fill_reply(self, pm, key, everybody):
        me = self.app.config.my_addresses()
        to = list(pm.reply_to or pm.from_)
        cc = []
        if all(a.lower() in me for _n, a in to) and pm.to:            # answering your own message: on to the same people
            to = [p for p in pm.to if p[1].lower() not in me] or to
            if everybody:
                cc = [p for p in pm.cc if p[1].lower() not in me]
        elif everybody:
            have = {a.lower() for _n, a in to} | me
            for p in pm.to + pm.cc:
                if p[1].lower() not in have:
                    have.add(p[1].lower())
                    cc.append(p)
        self.to.set_people(to)
        self.cc.set_people(cc)
        self.subject.set_text(pm.subject if re.match(r"re\s*:", pm.subject, re.I) else f"Re: {pm.subject}" if pm.subject != "(no subject)" else "Re:")
        self.reply, self.refs = pm.message_id or None, " ".join(x for x in (pm.references, pm.in_reply_to if not pm.references else "") if x) or None
        self.answered = tuple(key) if key else None
        # from the address it was sent to
        here = {a.lower() for _n, a in pm.to + pm.cc}
        mine = [s for s in self.senders if key and s[0].id == key[0]]
        self.sender = next((s for s in mine if s[1].lower() in here), mine[0] if mine else self.sender)
        self._show_sender()

    def _fill_from(self, pm, bcc=None):
        self.to.set_people(pm.to if pm.to != [("", "undisclosed-recipients:;")] else [])
        self.cc.set_people(pm.cc)
        self.bcc.set_people(pm.bcc if bcc is None else bcc)
        self.subject.set_text(pm.subject if pm.subject != "(no subject)" else "")
        h = pm.header
        self.important = h("Importance").lower() == "high" or h("X-Priority")[:1] in ("1", "2")
        self.flag.set_visible(self.important)
        self.receipt = bool(h("Disposition-Notification-To"))
        self.reply, self.refs = pm.in_reply_to or None, pm.references or None
        self.files = [File(att=a) for a in pm.visible_attachments]
        self.no_signature = True
        if pm.from_addr:
            self.sender = next((s for s in self.senders if s[1].lower() == pm.from_addr.lower()), self.sender)
            self._show_sender()
        return self._copy_of(pm, "far")

    def _fill_again(self, again):
        """Back from the Outbox, or found again after a crash."""
        d = again.get("draft")
        raw, meta, aid = (d["raw"], d["meta"], d["account"]) if d else (again["raw"], again["meta"], again["account"])
        pm = mime.ParsedMessage(bytes(raw))
        self.sender = next((s for s in self.senders if s[0].id == aid), self.sender)
        bcc = None
        if not d:
            shown = {a.lower() for _n, a in pm.to + pm.cc}
            names = {p[1].lower(): p[0] for p in meta.get("people") or []}
            bcc = [(names.get(a.lower(), ""), a) for a in again["rcpts"] if a.lower() not in shown]
        body = self._fill_from(pm, bcc)
        self.no_signature = False
        if d:
            self.draft_id = d["id"]
        for f in meta.get("files") or []:
            if os.path.isfile(f):
                self.files.append(File(path=f))
            else:
                GLib.timeout_add(900, lambda n=os.path.basename(f): (self.toast(f"{n} isn't where it was, so it's no longer attached", timeout=12), False)[1])
        if meta.get("draft"):
            self.draft_key = tuple(meta["draft"]) if len(meta["draft"]) == 3 else (aid, *meta["draft"])
        if meta.get("answered"):
            self.answered = tuple(meta["answered"]) if len(meta["answered"]) == 3 else (aid, *meta["answered"])
        self.plain = bool(meta.get("plain"))
        self.plain_slide.set_reveal_child(self.plain)
        self.dirty = True
        return body

    def _find_answered(self, aid, msgid):
        rows = self.app.store.find_msgid(aid, msgid)
        if rows:
            self.answered = (rows[0]["account"], rows[0]["folder"], rows[0]["uid"])

    def _ready(self):
        self.dirty = self.only_copy or (self.dirty and self.mode == "new" and bool(self._timer))
        if self.to.is_empty() and self.mode not in ("draft",):
            self.to.entry.grab_focus()
        elif not self.subject.get_text() and self.mode == "new":
            self.subject.grab_focus()
        else:
            self.editor.focus_start()

    # ------------------------------------------------------------ the lines
    def _show_line(self, x, focus=True):
        x.set_visible(True)
        self._show_lines()
        if focus:
            x.entry.grab_focus()

    def _hide_line(self, x):
        x.set_people([])
        x.entry.set_text("")
        x.set_visible(False)
        self._show_lines()
        self._touched()

    def _show_lines(self):
        for x, b in ((self.cc, self.b_cc), (self.bcc, self.b_bcc)):
            if not x.is_empty():
                x.set_visible(True)
            b.set_visible(not x.get_visible())

    def _added(self, row, tile_):
        """Somebody was added by hand."""
        self._typed.append((row, tile_))
        self._look_for_slips()

    def _look_for_slips(self, *_):
        """Does an address you typed look like a slip? One question at a time, and only while it's still there."""
        self._typed = [(row, t) for row, t in self._typed if t in row.tiles()]
        known = None
        for row, tile_ in self._typed:
            better = addresses.slip(tile_.addr) if tile_.addr.lower() not in self._fine else ""
            if better:
                known = self.app.store.sent_people() if known is None else known
                if tile_.addr.lower() not in known:
                    break
        else:
            self._asking = None
            self.slip_slide.set_reveal_child(False)
            return
        if self._asking is tile_:
            return
        self._asking = tile_
        empty(self.slip.side)

        def fix():
            row.take_out(tile_)
            row.add(tile_.name, better)
            self._look_for_slips()

        def fine():
            self._fine.add(tile_.addr.lower())
            self._look_for_slips()
        self.slip.say("", f"You typed {tile_.addr}. Did you mean {better}?")
        self.slip.side.append(tool("check", "Yes, change it", None, fix, css=("solid",)))
        self.slip.side.append(tool(None, "No, it's right", None, fine, css=("flat",)))
        self.slip_slide.set_reveal_child(True)

    def _retitle(self):
        words = self.subject.get_text().strip()
        kind = {"reply": "Reply", "reply_all": "Reply", "forward": "Forward", "draft": "Draft"}.get(self.mode, "New message")
        self.title.set_title(words or kind)
        self.set_title(words or kind)

    def look_changed(self):
        self.editor.restyle()

    def toast(self, words, button=None, run=None, timeout=5):
        return toast(self, words, button, run, timeout)

    # ------------------------------------------------------------ menus
    def _signature_menu(self):
        acc = self.account
        has = bool(self._signature(acc))

        def put():
            self.no_signature = False
            self.editor.set_signature(self._signature(acc))

        def out():
            self.no_signature = True
            self.editor.remove_signature()
        return [[Item("Put my signature in", "plus", put, enabled=has, under="" if has else "You haven't written one yet"),
                 Item("Take it out of this message", "minus", out)],
                [Item("Change my signature…", "pencil", lambda: self.app.window.get().edit_account(acc.id, on_done=self._account_changed, page="signature", parent=self))
                 if acc else None]]

    def _account_changed(self, *_):
        """You changed your name or signature just now: use it straight away."""
        fresh = self.app.config.account(self.sender[0].id) if self.sender else None
        self.senders = [(a, e) for a in self.app.config.accounts if a.enabled for e in [a.email] + list(getattr(a, "aliases", None) or [])]
        if fresh is not None:
            self.sender = next((s for s in self.senders if s[0].id == fresh.id and s[1] == self.sender[1]), (fresh, fresh.email))
            if not self.no_signature:
                self.editor.set_signature(self._signature(fresh))
        self._show_sender()

    def _replies_menu(self):
        saved = self.app.config.get("saved_replies") or []

        def put(r):
            self.editor.insert_html(sanitize(r.get("html") or text_to_html(r.get("text", ""))))
            if not self.subject.get_text() and r.get("subject"):
                self.subject.set_text(r["subject"])
        rows = [Item(r["name"], "bubble-text", lambda r=r: put(r), under=" ".join((r.get("text") or "").split())[:70]) for r in saved]
        return [rows or ["Words you send often, ready to use again"],
                [Item("Save what I wrote here…", "plus", self._save_reply),
                 Item("Change my saved replies…", "pencil", lambda: self.app.window.get().settings("writing"), enabled=bool(saved))]]

    def _save_reply(self):
        def named(html):
            words = own_words(html)
            if not words:
                self.toast("Write something first, then save it")
                return
            entry = Gtk.Entry(text=" ".join(words.split()[:5]), activates_default=True)

            def save(_a):
                name = entry.get_text().strip() or "Reply"
                keep = [r for r in self.app.config.get("saved_replies") or [] if r["name"] != name]
                self.app.config.set("saved_replies", keep + [{"name": name, "html": html, "text": words, "subject": self.subject.get_text().strip()}])
                self.toast(f"Saved as “{name}”")
            ask(self, "Save these words", "Give them a name, so you find them again.", [("no", "Cancel", ""), ("go", "Save", "go")], save, start="go", extra=entry)

        def got(picked):
            if picked.strip():
                named(picked)
            else:                                     # nothing picked: all you wrote, without signature and older messages
                self.editor.get_html(lambda h: named(text_to_html(own_words(h), links=True)))
        self.editor.get_picked(got)

    def _more_menu(self):
        spell = self.editor.spell_supported and self.editor.spellcheck
        eml = self.original is not None and self.mode in ("reply", "reply_all", "forward")
        acc = self.account
        return [[Item("Important", "flag", lambda: self._set("important", not self.important), on=self.important, under="It stands out for the people who get it"),
                 Item("Ask if they've read it", "check-double", lambda: self._set("receipt", not self.receipt), on=self.receipt,
                      under="Their mail program may ask them first"),
                 Item("Only plain words", "text-clear", lambda: self._set("plain", not self.plain), on=self.plain, under="No bold, colours or pictures")],
                [Item("Check my spelling", "spellcheck", self._spelling, on=spell) if self.editor.spell_supported else None,
                 Item("Add the original as a file", "mail", self._attach_original) if eml else None],
                [Item("Mailbox settings", "settings", lambda: self.app.window.get().edit_account(acc.id, on_done=self._account_changed, parent=self)) if acc else None]]

    def _set(self, what, on):
        setattr(self, what, on)
        self.flag.set_visible(self.important)
        self.plain_slide.set_reveal_child(self.plain)
        if what == "receipt":
            self.toast("They'll be asked to let you know" if on else "They won't be asked")
        self._touched()

    def _spelling(self):
        on = not self.editor.spellcheck
        self.editor.set_spellcheck(on)
        self.app.config.set("compose_spellcheck", on)

    def _attach_original(self):
        name = mime.safe_name((self.original.subject or "Message")[:80]) + ".eml"
        self._add([File(att=mime.Attachment(name, "message/rfc822", self.original.raw))])

    # ------------------------------------------------------------ files
    def pick_files(self):
        dlg = Gtk.FileDialog(title="Which files must go along?", accept_label="Attach")
        last = self.app.config.get("attach_folder")
        if isinstance(last, str) and os.path.isdir(last):
            dlg.set_initial_folder(Gio.File.new_for_path(last))

        def done(d, res):
            try:
                files = d.open_multiple_finish(res)
            except GLib.Error:
                return
            paths = [files.get_item(i).get_path() for i in range(files.get_n_items())]
            if paths and paths[0]:
                self.app.config.set("attach_folder", os.path.dirname(paths[0]))
            self.add_paths(paths)
        dlg.open_multiple(self, None, done)

    def _dropped(self, _t, value, _x, _y):
        self.drop_here.set_visible(False)
        paths = [f.get_path() for f in value.get_files() if f.get_path()]
        self.add_paths(paths)
        return bool(paths)

    def add_paths(self, paths):
        have = {f.path for f in self.files if f.path}
        new, folders = [], 0
        for p in paths:
            if p and os.path.isdir(p):
                folders += 1
            elif p and os.path.isfile(p) and p not in have:
                new.append(File(path=p))
        if folders:
            self.toast("A whole folder can't be sent. Open it and pick the files in it.", timeout=8)
        if new:
            self._add(new)

    def _add(self, new):
        self.files += new
        self._files_changed()

    def _remove(self, f):
        if f in self.files:
            self.files.remove(f)
        self._files_changed()

    def _files_changed(self, quiet=False):
        self.files_box.clear()
        for f in self.files:
            about = text(mime.human_size(f.size), ("small", "dim"))
            name = text(f.name, "strong", cut=True)
            name.set_max_width_chars(24)
            x = picture_button("close", f"Take {f.name} off", lambda f=f: self._remove(f), size=14)
            x.set_valign(Gtk.Align.CENTER)
            card = box(self._face(f), box(name, about, vertical=True, valign=Gtk.Align.CENTER), x, gap=9, css=("file-card", "going"))
            card.set_tooltip_text(f.path or f.name)
            self.files_box.append(card)
        self.files_slide.set_reveal_child(bool(self.files))
        total = sum(f.size for f in self.files)
        photos = [f for f in self.files if f.is_photo and f.size > 700_000]
        big = total > BIG or (len(photos) > 1 and sum(f.size for f in photos) > 8_000_000)
        if big:
            self.b_smaller.set_visible(bool(photos))
            self.big.say(f"{mime.human_size(total)} is a lot for one message",
                         "Many mail servers turn away more than 20 MB." + ("" if photos else " Send it in two messages, or share a link instead."))
        self.big_slide.set_reveal_child(big)
        restyle(self.b_files, words=f"{len(self.files)} files" if len(self.files) > 1 else "1 file" if self.files else "Attach files")
        if not quiet:
            self._touched()

    @staticmethod
    def _face(f):
        """A small copy of a photo, or the picture for its kind of file."""
        if f.is_photo and f.size < 30_000_000:
            try:
                if f.path:
                    pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(f.path, 108, 108, True)
                else:
                    loader = GdkPixbuf.PixbufLoader()
                    loader.connect("size-prepared", lambda ld, w, h: ld.set_size(max(1, round(w * 108 / max(w, h))), max(1, round(h * 108 / max(w, h)))))
                    loader.write(f.read())
                    loader.close()
                    pb = loader.get_pixbuf()
                pb = pb.apply_embedded_orientation() or pb
                side = min(pb.get_width(), pb.get_height())
                square = pb.new_subpixbuf((pb.get_width() - side) // 2, (pb.get_height() - side) // 2, side, side)
                holder = box(Gtk.Image(paintable=Gdk.Texture.new_for_pixbuf(square), pixel_size=36), css="photo-tile", valign=Gtk.Align.CENTER)
                holder.set_overflow(Gtk.Overflow.HIDDEN)
                return holder
            except (GLib.Error, OSError, AttributeError):
                pass
        return tile(f.name)

    def make_smaller(self):
        """Phone photos are far bigger than any screen. Make copies that aren't."""
        busy(self.b_smaller, True)
        photos = [f for f in self.files if f.is_photo and f.size > 700_000]

        def work():
            out = []
            for f in photos:
                try:
                    data, kind, _w, _h = light_picture(f.read(), 2048, "84")
                except (OSError, ValueError):
                    continue
                if len(data) < f.size:
                    ext = {"image/jpeg": ".jpg", "image/png": ".png"}.get(kind, "")
                    out.append((f, File(att=mime.Attachment(os.path.splitext(f.name)[0] + ext, kind, data))))
            return out

        def done(out, err):
            busy(self.b_smaller, False)
            if err or not out:
                self.toast("They couldn't be made any smaller")
                return
            was = sum(f.size for f in self.files)
            swap = dict((id(a), b) for a, b in out)
            self.files = [swap.get(id(f), f) for f in self.files]
            self._files_changed()
            self.toast(f"From {mime.human_size(was)} to {mime.human_size(sum(f.size for f in self.files))}. Your own photos stay as they are.", timeout=7)
        self.app.service.helper.submit(work, done)

    # ------------------------------------------------------------ keeping it safe while you type
    def _touched(self, *_):
        if self.done:
            return
        self.dirty = True
        if not self._timer:
            size = sum(f.size for f in self.files if f.att)
            self._timer = GLib.timeout_add(2500 if size < 2_000_000 else 20_000, self._autosave)

    def _autosave(self):
        self._timer = 0
        if not self.sending and not self.done and self.account:
            self.editor.get_html(self._autosave_with)
        return False

    def _autosave_with(self, html):
        self._html = html
        if self.sending or self.done or not self.worth_keeping(html):
            return
        job, aid, meta = self._collect(html), self.account.id, self._meta()
        meta["files"] = [f.path for f in self.files if f.path]
        svc, draft_id = self.app.service, self.draft_id

        def work():
            svc.store.save_local_draft(draft_id, aid, build(job, draft=True, paths=False)[0].as_bytes(), meta)

        def done(_r, err):
            if self.done:
                svc.forget_draft(draft_id)            # it was sent or thrown away in the meantime
            elif not err:
                self.title.set_subtitle(f"Kept safe at {time.strftime('%H:%M')}")
        svc.helper.submit(work, done, key=f"draft:{draft_id}")

    def _save_key(self):
        self._autosave()
        self.toast("Kept. That happens by itself while you type.")

    def _meta(self):
        return {"draft": list(self.draft_key) if self.draft_key else None, "answered": list(self.answered) if self.answered else None, "plain": self.plain}

    def _collect(self, html):
        acc, email = self.sender
        me = dataclasses.replace(acc, email=email) if email != acc.email else acc
        cfg = self.app.config
        return {"account": me, "to": self.to.people(), "cc": self.cc.people(), "bcc": self.bcc.people(),
                "typed": [(k, w) for k, x in (("to", self.to), ("cc", self.cc), ("bcc", self.bcc))
                          for w in [t.addr for t in x.wrong()] + [x.entry.get_text().strip()] if w],
                "subject": self.subject.get_text().strip(), "html": html + ("<div><br></div>" + self.tail if self.tail else ""), "plain": self.plain, "files": list(self.files), "reply": self.reply,
                "refs": self.refs, "important": self.important, "receipt": self.receipt, "look": (cfg.get("write_font") or "", cfg.get("write_size") or 15)}

    def worth_keeping(self, html=None):
        if not self.dirty:
            return False
        html = self._html if html is None else html
        if self.mode in ("draft", "again") or self.files or (self.mode == "new" and self.subject.get_text().strip()):
            return True
        return bool(own_words(html)) or "<img" in html.split('<div class="dfm-')[0] or \
            (self.mode in ("new", "forward") and not all(x.is_empty() for x in (self.to, self.cc, self.bcc)))

    def _finish(self):
        """This window is done with its message."""
        self.done = True
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        if self in self.app.writing:
            self.app.writing.remove(self)
        w, h = self.get_default_size()
        if w > 0 and h > 0 and not self.is_maximized() and [w, h] != self.app.config.get("compose_size"):
            self.app.config.set("compose_size", [w, h])

    def _on_close(self, *_):
        if self.done:
            return False
        if self.sending:
            return True
        self.editor.get_html(self._close_with)
        return True

    def _close_with(self, html):
        if not self.worth_keeping(html) or not self.account:
            self._finish()
            self.app.service.forget_draft(self.draft_id)
            self.destroy()
            return
        job, aid, meta, svc = self._collect(html), self.account.id, self._meta(), self.app.service
        self._finish()
        self.set_visible(False)

        def done(made, err):
            if err:
                self._unclose(err)
                return
            raw = made[0].as_bytes()
            svc.keep_draft(self.draft_id, aid, raw, replace=self._replaces(aid))
            win = self.app.window.window
            if win and win.get_mapped():
                again = {"draft": {"id": self.draft_id, "account": aid, "raw": raw, "meta": dict(meta, draft=None)}}
                win.toast("Kept in Drafts", "Open it again", lambda: self._reopen_kept(again), timeout=6)
            self.destroy()
        svc.helper.submit(lambda: build(job, draft=True), done)

    def _replaces(self, aid):
        """The older version of this draft, which the new one takes the place of."""
        if not self.draft_key:
            return None
        if self.draft_key[0] == aid:
            return tuple(self.draft_key[1:])
        self.app.service.delete([self.draft_key])           # it was in another mailbox
        return None

    def _reopen_kept(self, again):
        """“Open it again” right after closing: find the copy that's in Drafts now."""
        d = next((d for d in self.app.store.local_drafts() if d["id"] == self.draft_id), None)
        row = d["meta"].get("row") if d else None
        if d and row:                                        # it hasn't gone to the server yet
            key = (again["draft"]["account"], *row)
        else:
            msgid = mime.ParsedMessage(bytes(again["draft"]["raw"])).message_id
            rows = self.app.store.find_msgid(again["draft"]["account"], msgid)
            key = (rows[0]["account"], rows[0]["folder"], rows[0]["uid"]) if rows else None
        pm = mime.ParsedMessage(bytes(again["draft"]["raw"]))
        ComposeWindow(self.app, mode="draft", original=pm, orig_key=key).present()

    def _unclose(self, err):
        """It couldn't be kept (a file that's gone, most likely): show it again."""
        self.done = self.sending = False
        self.app.writing.append(self)
        self.set_visible(True)
        self.present()
        self._blame(err)

    def _blame(self, err):
        gone = [f for f in self.files if f.path and not os.path.isfile(f.path)]
        if gone:
            names = ", ".join(f.name for f in gone)
            ask(self, "A file isn't there any more", f"{names} was moved or deleted after you attached it.",
                [("no", "Back", ""), ("go", "Leave it out", "go")], lambda _a: (self.files.__setitem__(slice(None), [f for f in self.files if f not in gone]),
                                                                             self._files_changed()))
        else:
            print("compose:", err)
            self.toast("Something went wrong with this message. It's still here.", timeout=10)

    def keep_quietly(self):
        """The whole app is closing: no questions, and only a moment to fetch the last words."""
        if self.done:
            return
        got = []
        self.editor.get_html(got.append)
        end, ctx = time.monotonic() + 1.5, GLib.MainContext.default()
        while not got and time.monotonic() < end:
            if not ctx.iteration(False):
                time.sleep(0.005)
        html = got[0] if got else self._html
        if self.account and self.worth_keeping(html):
            aid = self.account.id
            try:
                raw = build(self._collect(html), draft=True)[0].as_bytes()
            except OSError:                                  # a file that's gone: keep the words at least
                raw = build(self._collect(html), draft=True, paths=False)[0].as_bytes()
            self.app.service.keep_draft(self.draft_id, aid, raw, replace=self._replaces(aid))
        else:
            self.app.service.forget_draft(self.draft_id)
        self._finish()

    # ------------------------------------------------------------ throwing it away
    def throw_away(self):
        self.editor.get_html(self._throw)

    def _throw(self, html):
        win = self.app.window.window
        self.dirty = self.dirty or self.draft_key is not None
        if not self.worth_keeping(html) or not self.account:
            self._gone_for_good()
            return
        if not (win and win.get_mapped()):
            ask(self, "Throw this message away?", "What you wrote is lost.", [("no", "Keep writing", ""), ("go", "Throw away", "danger")],
                lambda _a: self._gone_for_good(), start="no")
            return
        job, aid, meta = self._collect(html), self.account.id, self._meta()
        meta.update(files=[f.path for f in self.files if f.path], draft=None)
        raw = build(job, draft=True, paths=False)[0].as_bytes()
        ticket = self._gone_for_good()

        def undo():
            if ticket:
                self.app.service.undo(ticket, lambda *_: None)
            ComposeWindow(self.app, mode="new", again={"draft": {"id": uuid.uuid4().hex, "account": aid, "raw": raw, "meta": meta}}).present()
        win._undo_toast("Thrown away", undo)

    def _gone_for_good(self):
        self._finish()
        self.app.service.forget_draft(self.draft_id)
        ticket = self.app.service.delete([self.draft_key]) if self.draft_key else None
        self.destroy()
        return ticket

    # ------------------------------------------------------------ sending
    def send_at(self, when):
        self.send(at=when)

    def send(self, at=None):
        if self.sending or self.done:
            return
        if not self.account:
            self.app.window.get().add_account()
            return
        for x in (self.to, self.cc, self.bcc):
            x.finish()
        self.editor.get_html(lambda h: self._check(h, at))

    def _again(self, what, html, at):
        self._sure.add(what)
        self._check(html, at)

    def _check(self, html, at):
        """Catch the things people are sorry about afterwards. One question at a time."""
        if self.sending or self.done:
            return
        self._html = html
        lines = (self.to, self.cc, self.bcc)
        wrong = next(((x, x.wrong()[0]) for x in lines if x.wrong()), None)
        if wrong:
            self.toast(f"“{wrong[1].addr}” isn't a whole email address", timeout=6)
            wrong[1].grab_focus()
            return
        if not any(x.people() for x in lines):
            self.toast("Who is it for? Type a name or an address next to To.")
            self.to.entry.grab_focus()
            return
        if self.slip_slide.get_reveal_child() and "slip" not in self._sure:
            ask(self, "Is the address right?", self.slip.words.get_label(), [("no", "Let me look", ""), ("go", "It's right, send it", "go")],
                lambda _a: self._again("slip", html, at))
            return
        if not self.subject.get_text().strip() and "subject" not in self._sure:
            entry = Gtk.Entry(placeholder_text="What is it about?", activates_default=True)

            def subject(_a):
                self.subject.set_text(entry.get_text().strip())
                self._again("subject", html, at)
            d = ask(self, "It has no subject", "With a few words here, people know what it's about before they open it.",
                    [("no", "Back", ""), ("go", "Send", "go")], subject, start="go", extra=entry)
            d.set_focus(entry)
            return
        if not self.files and "files" not in self._sure and MENTIONS.search(own_words(html)):
            ask(self, "Did you forget the file?", "You wrote about something that's attached, but nothing is.",
                [("no", "Back", ""), ("send", "Send it like this", ""), ("add", "Attach a file", "go")],
                lambda a: self.pick_files() if a == "add" else self._again("files", html, at))
            return
        crowd = len(self.to.people()) + len(self.cc.people())
        if crowd >= 12 and self.mode in ("new", "forward") and "crowd" not in self._sure:
            def hide(a):
                if a == "hide":
                    everybody = self.to.people() + self.cc.people()
                    self.to.set_people([])
                    self.cc.set_people([])
                    self.bcc.set_people(self.bcc.people() + everybody)
                    self._show_line(self.bcc, focus=False)
                self._again("crowd", html, at)
            ask(self, f"{crowd} people will see each other's addresses", "You can hide them: then everybody gets it, but nobody sees who else did.",
                [("no", "Back", ""), ("send", "Send it like this", ""), ("hide", "Hide them", "go")], hide)
            return
        total = sum(f.size for f in self.files)
        if total > 25 * 1024 * 1024 and "big" not in self._sure:
            photos = any(f.is_photo and f.size > 700_000 for f in self.files)
            ask(self, f"{mime.human_size(total)} may be too big", "Most mail servers turn away messages of more than 25 MB, so it probably won't arrive.",
                [("no", "Back", ""), ("send", "Try it anyway", "")] + ([("small", "Make the photos smaller", "go")] if photos else []),
                lambda a: self.make_smaller() if a == "small" else self._again("big", html, at))
            return
        self._go(html, at)

    def _go(self, html, at):
        self.sending = True
        busy(self.b_send, True)
        self.b_send.set_sensitive(False)
        job, account, svc = self._collect(html), self.account, self.app.service

        def done(made, err):
            if err:
                self.sending = False
                busy(self.b_send, False)
                self.b_send.set_sensitive(True)
                self._blame(err)
                return
            msg, rcpts = made
            meta = self._meta()
            n = svc.queue_send(account, msg, rcpts, at=at, answered=meta["answered"], draft=meta["draft"], draft_id=self.draft_id,
                               people=job["to"] + job["cc"] + job["bcc"])
            self._finish()
            win = self.app.window.window
            if win and win.get_mapped():
                Leaving(win, n, at)
            self.destroy()
        svc.helper.submit(lambda: build(job), done)


class Leaving:
    """“Sending in 6… Undo” at the bottom of the main window."""

    def __init__(self, win, n, at=None):
        self.win, self.n = win, n
        self.store = win.app.store
        row = self.store.out(n)
        self.at = row["send_at"] if row else 0
        self.later = at is not None and self.at - time.time() > 60
        if self.later:
            w = when_words(self.at)
            words = f"It goes out {w if w.startswith(('today', 'tomorrow')) else 'on ' + w}"
        else:
            words = self._words()
        self.toast = toast(win, words, "Undo", self._undo, timeout=8 if self.later else 0, high=True)
        self.toast.connect("dismissed", lambda *_: self._stop())
        self.timer = 0 if self.later else GLib.timeout_add(250, self._tick)
        if not hasattr(win, "_sending"):
            win._sending = {}
        win._sending[n] = self

    def _words(self):
        left = int(self.at - time.time() + 0.99)
        return f"Sending in {left}…" if left > 0 else "Sending…"

    def _tick(self):
        row = self.store.out(self.n)
        if row is None or row["state"] not in ("waiting", "sending") or row["kind"] in ("network", "later"):
            self.toast.dismiss()
            return False
        words = self._words()
        if self.toast.get_title() != words:
            self.toast.set_title(words)
        if words == "Sending…" and self.toast.get_button_label():
            self.toast.set_button_label(None)
        return True

    def _undo(self):
        self.win.listpane.outbox.reopen(self.n)

    def sent(self, n):
        if n == self.n:
            self.toast.dismiss()

    def _stop(self):
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        getattr(self.win, "_sending", {}).pop(self.n, None)
