"""The app the way it runs on Windows: its own mail view and its own editor, no web engine. Reading, forwarding a
designed newsletter, answering, drafts, saving as PDF and printing.

    tests/run-gui.sh tests/gui_windows.py [folder for pictures]
"""
import os
import shutil
import subprocess
import sys

import rig as R

R.prepare()
import demo  # noqa: E402

PICS = sys.argv[1] if len(sys.argv) > 1 else None
home, work = demo.personal(), demo.work()
accs = [R.account(home, "nomsa@home.example", label="Home", signature="Nomsa Dlamini\n082 555 0134"),
        R.account(work, "nomsa@bluegum.example", label="Blue Gum", color="#e66100")]
H = accs[0].id
g = R.Rig(accounts=accs, settings={"theme": "light", "undo_send": 1})
import dadsfam_mail.bodyview as B  # noqa: E402
import dadsfam_mail.compose as C  # noqa: E402
import dadsfam_mail.editor as E  # noqa: E402
import dadsfam_mail.reader as D  # noqa: E402
from dadsfam_mail.winsupport.richtext import NativeEditor  # noqa: E402

B.HAVE_WEBKIT = E.HAVE_WEBKIT = D.HAVE_WEBKIT = False
E.RichEditor = NativeEditor
for m in (C,):
    if hasattr(m, "RichEditor"):
        m.RichEditor = NativeEditor


def pic(name, w=None):
    if PICS:
        g.shot(f"{PICS}/{name}.png", w)


def script(r):
    from gi.repository import Gtk
    from dadsfam_mail import mime, saveas
    yield 1.5
    win, store = r.win, r.app.store
    yield lambda: len(win.msglist) > 8
    yield 0.8

    def key(words, aid=H, folder="INBOX"):
        return next((m["account"], m["folder"], m["uid"]) for m in store.list_messages(aid, folder) if words in m["subject"])

    def open_(words):
        k = key(words)
        win.select_key(k)
        return lambda: win.reader.key == k and win.reader.pm is not None

    check("no web engine in the reader", win.reader.body.web is None if hasattr(win.reader, "body") else True)
    yield open_("The Garden Post")
    yield 0.5
    pic("read-newsletter")
    page = win.reader.body.view.canvas.page
    check("the newsletter is shown the way it was made", page.html and "what to plant" in page.plain().lower())

    # passing it on
    win.reader.do("forward") if hasattr(win.reader, "do") and not hasattr(win, "forward") else win.do("forward")
    yield 1.2
    w = next(x for x in r.app.writing)
    check("the editor is the one for Windows", w.editor.native)
    check("the newsletter sits whole under your own words", bool(w.tail) and w.tail_box.get_visible())
    w.to.set_people([("Thandi", "thandi@mokoena.example")])
    w.editor.focus_start() if hasattr(w.editor, "focus_start") else w.editor.grab_focus()
    buf = next(v for v in r.find(w.editor, lambda x: isinstance(x, Gtk.TextView))).get_buffer()
    buf.insert(buf.get_start_iter(), "Look at the beans, Mum!")
    yield 0.6
    pic("forward", w)
    n = len(home.sent)
    w.send()
    yield lambda: len(home.sent) > n
    raw = home.sent[-1]["raw"]
    pm = mime.ParsedMessage(raw)
    orig = win.reader.pm.html
    low = pm.html.replace('"', "'").lower()
    check("your own words come first", 0 < pm.html.find("Look at the beans, Mum!") < pm.html.find("Forwarded message"))
    if PICS:
        open(f"{PICS}/forward.html", "w", encoding="utf-8").write(pm.html)
        open(f"{PICS}/original.html", "w", encoding="utf-8").write(orig)
    colours = [c for c in ("#1d6f5c", "#f2f4f8") if c in orig.lower()]
    check(f"its colours, tables and button go with it ({colours})", all(c in low for c in colours) and low.count("<table") == orig.lower().count("<table")
          and "read the full guide" in low)
    check("its far-away picture too", "https://garden.example/pictures/beans.jpg" in low)
    check("and your signature", "082 555 0134" in pm.html)
    check("people with plain text mail can read it as well", "Look at the beans, Mum!" in pm.text and "Sow beans" in pm.text)
    if PICS:
        from dadsfam_mail.bodyview import BodyView
        v = BodyView()
        t = Gtk.Window(default_width=700, default_height=900, application=r.app, child=v)
        t.present()
        yield 0.3
        v.show_message(pm)
        yield 0.6
        pic("forward-arrived", t)
        t.close()

    # answering, with some formatting
    yield open_("Re: Sunday lunch")
    yield 0.3
    win.do("reply")
    yield 1
    w = next(x for x in r.app.writing)
    view = next(v for v in r.find(w.editor, lambda x: isinstance(x, Gtk.TextView)))
    buf = view.get_buffer()
    buf.place_cursor(buf.get_start_iter())
    w.editor.exec("bold")
    buf.insert_at_cursor("Half past twelve")
    yield 0.5
    pic("reply", w)
    n = len(home.sent)
    w.send()
    yield lambda: len(home.sent) > n
    pm = mime.ParsedMessage(home.sent[-1]["raw"])
    check("an answer goes to the sender", home.sent[-1]["to"] == ["thandi@mokoena.example"] or "thandi" in str(home.sent[-1]["to"]))
    check(f"with your words and theirs under it: {pm.text[:60]!r}", "Half past twelve" in pm.text and "malva pudding" in pm.text)

    # a draft, closed and opened again
    w = win.compose()
    yield 0.8
    w.to.set_people([("", "thandi@mokoena.example")])
    w.subject.set_text("A draft from Windows")
    buf = next(v for v in r.find(w.editor, lambda x: isinstance(x, Gtk.TextView))).get_buffer()
    buf.insert_at_cursor("Not ready yet")
    yield 0.5
    w.close()
    yield lambda: any(m["subject"] == "A draft from Windows" for m in store.list_messages(H, store.special_folder(H, "drafts")))
    k = key("A draft from Windows", folder=store.special_folder(H, "drafts"))
    r.app.service.open_message(*k, lambda pm, err: win.compose(mode="draft", original=pm, orig_key=k))
    yield lambda: len(r.app.writing) > 0
    yield 1
    w = next(iter(r.app.writing))
    buf = next(v for v in r.find(w.editor, lambda x: isinstance(x, Gtk.TextView))).get_buffer()
    check("a draft comes back with its words", "Not ready yet" in buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False))
    w._finish()
    w.destroy()
    yield 0.4

    # PDF
    try:
        import cairo  # noqa: F401
    except ImportError:
        print("skipped: PDFs (this computer has no pycairo; the Windows version brings it along)")
        cairo = None
    for words in ("The Garden Post", "Your parcel", "Invoice INV-2207") if cairo else ():
        yield open_(words)
        yield 0.3
        done, path = [], str(r.home / f"{words.split()[0]}.pdf")
        B.save_pdf(path, win.reader.pm, lambda problem, d=done: d.append(problem))
        yield lambda: done
        if shutil.which("pdftotext"):
            text = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, text=True).stdout if not done[0] else ""
            check(f"“{words}” as a PDF: {len(text)} letters in it", done == [None] and len(text) > 100)
            if PICS and not done[0]:
                subprocess.run(["pdftoppm", "-r", "60", "-png", "-f", "1", "-l", "1", path, f"{PICS}/pdf-{words.split()[0]}"], check=False)
        else:
            check(f"“{words}” as a PDF: {done}, {os.path.getsize(path) if os.path.exists(path) else 0} bytes", done == [None] and os.path.getsize(path) > 3000)
            if PICS and not done[0]:
                shutil.copy(path, f"{PICS}/{words.split()[0]}.pdf")
    del saveas
    if sys.platform == "win32":
        yield from only_there(r)


def only_there(r):
    """What only exists in the Windows version itself: the window's place on the screen, and files from the Explorer."""
    import ctypes

    import shelldrop
    from dadsfam_mail.winsupport import winpos
    win, user = r.win, ctypes.windll.user32

    def put(x, y):
        user.SetWindowPos(hwnd, None, x, y, 0, 0, 0x15)                    # only moves it
    hwnd = winpos.hwnd_of(win)
    check(f"the app knows its own window: {hwnd}", bool(hwnd) and user.IsWindow(hwnd))
    win.unmaximize()
    yield 0.8
    put(60, 40)
    yield 0.6
    win.save_layout()
    check(f"it remembers where the window was: {r.app.config.get('window_x')}, {r.app.config.get('window_y')}",
          (r.app.config.get("window_x"), r.app.config.get("window_y")) == (60, 40))
    put(0, 0)
    winpos.restore_position(win, 60, 40)
    yield 0.4
    check(f"and puts it back there: {winpos.get_position(win)}", winpos.get_position(win) == (60, 40))
    winpos.restore_position(win, 9000, 9000)
    yield 0.4
    x, y = winpos.get_position(win)
    check(f"but never off the screen: {x}, {y}", 0 < x < user.GetSystemMetrics(0) - 500 and 0 < y < user.GetSystemMetrics(1) - 300)
    sx, sy = winpos._shadow(win)
    winpos.restore_position(win, -sx, -sy)
    yield 0.4
    check(f"right against the edge it stays right against the edge: {winpos.get_position(win)}, shadow {sx}", sx > 0 and winpos.get_position(win) == (-sx, -sy))
    win.maximize()
    yield 1
    check("a window that fills the screen is left alone", not winpos.fix_offscreen_maximised(win) and win.is_maximized())
    put(-70, -50)
    yield 0.3
    check("unless it sits partly off the screen: then it's put right", winpos.fix_offscreen_maximised(win))
    yield 1
    x, y = winpos.get_position(win)
    check(f"it fits again: {x}, {y}", x >= -sx and y >= -sy)

    c = win.compose()
    yield 1.2
    path = str(r.home / "Holiday plan.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("sun cream")
    at, shown = winpos.POINT(400, 420), []
    user.ClientToScreen(winpos.hwnd_of(c), ctypes.byref(at))
    told = yield from shelldrop.drop(winpos.hwnd_of(c), path, at.x, at.y, look=lambda: (shown.append(c.drop_here.get_visible()), pic("drop-here", c)))
    check(f"a file from the Explorer can be dropped on a message: {told}, {[f.name for f in c.files]}",
          shown == [True] and told == (1, 1, 0) and [f.name for f in c.files] == ["Holiday plan.txt"] and not c.drop_here.get_visible())
    told = yield from shelldrop.drop(winpos.hwnd_of(c), path, at.x, at.y, let_go=False)
    check("moved away again nothing happens", len(c.files) == 1 and not c.drop_here.get_visible())
    told = yield from shelldrop.drop(winpos.hwnd_of(win), path, 400, 400)
    check(f"the main window doesn't take files: {told}", told[0] == 0)


check = R.Checks()
sys.exit(check.done(g.run(script)))
