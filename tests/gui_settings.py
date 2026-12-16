"""Settings: every page opens, everyday words find the right one, and email addresses on web pages. gui_settings.py [folder for pictures]"""
import os
import sys
from pathlib import Path

import rig as R

home = R.prepare()
os.environ["DFM_TEST_HOME"] = str(home)                           # (the same one for the app)
from demo import personal, work                                   # noqa: E402

PICS = sys.argv[1] if len(sys.argv) > 1 else None
apps = home / ".local/share/applications"
apps.mkdir(parents=True, exist_ok=True)
for name, title in (("za.co.dadsfam.Mail", "DadsFam Mail"), ("other.mail", "Other Mail")):
    (apps / f"{name}.desktop").write_text(f"[Desktop Entry]\nType=Application\nName={title}\nExec=/usr/bin/true %u\nMimeType=x-scheme-handler/mailto;\n")
os.system(f"update-desktop-database '{apps}' 2>/dev/null")
accs = [R.account(personal(), "nomsa@home.example", label="Home"), R.account(work(), "nomsa@bluegum.example", label="Blue Gum", color="#e66100")]
g = R.Rig(accounts=accs, settings={"theme": "light"})

WORDS = {"default": "Write from", "browser": "Email addresses on web pages", "dark": "", "dark mode": "", "font": "Letters", "colour": "Main colour",
         "color": "Main colour", "big": "", "signature": "", "replies": "", "reply": "", "undo": "Time to change your mind", "trash": "", "bin": "",
         "spam": "", "junk": "", "notifications": "Tell me about new mail", "sound": "", "pictures": "Pictures from the internet",
         "images": "Pictures from the internet", "password": "", "server": "", "folder": "", "save": "Where saved files go", "update": "",
         "version": "DadsFam Mail", "space": "", "language": "Languages to check", "spell": "Underline spelling mistakes", "startup": "Start with the computer",
         "quiet": "Keep quiet at night", "rules": "", "block": "", "conversation": "Put a conversation together", "order": "", "default mailbox": "Write from",
         "add": "", "google": "", "print": "Keyboard shortcuts", "remove account": "", "flicker": "Drawing", "animations": "Movement"}

if sys.platform == "win32":                                       # no spell check there
    del WORDS["language"], WORDS["spell"]

CHECK = R.Checks()


def script(r):
    check = CHECK
    win = r.win
    yield 1.5
    win.settings()
    yield 0.6
    dlg = win.dialog
    for key, (title, _pic, _fill) in dlg.pages.items():
        dlg.open_page(key)
        yield 0.35
        check(f"{title} opens", dlg.stack.get_visible_child() is not None and dlg.part(key).found)
        if PICS:
            r.shot(f"{PICS}/settings-{key}.png")
    missing = []
    for words, want in WORDS.items():
        dlg.find.set_text(words)
        yield 0.25
        titles = [h[2] for h in dlg.hits]
        if not titles or not any(want in t for t in titles[:6]):
            missing.append((words, titles[:4]))
    check(f"everyday words find something {missing or ''}", not missing)
    dlg.find.set_text("browser")
    yield 0.4
    if PICS:
        r.shot(f"{PICS}/settings-found.png")
    dlg._go(next(h for h in dlg.hits if h[2] == "Email addresses on web pages"))
    yield 0.8
    from gi.repository import Gio
    from dadsfam_mail import mailapp
    row = next(h[3] for h in dlg.part("writing").found if h[1] == "Email addresses on web pages")
    check("a find lands on the right page", dlg.here == "writing")
    if sys.platform == "win32":                                   # Windows keeps this to itself: the button only opens its Settings
        check(f"and it says what that's for: {row.get_subtitle()!r}", "Click one" in row.get_subtitle() and not mailapp.now()[0])
        return
    kind = "x-scheme-handler/mailto"
    next(a for a in Gio.AppInfo.get_all_for_type(kind) if a.get_id() == "other.mail.desktop").set_as_default_for_type(kind)
    dlg.part("writing").refresh()
    yield 0.3
    row = next(h[3] for h in dlg.part("writing").found if h[1] == "Email addresses on web pages")
    check(f"it says which program opens them now: {row.get_subtitle()!r}", "Other Mail" in row.get_subtitle() and not mailapp.now()[0])
    if PICS:
        r.shot(f"{PICS}/settings-mailto.png")
    from gi.repository import Gtk
    press = [b for b in r.find(row, lambda w: isinstance(w, Gtk.Button)) if b.get_visible()]
    press[0].emit("clicked")
    yield 0.4
    check(f"one press makes it DadsFam Mail: {row.get_subtitle()!r}", mailapp.now() == (True, "DadsFam Mail") and "starts a new message" in row.get_subtitle())
    check("only in the test's own folder", (Path(os.environ["XDG_CONFIG_HOME"]) / "mimeapps.list").exists() and str(home) in os.environ["XDG_CONFIG_HOME"])


sys.exit(CHECK.done(g.run(script)))
