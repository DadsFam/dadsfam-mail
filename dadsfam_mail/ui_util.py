import os
import threading
import time
from datetime import datetime

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Gdk, Gio, GLib  # noqa: E402


def short_date(ts):
    if not ts:
        return ""
    d = datetime.fromtimestamp(ts)
    now = datetime.now()
    if d.date() == now.date():
        return d.strftime("%H:%M")
    delta = (now.date() - d.date()).days
    if delta == 1:
        return "Yesterday"
    if 0 < delta < 7:
        return d.strftime("%a")
    if d.year == now.year:
        return f"{d.day} {d.strftime('%b')}"
    return f"{d.day} {d.strftime('%b %Y')}"


def long_date(ts):
    if not ts:
        return ""
    d = datetime.fromtimestamp(ts)
    return f"{d.strftime('%A')}, {d.day} {d.strftime('%B %Y at %H:%M')}"   # %-d doesn't exist on Windows


def css_color_class(widget, color, prop="background-color"):
    """Give a widget a solid colour with a tiny per-widget stylesheet."""
    name = "c" + color.strip("#").lower()
    if not hasattr(css_color_class, "_done"):
        css_color_class._done = set()
    if name not in css_color_class._done:
        prov = Gtk.CssProvider()
        css = f".{name} {{ background-color: {color}; }} .{name}-fg {{ color: {color}; }}"
        try:
            prov.load_from_string(css)
        except AttributeError:
            prov.load_from_data(css, -1)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        css_color_class._done.add(name)
    return name


def _app_window(parent=None):
    if parent is not None:
        root = parent.get_root() if hasattr(parent, "get_root") else parent
        if root is not None:
            return root
    app = Gtk.Application.get_default() if hasattr(Gtk.Application, "get_default") else None
    if app is None:
        from gi.repository import Gio as _G
        app = _G.Application.get_default()
    return app.get_active_window() if app is not None else None


def _toast(parent, text):
    w = _app_window(parent)
    toasts = getattr(w, "toasts", None)
    if toasts is not None:
        try:
            from gi.repository import Adw
            toasts.add_toast(Adw.Toast(title=text, timeout=6))
            return True
        except Exception as e:
            print("toast:", e)
    return False


def show_cant_open(target, parent=None, is_file=False):
    """Nothing on this computer opened it: show the address (or file) with a Copy button,
    in place of a raw error from Windows."""
    from gi.repository import Adw, Pango
    if is_file:
        heading, body = "Couldn't open this file", ("No program on this computer opened it. "
                                                   "Open its folder and double-click it, or copy where it is.")
        copy_label = "Copy where it is"
    else:
        heading, body = "Couldn't open your browser", ("Your computer's default browser didn't open this "
                                                      "address. Copy it and paste it into your browser's address bar.")
        copy_label = "Copy address"
    dlg = Adw.AlertDialog(heading=heading, body=body)
    lbl = Gtk.Label(label=target, wrap=True, selectable=True, xalign=0)
    lbl.set_wrap_mode(Pango.WrapMode.CHAR)
    lbl.set_lines(6)
    lbl.set_ellipsize(Pango.EllipsizeMode.END)
    lbl.add_css_class("monospace")
    lbl.add_css_class("cant-open-address")
    dlg.set_extra_child(lbl)
    dlg.add_response("close", "Close")
    if is_file:
        dlg.add_response("folder", "Open folder")
    dlg.add_response("copy", copy_label)
    dlg.set_response_appearance("copy", Adw.ResponseAppearance.SUGGESTED)
    dlg.set_default_response("copy")
    dlg.set_close_response("close")

    def answered(d, r):
        if r == "copy":
            Gdk.Display.get_default().get_clipboard().set(target)
            _toast(parent, "Copied" if is_file else "Address copied: paste it into your browser")
        elif r == "folder":
            _show_in_folder(target, parent)
    dlg.connect("response", answered)
    dlg.present(_app_window(parent))
    return dlg


def _show_in_folder(path, parent=None):
    import sys
    if sys.platform == "win32":
        from .winsupport import winopen
        threading.Thread(target=winopen.show_in_folder, args=(path,), daemon=True).start()
        return
    try:
        Gtk.FileLauncher.new(Gio.File.new_for_path(path)).open_containing_folder(_app_window(parent), None, None, None)
    except Exception as e:
        print("open folder:", e)


def _windows_open(target, parent, is_file):
    """Hand it to Windows in the background (Windows' open call can take a moment, and must never
    hold the window up), trying every way quietly; tell the person in plain words what happened."""
    from .winsupport import winopen

    def work():
        try:
            how = winopen.open_target(target)
        except Exception as e:
            print("open:", e)
            how = None
        GLib.idle_add(done, how)

    def done(how):
        if how is None:
            show_cant_open(target, parent, is_file)
        elif how not in ("windows", "your default program"):
            _toast(parent, f"Your default browser didn't open it, so it opened in {how}.")
        return False
    threading.Thread(target=work, daemon=True).start()


def _web(uri):
    return str(uri).lower().startswith(("http://", "https://", "mailto:"))


def open_uri(uri, parent=None):
    """Open a web address in the computer's browser. Never shows a raw system error: if nothing
    opens it, the address is shown with a Copy button. Only web and mail addresses: any other kind
    (a file, a program's own kind of link) is never opened from here."""
    import sys
    if not _web(uri):
        print("open: only web and mail addresses are opened")
        return
    if sys.platform == "win32":
        # only web and mail links go to Windows, so a link in a mail can never start a program
        _windows_open(uri, parent, False)
        return

    def finished(launcher, result, *_):
        try:
            launcher.launch_finish(result)
        except Exception as e:
            print("open:", e)
            if _web(uri):
                show_cant_open(uri, parent)
    try:
        launcher = Gtk.UriLauncher.new(uri)
        launcher.launch(_app_window(parent), None, finished)
    except Exception as e:
        print("open:", e)
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception:
            if _web(uri):
                show_cant_open(uri, parent)


def open_path(path, parent=None):
    """Open a file (a saved message, an attachment) in the program set for it on this computer."""
    import sys
    if sys.platform == "win32":
        _windows_open(path, parent, True)
        return

    def finished(launcher, result, *_):
        try:
            launcher.launch_finish(result)
        except Exception as e:
            print("open:", e)
            if not os.path.isdir(path):
                show_cant_open(path, parent, True)
    try:
        Gtk.FileLauncher.new(Gio.File.new_for_path(path)).launch(_app_window(parent), None, finished)
    except Exception as e:
        print("open:", e)
        try:
            Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(path).get_uri(), None)
        except Exception:
            show_cant_open(path, parent, True)


def label(text="", css=(), xalign=0.0, wrap=False, ellipsize=False, selectable=False, lines=0):
    from gi.repository import Pango
    lbl = Gtk.Label(label=text, xalign=xalign)
    for c in css:
        lbl.add_css_class(c)
    if wrap:
        lbl.set_wrap(True)
        lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    if ellipsize:
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
    if lines:
        lbl.set_lines(lines)
    lbl.set_selectable(selectable)
    return lbl


def fit_on_screen(win):
    """Never open bigger than the screen."""
    try:
        surf = win.get_surface()
        mon = Gdk.Display.get_default().get_monitor_at_surface(surf) if surf else None
        if mon and not win.is_maximized():
            g = mon.get_geometry()
            w, h = win.get_default_size()
            nw, nh = min(w, max(360, g.width - 24)), min(h, max(380, g.height - 72))
            if (nw, nh) != (w, h):
                win.set_default_size(nw, nh)
    except Exception as e:
        print("fit on screen:", e)


def idle(fn, *args):
    def run():
        fn(*args)
        return False
    GLib.idle_add(run)


def now():
    return time.time()


def esc(text):
    """Escape for Pango markup, keeping quotes readable (&apos; shows literally on some libadwaita builds)."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def translate(src, dest, x, y):
    """A point in src's coordinates as (x, y) in dest's, or None.

    Older PyGObject gives translate_coordinates() back as (ok, x, y); the newer one in the Windows
    bundle drops the ok and gives (x, y), or None when the widgets aren't related. 1.4.8 only
    handled the first, so right-clicking a folder on Windows did nothing."""
    try:
        r = src.translate_coordinates(dest, x, y)
    except Exception as e:
        print("translate:", e)
        return None
    if r is None or r is False:
        return None
    if isinstance(r, tuple):
        if len(r) == 3:
            ok, a, b = r
            return (a, b) if ok else None
        if len(r) == 2:
            return r[0], r[1]
    return None


def mailto_parts(uri):
    """mailto:a@x,b@y?subject=Hi&body=... -> ("a@x, b@y", {"subject": "Hi", "body": ...}); only harmless fields."""
    from urllib.parse import unquote
    rest = uri.split(":", 1)[1] if uri.lower().startswith("mailto:") else uri
    to, _, query = rest.partition("?")
    fields = {}
    for bit in query.replace("&amp;", "&").split("&"):
        k, _, v = bit.partition("=")
        k = unquote(k).strip().lower()
        if k in ("subject", "body", "cc", "bcc", "to", "in-reply-to"):      # never "attach": a link mustn't pick files
            v = unquote(v)
            fields[k] = ", ".join(x for x in (fields.get(k), v) if x) if k in ("cc", "bcc", "to") else v
    to = ", ".join(x for x in (unquote(to).strip(), fields.pop("to", "")) if x)
    return to, fields


def app_config(key):
    """A setting, from places that don't know the app object."""
    app = Gio.Application.get_default()
    cfg = getattr(app, "config", None)
    return cfg.get(key) if cfg is not None else None
