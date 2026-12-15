"""Text size: Ctrl + / Ctrl - / Ctrl 0 and Ctrl + mouse wheel in every DadsFam Mail window.

The size is a percentage kept in Preferences > Appearance > Text size, so it stays after a restart.
"""
from gi.repository import Gdk, Gtk

STEPS = [80, 90, 100, 110, 120, 135, 150, 175, 200]
NAMES = {80: "Smaller", 90: "A bit smaller", 100: "Normal", 110: "A bit bigger", 120: "Bigger",
         135: "Bigger still", 150: "Big", 175: "Very big", 200: "Biggest"}


def snap(value):
    """Nearest step, so older settings (85, 115, 130) still fit."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return 100
    return min(STEPS, key=lambda s: (abs(s - v), -s))     # a tie goes to the bigger size


def label(value):
    return f"{NAMES.get(value, '')} ({value}%)".strip()


def choices():
    return [(s, label(s)) for s in STEPS]


def change(app, direction, win=None):
    cfg = app.config
    cur = snap(cfg.get("text_size"))
    if direction == 0:
        new = 100
    else:
        i = STEPS.index(cur) + (1 if direction > 0 else -1)
        new = STEPS[max(0, min(len(STEPS) - 1, i))]
    if new != cfg.get("text_size"):
        cfg.set("text_size", new)
        app.apply_theme()
        prefs = getattr(app, "prefs_dialog", None)
        row = getattr(prefs, "text_row", None) if prefs is not None else None
        if row is not None:
            try:
                row.set_selected(STEPS.index(new))
            except Exception:
                pass
    if win is not None and (hasattr(win, "toast") or hasattr(win, "toasts")):
        if new == cur and direction > 0:
            text = f"Text is as big as it goes ({new}%)"
        elif new == cur and direction < 0:
            text = f"Text is as small as it goes ({new}%)"
        else:
            text = f"Text size {new}%" + ("" if new == 100 else "   ·   Ctrl+0 for normal")
        overlay = getattr(win, "toasts", None)
        if overlay is not None and hasattr(overlay, "add_toast"):
            from gi.repository import Adw
            prev = getattr(win, "_zoom_toast", None)
            if prev is not None:
                prev.dismiss()           # one message at a time, not a queue of them
            t = Adw.Toast(title=text, timeout=2)
            overlay.add_toast(t)
            win._zoom_toast = t
        else:
            try:
                win.toast(text, timeout=2)
            except TypeError:
                win.toast(text)
    return new


def attach(win, app):
    """Add the zoom keys and Ctrl + mouse wheel to a window."""
    sc = Gtk.ShortcutController()
    sc.set_scope(Gtk.ShortcutScope.GLOBAL)
    for keys, direction in (("<Control>plus|<Control>equal|<Control>KP_Add|<Control><Shift>plus", 1),
                            ("<Control>minus|<Control>KP_Subtract|<Control>underscore", -1),
                            ("<Control>0|<Control>KP_0", 0)):
        trigger = Gtk.ShortcutTrigger.parse_string(keys)
        action = Gtk.CallbackAction.new(lambda *_a, d=direction: (change(app, d, win), True)[1])
        sc.add_shortcut(Gtk.Shortcut.new(trigger, action))
    win.add_controller(sc)

    scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
    scroll.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    acc = [0.0]

    def on_scroll(ctrl, _dx, dy):
        if not (ctrl.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK):
            acc[0] = 0.0
            return False
        acc[0] += dy
        if abs(acc[0]) >= 1:            # touchpads send small steps: wait for a whole notch
            change(app, -1 if acc[0] > 0 else 1, win)
            acc[0] = 0.0
        return True
    scroll.connect("scroll", on_scroll)
    win.add_controller(scroll)
