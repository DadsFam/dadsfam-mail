"""Save emails to files, like Outlook's “Save as”: a PDF (best for reading, printing or uploading to Claude)
or the email file itself (.eml), which keeps everything, attachments included, and opens in any mail app."""
import os
import re
import unicodedata
from datetime import datetime

from gi.repository import Adw, Gio, GLib, Gtk, Pango, PangoCairo

from . import mime
from .ui_util import long_date

LAST_FORMAT_KEY = "save_email_format"
LAST_FOLDER_KEY = "save_email_folder"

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


def unique_path(folder, name):
    base, ext = os.path.splitext(name)
    path, n = os.path.join(folder, name), 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({n}){ext}")
        n += 1
    return path


def write_eml(path, raw):
    with open(path, "wb") as f:
        f.write(raw)


def _esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _markup(pm):
    """The page as Pango markup: a clear header block, then the message text."""
    rows = [("From", mime.fmt_addresses(pm.from_) or pm.from_name),
            ("To", mime.fmt_addresses(pm.to)),
            ("Cc", mime.fmt_addresses(pm.cc)),
            ("Date", long_date(pm.date))]
    head = [f"<span size='x-large' weight='bold'>{_esc(pm.subject)}</span>", ""]
    head += [f"<span foreground='#5e5c64'>{k}:</span>  {_esc(v)}" for k, v in rows if v]
    atts = pm.visible_attachments
    if atts:
        names = ", ".join(f"{a.filename} ({mime.human_size(a.size)})" for a in atts)
        head.append(f"<span foreground='#5e5c64'>Attachments:</span>  {_esc(names)}")
    body = (pm.plain_text() or "").replace("\r\n", "\n")
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip() or "(This message has no text.)"
    return "\n".join(head) + "\n\n" + _esc(body)


def write_pdf(path, pm):
    """Lay the message out on A4 pages and write it as a PDF, with no dialog. The text stays real text,
    so it can be searched, copied and read by Claude. Works the same on Linux and Windows."""
    op = Gtk.PrintOperation()
    op.set_job_name(pm.subject or "Email")
    op.set_unit(Gtk.Unit.POINTS)
    setup = Gtk.PageSetup()
    setup.set_paper_size(Gtk.PaperSize.new(Gtk.PAPER_NAME_A4))
    for side in ("top", "bottom", "left", "right"):
        getattr(setup, f"set_{side}_margin")(42, Gtk.Unit.POINTS)
    op.set_default_page_setup(setup)
    op.set_export_filename(path)
    state = {}
    footer_h = 18.0

    def begin(op_, ctx):
        lay = ctx.create_pango_layout()
        lay.set_width(int(ctx.get_width() * Pango.SCALE))
        lay.set_wrap(Pango.WrapMode.WORD_CHAR)
        lay.set_font_description(Pango.FontDescription.from_string("Segoe UI, Cantarell, DejaVu Sans, sans-serif 10.5"))
        lay.set_markup(_markup(pm), -1)
        height = ctx.get_height() - footer_h
        pages, page_start, y0 = [], 0, 0.0
        it = lay.get_iter()
        while True:
            rect = it.get_line_extents()[1]
            top = rect.y / Pango.SCALE
            bottom = (rect.y + rect.height) / Pango.SCALE
            if bottom - y0 > height and it.get_index() != page_start:
                pages.append((page_start, y0))
                page_start, y0 = it.get_index(), top
            if not it.next_line():
                break
        pages.append((page_start, y0))
        # where the header block ends, for the line under it
        head_lines = pm and _markup(pm).split("\n\n", 1)[0].count("\n") + 1
        it = lay.get_iter()
        for _ in range(head_lines):
            if not it.next_line():
                break
        state.update(layout=lay, pages=pages, rule_y=it.get_line_extents()[1].y / Pango.SCALE - 6)
        op_.set_n_pages(len(pages))

    def draw(op_, ctx, n):
        lay = state["layout"]
        _start, y0 = state["pages"][n]
        end_y = state["pages"][n + 1][1] if n + 1 < len(state["pages"]) else None
        cr = ctx.get_cairo_context()
        w, h = ctx.get_width(), ctx.get_height()
        if n == 0:                                   # a thin line between the header and the message
            cr.set_source_rgb(0.75, 0.75, 0.78)
            cr.set_line_width(0.8)
            cr.move_to(0, state["rule_y"])
            cr.line_to(w, state["rule_y"])
            cr.stroke()
        cr.set_source_rgb(0.1, 0.1, 0.12)
        cr.save()
        cr.rectangle(0, 0, w, h - footer_h)
        cr.clip()
        it = lay.get_iter()
        while True:
            line = it.get_line_readonly()
            rect = it.get_line_extents()[1]
            top = rect.y / Pango.SCALE
            if top >= y0 and (end_y is None or top < end_y):
                cr.move_to(rect.x / Pango.SCALE, it.get_baseline() / Pango.SCALE - y0)
                PangoCairo.show_layout_line(cr, line)
            if not it.next_line():
                break
        cr.restore()
        foot = ctx.create_pango_layout()
        foot.set_font_description(Pango.FontDescription.from_string("sans-serif 8"))
        foot.set_width(int(w * Pango.SCALE))
        foot.set_alignment(Pango.Alignment.RIGHT)
        foot.set_text(f"Saved with DadsFam Mail  ·  page {n + 1} of {len(state['pages'])}", -1)
        cr.set_source_rgb(0.55, 0.55, 0.58)
        cr.move_to(0, h - footer_h + 6)
        PangoCairo.show_layout(cr, foot)

    op.connect("begin-print", begin)
    op.connect("draw-page", draw)
    res = op.run(Gtk.PrintOperationAction.EXPORT, None)
    if res == Gtk.PrintOperationResult.ERROR or not os.path.exists(path):
        raise OSError("The PDF couldn't be written")


def save_one(path, raw, fmt):
    if fmt == "pdf":
        write_pdf(path, mime.ParsedMessage(raw))
    else:
        write_eml(path, raw)
    os.chmod(path, 0o600) if os.name != "nt" else None


def downloads_dir():
    return GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or os.path.expanduser("~")


def start_folder(app):
    f = app.config.get(LAST_FOLDER_KEY)
    return f if isinstance(f, str) and os.path.isdir(f) else downloads_dir()


def _where(folder):
    d = downloads_dir()
    return "Downloads" if os.path.abspath(folder) == os.path.abspath(d) else os.path.basename(folder) or folder


class Saver:
    """Asks PDF or email file, then where, then saves. `keys` are (account, folder, uid);
    `first_raw` is the open message's bytes, so a single save needs no download."""

    def __init__(self, win, keys, first_raw=None):
        self.win, self.app = win, win.app
        self.keys = list(dict.fromkeys(keys))
        self.first_raw = first_raw

    def run(self):
        if not self.keys:
            return
        n = len(self.keys)
        dlg = Adw.AlertDialog(
            heading="Save this email" if n == 1 else f"Save {n} emails",
            body="PDF is best for reading, printing or uploading to Claude.\n"
                 "An email file (.eml) keeps everything, attachments included, and opens in any mail app.")
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("eml", "Email file (.eml)")
        dlg.add_response("pdf", "PDF")
        last = self.app.config.get(LAST_FORMAT_KEY)
        dlg.set_response_appearance("eml" if last == "eml" else "pdf", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("eml" if last == "eml" else "pdf")
        dlg.set_close_response("cancel")
        dlg.connect("response", lambda d, r: r in ("pdf", "eml") and self._chosen(r))
        dlg.present(self.win)
        self.dialog = dlg

    def _chosen(self, fmt):
        self.fmt = fmt
        self.app.config.set(LAST_FORMAT_KEY, fmt)
        folder = Gio.File.new_for_path(start_folder(self.app))
        if len(self.keys) == 1:
            name = "email." + fmt
            if self.first_raw:
                try:
                    name = file_name(mime.ParsedMessage(self.first_raw), fmt)
                except Exception:
                    pass
            fd = Gtk.FileDialog(title="Save email", initial_name=name, initial_folder=folder)
            fd.save(self.win, None, self._got_file)
        else:
            fd = Gtk.FileDialog(title=f"Choose a folder for the {len(self.keys)} emails", initial_folder=folder)
            fd.select_folder(self.win, None, self._got_folder)

    def _got_file(self, fd, res):
        try:
            f = fd.save_finish(res)
        except GLib.Error:
            return
        if f and f.get_path():
            path = f.get_path()
            if not path.lower().endswith("." + self.fmt):
                path += "." + self.fmt
            self.save_to([path])

    def _got_folder(self, fd, res):
        try:
            f = fd.select_folder_finish(res)
        except GLib.Error:
            return
        if f and f.get_path():
            self.save_to(None, folder=f.get_path())

    def save_to(self, paths=None, folder=None):
        """Fetch each message (the open one is already here) and write it. Used by the dialogs and the tests."""
        folder = folder or os.path.dirname(paths[0])
        self.app.config.set(LAST_FOLDER_KEY, folder)
        self.app.config.set(LAST_FORMAT_KEY, self.fmt)
        todo = list(self.keys)
        done, failed = [], []

        def next_one():
            if not todo:
                finish()
                return
            key = todo.pop(0)
            if key == self.keys[0] and self.first_raw:
                write(key, self.first_raw, None)
            else:
                self.app.service.fetch_body(*key, lambda raw, err, k=key: write(k, raw, err))

        def write(key, raw, err):
            try:
                if err or not raw:
                    raise OSError(str(err or "couldn't be downloaded"))
                if paths:
                    path = paths[0]
                else:
                    path = unique_path(folder, file_name(mime.ParsedMessage(raw), self.fmt))
                save_one(path, raw, self.fmt)
                done.append(path)
            except Exception as e:
                failed.append((key, str(e)))
            GLib.idle_add(lambda: (next_one(), False)[1])

        def finish():
            self.saved, self.failed = done, failed
            if not done:
                self.win.toast("Nothing was saved: " + (failed[0][1] if failed else "no emails"))
                return
            what = os.path.basename(done[0]) if len(done) == 1 else f"{len(done)} emails"
            msg = f"Saved {what} to {_where(folder)}"
            if failed:
                msg += f" ({len(failed)} couldn't be saved)"
            t = Adw.Toast(title=GLib.markup_escape_text(msg), button_label="Show", timeout=6)
            t.connect("button-clicked", lambda *_: self._show(done[0], folder))
            self.win.toasts.add_toast(t)

        next_one()

    def _show(self, path, folder):
        try:
            Gtk.FileLauncher.new(Gio.File.new_for_path(path)).open_containing_folder(self.win, None, None, None)
        except Exception:
            from .ui_util import open_path
            open_path(folder, self.win)
