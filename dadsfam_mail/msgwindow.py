"""One message in a window of its own (double-click a message in the list)."""
import json

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .compose import ComposeWindow
from .reader import Reader


from .widgets import WrapBox, big_button, ribbon_box  # noqa: F401  (kept here for older imports)


class MessageWindow(Adw.Window):
    def __init__(self, app, key):
        super().__init__(title="Message", default_width=920, default_height=780)
        self.app, self.key = app, key
        from .zoom import attach as _zoom
        _zoom(self, app)
        self.main = app.window.get()
        self.set_transient_for(None)
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        self.title_w = Adw.WindowTitle(title="Opening…")
        hb.set_title_widget(self.title_w)
        tv.add_top_bar(hb)

        bar = ribbon_box(margin_top=4, margin_bottom=6)
        self.buttons = {}
        for name, icon, text, tip, fn in (
                ("reply", "mail-reply-sender-symbolic", "Reply", "Reply (Ctrl+R)", lambda: self._reply("reply")),
                ("reply_all", "mail-reply-all-symbolic", "Reply all", "Reply to everyone",
                 lambda: self._reply("reply_all")),
                ("forward", "mail-forward-symbolic", "Forward", "Forward (Ctrl+L)", lambda: self._reply("forward")),
                (None, None, None, None, None),
                ("archive", "dfm-archive-symbolic", "Archive", "Archive", lambda: self._remove("archive")),
                ("delete", "user-trash-symbolic", "Delete", "Delete", lambda: self._remove("delete")),
                ("spam", "dfm-spam-symbolic", "Junk", "Report spam or a scam", lambda: self._remove("spam")),
                (None, None, None, None, None),
                ("save", "document-save-symbolic", "Save", "Save it as a PDF or email file (Ctrl+S)", self._save),
                ("print", "printer-symbolic", "Print", "Print (Ctrl+P)", self._print)):
            if name is None:
                bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_start=4, margin_end=4))
                continue
            b = big_button(icon, text, tip)
            b.connect("clicked", lambda _b, f=fn: f())
            bar.append(b)
            self.buttons[name] = b
        sc = Gtk.ScrolledWindow(vscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True)
        sc.set_child(bar)
        tv.add_top_bar(sc)

        self.reader = Reader(app)
        self.reader.reopen = self.load
        self.reader.connect("mailto", lambda r, uri: self.main.compose(mailto=uri))
        self.reader.connect("spam-action", self._spam_action)
        self.reader.connect("open-other", lambda r, k: self._switch(k))
        tv.set_content(self.reader)
        self.toasts = Adw.ToastOverlay()
        self.toasts.set_child(tv)
        self.set_content(self.toasts)

        for accel, fn in (("<Control>r", lambda: self._reply("reply")), ("<Control>l", lambda: self._reply("forward")),
                          ("<Control>p", self._print), ("<Control>s", self._save), ("Escape", self.close), ("<Control>w", self.close)):
            sc_ = Gtk.ShortcutController(scope=Gtk.ShortcutScope.MANAGED)
            sc_.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string(accel),
                                          action=Gtk.CallbackAction.new(lambda *_a, f=fn: (f(), True)[1])))
            self.add_controller(sc_)
        self.load()

    def _switch(self, key):
        self.key = key
        self.load()

    def load(self):
        key = self.key
        self.reader.loading(key)
        self.reader.set_thread(self.main._thread_rows(key))

        def got(raw, err):
            if key != self.key:
                return
            if err:
                self.reader.show_error(key, str(err))
                return
            self.reader.show(key, raw)
            pm = self.reader.pm
            self.title_w.set_title(pm.subject or "(no subject)")
            self.title_w.set_subtitle(pm.from_name or pm.from_addr or "")
            self.set_title(pm.subject or "Message")
            row = self.app.store.message(*key) or {}
            special = self.main._folder_special(key)
            verdict = {}
            try:
                verdict = json.loads(row.get("spam") or "{}")
            except ValueError:
                pass
            self.reader.set_spam(verdict, in_junk=special == "junk")
            self.buttons["spam"].set_visible(special != "junk")
            if row and not row["seen"]:
                self.app.service.set_seen(*key, True)
                self.main.msglist.refresh_item(key, seen=1)
                self.main.sidebar.update_counts()
                self.app.update_badge()
        self.app.service.fetch_body(*key, got)

    def _reply(self, mode):
        if self.reader.pm:
            ComposeWindow(self.app, mode=mode, original=self.reader.pm, orig_key=self.key).present()

    def toast(self, text, timeout=4):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=timeout))

    def _save(self):
        if not self.reader.raw:
            self.toast("Wait for the message to open, then press Save again.")
            return
        from .saveas import Saver
        self.saver = Saver(self, [self.key], self.reader.raw)
        self.saver.run()

    def _print(self):
        if not self.reader.print_message():
            self.main.toast("Printing needs the web view, which isn't installed.")

    def _remove(self, how):
        self.main._remove([self.key], how)
        self.close()

    def _spam_action(self, reader, action):
        if action == "junk":
            self._remove("spam")
        else:
            self.app.service.mark_safe(*self.key)
            self.reader.set_spam(None)
            self.main.toast("Got it. Mail like this from them won't be flagged.")
