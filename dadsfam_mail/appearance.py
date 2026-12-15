"""Appearance: light or dark, colour, text size, how roomy the list is, and the button row."""
import re

from gi.repository import Adw, Gdk, Gtk

# name -> (shown as, three colours for the gradients)
ACCENTS = {
    "": ("DadsFam (blue to purple)", ("#3a8ff7", "#6a4ff0", "#b03fd6")),
    "blue": ("Blue", ("#3a8ff7", "#1c71d8", "#1a5fb4")),
    "teal": ("Teal", ("#2190a4", "#13808f", "#0e6b78")),
    "green": ("Green", ("#33b36b", "#26a269", "#1b8553")),
    "orange": ("Orange", ("#ff8c2e", "#e66100", "#c64600")),
    "red": ("Red", ("#f05a5a", "#e01b24", "#c01c28")),
    "pink": ("Pink", ("#f27aa6", "#d6487e", "#b02a62")),
    "purple": ("Purple", ("#a971e0", "#9141ac", "#813d9c")),
    "slate": ("Slate", ("#8a96a8", "#6f7b8f", "#56627a")),
}
from .zoom import choices as _zoom_choices, snap as _snap

TEXT_SIZES = _zoom_choices()

_provider = None
_base = {}          # the desktop's own text settings, read once before the app changes them


def _windows_extra():
    """How much bigger Windows wants things than GTK draws them.

    Windows' display scale (Settings > Display > Scale, e.g. 125% or 150%) is not always
    passed on to the text in full, so the difference is made up here. Never makes text smaller."""
    try:
        import ctypes
        dpi = ctypes.windll.user32.GetDpiForSystem()
        win_scale = (dpi or 96) / 96.0
    except Exception:
        return 1.0
    gtk_scale = 1.0
    try:
        mons = Gdk.Display.get_default().get_monitors()
        if mons.get_n_items():
            m = mons.get_item(0)
            gtk_scale = m.get_scale() if hasattr(m, "get_scale") else m.get_scale_factor()
    except Exception:
        pass
    return extra_needed(win_scale, gtk_scale, _base["dpi"])


def extra_needed(win_scale, gtk_scale, base_dpi):
    """Windows scale ÷ what GTK already does (its window scale × its text DPI). Never below 1."""
    font_scale = (base_dpi or 96 * 1024) / (96.0 * 1024)
    extra = win_scale / max(0.5, (gtk_scale or 1.0) * font_scale)
    return max(1.0, min(2.5, extra))


def _remember_base():
    if _base:
        return
    st = Gtk.Settings.get_default()
    dpi = st.get_property("gtk-xft-dpi") or 0
    _base["dpi"] = dpi if dpi > 0 else 96 * 1024
    _base["font"] = st.get_property("gtk-font-name") or ""
    _base["extra"] = 1.0
    from . import WINDOWS
    if WINDOWS:
        # Windows' own UI text (Segoe UI 9) is tiny next to what this app's layout is made for
        # (11 on Linux desktops); use the same 11 so it reads like it does on Linux.
        m = re.match(r"^(.*?)\s*(\d+(?:\.\d+)?)\s*$", _base["font"])
        family, pt = (m.group(1), float(m.group(2))) if m else ("Segoe UI", 9.0)
        if pt < 11:
            st.set_property("gtk-font-name", f"{family or 'Segoe UI'} 11")
        _base["extra"] = _windows_extra()


def text_scale(cfg):
    """The text size as a factor: the person's choice times what Windows' display scale needs."""
    return _snap(cfg.get("text_size")) / 100.0 * _base.get("extra", 1.0)


def apply_text_size(app):
    _remember_base()
    cfg = app.config
    if cfg.get("text_size") != _snap(cfg.get("text_size")):
        cfg.set("text_size", _snap(cfg.get("text_size")))
    factor = text_scale(cfg)
    st = Gtk.Settings.get_default()
    want = int(round(_base["dpi"] * factor))
    if want != st.get_property("gtk-xft-dpi") and (factor != 1.0 or _base.get("changed")):
        st.set_property("gtk-xft-dpi", want)
        _base["changed"] = True
    # The reading pane and the writer on Linux (web pages) follow this same text DPI by
    # themselves, so they get no zoom of their own (that would make their text grow twice).


def css_for(cfg):
    out = []
    accent = cfg.get("accent") or ""
    a, b, c = ACCENTS.get(accent, ACCENTS[""])[1]
    if accent:
        out.append(f"@define-color df_a {a};\n@define-color df_b {b};\n@define-color df_c {c};")
        out.append(f"@define-color accent_bg_color {b};\n@define-color accent_color {b};")
        if Adw.get_minor_version() >= 6:
            out.append(f":root {{ --accent-bg-color: {b}; --accent-color: {b}; }}")
    if cfg.get("density") == "compact":
        out.append(".message-row { padding-top: 4px; padding-bottom: 4px; }\n"
                   ".folder-list row { min-height: 28px; padding-top: 2px; padding-bottom: 2px; }")
    return "\n".join(out)


def apply(app):
    global _provider
    cfg = app.config
    sm = Adw.StyleManager.get_default()
    sm.set_color_scheme({"light": Adw.ColorScheme.FORCE_LIGHT, "dark": Adw.ColorScheme.FORCE_DARK}
                        .get(cfg.get("theme"), Adw.ColorScheme.DEFAULT))
    display = Gdk.Display.get_default()
    if display is None:
        return
    if _provider is None:
        _provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(display, _provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)
    css = css_for(cfg)
    if hasattr(_provider, "load_from_string"):
        _provider.load_from_string(css)
    else:
        _provider.load_from_data(css, -1)
    Gtk.Settings.get_default().set_property("gtk-enable-animations", bool(cfg.get("animations")))
    apply_text_size(app)
    from .widgets import RibbonRow
    RibbonRow.set_style(cfg.get("toolbar_style") or "auto")
    from .msglist import MessageList
    w = app.window.window if getattr(app, "window", None) else None
    look = (cfg.get("show_previews"), cfg.get("show_avatars"), cfg.get("density") == "compact")
    if w is not None:
        w.msglist.apply_look(*look)
        w.apply_reading_pane()
    else:
        MessageList.look = {"previews": bool(look[0]), "avatars": bool(look[1]), "compact": bool(look[2])}
