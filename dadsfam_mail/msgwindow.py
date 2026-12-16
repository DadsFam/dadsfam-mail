"""One message in a window of its own (double-click it in the list)."""
from gi.repository import Adw

from .doing import Doing
from .reader import Reader
from .widgets import box, shortcut


class MessageWindow(Adw.Window, Doing):
    def __init__(self, app, key):
        super().__init__(application=app, title="Message", default_width=920, default_height=780, width_request=420, height_request=360)
        self.app, self.key = app, key
        app.own_windows.add(self)
        from .zoom import attach as _zoom
        _zoom(self, app)
        self.reader = Reader(app, self, own_window=True)
        self.reader.add_css_class("sheet")
        self.reader.set_margin_start(10)
        self.reader.set_margin_end(10)
        self.reader.set_margin_bottom(10)
        self.title_words = Adw.WindowTitle(title="Opening…")
        bar = Adw.HeaderBar(title_widget=self.title_words)
        tv = Adw.ToolbarView(content=box(self.reader, vertical=True))
        self.reader.set_vexpand(True)
        tv.add_top_bar(bar)
        self.toasts = Adw.ToastOverlay(child=tv)
        self.set_content(self.toasts)
        for keys, what in (("<Control>r", "reply"), ("<Control><Shift>r", "reply_all"), ("<Control>l", "forward"),
                           ("<Control>p", "print"), ("<Control>s", "save")):
            shortcut(self, keys, lambda w=what: self.do(w))
        shortcut(self, "<Control>f", self.reader.find)
        shortcut(self, "<Control>w", self.close)
        shortcut(self, "Escape", lambda: self.reader.stop_finding() or self.close())
        self._on = [("messages", self._changed)]
        for e, fn in self._on:
            app.service.on(e, fn)
        self.connect("close-request", self._closing)
        self.open_key(key)

    def _closing(self, *_):
        for e, fn in self._on:
            self.app.service.off(e, fn)
        self.app.own_windows.discard(self)
        return False

    # ------------------------------------------------------------ what doing.py needs
    def keys_now(self):
        return [self.key] if self.key else []

    def newest(self, keys):
        return keys

    def gone(self, _keys):
        self.close()

    def say_in(self):
        """This window closes after most actions, so the Undo shows in the main one."""
        main = self.app.window.window
        return main if main is not None and main.get_mapped() and not self.get_mapped() else self

    def _undo_toast(self, words, undo, timeout=8):
        main = self.app.window.window
        if main is not None and main.get_mapped():
            return main._undo_toast(words, undo, timeout)
        return super()._undo_toast(words, undo, timeout)

    def make_folder(self, account_id, then=None):
        self.app.window.get().sidebar.make_folder(account_id, then=then)

    def stop_picking(self):
        pass

    # ------------------------------------------------------------ showing
    def open_key(self, key, from_list=True, again=False):
        self.key = key
        app, row = self.app, self.app.store.message(*key)
        self.title_words.set_title((row or {}).get("subject") or "Message")
        self.title_words.set_subtitle((row or {}).get("from_name") or (row or {}).get("from_addr") or "")
        self.reader.expect(key, row, app.conversation(key))

        def got(pm, err):
            if key != self.key:
                return
            if err:
                self.reader.failed(key, err)
                return
            self.reader.show(key, pm)
            self.title_words.set_title(pm.subject)
            self.title_words.set_subtitle(pm.from_name)
            self.set_title(pm.subject)
            self.opened([key], lambda: self.key == key and self.get_mapped())
        app.service.open_message(*key, got, progress=lambda a, b: self.reader.progress(key, a, b), wait_for_it=False)

    def _changed(self, account_id, _path):
        if self.key and self.key[0] == account_id and self.reader.key:
            self.reader.update_conversation(self.app.conversation(self.key))
            self.reader.refresh_buttons()

    def look_changed(self):
        self.reader.look_changed()
