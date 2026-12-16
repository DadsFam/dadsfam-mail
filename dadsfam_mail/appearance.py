"""How the app looks: light or dark, its colour, text size and how roomy the list is.

Everything on screen is painted from one set of colours (`palette`), worked out from a single main colour. So
picking "Green" changes the whole app, not only a few buttons, and text stays readable on every background.
The shapes and sizes are in resources/style.css, which only uses these names.
"""
import colorsys
import re

from gi.repository import Adw, Gdk, GLib, Gtk

from .zoom import choices as _zoom_choices, snap as _snap

# name -> (shown as, main colour, the three colours of the big button)
ACCENTS = {
    "": ("DadsFam", "#5b41e0", ("#2a6ce6", "#6040e4", "#a02fc2")),
    "blue": ("Blue", "#1a5fd0", ("#266edf", "#1a5fd0", "#174fb0")),
    "teal": ("Teal", "#0c7180", ("#0f7f8f", "#0c7180", "#0a5f6c")),
    "green": ("Green", "#1a7a48", ("#1f8650", "#1a7a48", "#14683c")),
    "orange": ("Orange", "#b64c05", ("#be5207", "#b64c05", "#9c3f02")),
    "red": ("Red", "#c4242e", ("#d5323c", "#c4242e", "#a81a24")),
    "pink": ("Pink", "#bd3469", ("#cc4179", "#bd3469", "#a0285a")),
    "purple": ("Purple", "#8637ab", ("#9545bb", "#8637ab", "#702c91")),
    "slate": ("Grey", "#54617a", ("#627089", "#54617a", "#465168")),
}
TEXT_SIZES = _zoom_choices()
AVATARS = 12
_HUES = (252, 205, 168, 132, 88, 44, 26, 6, 340, 312, 282, 226)


# ---------------------------------------------------------------- working with colours
def rgb(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


def hexed(t):
    return "#" + "".join(f"{max(0, min(255, int(round(v)))):02x}" for v in t)


def mix(a, b, part):
    """`part` of a, the rest b."""
    return hexed(tuple(x * part + y * (1 - part) for x, y in zip(rgb(a), rgb(b))))


def see_through(c, alpha):
    r, g, b = rgb(c)
    return f"rgba({r},{g},{b},{alpha:g})"


def hsl(h, s, l):
    r, g, b = colorsys.hls_to_rgb(h / 360, l / 100, s / 100)
    return hexed((r * 255, g * 255, b * 255))


def light_of(c):
    def part(v):
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    r, g, b = (part(v) for v in rgb(c))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    """How well a reads on b: 4.5 or more is right for normal text."""
    x, y = sorted((light_of(a), light_of(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def readable(c, on, toward, least=5.0):
    """c, moved toward black or white until it reads well on the other colour."""
    for i in range(21):
        got = mix(toward, c, i / 20)
        if contrast(got, on) >= least:
            return got
    return toward


def palette(accent="", dark=False, strong=False):
    """Every colour the app uses, by name. strong: the system asks for high contrast."""
    _name, main, (a, b, c) = ACCENTS.get(accent or "", ACCENTS[""])
    if dark:
        card = mix(main, "#191a22", 0.06)
        p = {"window": mix(main, "#0d0e14", 0.07), "card": card, "raised": mix(main, "#24252f", 0.08),
             "sunken": mix(main, "#121319", 0.06), "field": mix(main, "#20212b", 0.07),
             "text": mix(main, "#f3f3f8", 0.04), "muted": mix(main, "#b4b5c6", 0.12),
             "accent": main, "accent_text": readable(main, mix(main, card, 0.22), "#ffffff", 6.2), "on_accent": "#ffffff",
             "soft": see_through(mix(main, "#ffffff", 0.62), 0.20), "hover": see_through(mix(main, "#ffffff", 0.45), 0.10),
             "press": see_through(mix(main, "#ffffff", 0.45), 0.17), "line": "rgba(214,212,255,0.12)",
             "line_strong": "rgba(214,212,255,0.26)",
             "good": "#62dca4", "good_soft": "rgba(52,200,140,0.17)", "warn": "#f8cb62", "warn_soft": "rgba(248,190,50,0.15)",
             "bad": "#ff9d96", "bad_soft": "rgba(250,100,95,0.17)", "star": "#f9c846", "shadow": "rgba(0,0,0,0.45)"}
        if not accent:
            p["accent"] = "#6a52ee"
    else:
        p = {"window": mix(main, "#f3f4f8", 0.065), "card": "#ffffff", "raised": "#ffffff",
             "sunken": mix(main, "#f8f8fb", 0.025), "field": "#ffffff",
             "text": mix(main, "#15151f", 0.10), "muted": mix(main, "#575a6b", 0.12),
             "accent": main, "accent_text": readable(main, mix(main, "#ffffff", 0.14), "#000000", 5.2), "on_accent": "#ffffff",
             "soft": see_through(main, 0.125), "hover": see_through(main, 0.07), "press": see_through(main, 0.14),
             "line": see_through(mix(main, "#1c1c30", 0.25), 0.13), "line_strong": see_through(mix(main, "#1c1c30", 0.25), 0.28),
             "good": "#0c6a45", "good_soft": "rgba(18,150,100,0.13)", "warn": "#875000", "warn_soft": "rgba(225,145,10,0.16)",
             "bad": "#b3231c", "bad_soft": "rgba(205,45,38,0.11)", "star": "#e6a100", "shadow": "rgba(30,24,70,0.14)"}
    p["toast"] = mix(main, "#1b1b26", 0.22)
    if strong:
        p["line"], p["line_strong"] = p["line_strong"], p["text"]
        p["muted"] = p["text"]
    p.update(a=a, b=b, c=c)
    return p


def avatar_colours(dark=False):
    """(background, letters) for each of the colours people get."""
    out = []
    for h in _HUES:
        if dark:
            out.append((hsl(h, 34, 27), hsl(h, 80, 87)))
        else:
            out.append((hsl(h, 78, 90), hsl(h, 62, 27)))
    return out


def css_for(accent="", dark=False, strong=False, compact=False):
    p = palette(accent, dark, strong)
    out = [f"@define-color df_{k} {v};" for k, v in p.items()]
    # the same colours under the names libadwaita's own widgets ask for
    names = {
        "window_bg": p["window"], "window_fg": p["text"], "view_bg": p["card"], "view_fg": p["text"],
        "headerbar_bg": p["window"], "headerbar_fg": p["text"], "headerbar_backdrop": p["window"],
        "headerbar_border": p["text"], "headerbar_shade": "transparent", "headerbar_darker_shade": "transparent",
        "sidebar_bg": p["window"], "sidebar_fg": p["text"], "sidebar_backdrop": p["window"], "sidebar_shade": "transparent",
        "sidebar_border": p["line"], "secondary_sidebar_bg": p["window"], "secondary_sidebar_fg": p["text"],
        "secondary_sidebar_backdrop": p["window"], "secondary_sidebar_border": p["line"],
        "card_bg": p["raised"] if dark else p["card"], "card_fg": p["text"], "card_shade": p["line"],
        "dialog_bg": p["card"] if dark else p["window"], "dialog_fg": p["text"],
        "popover_bg": p["raised"], "popover_fg": p["text"], "popover_shade": p["line"],
        "overview_bg": p["window"], "overview_fg": p["text"],
        "accent_bg": p["accent"], "accent_fg": p["on_accent"],
    }
    for k, v in names.items():
        out.append(f"@define-color {k}_color {v};")
    out.append(f"@define-color accent_color {p['accent_text']};")
    if Adw.get_minor_version() >= 6:
        inner = "".join(f"--{k.replace('_', '-')}-color:{v};" for k, v in names.items())
        out.append(f":root{{{inner}--accent-color:{p['accent_text']};}}")
    for i, (bg, fg) in enumerate(avatar_colours(dark)):
        out.append(f".avatar.tone-{i}{{background-color:{bg};color:{fg};}}")
    if compact:
        out.append(".mail-row{padding-top:5px;padding-bottom:5px;}.nav-list>row{min-height:30px;}")
    return "\n".join(out)


# ---------------------------------------------------------------- text size
_provider = None
_base = {}          # the desktop's own text settings, read once before the app changes them
_dark_watch = None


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
    now = st.get_property("gtk-xft-dpi") or 0
    # A desktop without a "settings portal" doesn't say how big its letters are (-1). The web engine then works it out
    # from the screen's size in millimetres: a mail in its own window comes out bigger or smaller than in the main window,
    # or stays white on a screen that has no size in millimetres (a virtual machine, a remote desktop). So say it here.
    if want != now and (factor != 1.0 or _base.get("changed") or now <= 0):
        st.set_property("gtk-xft-dpi", want)
        _base["changed"] = True
    from .widgets import grow_pictures
    grow_pictures((st.get_property("gtk-xft-dpi") or 0) / (96 * 1024))
    # The reading pane and the writer on Linux (web pages) follow this same text DPI by
    # themselves, so they get no zoom of their own (that would make their text grow twice).


# ---------------------------------------------------------------- putting it on screen
def is_dark():
    return Adw.StyleManager.get_default().get_dark()


def _paint(app):
    global _provider
    display = Gdk.Display.get_default()
    if display is None:
        return
    if _provider is None:
        _provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(display, _provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 2)
    cfg, sm = app.config, Adw.StyleManager.get_default()
    css = css_for(cfg.get("accent"), sm.get_dark(), sm.get_high_contrast(), cfg.get("density") == "compact")
    if hasattr(_provider, "load_from_string"):
        _provider.load_from_string(css)
    else:
        _provider.load_from_data(css, -1)


def apply(app):
    global _dark_watch
    cfg = app.config
    sm = Adw.StyleManager.get_default()
    sm.set_color_scheme({"light": Adw.ColorScheme.FORCE_LIGHT, "dark": Adw.ColorScheme.FORCE_DARK}
                        .get(cfg.get("theme"), Adw.ColorScheme.DEFAULT))
    _paint(app)
    if _dark_watch is None:
        def changed(*_):
            _paint(app)
            GLib.idle_add(lambda: (_tell(app, "look_changed"), False)[1])
        _dark_watch = (sm.connect("notify::dark", changed), sm.connect("notify::high-contrast", changed))
    Gtk.Settings.get_default().set_property("gtk-enable-animations", bool(cfg.get("animations")))
    apply_text_size(app)
    from .widgets import ToolRow
    ToolRow.set_words(cfg.get("toolbar_style") != "icons")
    _tell(app, "look_changed")


def _tell(app, what):
    """Let open windows follow a change of look."""
    for w in list(app.get_windows()) if hasattr(app, "get_windows") else []:
        fn = getattr(w, what, None)
        if fn:
            fn()
