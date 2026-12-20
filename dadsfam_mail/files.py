"""The files that came with a message: opening, saving, and being careful with the risky ones."""
import os
import shutil
import tempfile
import time

from gi.repository import Gio, GLib, Gtk, Pango

from . import mime
from .paths import CACHE_DIR
from .ui_util import open_path
from .widgets import ask, box, icon, picture_button, text, toast

_KINDS = (({"pdf"}, "pdf", "t-red"),
          ({"jpg", "jpeg", "png", "gif", "webp", "bmp", "heic", "heif", "tif", "tiff", "avif"}, "image", "t-green"),
          ({"xls", "xlsx", "ods", "csv", "numbers"}, "file-sheet", "t-green"),
          ({"doc", "docx", "odt", "rtf", "txt", "pages", "md"}, "page-text", ""),
          ({"ppt", "pptx", "odp", "key"}, "presentation", "t-amber"),
          ({"zip", "rar", "7z", "gz", "tar", "tgz"}, "file-zip", "t-amber"),
          ({"mp3", "wav", "ogg", "m4a", "flac", "opus", "amr"}, "music", ""),
          ({"mp4", "mov", "avi", "mkv", "webm", "3gp"}, "file-video", ""),
          ({"ics", "ical"}, "calendar", ""), ({"eml", "msg"}, "mail", ""), ({"vcf"}, "person", ""))


def kind(name, content_type=""):
    """(picture, colour) for a file"""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    for exts, picture, colour in _KINDS:
        if ext in exts:
            return picture, colour
    top = (content_type or "").split("/")[0]
    return {"image": ("image", "t-green"), "audio": ("music", ""), "video": ("file-video", "")}.get(top, ("page", ""))


def tile(name, content_type="", risk="", size=20):
    picture, colour = kind(name, content_type)
    if risk in ("program", "disguised"):
        picture, colour = "shield-alert", "t-red"
    elif risk and risk != "packed":
        colour = "t-amber"
    t = box(css=("file-tile", colour), valign=Gtk.Align.CENTER)
    pic = icon(picture, size)
    pic.set_hexpand(True)
    pic.set_vexpand(True)
    t.append(pic)
    return t


class FileCard(Gtk.Box):
    """Click to open it; the button on the right saves it."""

    def __init__(self, att, get_parent):
        super().__init__()
        self.add_css_class("file-card")
        self.att = att
        risk = mime.file_risk(att.filename, att.content_type)
        name = text(att.filename, "strong", cut=True)
        name.set_max_width_chars(26)
        name.set_ellipsize(Pango.EllipsizeMode.MIDDLE)          # the end of the name says what kind of file it is
        about = mime.human_size(att.size)
        if risk in ("program", "disguised"):
            about += " · dangerous"
            self.add_css_class("risky")
        elif risk:
            about += " · be careful"
        go = Gtk.Button(tooltip_text=att.filename if not risk else f"{att.filename}\n{mime.RISK_TEXT[risk]}")
        go.set_child(box(tile(att.filename, att.content_type, risk),
                         box(name, text(about, ("small", "bad-text" if risk in ("program", "disguised") else "dim")),
                             vertical=True, valign=Gtk.Align.CENTER), gap=9))
        go.connect("clicked", lambda *_: ask_open(get_parent(), att, risk))
        self.append(go)
        save = picture_button("download", f"Save {att.filename}", lambda: save_one(get_parent(), att), size=17)
        save.set_valign(Gtk.Align.CENTER)
        save.set_margin_end(5)
        self.append(save)


def ask_open(win, att, risk=None):
    if risk is None:
        risk = mime.file_risk(att.filename, att.content_type)
    if not risk:
        open_now(win, att)
    elif risk in ("program", "disguised"):
        ask(win, "This file can harm your computer", f"{att.filename}\n\n{mime.RISK_TEXT[risk]}",
            [("no", "Leave it", ""), ("save", "Save it anyway", "danger")], lambda _r: save_one(win, att), start="no")
    else:
        ask(win, f"Open {att.filename}?", mime.RISK_TEXT[risk] + "\n\nOnly open it if you were expecting it from somebody you know.",
            [("no", "Don't open it", ""), ("open", "Open it", "danger")], lambda _r: open_now(win, att), start="no")


def temp_copy(name, data):
    folder = tempfile.mkdtemp(prefix="open-", dir=CACHE_DIR)
    path = os.path.join(folder, mime.safe_name(name))
    with open(path, "wb") as f:
        f.write(data)
    if os.name != "nt":
        os.chmod(path, 0o600)
    mime.mark_from_internet(path)
    return path


def open_now(win, att):
    if mime.file_risk(att.filename, att.content_type) in ("program", "disguised"):
        toast(win, "DadsFam Mail won't open programs that come with mail.")      # (the last check, whatever came before)
        return
    try:
        open_path(temp_copy(att.filename, att.data), win)
    except OSError as e:
        print("open file:", e)
        toast(win, "That file couldn't be opened. Is the disk full?")


def clean_up(older_than=20 * 3600):
    """Opened files are copies in the cache folder; throw yesterday's away. (Runs in the background.)"""
    now = time.time()
    try:
        names = os.listdir(CACHE_DIR)
    except OSError:
        return
    for n in names:
        path = os.path.join(CACHE_DIR, n)
        if n.startswith(("open-", "view-")) and os.path.isdir(path) and not os.path.islink(path):
            try:
                if now - os.stat(path).st_mtime > older_than:
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                pass


def downloads():
    return GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or os.path.expanduser("~")


def place(folder):
    """“Downloads” or the folder's own name"""
    if os.path.abspath(folder) == os.path.abspath(downloads()):
        return "Downloads"
    return os.path.basename(os.path.abspath(folder)) or folder


def free_path(folder, name):
    """folder/name, or name (2) when that one's taken"""
    base, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({n}){ext}")
        n += 1
    return path


def _saved(win, path, words):
    toast(win, words, "Show", lambda: show_in_folder(win, path), timeout=7)


def show_in_folder(win, path):
    from .ui_util import _show_in_folder
    _show_in_folder(path, win)


def _write(path, data):
    with open(path, "wb") as f:
        f.write(data)
    mime.mark_from_internet(path)


def save_one(win, att):
    app = win.app
    dlg = Gtk.FileDialog(title="Save this file", initial_name=mime.safe_name(att.filename),
                         initial_folder=Gio.File.new_for_path(last_folder(app)))

    def done(d, res):
        try:
            f = d.save_finish(res)
        except GLib.Error:
            return
        path = f.get_path() if f else None
        if not path:
            return
        app.config.set("save_email_folder", os.path.dirname(path))

        def go():
            _write(path, att.data)
        app.service.helper.submit(go, lambda _r, e: toast(win, "That file couldn't be saved there.") if e else
                                  _saved(win, path, f"Saved {os.path.basename(path)} to {place(os.path.dirname(path))}"))
    dlg.save(win, None, done)


def save_all(win, atts):
    app = win.app
    dlg = Gtk.FileDialog(title=f"Where must the {len(atts)} files go?", accept_label="Save them here",
                         initial_folder=Gio.File.new_for_path(last_folder(app)))

    def done(d, res):
        try:
            f = d.select_folder_finish(res)
        except GLib.Error:
            return
        folder = f.get_path() if f else None
        if folder:
            write_all(win, atts, folder)
    dlg.select_folder(win, None, done)


def write_all(win, atts, folder):
    win.app.config.set("save_email_folder", folder)

    def go():
        first = None
        for a in atts:
            path = free_path(folder, mime.safe_name(a.filename))
            _write(path, a.data)
            first = first or path
        return first
    win.app.service.helper.submit(go, lambda path, e: toast(win, "The files couldn't be saved there.") if e else
                                  _saved(win, path, f"Saved {len(atts)} files to {place(folder)}"))


def last_folder(app):
    f = app.config.get("save_email_folder")
    return f if isinstance(f, str) and os.path.isdir(f) else downloads()
