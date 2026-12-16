"""“Remind me” and “Send later”: handy times to pick from, and a day and time of your own."""
from datetime import datetime, timedelta

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _at(day, hour, minute=0):
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def is_quiet(cfg, now=None):
    """Is it quiet time (Settings, Alerts)? It may run past midnight."""
    if not cfg.get("quiet_on"):
        return False
    a, b, h = int(cfg.get("quiet_from") or 0), int(cfg.get("quiet_to") or 0), (now or datetime.now()).hour
    return a <= h < b if a < b else h >= a or h < b


def choices(now=None):
    """[(words, when in words, timestamp)], soonest first. Only times that make sense right now."""
    now = now or datetime.now()
    out = []
    soon = now + timedelta(hours=3)
    soon = _at(soon, soon.hour, 30 if soon.minute >= 30 else 0)
    if 5 <= now.hour < 19:
        out.append(("Later today", soon))
    if now.hour < 16:
        out.append(("This evening", _at(now, 18)))
    tomorrow = now + timedelta(days=1)
    out.append(("Tomorrow morning", _at(tomorrow, 8)))
    out.append(("Tomorrow afternoon", _at(tomorrow, 14)))
    if now.weekday() <= 3:
        out.append(("This weekend", _at(now + timedelta(days=5 - now.weekday()), 9)))
    out.append(("Next week", _at(now + timedelta(days=7 - now.weekday()), 8)))
    out.sort(key=lambda c: c[1])
    seen, keep = set(), []
    for words, t in out:
        if t not in seen and t > now:
            seen.add(t)
            keep.append((words, when_words(t, now), t.timestamp()))
    return keep


def when_words(t, now=None):
    """Today at 18:00 · Tomorrow at 08:00 · Friday at 09:00 · 3 January at 08:00"""
    if not isinstance(t, datetime):
        t = datetime.fromtimestamp(t)
    now = now or datetime.now()
    clock = t.strftime("%H:%M")
    days = (t.date() - now.date()).days
    if days == 0:
        return f"today at {clock}"
    if days == 1:
        return f"tomorrow at {clock}"
    if 1 < days < 7:
        return f"{DAYS[t.weekday()]} at {clock}"
    year = "" if t.year == now.year else f" {t.year}"
    return f"{t.day} {t.strftime('%B')}{year} at {clock}"


def short_when(t):
    """For a narrow spot: 18:00 · Fri 09:00 · 3 Jan"""
    t = datetime.fromtimestamp(t)
    days = (t.date() - datetime.now().date()).days
    if days == 0:
        return t.strftime("%H:%M")
    if 0 < days < 7:
        return f"{DAYS[t.weekday()][:3]} {t.strftime('%H:%M')}"
    return f"{t.day} {t.strftime('%b')}"


def sections(pick, parent, title, button, heading=None):
    """Menu lines for a time. pick(timestamp); the last line opens a calendar."""
    from .widgets import Item
    icons = {"Later today": "clock", "This evening": "moon", "Tomorrow morning": "sun", "Tomorrow afternoon": "sun",
             "This weekend": "smile", "Next week": "calendar"}
    return [([heading] if heading else []) + [Item(words, icons.get(words, "clock"), lambda t=ts: pick(t), under=said[0].upper() + said[1:])
                                              for words, said, ts in choices()],
            [Item("Pick a day and time…", "calendar", lambda: ask_when(parent, pick, title, button))]]


def ask_when(parent, pick, title, button):
    from gi.repository import Adw, GLib, Gtk
    from .widgets import box, text, tool
    dlg = Adw.Dialog(title=title, content_width=380)
    tv = Adw.ToolbarView()
    tv.add_top_bar(Adw.HeaderBar())
    cal = Gtk.Calendar()
    start = _at(datetime.now() + timedelta(days=1), 8)
    cal.select_day(GLib.DateTime.new_local(start.year, start.month, start.day, 0, 0, 0))
    hour = Gtk.SpinButton.new_with_range(0, 23, 1)
    minute = Gtk.SpinButton.new_with_range(0, 55, 5)
    for s, v in ((hour, 8), (minute, 0)):
        s.set_orientation(Gtk.Orientation.HORIZONTAL)
        s.set_wrap(True)
        s.set_value(v)
        s.set_width_chars(2)
        s.connect("output", lambda b: (b.set_text(f"{int(b.get_value()):02d}"), True)[1])
    said = text("", "dim", xalign=0.5)
    go = tool(None, button, None, css=("solid", "pill"))
    go.set_halign(Gtk.Align.CENTER)

    def chosen():
        d = cal.get_date()
        return datetime(d.get_year(), d.get_month(), d.get_day_of_month(), int(hour.get_value()), int(minute.get_value()))

    def update(*_):
        t = chosen()
        ok = t > datetime.now()
        w = when_words(t)
        said.set_label(w[0].upper() + w[1:] if ok else "That time has passed. Pick a later one.")
        go.set_sensitive(ok)

    def finish():
        t = chosen()
        dlg.close()
        pick(t.timestamp())
    cal.connect("day-selected", update)
    hour.connect("value-changed", update)
    minute.connect("value-changed", update)
    go.connect("clicked", lambda *_: finish())
    update()
    clock = box(text("Time", "strong"), hour, text(":", "strong"), minute, gap=10, halign=Gtk.Align.CENTER)
    tv.set_content(box(cal, clock, said, go, vertical=True, gap=14, margin_start=18, margin_end=18, margin_top=4,
                       margin_bottom=20))
    dlg.set_child(tv)
    dlg.present(parent)
    return dlg
