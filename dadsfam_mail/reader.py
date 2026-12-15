"""Right column: one message, shown safely."""
import os
import tempfile

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from . import mime
from .paths import CACHE_DIR
from .ui_util import label, long_date, open_path, open_uri
from .widgets import WrapBox

try:
    import gi
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit
    HAVE_WEBKIT = True
except (ValueError, ImportError):
    WebKit = None
    HAVE_WEBKIT = False


class Reader(Gtk.Box):
    __gsignals__ = {
        "mailto": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "remote-allowed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "open-other": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "bulk": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "spam-action": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, app):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app = app
        self.pm = None
        self._link_words = {}
        self.key = None
        self.raw = None
        self.allow_remote = False
        self.thread_rows = []
        self._show_all_cards = False
        self.reopen = None          # set by a pop-out window; else the main window reopens

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vexpand=True)
        self.append(self.stack)

        from .logo import AnimatedLogo
        empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER,
                        halign=Gtk.Align.CENTER, margin_start=24, margin_end=24)
        empty.add_css_class("empty-reader")
        empty.append(AnimatedLogo(size=104, margin_bottom=14))
        for text, css in (("No message open", ("title-1",)),
                          ("Pick a message on the left to read it here.", ("dim-label", "empty-hint"))):
            lab = label(text, css=css, xalign=0.5, wrap=True)
            lab.set_justify(Gtk.Justification.CENTER)
            empty.append(lab)
        self.stack.add_named(empty, "empty")

        loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER,
                          halign=Gtk.Align.CENTER, spacing=12)
        sp = Gtk.Spinner(width_request=32, height_request=32)
        sp.start()
        loading.append(sp)
        loading.append(label("Opening…", css=("dim-label",), xalign=0.5))
        self.stack.add_named(loading, "loading")

        self.error_page = Adw.StatusPage(icon_name="dialog-warning-symbolic", title="Couldn't open this message")
        retry = Gtk.Button(label="Try again", halign=Gtk.Align.CENTER)
        retry.add_css_class("pill")
        retry.connect("clicked", lambda *_: self.reload())
        self.error_page.set_child(retry)
        self.stack.add_named(self.error_page, "error")
        self.stack.add_named(self._build_bulk_page(), "bulk")

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.stack.add_named(page, "message")

        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_start=18, margin_end=18,
                       margin_top=14, margin_bottom=8)
        self.subject = label("", css=("reader-subject",), wrap=True, selectable=True)
        head.append(self.subject)
        self.cards_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                               propagate_natural_height=True, max_content_height=230)
        self.cards = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.cards_scroll.set_child(self.cards)
        self.cards_scroll.set_visible(False)
        head.append(self.cards_scroll)
        who = Gtk.Box(spacing=12)
        self.avatar = Adw.Avatar(size=44, show_initials=True)
        who.append(self.avatar)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True, valign=Gtk.Align.CENTER)
        self.from_label = label("", css=("heading",), ellipsize=True, selectable=True)
        namerow = Gtk.Box(spacing=8)
        namerow.append(self.from_label)
        # did the sender's own mail server prove the mail is really from them? (SPF / DKIM / DMARC)
        self.sender_badge = label("", css=("sender-badge",))
        self.sender_badge.set_valign(Gtk.Align.CENTER)
        self.sender_badge.set_visible(False)
        namerow.append(self.sender_badge)
        col.append(namerow)
        self.to_label = label("", css=("dim-label", "caption"), wrap=True, selectable=True)
        col.append(self.to_label)
        who.append(col)
        self.date_label = label("", css=("dim-label", "caption"), xalign=1)
        self.date_label.set_valign(Gtk.Align.START)
        who.append(self.date_label)
        head.append(who)
        page.append(head)

        # spam / scam warning
        self.spam_rev = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN)
        warn = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_bottom=8)
        warn.add_css_class("spam-warning")
        self.spam_icon = Gtk.Image(icon_name="dialog-warning-symbolic", pixel_size=28, valign=Gtk.Align.START)
        warn.append(self.spam_icon)
        wcol = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        self.spam_title = label("", css=("heading",), wrap=True)
        wcol.append(self.spam_title)
        self.spam_why = label("", wrap=True)
        wcol.append(self.spam_why)
        btns = WrapBox(spacing=8, row_spacing=6, margin_top=6)   # wraps in a narrow reading pane
        self.spam_junk_btn = Gtk.Button()
        self.spam_junk_btn.set_child(Adw.ButtonContent(icon_name="dfm-spam-symbolic", label="Move to Junk"))
        self.spam_junk_btn.add_css_class("destructive-action")
        self.spam_junk_btn.connect("clicked", lambda *_: self.emit("spam-action", "junk"))
        btns.append(self.spam_junk_btn)
        safe = Gtk.Button()
        safe.set_child(Adw.ButtonContent(icon_name="emblem-ok-symbolic", label="It's fine, not junk"))
        safe.connect("clicked", lambda *_: self.emit("spam-action", "safe"))
        btns.append(safe)
        wcol.append(btns)
        warn.append(wcol)
        self.spam_rev.set_child(warn)
        page.append(self.spam_rev)

        self.banner = Adw.Banner(title="Pictures from the internet are hidden to stop tracking.",
                                 button_label="Show pictures")
        self.banner.connect("button-clicked", self._show_remote)
        page.append(self.banner)

        self.attach_box = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=6,
                                      column_spacing=8, row_spacing=8, margin_start=18, margin_end=18,
                                      margin_bottom=8)
        page.append(self.attach_box)

        self.body_frame = Gtk.Box(vexpand=True, margin_start=12, margin_end=12, margin_bottom=12)
        self.body_frame.add_css_class("paper")
        self.body_frame.set_overflow(Gtk.Overflow.HIDDEN)
        page.append(self.body_frame)
        if HAVE_WEBKIT:
            self.web = WebKit.WebView(vexpand=True, hexpand=True)
            s = self.web.get_settings()
            s.set_enable_javascript(False)
            s.set_enable_javascript_markup(False)
            s.set_auto_load_images(True)
            for name in ("set_enable_developer_extras", "set_enable_webaudio", "set_enable_webgl",
                         "set_enable_media", "set_enable_page_cache", "set_enable_html5_database",
                         "set_enable_html5_local_storage"):
                fn = getattr(s, name, None)
                if fn:
                    fn(False)
            if hasattr(s, "set_enable_back_forward_navigation_gestures"):
                s.set_enable_back_forward_navigation_gestures(False)
            self.web.connect("decide-policy", self._decide)
            self.web.connect("context-menu", lambda *a: False)
            self.body_frame.append(self.web)
            # start the web engine early, so the first message opens without a pause
            GLib.timeout_add(1200, self._warm_up)
        else:
            # no web engine (Windows): GTK's own text view shows the formatted mail
            from .winsupport.htmlview import HtmlView
            self.html_view = HtmlView()
            self.html_view.connect("link", lambda _v, uri: self._link(uri))
            self.body_frame.append(self.html_view)
            self.browser_btn = Gtk.Button(halign=Gtk.Align.END, margin_end=12, margin_bottom=6,
                                          tooltip_text="Some fancy newsletters look better in a web browser")
            self.browser_btn.set_child(Adw.ButtonContent(icon_name="web-browser-symbolic",
                                                         label="Open in your web browser"))
            self.browser_btn.add_css_class("flat")
            self.browser_btn.connect("clicked", lambda *_: self.open_in_browser())
            page.insert_child_after(self.browser_btn, self.attach_box)
        self.stack.set_visible_child_name("empty")

    # several picked
    def _build_bulk_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER,
                       spacing=18, margin_start=24, margin_end=24)
        icon = Gtk.Image(icon_name="edit-select-all-symbolic", pixel_size=64)
        icon.add_css_class("bulk-icon")
        page.append(icon)
        self.bulk_title = label("", css=("title-1",), xalign=0.5, wrap=True)
        page.append(self.bulk_title)
        page.append(label("Pick what to do with all of them.", css=("dim-label",), xalign=0.5))
        grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3, min_children_per_line=1,
                           column_spacing=10, row_spacing=10, homogeneous=True)
        self.bulk_buttons = {}
        for act, icon_name, text in (("archive", "dfm-archive-symbolic", "Archive"),
                                     ("delete", "user-trash-symbolic", "Delete"),
                                     ("read", "mail-read-symbolic", "Mark read"),
                                     ("unread", "mail-unread-symbolic", "Mark unread"),
                                     ("star", "starred-symbolic", "Star"),
                                     ("spam", "dfm-spam-symbolic", "Report spam"),
                                     ("save", "document-save-symbolic", "Save as files")):
            b = Gtk.Button()
            b.set_child(Adw.ButtonContent(icon_name=icon_name, label=text))
            b.add_css_class("bulk-button")
            if act == "delete":
                b.add_css_class("destructive-action")
            b.connect("clicked", lambda _b, a=act: self.emit("bulk", a))
            self.bulk_buttons[act] = b
            grid.append(b)
        page.append(grid)
        row = WrapBox(spacing=10, row_spacing=8, halign=Gtk.Align.CENTER)
        self.bulk_move = Gtk.MenuButton(label="Move to…")
        self.bulk_move.add_css_class("pill")
        row.append(self.bulk_move)
        clear = Gtk.Button(label="Clear selection")
        clear.add_css_class("pill")
        clear.add_css_class("flat")
        clear.connect("clicked", lambda *_: self.emit("bulk", "clear"))
        row.append(clear)
        page.append(row)
        return page

    def show_bulk(self, n_conv, n_msgs, move_menu=None):
        self.pm = None
        self.key = None
        what = f"{n_conv} conversation{'s' if n_conv != 1 else ''}"
        if n_msgs != n_conv:
            what += f" ({n_msgs} messages)"
        self.bulk_title.set_label(f"{what} selected")
        self.bulk_move.set_menu_model(move_menu)
        self.bulk_move.set_visible(move_menu is not None)
        self.stack.set_visible_child_name("bulk")

    # conversation cards
    def set_thread(self, rows):
        """rows: the other messages of this conversation, oldest first (dicts from the store)."""
        self.thread_rows = rows or []
        self._show_all_cards = False
        self._fill_cards()

    def _fill_cards(self):
        child = self.cards.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.cards.remove(child)
            child = nxt
        rows = [r for r in self.thread_rows if (r["account"], r["folder"], r["uid"]) != self.key]
        self.cards_scroll.set_visible(bool(rows))
        if not rows:
            return
        cur = next((r for r in self.thread_rows if (r["account"], r["folder"], r["uid"]) == self.key), None)
        cur_date = cur["date"] if cur else 0
        shown = rows
        if len(rows) > 4 and not self._show_all_cards:
            shown = rows[-3:]
            more = Gtk.Button(halign=Gtk.Align.START)
            more.set_child(label(f"Show {len(rows) - 3} earlier messages in this conversation",
                                 css=("accent",)))
            more.add_css_class("flat")
            more.add_css_class("thread-more")
            more.connect("clicked", self._more_cards)
            self.cards.append(more)
        for r in shown:
            self.cards.append(self._card(r, newer=r["date"] > cur_date))

    def _more_cards(self, *_):
        self._show_all_cards = True
        self._fill_cards()

    def _card(self, r, newer=False):
        btn = Gtk.Button()
        btn.add_css_class("thread-card")
        if not r["seen"]:
            btn.add_css_class("unread")
        box = Gtk.Box(spacing=10)
        av = Adw.Avatar(size=28, show_initials=True, text=r["from_name"] or r["from_addr"] or "?")
        box.append(av)
        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
        top = Gtk.Box(spacing=8)
        name = r["from_name"] or r["from_addr"] or "Unknown sender"
        who = label(name, css=("heading",), ellipsize=True)
        who.set_hexpand(True)
        top.append(who)
        if newer:
            top.append(label("Newer", css=("thread-newer",)))
        top.append(label(long_date(r["date"]), css=("dim-label", "caption")))
        col.append(top)
        col.append(label(r["snippet"] or r["subject"] or "", css=("dim-label", "caption"), ellipsize=True))
        box.append(col)
        btn.set_child(box)
        btn.set_tooltip_text("Open this message")
        btn.connect("clicked", lambda *_: self.emit("open-other", (r["account"], r["folder"], r["uid"])))
        return btn

    # tools
    def print_message(self):
        if not self.pm:
            return False
        if not HAVE_WEBKIT:
            from .winsupport.printing import print_text
            pm = self.pm
            heads = [pm.subject or "(no subject)", "From: " + self.from_label.get_label(),
                     self.to_label.get_label(), "Date: " + long_date(pm.date)]
            return print_text(self.get_root(), pm.subject, heads, pm.plain_text())
        op = WebKit.PrintOperation.new(self.web)
        op.run_dialog(self.get_root())
        return True

    def open_in_browser(self):
        """Show the message in the computer's web browser (pictures from the internet still only if allowed)."""
        if not self.pm:
            return
        page = mime.build_view_html(self.pm, False, self.allow_remote)
        d = tempfile.mkdtemp(prefix="view-", dir=CACHE_DIR)
        path = os.path.join(d, "message.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(page)
        open_path(path, self.get_root())

    def _link(self, uri):
        if uri.startswith("mailto:"):
            self.emit("mailto", uri)
        elif uri.startswith(("http://", "https://")):
            pm = self.pm
            if pm is not None and getattr(self, "_links_of", None) is not pm:
                self._links_of, self._link_words = pm, mime.link_texts(pm.html)
            warn = mime.link_warning(uri, (self._link_words or {}).get(uri, "") if pm is not None else "")
            if not warn:
                open_uri(uri, self.get_root())
                return
            dlg = Adw.AlertDialog(heading="Careful: this link may be a trick",
                                  body=warn + "\n\nOnly open it if you trust who sent this mail.")
            dlg.add_response("cancel", "Don't open")
            dlg.add_response("open", "Open anyway")
            dlg.set_response_appearance("open", Adw.ResponseAppearance.DESTRUCTIVE)
            dlg.set_default_response("cancel")
            dlg.set_close_response("cancel")
            dlg.connect("response", lambda d, r: r == "open" and open_uri(uri, self.get_root()))
            dlg.present(self.get_root())

    def show_source(self):
        if not self.raw:
            return
        win = Adw.Window(title="Original message", default_width=760, default_height=620,
                         transient_for=self.get_root(), modal=True)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        copy = Gtk.Button(tooltip_text="Copy everything")
        copy.set_child(Adw.ButtonContent(icon_name="edit-copy-symbolic", label="Copy all"))
        text = self.raw.decode("utf-8", "replace")
        copy.connect("clicked", lambda *_: (Gdk.Display.get_default().get_clipboard().set(text),
                                            self.app.window.toast("Copied")))
        hb.pack_start(copy)
        tv.add_top_bar(hb)
        view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.CHAR,
                            left_margin=12, right_margin=12, top_margin=10, bottom_margin=10)
        view.get_buffer().set_text(text[:2_000_000])
        sc = Gtk.ScrolledWindow(vexpand=True)
        sc.set_child(view)
        tv.set_content(sc)
        win.set_content(tv)
        win.present()

    # showing
    def clear(self):
        self.pm = None
        self.key = None
        self.raw = None
        self.thread_rows = []
        self.stack.set_visible_child_name("empty")

    def loading(self, key):
        self.key = key
        self.stack.set_visible_child_name("loading")

    def show_error(self, key, message):
        if key != self.key:
            return
        self.error_page.set_description(message)
        self.stack.set_visible_child_name("error")

    def reload(self):
        if self.key:
            if self.reopen:
                self.reopen()
            else:
                self.app.window.open_key(self.key, force=True)

    def set_spam(self, verdict, in_junk=False):
        """Show the warning for mail the checks flagged."""
        v = verdict or {}
        label_ = v.get("label")
        if in_junk or label_ not in ("spam", "suspect") or v.get("taught") == "ham":
            self.spam_rev.set_reveal_child(False)
            return
        warn = self.spam_rev.get_child()
        (warn.add_css_class if label_ == "spam" else warn.remove_css_class)("spam")
        if label_ == "spam":
            self.spam_title.set_label("This looks like spam or a scam. Don't click links or reply.")
        else:
            self.spam_title.set_label("Be careful: this message looks suspicious.")
        why = v.get("why") or []
        self.spam_why.set_label("\n".join("• " + w for w in why) if why else "")
        self.spam_why.set_visible(bool(why))
        self.spam_rev.set_reveal_child(True)

    def show(self, key, raw):
        if key != self.key:
            return
        try:
            pm = mime.ParsedMessage(raw)
        except Exception as e:
            self.show_error(key, f"This message couldn't be read: {e}")
            return
        self.pm = pm
        self.raw = raw
        self.allow_remote = (self.app.config.get("remote_images") == "always" or
                             pm.from_addr.lower() in self.app.config.get("trusted_senders") or [])
        self.subject.set_label(pm.subject)
        self.avatar.set_text(pm.from_name)
        frm = pm.from_name + (f"  <{pm.from_addr}>" if pm.from_addr and pm.from_addr != pm.from_name else "")
        self.from_label.set_label(frm)
        to = "To: " + (mime.fmt_addresses(pm.to) or "(no recipient)")
        if pm.cc:
            to += "\nCc: " + mime.fmt_addresses(pm.cc)
        self.to_label.set_label(to)
        self.date_label.set_label(long_date(pm.date))
        self._sender_check(pm)
        self._fill_attachments()
        self._fill_cards()
        self._render()
        self.stack.set_visible_child_name("message")

    def _warm_up(self):
        if getattr(self, "pm", None) is None:
            self.web.load_html("<html><body></body></html>", "about:blank")
        return False

    def _render(self):
        pm = self.pm
        dark = Adw.StyleManager.get_default().get_dark()
        remote = pm.html and mime.has_remote_content(pm.html)
        self.banner.set_revealed(bool(remote) and not self.allow_remote)
        if HAVE_WEBKIT:
            page = mime.build_view_html(pm, dark, self.allow_remote)
            rgba = Gdk.RGBA()
            rgba.parse("#ffffff" if (pm.html or not dark) else "#242428")
            self.web.set_background_color(rgba)
            if pm.html or not dark:
                self.body_frame.remove_css_class("dark-paper")
            else:
                self.body_frame.add_css_class("dark-paper")
            self.web.load_html(page, "about:blank")
        else:
            self.browser_btn.set_visible(bool(pm.html))
            if pm.html:
                self.body_frame.remove_css_class("dark-paper")
                images = {a.content_id: a.data for a in pm.attachments
                          if a.content_id and a.content_type.startswith("image/")}
                self.html_view.show_html(pm.html, images, self.allow_remote)
            else:
                (self.body_frame.add_css_class if dark else self.body_frame.remove_css_class)("dark-paper")
                self.html_view.show_text(pm.text or pm.plain_text(), dark)

    def _show_remote(self, *_):
        self.allow_remote = True
        self._render()
        if self.pm and self.pm.from_addr:
            self.emit("remote-allowed", self.pm.from_addr.lower())

    def _decide(self, web, decision, kind):
        if kind in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri = decision.get_navigation_action().get_request().get_uri()
            if uri in ("about:blank", "") or uri.startswith("data:"):
                return False
            decision.ignore()
            self._link(uri)
            return True
        return False

    def _sender_check(self, pm):
        b = self.sender_badge
        for c in ("verified", "unverified"):
            b.remove_css_class(c)
        try:
            from . import spam
            sig = spam.header_signals(pm.msg, pm.from_name, pm.from_addr)
        except Exception:
            sig = {}
        dom = (pm.from_addr or "").rpartition("@")[2]
        if sig.get("spoof"):
            b.set_label("⚠ Be careful")
            b.add_css_class("unverified")
            b.set_tooltip_text(sig["spoof"])
        elif sig.get("auth") == "pass":
            b.set_label("✓ Verified")
            b.add_css_class("verified")
            b.set_tooltip_text(f"{dom}'s own mail server proved this really came from {dom}.")
        elif sig.get("auth") == "fail":
            b.set_label("⚠ Not verified")
            b.add_css_class("unverified")
            b.set_tooltip_text(f"This says it's from {dom}, but {dom}'s checks failed, so it may be fake. "
                               "Be careful with its links and attachments.")
        else:
            b.set_visible(False)
            return
        b.set_visible(True)

    # attachments
    def _fill_attachments(self):
        child = self.attach_box.get_first_child()
        while child:
            nxt = child.get_next_sibling()
            self.attach_box.remove(child)
            child = nxt
        atts = self.pm.visible_attachments
        self.attach_box.set_visible(bool(atts))
        for att in atts:
            btn = Gtk.MenuButton()
            btn.add_css_class("attachment-chip")
            content = Gtk.Box(spacing=8)
            gicon = Gio.content_type_get_icon(Gio.content_type_from_mime_type(att.content_type) or att.content_type)
            content.append(Gtk.Image(gicon=gicon))
            content.append(label(att.filename, ellipsize=True))
            content.append(label(mime.human_size(att.size), css=("dim-label", "caption")))
            btn.set_child(content)
            pop = Gtk.Popover()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=6, margin_bottom=6,
                          margin_start=6, margin_end=6)
            risk = mime.attachment_risk(att.filename, att.content_type)
            if risk:
                btn.add_css_class("risky")
                content.prepend(Gtk.Image(icon_name="dialog-warning-symbolic", css_classes=["risk-icon"]))
                warn = label(mime.RISK_TEXT[risk], wrap=True, css=("risk-text",))
                warn.set_max_width_chars(34)
                box.append(warn)
            if risk not in ("program", "disguised"):
                b_open = Gtk.Button(label="Open")
                b_open.add_css_class("flat")
                b_open.connect("clicked", lambda _b, a=att, p=pop, r=risk: (p.popdown(), self._ask_open(a, r)))
                box.append(b_open)
            b_save = Gtk.Button(label="Save to…")
            b_save.add_css_class("flat")
            b_save.connect("clicked", lambda _b, a=att, p=pop: (p.popdown(), self._save(a)))
            box.append(b_save)
            pop.set_child(box)
            btn.set_popover(pop)
            self.attach_box.append(btn)

    def _ask_open(self, att, risk):
        if not risk:
            self._open(att)
            return
        dlg = Adw.AlertDialog(heading=f"Open {os.path.basename(att.filename)}?",
                              body=mime.RISK_TEXT[risk] + "\n\nOnly open it if you were expecting it "
                              "from someone you know.")
        dlg.add_response("cancel", "Don't open")
        dlg.add_response("open", "Open anyway")
        dlg.set_response_appearance("open", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda d, r: r == "open" and self._open(att))
        dlg.present(self.get_root())

    def _open(self, att):
        d = tempfile.mkdtemp(prefix="open-", dir=CACHE_DIR)
        safe = os.path.basename(att.filename).replace("/", "_").replace("\\", "_") or "attachment"
        path = os.path.join(d, safe)
        with open(path, "wb") as f:
            f.write(att.data)
        os.chmod(path, 0o600)
        mime.mark_from_internet(path)
        open_path(path, self.get_root())

    def _save(self, att):
        dlg = Gtk.FileDialog(title="Save attachment", initial_name=os.path.basename(att.filename))
        downloads = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
        if downloads:
            dlg.set_initial_folder(Gio.File.new_for_path(downloads))

        def done(d, res):
            try:
                f = d.save_finish(res)
            except GLib.Error:
                return
            if f:
                f.replace_contents(att.data, None, False, Gio.FileCreateFlags.REPLACE_DESTINATION, None)
                if f.get_path():
                    mime.mark_from_internet(f.get_path())
                self.app.window.toast(f"Saved {f.get_basename()}")
        dlg.save(self.get_root(), None, done)
