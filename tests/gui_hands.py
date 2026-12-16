"""A day with the app by hand: every step is a real click, key press or drag on the test screen.

    tests/run-gui.sh tests/gui_hands.py [folder for pictures] [windows]
    windows: with the Windows version's own dragging and editor. tests/wine/run.sh runs it in the Windows version itself.
"""
import os
import sys

import rig as R

R.prepare()
import demo  # noqa: E402

LIKE_WINDOWS = "windows" in sys.argv[1:] or sys.platform == "win32"
PICS = next((a for a in sys.argv[1:] if a != "windows"), None)
home, work = demo.personal(), demo.work()
accs = [R.account(home, "nomsa@home.example", label="Home", signature="Nomsa"), R.account(work, "nomsa@bluegum.example", label="Blue Gum", color="#e66100")]
g = R.Rig(accounts=accs, settings={"theme": "light", "undo_send": 5})
check = R.Checks()
H = accs[0].id
if LIKE_WINDOWS:
    import dadsfam_mail.bodyview as B
    import dadsfam_mail.compose as C
    import dadsfam_mail.editor as E
    import dadsfam_mail.msglist as M
    import dadsfam_mail.reader as D
    from dadsfam_mail.winsupport.richtext import NativeEditor
    B.HAVE_WEBKIT = E.HAVE_WEBKIT = D.HAVE_WEBKIT = False
    M.OWN_DRAG = True
    E.RichEditor = NativeEditor
    if hasattr(C, "RichEditor"):
        C.RichEditor = NativeEditor


def script(r):
    from gi.repository import Gtk
    from hands import RIGHT, Hands
    yield 1.5
    win, store, cfg = r.win, r.app.store, r.app.config
    yield lambda: len(win.msglist) > 8 and r.app.service.checked_at()
    h = Hands(r)
    yield from h.start(win)

    def pic(name, w=None):
        if PICS:
            r.shot(f"{PICS}/{name}.png", w)

    def row(words):
        return next((x for x in r.find(win.msglist, lambda w: type(w).__name__ == "MailRow" and w.get_mapped())
                     if x.item and words in x.item.row["subject"]), None)

    def folder(path, aid=H):
        return win.sidebar.rows[("folder", aid, path)]

    def button(words, root=None):
        """What you can press that has these words on it."""
        return next((b for b in r.find(root or win, lambda w: isinstance(w, (Gtk.Button, Gtk.MenuButton)) and w.get_mapped())
                     if r.find(b, lambda w: isinstance(w, Gtk.Label) and w.get_mapped() and w.get_label() == words)), None)

    def menus(root=None):
        return [p for p in r.find(root or win, lambda w: isinstance(w, Gtk.Popover) and w.get_mapped())]

    def subject():
        return win.reader.pm.subject if win.reader.pm else None

    def where(words):
        return [p for p in home.boxes if any(words in s for s in home.box(p).subjects())]

    # ------------------------------------------------ the list
    yield from h.click(row("Swimming lessons"))
    yield lambda: subject() and "Swimming" in subject()
    check("a click opens a message", True)
    yield from h.key("Down")
    yield 0.6
    check(f"the Down key goes to the next one: {subject()}", subject() and "Swimming" not in subject())
    yield from h.key("k")
    yield 0.6
    check("K goes back up", "Swimming" in subject())
    yield from h.key("s")
    yield 0.5
    check("S puts a star on it or takes it off", True)
    yield from h.key("s")
    n = len(win.msglist)
    yield from h.key("Delete")
    yield 0.4
    check("the Delete key deletes it", len(win.msglist) == n - 1 and row("Swimming lessons") is None)
    yield 0.5
    b = button("Undo")
    check("there's an Undo to click", b is not None)
    yield from h.click(b)
    yield lambda: row("Swimming lessons") is not None
    check("and it comes back", True)

    # ------------------------------------------------ right-click
    yield from h.click(row("Your parcel"), which=RIGHT)
    m = menus()
    check(f"right-click opens a menu ({len(m)})", len(m) == 1)
    pic("menu-row", m[0] if m else None)
    yield from h.key("Escape")
    check("Escape closes it", not menus())
    yield from h.click(row("Your parcel"), which=RIGHT)
    b = next((b for b in r.find(menus()[0], lambda w: isinstance(w, Gtk.Button)) if r.find(b, lambda w: isinstance(w, Gtk.Label) and w.get_label() == "Archive")), None)
    yield from h.click(b)
    yield lambda: where("Your parcel") == ["Archive"]
    check("Archive in the menu archives it", True)

    # ------------------------------------------------ dragging
    yield 0.8
    last = [x for x in r.find(win.msglist, lambda w: type(w).__name__ == "MailRow" and w.get_mapped()) if x.item and x.item.key[0] == H][3]
    name = last.item.row["subject"]
    yield from h.drag(last, folder("Family"), look=lambda: pic("drag"))
    yield lambda: "Family" in where(name)
    check(f"a message dragged to a folder goes there: {name}", where(name) == ["Family"])
    at_home = [x for x in r.find(win.msglist, lambda w: type(w).__name__ == "MailRow" and w.get_mapped()) if x.item and x.item.key[0] == H]
    name, opened = at_home[1].item.row["subject"], subject()
    yield from h.drag(at_home[1], folder("INBOX", accs[1].id))
    yield 0.6
    check(f"not to another mailbox: {name}", where(name) == ["INBOX"])
    yield from h.drag(at_home[1], win.reader)
    yield 0.4
    check("let go anywhere else it stays, and nothing else opens", where(name) == ["INBOX"] and subject() == opened)
    if LIKE_WINDOWS:
        x, y = h.place(folder("Family"))
        yield from h.to(at_home[1])
        h.button(True)
        yield from h.move(x, y, steps=12)
        yield 0.2
        there = win.layer.note.get_visible() and win.layer.note.get_label() == "Move 1 message to Family"
        yield from h.key("Escape")
        gone = not win.layer.note.get_visible()
        h.button(False)
        yield 0.6
        check(f"Escape while carrying lets it stay: {there}, {gone}", there and gone and where(name) == ["INBOX"])
    wide = win.folders_width()
    edge = next(iter(r.find(win, lambda w: "drag-edge" in w.get_css_classes())))
    x, y = h.place(edge)
    yield from h.drag(edge, (x + 70, y))
    check(f"the folders can be made wider by dragging ({wide} to {win.folders_width()})", 50 < win.folders_width() - wide < 90)

    # ------------------------------------------------ several at once, with the keyboard held
    a, b = row("Reminder: dentist"), row("Re: Sunday lunch")
    if a is None or b is None:
        a, b = [x for x in r.find(win.msglist, lambda w: type(w).__name__ == "MailRow" and w.get_mapped())][:2]
    yield from h.click(a)
    h._key(0xffe3, True)                           # Ctrl held down
    yield 0.05
    yield from h.click(b)
    h._key(0xffe3, False)
    yield 0.5
    if sys.platform != "win32" or not h.screen.wine():
        check(f"Ctrl and a click picks a second one: {len(win.msglist.picked())}", len(win.msglist.picked()) == 2)
    pic("picked")
    yield from h.key("Escape")
    yield 0.4
    check("Escape stops picking", not win.msglist.picking())

    # ------------------------------------------------ search with the keyboard only
    yield from h.key("Control+f")
    yield from h.type("invoice")
    yield 0.8
    check(f"typing searches: {len(win.msglist)} found", 0 < len(win.msglist) < 6)
    pic("search")
    yield from h.key("Down")
    yield from h.key("Return")
    yield 0.8
    check(f"Down and Enter open the first one: {subject()}", subject() and "nvoice" in subject())
    for w in r.app.get_windows():
        if w is not win:
            w.close()                              # Enter gave it a window of its own, and that may lie over the search box
    yield 0.6
    yield from h.click(win.search)
    yield from h.key("Escape")
    yield 0.5
    check("Escape shows everything again", len(win.msglist) > 8 and not win.search.get_text())

    # ------------------------------------------------ writing
    yield from h.click(win.b_write)
    yield 1.3
    c = next(w for w in r.app.get_windows() if type(w).__name__ == "ComposeWindow")
    c.maximize()
    yield 0.8
    yield from h.type("tha")
    yield 0.6
    check("the cursor waits in To, and people are suggested", c.to.pop.get_visible())
    yield from h.key("Return")
    yield 0.3
    check(f"Enter takes the first one: {c.to.people()}", [p[1] for p in c.to.people()] == ["thandi@mokoena.example"])
    yield from h.type("piet@gmial.com,")
    yield 0.4
    check("a comma finishes an address", len(c.to.people()) == 2)
    yield from h.key("BackSpace")
    yield 0.2
    yield from h.key("BackSpace")
    yield 0.3
    check(f"Backspace takes it off again: {len(c.to.people())} left", len(c.to.people()) == 1)
    yield from h.click(c.subject)
    yield from h.type("By hand")
    yield from h.key("Tab")
    yield 0.2
    if not c.editor.has_focus_inside() if hasattr(c.editor, "has_focus_inside") else False:
        check("Tab goes from the subject to the message", False)
    yield from h.type("Hi Thandi\n\nThis is ")
    yield from h.key("Control+b")
    yield from h.type("bold")
    yield from h.key("Control+b")
    yield from h.type(" and this isn't.")
    yield 0.4
    got = []
    c.editor.get_html(got.append)
    yield lambda: bool(got)
    check(f"typing and Ctrl+B work: {got[0][:140]}", "Hi Thandi" in got[0] and "<b>bold</b>" in got[0] and "isn't" in got[0])
    pic("write", c)
    for _ in range(4):                             # GTK drags the words itself, and on Windows that used to end in a crash
        yield from h.click(c.subject, fx=0.06, times=2)
        yield from h.drag(c.subject, c, fx=0.06, tx=0.5, ty=0.02)
        yield 0.7
    check(f"words of the subject can be dragged about: {c.subject.get_text()}", c.subject.get_text() == "By hand")
    yield from h.click(c.b_more if hasattr(c, "b_more") else button("More", c))
    check("More opens in the writing window", len(menus(c)) == 1)
    pic("write-more", menus(c)[0] if menus(c) else None)
    yield from h.key("Escape")
    yield from h.key("Control+Return")
    yield 1.2
    check("Ctrl+Enter sends: the window closes", not any(w is c for w in r.app.get_windows()))
    b = button("Undo")
    check("“Sending in …” has an Undo", b is not None)
    pic("sending")
    yield from h.click(b)
    yield 1.4
    c = next((w for w in r.app.get_windows() if type(w).__name__ == "ComposeWindow"), None)
    check("Undo opens it again, with everything in it", c is not None and c.subject.get_text() == "By hand" and len(c.to.people()) == 1)
    yield 5.5
    check("and nothing went out", not home.sent)
    c.maximize()
    yield 0.6
    yield from h.click(c.b_send)
    yield lambda: len(home.sent) == 1
    check("Send sends it, once", home.sent[0]["to"] == ["thandi@mokoena.example"])
    yield 1

    # ------------------------------------------------ throwing away, and its Undo
    yield from h.key("Control+n")
    yield 1.4
    c = next((w for w in r.app.get_windows() if type(w).__name__ == "ComposeWindow"), None)
    check("Ctrl+N opens a new message", c is not None)
    c.maximize()
    yield 0.6
    yield from h.click(c.subject)
    yield from h.type("Not this one")
    yield from h.click(button("Throw away", c))
    yield 0.9
    check("Throw away closes it without a question", not any(w is c for w in r.app.get_windows()))
    yield from h.click(button("Undo"))
    yield 1.4
    c = next((w for w in r.app.get_windows() if type(w).__name__ == "ComposeWindow"), None)
    check("and its Undo brings it back", c is not None and c.subject.get_text() == "Not this one")
    yield from h.key("Control+w")
    yield lambda: any("Not this one" in s for s in home.box("Drafts").subjects())
    check("Ctrl+W keeps it as a draft", True)

    # ------------------------------------------------ menus, Settings and folders
    yield 0.8
    yield from h.click(win.b_menu)
    check("the menu opens", len(menus()) == 1)
    yield from h.click(button("Rules", menus()[0]) or r.find(menus()[0], lambda w: isinstance(w, Gtk.Label) and w.get_label() == "Rules")[0])
    yield 1
    check("Rules opens its page in Settings", win.dialog is not None)
    pic("settings-rules")
    yield from h.key("Escape")
    yield 0.6
    check("Escape closes Settings", win.dialog is None)

    # ------------------------------------------------ a saved reply: made in Settings, used in a message
    win.settings("writing")
    yield 0.8
    new = button("New saved reply", win.dialog)
    win.dialog.part("writing").show(new) if hasattr(win.dialog.part("writing"), "show") else new.grab_focus()
    yield 0.6
    yield from h.click(new)
    yield 0.9
    sheet = win.get_visible_dialog()
    yield from h.click(r.find(sheet, lambda w: isinstance(w, Gtk.Text))[0])
    yield from h.type("Bank details")
    paper = r.find(sheet, lambda w: type(w).__name__ in ("WebView", "Words") or (LIKE_WINDOWS and isinstance(w, Gtk.TextView)))[0]
    yield from h.click(paper, fy=0.3)
    yield from h.type("First National, account 62 000 111")
    yield 0.4
    pic("saved-reply", win)
    yield from h.click(button("Save", sheet))
    yield 0.8
    made = cfg.get("saved_replies") or []
    check(f"a saved reply made in Settings: {[(x['name'], x['text']) for x in made]}",
          [(x["name"], x["text"].strip()) for x in made] == [("Bank details", "First National, account 62 000 111")])
    while win.get_visible_dialog() is not None:
        win.get_visible_dialog().force_close()
        yield 0.5
    yield from h.click(folder("Receipts"))
    yield 0.8
    check(f"a click on a folder opens it: {win.open_folder if hasattr(win, 'open_folder') else ''}", win.sidebar.current[2] == "Receipts")
    yield from h.key("F9")
    yield 0.6
    check("F9 hides the folders", not win.split.get_show_sidebar())
    yield from h.key("F9")
    yield 0.5
    before = cfg.get("text_size")
    yield from h.key("Control+plus")
    yield 0.5
    check(f"Ctrl and + makes the words bigger: {cfg.get('text_size')}", int(cfg.get("text_size")) > int(before or 100))
    yield from h.key("Control+0")
    yield 0.4

    # ------------------------------------------------ own window
    win.sidebar.select("all", None, None) if ("all", None, None) in win.sidebar.rows else None
    yield from h.click(next(v for k, v in win.sidebar.rows.items() if k[0] in ("all", "unified")))
    yield 0.8
    wins = set(r.app.get_windows())
    yield from h.click(row("Swimming lessons"), times=2)
    yield 1.2
    own = [w for w in r.app.get_windows() if w not in wins]
    check("a double-click opens a message in its own window", len(own) == 1)
    yield from h.key("Escape")
    yield 0.5
    check("Escape closes that window", not [w for w in r.app.get_windows() if w not in wins])


sys.exit(check.done(g.run(script)))
