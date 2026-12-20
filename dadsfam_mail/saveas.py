"""Save messages as files: a PDF that looks like the message, or the message itself (.eml), which keeps everything and opens
in any mail app. The files that came with it can go along."""
import os
import re
import unicodedata
from datetime import datetime

from gi.repository import Adw, Gio, GLib, Gtk

from . import files, mime
from .bodyview import save_pdf
from .setrows import Part
from .widgets import ask, icon

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]+')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def file_name(pm, ext):
    """“2026-12-12 Invoice 4471 - Takealot.pdf”: date, subject and sender, safe on Linux and Windows."""
    day = datetime.fromtimestamp(pm.date).strftime("%Y-%m-%d") if pm.date else "No date"
    subject = (pm.subject or "").strip()
    if subject == "(no subject)":
        subject = "No subject"
    subject = re.sub(r"^((re|fw|fwd|aw)\s*:\s*)+", "", subject, flags=re.I) or "No subject"
    who = (pm.from_name or "").strip()
    text = f"{day} {subject}" + (f" - {who}" if who and who != "Unknown sender" else "")
    text = unicodedata.normalize("NFC", text)
    text = _BAD.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > 120:
        text = text[:120].rstrip(" .-")
    if text.split(".")[0].upper() in _RESERVED:
        text = "_" + text
    return f"{text or 'Email'}.{ext}"


class Saver:
    """Asks what kind of file, then where, then saves. first_raw: the open message, so that one needs no fetching."""

    def __init__(self, win, keys, first_raw=None):
        self.win, self.app = win, win.app
        self.keys = list(dict.fromkeys(keys))
        self.first_raw = first_raw
        self.fmt, self.with_files = "pdf", False
        self.saved, self.failed, self.stop = [], [], False

    def run(self):
        if not self.keys:
            return
        cfg, n = self.app.config, len(self.keys)
        rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        rows.add_css_class("boxed-list")
        first, picks = None, {}
        last = cfg.get("save_email_format") or "pdf"
        for key, title, words, picture in (("pdf", "PDF", "Looks like the message. Best to read, print or send on.", "pdf"),
                                           ("eml", "Email file (.eml)", "Keeps everything and opens in any mail app.", "mail")):
            c = Gtk.CheckButton(group=first, active=key == last, valign=Gtk.Align.CENTER)
            first = first or c
            picks[key] = c
            r = Part.dress(Adw.ActionRow(), title, words)
            r.add_prefix(icon(picture, 20))
            r.add_prefix(c)
            r.set_activatable_widget(c)
            rows.append(r)
        pm = mime.ParsedMessage(self.first_raw) if self.first_raw and n == 1 else None
        with_it = len(pm.visible_attachments) if pm else None
        extra = None
        if with_it != 0:
            extra = Part.dress(Adw.SwitchRow(), "Save the files that came with it too" if n == 1 else "Save the files that came with them too",
                               ", ".join(a.filename for a in pm.visible_attachments[:3]) + (f" and {with_it - 3} more" if with_it > 3 else "") if with_it else "")
            extra.set_active(bool(cfg.get("save_with_files")))
            rows.append(extra)

        def go(_r):
            self.fmt = next(k for k, c in picks.items() if c.get_active())
            self.with_files = bool(extra is not None and extra.get_active())
            cfg.set("save_email_format", self.fmt)
            if extra is not None:
                cfg.set("save_with_files", self.with_files)
            self._where(pm)
        ask(self.win, "Save this message" if n == 1 else f"Save {n} messages", "", [("no", "Cancel", ""), ("go", "Save…", "go")], go, start="go",
            extra=rows)

    def _where(self, pm):
        folder = Gio.File.new_for_path(files.last_folder(self.app))
        if len(self.keys) == 1 and not self.with_files:
            d = Gtk.FileDialog(title="Save the message", initial_name=file_name(pm, self.fmt) if pm else f"Message.{self.fmt}", initial_folder=folder)
            d.save(self.win, None, self._got_file)
        else:
            d = Gtk.FileDialog(title="Where must it go?" if len(self.keys) == 1 else f"Where must the {len(self.keys)} messages go?", accept_label="Save here",
                               initial_folder=folder)
            d.select_folder(self.win, None, self._got_folder)

    def _got_file(self, d, res):
        try:
            f = d.save_finish(res)
        except GLib.Error:
            return
        if f and f.get_path():
            path = f.get_path()
            self.save_to(path if path.lower().endswith("." + self.fmt) else f"{path}.{self.fmt}")

    def _got_folder(self, d, res):
        try:
            f = d.select_folder_finish(res)
        except GLib.Error:
            return
        if f and f.get_path():
            self.save_to(folder=f.get_path())

    # ------------------------------------------------------------ one after the other
    def save_to(self, path=None, folder=None):
        self.folder = folder or os.path.dirname(path)
        self.path = path
        self.app.config.set("save_email_folder", self.folder)
        self.todo = list(self.keys)
        self.toast = None
        if len(self.keys) > 3:
            def stop():
                self.stop = True
            self.toast = self.win.toast("Saving…", "Stop", stop, timeout=0)
        self._next()

    def _next(self):
        if self.toast is not None and not self.stop:
            self.toast.set_title(f"Saving {len(self.saved) + len(self.failed) + 1} of {len(self.keys)}…")
        if not self.todo or self.stop:
            self._finish()
            return
        key = self.todo.pop(0)
        if key == self.keys[0] and self.first_raw:
            self._write(key, self.first_raw, None)
        else:
            self.app.service.raw_message(*key, lambda raw, err: self._write(key, raw, err))

    def _write(self, key, raw, err):
        def done(problem=None, path=None):
            if problem:
                self.failed.append((key, str(problem)))
            else:
                self.saved.append(path)
            GLib.idle_add(lambda: (self._next(), False)[1])
        if err or not raw:
            done(err or "It couldn't be fetched")
            return
        try:
            pm = mime.ParsedMessage(raw)
            path = self.path or files.free_path(self.folder, file_name(pm, self.fmt))
            if self.with_files:
                for a in pm.visible_attachments:
                    files._write(files.free_path(self.folder, mime.safe_name(a.filename)), a.data)
            if self.fmt == "eml":
                with open(path, "wb") as f:
                    f.write(raw)
                self._own(path)
                done(path=path)
            else:
                self.job = save_pdf(path, pm, lambda problem: (self._own(path), done(problem, path)), self._far_pictures(key, pm))
        except OSError as e:
            print("save message:", e)
            done("there's no room, or that folder can't be written to")

    def _far_pictures(self, key, pm):
        """Pictures from the internet only where you already see them."""
        cfg, reader = self.app.config, getattr(self.win, "reader", None)
        if reader is not None and reader.key == key and reader.body.allow_remote:
            return True
        if cfg.get("remote_images") == "always":
            return True
        if (pm.from_addr or "").lower() not in (cfg.get("trusted_senders") or []):
            return False
        try:                            # a trusted sender, unless the mail only pretends to come from them
            from . import spam
            sig = spam.header_signals(pm.msg, pm.from_name, pm.from_addr)
            return not (sig.get("spoof") or sig.get("auth") == "fail")
        except Exception:
            return False

    @staticmethod
    def _own(path):
        if os.name != "nt" and os.path.exists(path):
            os.chmod(path, 0o600)

    def _finish(self):
        if self.toast is not None:
            self.toast.dismiss()
        n, bad = len(self.saved), len(self.failed)
        if not n:
            if bad:
                self.win.toast(f"Nothing was saved: {self.failed[0][1]}", timeout=8)
            return
        words = f"Saved {os.path.basename(self.saved[0]) if n == 1 else f'{n} messages'} to {files.place(self.folder)}"
        if bad:
            words += f". {bad} couldn't be saved."
        self.win.toast(words, "Show", lambda: files.show_in_folder(self.win, self.saved[0]), timeout=7)
