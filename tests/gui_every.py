"""Every button and every menu line, pressed by the words on it: does it do what it says?

    tests/run-gui.sh tests/gui_every.py <part> [windows] [folder for pictures]
    parts: see PARTS at the end. windows: with the Windows version's own message view and editor.

DFM_LEFT_OUT=<file> adds what was made in this part but never pressed.
"""
import os
import sys
import time
from datetime import datetime, timedelta

import rig as R

HOME = R.prepare()
os.environ["DFM_TEST_HOME"] = str(HOME)                           # (the same one for the app)
import press as PR  # noqa: E402

PR.watch()
import demo  # noqa: E402
from fakemail import make_mail  # noqa: E402

ARGS = sys.argv[1:]
PART = ARGS[0] if ARGS else ""
LIKE_WINDOWS = "windows" in ARGS[1:] or sys.platform == "win32"
PICS = next((a for a in ARGS[1:] if a != "windows"), None)
check = R.Checks()


class T:
    """What every part needs: two pretend mailboxes, the running app, and short ways to say things."""

    def __init__(self, **settings):
        self.home, self.work = demo.personal(), demo.work()
        self.accs = [R.account(self.home, "nomsa@home.example", label="Home", signature="Nomsa"),
                     R.account(self.work, "nomsa@bluegum.example", label="Blue Gum", color="#e66100")]
        self.H, self.W = (a.id for a in self.accs)
        self.r = R.Rig(accounts=self.accs, settings=dict({"theme": "light", "undo_send": 2}, **settings))
        if LIKE_WINDOWS and sys.platform != "win32":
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
        self.p = PR.Press(self.r)

    def run(self, part):
        def script(_r):
            yield 1.5
            self.win, self.cfg, self.svc, self.store = self.r.win, self.r.app.config, self.r.app.service, self.r.app.store
            self.opened, self.chooser = PR.Opened(), PR.Chooser()
            yield lambda: len(self.win.msglist) > 8 and self.svc.checked_at()
            yield 0.6
            yield from part(self)
        return self.r.run(script)

    def pic(self, name, w=None):
        if PICS:
            self.r.shot(f"{PICS}/{PART}-{name}.png", w)

    # ------------------------------------------------ mail
    def key(self, words, aid=None, folder="INBOX"):
        return next(((m["account"], m["folder"], m["uid"]) for m in self.store.list_messages(aid or self.H, folder) if words in (m["subject"] or "")), None)

    def row_of(self, words):
        """The line in the list."""
        return next((x for x in self.r.find(self.win.msglist, lambda w: type(w).__name__ == "MailRow" and w.get_mapped())
                     if x.item and words in (x.item.row["subject"] or "")), None)

    def item(self, words):
        return next((i for i in self.win.msglist.items() if words in (i.row["subject"] or "")), None)

    def open(self, words, aid=None, folder="INBOX"):
        yield lambda: self.key(words, aid, folder) is not None
        self.win.select_key(self.key(words, aid, folder))
        yield lambda: self.win.reader.pm is not None and words in self.win.reader.pm.subject
        yield 0.35

    def click(self, words):
        """Open a message that's in the list."""
        self.win.msglist.select_index(self.win.msglist.index_of(self.item(words).key))
        yield lambda: self.win.reader.pm is not None and words in self.win.reader.pm.subject
        yield 0.35

    def go(self, path=None, aid=None):
        """Open a folder, or all inboxes."""
        rows = self.win.sidebar.rows
        row = rows[("folder", aid or self.H, path)] if path else next(v for k, v in rows.items() if k[0] == "unified")
        self.win.sidebar.list.select_row(row)
        yield 0.5

    @staticmethod
    def where(server, words):
        """The folders at the mail server that have it."""
        return [p for p in server.boxes if any(words in s for s in server.box(p).subjects())]

    @staticmethod
    def marks(server, words, path="INBOX"):
        box = server.box(path)
        return next((m.flags for m, s in zip(box.msgs, box.subjects()) if words in s), set())

    def right_click(self, words, *path):
        """The menu of a line in the list."""
        from gi.repository import Graphene, Gtk
        view, it = self.win.msglist.view, self.item(words)
        if it is not None:
            view.scroll_to(self.win.msglist.index_of(it.key), Gtk.ListScrollFlags.NONE, None)
            yield 0.15
        w = self.row_of(words)
        if w is None:
            raise PR.CantPress(f"“{words}” isn't in the list: {[i.row['subject'] for i in self.win.msglist.items()][:12]}")
        _ok, at = w.compute_point(view, Graphene.Point().init(w.get_width() / 2, w.get_height() / 2))
        pop = yield from self.p.right_menu(view, lambda: self.win.msglist._on_right_click(None, 1, at.x, at.y))
        if path:
            yield from self.p.pick(pop, *path)
        return pop

    def undo(self, win=None):
        """Press Undo at the bottom and wait a moment."""
        yield 0.45                                    # (the one of the last thing you did is still fading away)
        yield from self.p.soon(lambda: self.p.button("Undo", win) is not None, 4)
        self.p.press("Undo", win)
        yield 0.5

    def clipboard(self):
        """words = yield from t.clipboard()"""
        from gi.repository import Gdk, GLib
        got = []

        def read(c, res):
            try:
                got.append(c.read_text_finish(res) or "")
            except GLib.Error as e:
                got.append(f"nothing ({e})")
        Gdk.Display.get_default().get_clipboard().read_text_async(None, read)
        yield from self.p.soon(lambda: got, 3)
        return got[0] if got else ""

    def html(self, editor):
        got = []
        editor.get_html(got.append)
        yield from self.p.soon(lambda: got, 4)
        return got[0] if got else ""


# --------------------------------------------------------------------------------------------------------- the main window
def window(t):
    """The bar on top, the menu, what's around the list, the chips, and the page for several messages."""
    from gi.repository import Adw
    p, win, home, work, store, cfg = t.p, t.win, t.home, t.work, t.store, t.cfg
    split = win.split
    p.press("Folders")
    yield 0.5
    check("Folders hides your folders", not split.get_show_sidebar())
    p.press("Folders")
    yield 0.5
    check("... and shows them again", split.get_show_sidebar())
    n = len(home.log), len(work.log)
    yield 0.7
    quiet = (len(home.log), len(work.log)) == n
    p.press("Check mail")
    check("Check mail asks every mail server", (yield from p.soon(lambda: len(home.log) > n[0] and len(work.log) > n[1])) and quiet)

    # ------------------------------------------------ under and above the folders
    p.press("Write a message")
    c = yield from p.window("ComposeWindow")
    check("Write a message opens an empty message", c is not None and c.to.is_empty() and not c.subject.get_text())
    c.close()
    p.press("Add a mailbox")
    check("Add a mailbox opens its window", type((yield from p.dialog())).__name__ == "AccountDialog")
    yield from p.shut()
    p.press("Settings")
    check("Settings opens Settings", (yield from p.dialog()) is win.dialog is not None)
    yield from p.shut()

    # ------------------------------------------------ the menu
    from dadsfam_mail import updater as U
    yield from p.choose(win.b_menu, "Add a mailbox…")
    check("menu: Add a mailbox…", type((yield from p.dialog())).__name__ == "AccountDialog")
    yield from p.shut()
    if sys.platform != "win32":
        yield from p.choose(win.b_menu, "Bring over from Evolution…")
        d = yield from p.dialog()
        check("menu: Bring over from Evolution…", type(d).__name__ == "EvolutionImportDialog")
        p.press("Close", d)
        yield 0.6
        check("... its Close button closes it", win.get_visible_dialog() is None)
    for line, page in (("Rules", "rules"), ("Junk and scams", "junk")):
        yield from p.choose(win.b_menu, line)
        yield from p.dialog()
        check(f"menu: {line}", win.dialog is not None and win.dialog.here == page)
        yield from p.shut()
    yield from p.choose(win.b_menu, "Settings")
    yield from p.dialog()
    check("menu: Settings", win.dialog is not None)
    yield from p.shut()
    real, U.check = U.check, lambda kind=None: None
    yield from p.choose(win.b_menu, "Check for updates")
    check("menu: Check for updates, when there's nothing newer", (yield from p.told("You have the newest version")))
    U.check = lambda kind=None: {"version": "99.1.0", "page": "https://example.org/release", "package": None, "sums": None}
    yield from p.choose(win.b_menu, "Check for updates")
    check("... and when there is", (yield from p.soon(lambda: win.updates.banner.get_revealed() and "99.1.0" in win.updates.banner.get_title())))
    yield 0.5
    p.press("Open download page")
    check("... Open download page opens it", t.opened.uris == ["https://example.org/release"])
    win.updates.banner.set_revealed(False)
    win.updates.state, win.updates.info, U.check = "idle", None, real
    yield from p.choose(win.b_menu, "What's new")
    d = yield from p.dialog()
    check("menu: What's new", d is not None and d.get_title() == "What's new")
    p.press("Pick your colour", d)
    yield 1
    check("... Pick your colour opens that page of Settings", win.dialog is not None and win.dialog.here == "look")
    yield from p.shut()
    yield from p.choose(win.b_menu, "What's new")
    d = yield from p.dialog()
    p.press("Good, thanks", d)
    yield 0.6
    check("... Good, thanks closes it", win.get_visible_dialog() is None)
    yield from p.choose(win.b_menu, "Keyboard shortcuts")
    d = yield from p.dialog()
    check("menu: Keyboard shortcuts", d is not None and p.says(d, "Ctrl+N"))
    yield from p.shut()
    yield from p.choose(win.b_menu, "About")
    d = yield from p.dialog()
    check("menu: About", isinstance(d, Adw.AboutDialog))
    yield from p.shut()

    # ------------------------------------------------ the buttons of the list
    p.press("Select")
    yield 0.4
    check("Select: now you can pick several", win.msglist.picking() and p.button("Done") is not None)
    p.press("All")
    yield 0.4
    check(f"All picks all of them ({len(win.msglist.picked())} of {len(win.msglist)})", len(win.msglist.picked()) == len(win.msglist))
    p.press("Done")
    yield 0.4
    check("Done stops it", not win.msglist.picking() and p.button("Select") is not None)
    chips = {"Unread": lambda i: not i.row["seen"], "Starred": lambda i: i.row["flagged"], "Files": lambda i: i.row["attach"]}
    every = len(win.msglist)
    for words, right in chips.items():
        p.press(words, win.listpane.chips)
        yield 0.5
        items = win.msglist.items()
        check(f"{words}: only those ({len(items)})", 0 < len(items) < every and all(right(i) for i in items))
    p.press("All", win.listpane.chips)
    yield 0.5
    check("All: everything again", len(win.msglist) == every)
    yield from t.go("Family")
    p.press("Starred", win.listpane.chips)
    yield 0.5
    check("a folder without any says so", p.says(win.listpane, "Nothing starred"))
    p.press("Show all mail")
    yield 0.5
    check("... Show all mail does that", len(win.msglist) == 1 and win.listpane.only == "all")
    yield from t.go()
    unread = [(s, f) for s, f in ((home, "INBOX"), (work, "INBOX")) if any("\\Seen" not in m.flags for m in s.box(f).msgs)]
    p.press("All read")
    ok = yield from p.soon(lambda: all("\\Seen" in m.flags for s, f in unread for m in s.box(f).msgs))
    check("All read marks them, also at the mail servers", ok and len(unread) == 2 and not store.unread_count([(t.H, "INBOX"), (t.W, "INBOX")]))
    yield from t.undo()
    check("... Undo makes them unread again", (yield from p.soon(lambda: any("\\Seen" not in m.flags for m in home.box("INBOX").msgs))))

    # ------------------------------------------------ several messages
    def pick(*names):
        win.msglist.stop_picking()
        win.msglist.start_picking()
        for i, w in enumerate(names):
            at = win.msglist.index_of(t.item(w).key)
            win.msglist.selection.select_item(at, i == 0)
        yield 0.5
    two = ("Your parcel", "Reminder: dentist")
    seen = lambda: ["\\Seen" in t.marks(home, w) for w in two]
    yield from pick(*two)
    check("two picked: the page says so", p.says(win.reader, "2 messages picked"))
    t.pic("several")
    p.press("Mark as read", win.reader)
    check("Mark as read", (yield from p.soon(lambda: all(seen()))))
    yield 0.3
    p.press("Mark as unread", win.reader)
    check("Mark as unread", (yield from p.soon(lambda: not any(seen()))))
    p.press("Star", win.reader)
    check("Star", (yield from p.soon(lambda: all("\\Flagged" in t.marks(home, w) for w in two))))
    for button, folder in (("Archive", "Archive"), ("Delete", "Trash"), ("Junk", "Junk")):
        yield from pick(*two)
        p.press(button, win.reader)
        check(f"{button} with two", (yield from p.soon(lambda: all(t.where(home, w) == [folder] for w in two))))
        yield from t.undo()
        check("... Undo brings both back", (yield from p.soon(lambda: all(t.where(home, w) == ["INBOX"] for w in two) and t.item(two[0]) and t.item(two[1]))))
        yield 0.3
    yield from pick(*two)
    yield from p.choose(win.reader.tiles["move"], "Family")
    PR.PRESSED.add("Move")
    check("Move with two", (yield from p.soon(lambda: all(t.where(home, w) == ["Family"] for w in two))))
    yield from t.undo()
    yield from p.soon(lambda: t.item(two[0]) and t.item(two[1]))
    yield from pick(*two)
    folder = HOME / "saved"
    folder.mkdir()
    cfg.set("save_email_format", "eml")
    p.press("Save as files", win.reader)
    d = yield from p.dialog()
    t.chooser.answers = [folder]
    yield from p.answer(d, "Save…")
    check("Save as files", (yield from p.soon(lambda: len(list(folder.iterdir())) == 2)))
    yield from p.soon(lambda: p.button("Show") is not None, 5)
    p.press("Show")
    check("... Show opens the folder", (yield from p.soon(lambda: len(t.opened.shown) == 1)))
    yield from pick(*two)
    p.press("Stop picking", win.reader)
    yield 0.4
    check("Stop picking", not win.msglist.picking())

    # ------------------------------------------------ looking for something
    win.search.set_text("invoice")
    yield 1
    found = len(win.msglist)
    check(f"searching finds {found}", found >= 1)
    lp = win.listpane
    yield from p.choose(lp.c_what, "The subject")
    yield 0.6
    check("What: only in the subject", lp.look_in == "subject" and all("nvoice" in i.row["subject"] for i in win.msglist.items()) and len(win.msglist))
    yield from p.choose(lp.c_what, "Who it's to")
    yield 1.4
    check("... nobody called “invoice” gets mail: nothing found", len(win.msglist) == 0 and p.says(lp, "Nothing found"))
    p.press("Look everywhere")
    yield 0.8
    check("Look everywhere takes the choices off again", lp.look_in == "" and len(win.msglist) == found)
    yield from p.choose(lp.c_what, "Who it's from")
    yield 0.5
    check("What: who it's from", lp.look_in == "sender")
    yield from p.choose(lp.c_what, "Everything")
    yield 0.6
    check("What: everything", len(win.msglist) == found)
    days = {"The last 7 days": 7, "The last month": 31, "The last 6 months": 183, "The last year": 366}
    win.search.set_text("parkrun")
    yield 1
    weeks = len(win.msglist)
    ages = []
    for words, n in days.items():
        yield from p.choose(lp.c_when, words)
        yield 0.6
        ages.append(len(win.msglist))
        if any((i.row["date"] or 0) < time.time() - n * 86400 for i in win.msglist.items()):
            ages.append("too old")
    check(f"When: {ages} of {weeks}", ages == sorted(ages) and ages[0] < ages[-1] <= weeks and "too old" not in ages)
    yield from p.choose(lp.c_when, "Any time")
    yield 0.6
    check("When: any time", len(win.msglist) == weeks)
    win.search.set_text("")
    yield 0.6
    yield from t.go("Receipts")
    win.search.set_text("karoo")
    yield 1
    both = len(win.msglist)
    yield from p.choose(lp.c_where, "Only Receipts")
    yield 0.6
    check(f"Where: only this folder ({len(win.msglist)} of {both})", {i.row["folder"] for i in win.msglist.items()} == {"Receipts"} and both > len(win.msglist))
    yield from p.choose(lp.c_where, "All mailboxes and folders")
    yield 0.8
    check("Where: everywhere again", len(win.msglist) == both)
    p.press("Unread", lp.find_chips)
    yield 0.6
    check("Unread, while searching", all(not i.row["seen"] for i in win.msglist.items()) and len(win.msglist) < both)
    p.press("Unread", lp.find_chips)
    yield 0.4
    p.press("Stop searching")
    yield 0.5
    check("Stop searching shows the folder again", not lp.words and not win.search.get_text() and lp.view[2] == "Receipts" and len(win.msglist) == 1)

    # ------------------------------------------------ the little buttons on a line, when the mouse is over it
    yield from t.go()
    name = "Swimming lessons"

    def over():
        yield from p.soon(lambda: t.where(home, name) == ["INBOX"] and t.row_of(name), 5)
        line = t.row_of(name)
        line._hover(True)
        yield 0.2
        return line
    for flag in ("\\Seen", "\\Flagged"):
        for _ in range(2):
            line = yield from over()
            on = flag in t.marks(home, name)
            words = {"\\Seen": ("Mark as read", "Mark as unread"), "\\Flagged": ("Star", "Take the star off")}[flag][on]
            p.press(words, line)
            check(f"{words}, on the line itself", (yield from p.soon(lambda: (flag in t.marks(home, name)) != on)))
            yield 0.3
    for words, folder in (("Archive", "Archive"), ("Delete", "Trash")):
        p.press(words, (yield from over()))
        check(f"{words}, on the line itself", (yield from p.soon(lambda: t.where(home, name) == [folder])))
        yield from t.undo()

    # ------------------------------------------------ and out
    from dadsfam_mail.widgets import Menu
    pop = yield from p.open(win.b_menu)
    check("the menu is mine", isinstance(pop, Menu))
    yield from p.pick(pop, "Quit")
    yield 4
    check("menu: Quit", False)                                    # (it never gets here: the app is gone)


# --------------------------------------------------------------------------------------------------------- a message in the list
def rows(t):
    """The right-click menu of a message in every kind of folder, and the same choices above the open message."""
    p, win, home, work, store, cfg, reader = t.p, t.win, t.home, t.work, t.store, t.cfg, t.win.reader
    name = "Reminder: dentist"
    from dadsfam_mail.times import when_words
    from gi.repository import GLib, Graphene, Gtk

    def back(words=name, box="INBOX"):
        """Wait until it's where it was."""
        ok = yield from p.soon(lambda: t.where(home, words) == [box] and t.row_of(words) is not None)
        yield 0.3
        return ok

    def compose(kind, c, to, about):
        people = [a for _n, a in c.to.people()] if c else None
        ok = c is not None and c.mode == kind and people == to and about in c.subject.get_text()
        if c is not None:
            c.close()
            yield 0.4
        return ok

    # ------------------------------------------------ an ordinary message, with the right mouse button
    pop = yield from t.right_click(name)
    t.pic("menu", pop)
    print("      the menu:", list(p.lines(pop)))
    yield from p.close_menu(pop)
    for line, kind, to, about in (("Reply", "reply", ["desk@smiledental.example"], "Re: Reminder"), ("Forward", "forward", [], "Reminder: dentist")):
        yield from t.right_click(name, line)
        check(f"{line} in its menu", (yield from compose(kind, (yield from p.window("ComposeWindow")), to, about)))
    yield from t.go(aid=t.W, path="INBOX")
    yield from t.right_click("Website text", "Reply all")
    c = yield from p.window("ComposeWindow")
    both = {a for _n, a in c.to.people() + c.cc.people()} if c else set()
    check(f"Reply all in its menu: {sorted(both)}", both == {"ayesha@protealodge.example", "sipho@bluegum.example"} and c.mode == "reply_all")
    c.close()
    yield from t.go()
    yield from t.right_click("Minutes of Monday", "Mark as unread")
    check("Mark as unread in its menu", (yield from p.soon(lambda: "\\Seen" not in t.marks(work, "Minutes of Monday"))))
    yield 0.3
    yield from t.right_click("Minutes of Monday", "Mark as read")
    check("Mark as read in its menu", (yield from p.soon(lambda: "\\Seen" in t.marks(work, "Minutes of Monday"))))
    yield 0.3
    yield from t.right_click(name, "Star")
    check("Star in its menu", (yield from p.soon(lambda: "\\Flagged" in t.marks(home, name))))
    yield 0.3
    yield from t.right_click(name, "Take the star off")
    check("Take the star off in its menu", (yield from p.soon(lambda: "\\Flagged" not in t.marks(home, name))))
    yield 0.3
    pop = yield from t.right_click(name, "Remind me later")
    times = [x for x in p.lines(pop) if x not in ("Remind me later", "Pick a day and time…")]
    yield from p.close_menu(pop)
    for words in times:
        pop = yield from t.right_click(name, "Remind me later")
        under = next(x for x in p.labels(p.lines(pop)[words]) if x != words)
        yield from p.pick(pop, words)
        yield from p.soon(lambda: store.reminders(), 3)
        got = [when_words(when) for when, _m in store.reminders()]
        check(f"Remind me later, {words}: {got} as it says", [x.lower() for x in got] == [under.lower()] and t.item(name) is None)
        yield from t.undo()
        yield from back()
    yield from t.right_click(name, "Remind me later", "Pick a day and time…")
    d = yield from p.dialog()
    b = p.button("Remind me then", d)
    day = datetime.now() + timedelta(days=3)
    cal = t.r.find(d, lambda w: isinstance(w, Gtk.Calendar))[0]
    cal.select_day(GLib.DateTime.new_local(day.year, day.month, day.day, 0, 0, 0))
    hour, minute = sorted(t.r.find(d, lambda w: isinstance(w, Gtk.SpinButton)), key=lambda w: w.compute_point(d, Graphene.Point().init(0, 0))[1].x)
    hour.set_value(17)
    minute.set_value(25)
    yield 0.2
    t.pic("pick-a-time")
    said = p.labels(d)
    p.press("Remind me then", d)
    yield 0.5
    want = day.replace(hour=17, minute=25, second=0, microsecond=0).timestamp()
    got = [when for when, _m in store.reminders()]
    check(f"Pick a day and time…: {[when_words(x) for x in got]}", len(got) == 1 and abs(got[0] - want) < 60 and any("17:25" in x for x in said) and b is not None)

    # ------------------------------------------------ among the reminders
    win.sidebar.list.select_row(next(v for k, v in win.sidebar.rows.items() if k[0] == "reminders"))
    yield 0.6
    check("it waits under Reminders", t.row_of(name) is not None)
    yield from t.click(name)
    p.press("Bring it back now", reader)
    yield 0.6
    check("Bring it back now", not store.reminders() and t.item(name) is None)
    yield from t.go()
    check("... and it's on top of the Inbox", (yield from back()) and win.msglist.items()[0].row["subject"].startswith(name))

    for line, folder in (("Archive", "Archive"), ("Junk", "Junk"), ("Delete", "Trash")):
        yield from t.right_click(name, line)
        check(f"{line} in its menu", (yield from p.soon(lambda: t.where(home, name) == [folder])))
        yield from t.undo()
        check("... and Undo", (yield from back()))
    yield from t.right_click(name, "Move to a folder", "School")
    check("Move to a folder in its menu", (yield from p.soon(lambda: t.where(home, name) == ["School"])))
    yield from t.undo()
    yield from back()
    yield from t.right_click(name, "Move to a folder", "Make a new folder…")
    d = yield from p.dialog()
    t.r.find(d, lambda w: isinstance(w, Gtk.Entry))[0].set_text("Teeth")
    yield 0.2
    yield from p.answer(d, "Make it")
    check("... into a folder made on the spot", (yield from p.soon(lambda: t.where(home, name) == ["Teeth"], 8)))
    yield from t.undo()
    yield from back()
    yield from t.right_click(name, "Open in its own window")
    own = yield from p.window("MessageWindow")
    check("Open in its own window", own is not None and (yield from p.soon(lambda: own.reader.pm is not None and name in own.reader.pm.subject)))
    own.close()
    yield from t.right_click(name, "Save as a file…")
    d = yield from p.dialog()
    path = HOME / "one.pdf"
    t.chooser.answers = [path]
    yield from p.answer(d, "Save…")
    ok = yield from p.soon(lambda: path.exists() and path.stat().st_size > 800, 10)
    check(f"Save as a file…: a PDF, called {t.chooser.asked[-1].kw.get('initial_name')}", ok and path.read_bytes()[:5] == b"%PDF-")

    # ------------------------------------------------ in the other folders
    yield from t.go("Sent")
    yield from t.right_click("Geyser booking", "Use it again")
    c = yield from p.window("ComposeWindow")
    check("Use it again, in Sent", c is not None and c.subject.get_text() == "Geyser booking" and [a for _n, a in c.to.people()] == ["accounts@bluecrane.example"])
    c.close()
    yield 0.3
    pop = yield from t.right_click("Geyser booking")
    lines = list(p.lines(pop))
    check(f"... and nothing that makes no sense there: {lines}", "Junk" not in lines and "Remind me later" not in lines)
    yield from p.close_menu(pop)
    yield from t.go("Drafts")
    pop = yield from t.right_click("Holiday house")
    lines = list(p.lines(pop))
    check(f"a draft's menu: {lines}", lines[0] == "Keep writing" and "Reply" not in lines and "Junk" not in lines)
    yield from p.pick(pop, "Keep writing")
    c = yield from p.window("ComposeWindow")
    check("Keep writing opens the draft", c is not None and c.subject.get_text() == "Holiday house" and [a for _n, a in c.to.people()] == ["johan@botha.example"])
    c.close()
    yield 0.5
    yield from t.go("Junk")
    prize = home.box("Junk").subjects()[0]
    yield from t.right_click(prize, "Not junk")
    check("Not junk, in Junk", (yield from p.soon(lambda: t.where(home, prize) == ["INBOX"])))
    yield from t.undo()
    check("... and Undo", (yield from back(prize, "Junk")))
    p.press("Empty")
    d = yield from p.dialog()
    yield from p.answer(d, "Keep them")
    check("Empty asks first, and Keep them keeps them", t.where(home, prize) == ["Junk"])
    p.press("Empty")
    d = yield from p.dialog()
    yield from p.answer(d, "Empty Junk")
    check("Empty Junk", (yield from p.soon(lambda: not home.box("Junk").msgs)))
    yield from t.go()
    yield from t.right_click(name, "Delete")
    yield from p.soon(lambda: t.where(home, name) == ["Trash"])
    yield 0.4
    yield from t.go("Trash")
    yield from p.soon(lambda: t.row_of(name))
    yield from t.right_click(name, "Delete")
    d = yield from p.dialog()
    yield from p.answer(d, "Keep it")
    check("Delete in Trash asks first, and Keep it keeps it", t.where(home, name) == ["Trash"])
    yield from t.right_click(name, "Delete")
    d = yield from p.dialog()
    yield from p.answer(d, "Delete for good")
    check("Delete for good", (yield from p.soon(lambda: not t.where(home, name))))

    # ------------------------------------------------ the same from the buttons above the message
    yield from t.go("INBOX")
    name = "Your parcel is on its way"
    for button, kind, to in (("Reply", "reply", ["orders@karoobooks.example"]), ("Forward", "forward", [])):
        yield from t.open(name)
        p.press(button, reader)
        check(f"{button} above the message", (yield from compose(kind, (yield from p.window("ComposeWindow")), to, name)))
    for button, folder in (("Archive", "Archive"), ("Junk", "Junk"), ("Delete", "Trash")):
        yield from t.open(name)
        p.press(button, reader)
        check(f"{button} above the message", (yield from p.soon(lambda: t.where(home, name) == [folder])))
        yield from t.undo()
        check("... and Undo", (yield from back(name)))
    yield from t.open(name)
    for button, flag, on in (("Unread", "\\Seen", False), ("Read", "\\Seen", True), ("Star", "\\Flagged", True), ("Starred", "\\Flagged", False)):
        b = p.button(button, reader)
        if b is None:                                             # no room for it: it's in the menu at the end
            yield from p.choose(reader.b_more, button)
        else:
            p.press(button, reader)
        check(f"{button} above the message", (yield from p.soon(lambda: (flag in t.marks(home, name)) is on)))
        yield 0.35
    if p.button("Later", reader) is not None:
        yield from p.choose(reader.b_later, times[-1])
    else:
        yield from p.choose(reader.b_more, "Remind me later", times[-1])
    PR.PRESSED.add("Later")
    check("Later above the message", (yield from p.soon(lambda: len(store.reminders()) == 1 and t.item(name) is None)))
    yield from t.undo()
    yield from back(name)
    yield from t.open(name)
    if p.button("Move", reader) is not None:
        yield from p.choose(reader.b_move, "2026")
    else:
        yield from p.choose(reader.b_more, "Move to a folder", "2026")
    check("Move above the message, to a folder in a folder", (yield from p.soon(lambda: t.where(home, name) == ["Receipts/2026"])))
    yield from t.undo()
    check("... and Undo", (yield from back(name)))
    yield from t.go("INBOX", t.W)
    yield from t.open("Website text", t.W)
    if p.button("Reply all", reader) is not None:
        p.press("Reply all", reader)
    else:
        yield from p.choose(reader.b_more, "Reply all")
    c = yield from p.window("ComposeWindow")
    check("Reply all above the message", c is not None and {a for _n, a in c.to.people() + c.cc.people()} == {"ayesha@protealodge.example", "sipho@bluegum.example"})
    c.close()

    # ------------------------------------------------ a narrow window: the choices come above the list
    win.unmaximize()
    yield from t.go("INBOX")
    win.set_default_size(480, 800)
    yield from p.soon(lambda: win.one_pane, 4)
    yield 0.6
    check("in a narrow window only the list shows", win.one_pane and not reader.get_mapped())
    tools = win.listpane.pick_tools

    def two():
        win.msglist.stop_picking()
        win.msglist.start_picking()
        for i, w in enumerate(("Your parcel", "Swimming lessons")):
            win.msglist.selection.select_item(win.msglist.index_of(t.item(w).key), i == 0)
        yield 0.5

    def both(box):
        return all(t.where(home, w) == [box] for w in ("Your parcel", "Swimming lessons"))

    def press(words):
        if p.button(words, tools) is not None:
            p.press(words, tools)
        else:
            yield from p.choose(p.button("More", tools), words)
        yield 0.1
    yield from two()
    t.pic("narrow-picking")
    flags = lambda f: [f in t.marks(home, w) for w in ("Your parcel", "Swimming lessons")]
    for words, flag, on in (("Read", "\\Seen", True), ("Unread", "\\Seen", False), ("Star", "\\Flagged", True)):
        yield from press(words)
        check(f"{words} with two, in a narrow window", (yield from p.soon(lambda: flags(flag) == [on, on])))
        yield 0.3
    for words, box in (("Archive", "Archive"), ("Delete", "Trash"), ("Junk", "Junk")):
        yield from two()
        yield from press(words)
        check(f"{words} with two, in a narrow window", (yield from p.soon(lambda: both(box))))
        yield from t.undo()
        yield from p.soon(lambda: both("INBOX") and t.item("Your parcel") and t.item("Swimming lessons"))
        yield 0.3
    yield from two()
    yield from p.choose(p.button("More", tools), "Move to a folder", "Family")
    check("Move to a folder with two, in a narrow window", (yield from p.soon(lambda: both("Family"))))
    yield from t.undo()
    yield from p.soon(lambda: both("INBOX") and t.item("Your parcel") and t.item("Swimming lessons"))
    yield from two()
    folder = HOME / "two"
    folder.mkdir()
    yield from p.choose(p.button("More", tools), "Save as files…")
    d = yield from p.dialog()
    t.chooser.answers = [folder]
    yield from p.answer(d, "Save…")
    check("Save as files… with two, in a narrow window", (yield from p.soon(lambda: len(list(folder.iterdir())) == 2, 12)))
    win.msglist.stop_picking()
    yield 0.4
    win.msglist.select_index(win.msglist.index_of(t.item("Your parcel").key))
    win.open_item(t.item("Your parcel"))
    yield from p.soon(lambda: reader.pm is not None and reader.get_mapped())
    yield 0.3
    p.press("Back", reader)
    yield 0.5
    check("Back goes back to the list", win.listpane.get_mapped() and not reader.get_mapped())


# --------------------------------------------------------------------------------------------------------- reading
def invitation(uid, day):
    from email.message import EmailMessage
    ics = f"""BEGIN:VCALENDAR
VERSION:2.0
METHOD:REQUEST
PRODID:-//Test//EN
BEGIN:VEVENT
UID:{uid}
SEQUENCE:0
DTSTAMP:20261201T080000Z
DTSTART:{day:%Y%m%d}T083000Z
DTEND:{day:%Y%m%d}T093000Z
SUMMARY:Planning for next year
LOCATION:The stoep
ORGANIZER;CN=Zanele Nkosi:mailto:zanele@bluegum.example
ATTENDEE;CN=Nomsa Dlamini;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:nomsa@bluegum.example
END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n")
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "Zanele Nkosi <zanele@bluegum.example>", "nomsa@bluegum.example", "Invitation: Planning for next year"
    m["Date"], m["Message-ID"] = "Tue, 01 Dec 2026 08:00:00 +0200", f"<mail-{uid}>"
    m.set_content("You're invited.")
    m.add_alternative(ics, subtype="calendar", params={"method": "REQUEST"})
    return m.as_bytes()


BIG_LINK = ('<html><body style="margin:0"><a href="{0}" style="display:block;background:#dbe7ff;padding:170px 20px;font-size:42px;text-align:center">'
            '{1}</a></body></html>')


def reading(t):
    """Everything above and around an open message, its own menu, its files, links and questions."""
    from gi.repository import Gtk
    from dadsfam_mail import doing
    from hands import RIGHT, Hands
    p, win, home, work, store, cfg, reader = t.p, t.win, t.home, t.work, t.store, t.cfg, t.win.reader
    shop = "Karoo Book Shop <orders@karoobooks.example>"
    inbox = home.box("INBOX")
    inbox.add(make_mail("A link to click", "Track it: https://karoobooks.example/track?order=1&key=2", shop,
                        html=BIG_LINK.format("https://karoobooks.example/track?order=1&amp;key=2", "Track your parcel")))
    inbox.add(make_mail("Somebody to write to", "Write to lerato@school.example", shop, html=BIG_LINK.format("mailto:lerato@school.example?subject=Hats", "Write to Lerato")))
    inbox.add(make_mail("Only words", "Banana bread\n\nTwo bananas, a cup of sugar, and then more bananas.", shop))
    inbox.add(make_mail("Stop by mail", "Our news", "Old Club <news@oldclub.example>", headers=[("List-Unsubscribe", "<mailto:stop@oldclub.example?subject=leave%20me%20out>")]))
    inbox.add(make_mail("Stop on their page", "Our news", "Web Club <news@webclub.example>", headers=[("List-Unsubscribe", "<https://webclub.example/stop?id=3>")]))
    inbox.add(make_mail("Files to be careful with", "Look", "Sam <sam@files.example>",
                        files=[("Prize.exe", "application/octet-stream", b"MZ" + b"x" * 3000), ("List.docm", "application/vnd.ms-word", b"PK" + b"y" * 3000),
                               ("notes.txt", "text/plain", b"hello")]))
    work.box("INBOX").add(invitation("plan-1", datetime.now() + timedelta(days=9)))
    yield lambda: t.key("Files to be careful with") and t.key("Invitation: Planning", t.W)

    def soon(test, seconds=6):
        return p.soon(test, seconds)

    def more(*path):
        yield from p.choose(reader.b_more, *path)

    # ------------------------------------------------ the menu at the end
    yield from t.open("Only words")
    pop = yield from p.open(reader.b_more)
    print("      More:", list(p.lines(pop)))
    t.pic("more", pop)
    yield from p.close_menu(pop)
    yield from more("Open in its own window")
    own = yield from p.window("MessageWindow")
    check("Open in its own window", own is not None and (yield from soon(lambda: own.reader.pm and own.reader.pm.subject == "Only words")))
    pop = yield from p.open(own.reader.b_more)
    check("... and that window doesn't offer it again", "Open in its own window" not in p.lines(pop))
    yield from p.pick(pop, "Find words in it")
    check("... where you can find words too", own.reader.find_slide.get_reveal_child())
    own.close()
    yield from more("Find words in it")
    check("Find words in it", reader.find_slide.get_reveal_child())
    reader.find_entry.set_text("banana")
    said = reader.find_said.get_label
    check("it says how many there are", (yield from soon(lambda: "3" in said())))
    yield 0.7
    seen, words = [p.looks(reader.body)], [said()]
    for b in ("The next one", "The one before"):
        p.press(b, reader)
        yield 0.7
        seen.append(p.looks(reader.body))
        words.append(said())
    check(f"The next one, and The one before ({', '.join(words)})", seen[0] != seen[1] and seen[2] == seen[0])
    reader.find_entry.set_text("pineapple")
    check("words that aren't there", (yield from soon(lambda: said() == "Not in this message")))
    p.press("Stop finding", reader)
    yield 0.4
    check("Stop finding", not reader.find_slide.get_reveal_child())
    asked = []
    win.act_print = lambda _k: asked.append("print")
    yield from more("Print…")
    check("Print…", asked == ["print"])
    del win.act_print
    cfg.set("save_email_format", "eml")
    path = HOME / "only.eml"
    yield from more("Save as a file…")
    d = yield from p.dialog()
    t.chooser.answers = [path]
    yield from p.answer(d, "Save…")
    raw = next(m.raw for m, x in zip(inbox.msgs, inbox.subjects()) if x == "Only words")
    check("Save as a file…: the message itself", (yield from soon(lambda: path.exists() and path.read_bytes() == raw)))
    yield from more("Show the raw message")
    src = yield from p.window("SourceWindow")
    p.press("Copy all", src)
    yield 0.3
    words = yield from t.clipboard()
    check(f"Show the raw message, and Copy all ({len(words)} letters)", "Subject: Only words" in words and "Banana bread" in words)
    src.close()
    yield from more("Make a rule for mail like this…")
    d = yield from p.dialog(kind="RuleDialog")
    conds = d.current()["conditions"] if d else None
    check(f"Make a rule for mail like this…: {conds}", conds == [{"field": "from", "op": "contains", "value": "orders@karoobooks.example"}])
    chips = [w for w in t.r.find(d, lambda w: isinstance(w, Gtk.ToggleButton)) if "chip" in w.get_css_classes()]
    chips[1].set_active(True)
    yield 0.2
    check(f"... “{chips[1].get_label()}”", d.current()["conditions"][0] == {"field": "from_domain", "op": "is", "value": "karoobooks.example"})
    p.press("Cancel", d)
    yield 0.5
    check("... Cancel makes no rule", win.get_visible_dialog() is None and not cfg.get("rules"))
    yield from more("Find all mail from them")
    yield 0.8
    got = win.msglist.items()
    check(f"Find all mail from them: {len(got)}", len(got) >= 4 and all(i.row["from_addr"] == "orders@karoobooks.example" for i in got))
    win.stop_search()
    yield 0.5

    # ------------------------------------------------ blocking
    for answer, entry in (("Block this sender", "sam@files.example"), ("Block everybody at files.example", "@files.example")):
        yield from t.open("Files to be careful with")
        yield from more("Block this sender…")
        d = yield from p.dialog()
        yield from p.answer(d, answer)
        check(answer, (yield from soon(lambda: t.where(home, "Files to be careful") == ["Junk"])) and cfg.get("blocked_senders") == [entry])
        yield from t.undo()
        check("... and Undo", (yield from soon(lambda: t.where(home, "Files to be careful") == ["INBOX"])) and not cfg.get("blocked_senders"))
        yield from soon(lambda: t.item("Files to be careful"))
        yield 0.3

    # ------------------------------------------------ files
    yield from t.open("Files to be careful with")
    t.pic("files")
    card = lambda name: next(w for w in t.r.find(reader, lambda w: type(w).__name__ == "FileCard") if w.att.filename == name)
    card("Prize.exe").get_first_child().emit("clicked")
    d = yield from p.dialog()
    yield from p.answer(d, "Leave it")
    check("a program: it warns, and Leave it leaves it", "harm" in d.get_heading() and not t.opened.paths and not t.chooser.answers)
    card("Prize.exe").get_first_child().emit("clicked")
    d = yield from p.dialog()
    t.chooser.answers = [HOME / "Prize.exe"]
    yield from p.answer(d, "Save it anyway")
    check("... Save it anyway saves it and doesn't open it", (yield from soon(lambda: (HOME / "Prize.exe").exists())) and not t.opened.paths)
    card("List.docm").get_first_child().emit("clicked")
    d = yield from p.dialog()
    yield from p.answer(d, "Don't open it")
    check("a file with macros: it asks first", not t.opened.paths)
    card("List.docm").get_first_child().emit("clicked")
    d = yield from p.dialog()
    yield from p.answer(d, "Open it")
    check("... Open it opens it", (yield from soon(lambda: len(t.opened.paths) == 1)) and t.opened.paths[0].endswith("List.docm"))
    card("notes.txt").get_first_child().emit("clicked")
    check("an ordinary file opens at once", (yield from soon(lambda: len(t.opened.paths) == 2)) and open(t.opened.paths[1], "rb").read() == b"hello")
    t.chooser.answers = [HOME / "my notes.txt"]
    p.press("Save notes.txt", reader)
    check("the little arrow saves one file", (yield from soon(lambda: (HOME / "my notes.txt").exists())))
    folder = HOME / "all of them"
    folder.mkdir()
    t.chooser.answers = [folder]
    p.press("Save all", reader)
    check("Save all", (yield from soon(lambda: sorted(x.name for x in folder.iterdir()) == ["List.docm", "Prize.exe", "notes.txt"])))

    # ------------------------------------------------ who it's from and to, and a conversation
    yield from t.go("INBOX")
    yield from t.open("Re: Sunday lunch")
    p.press("Show all names, addresses and the exact time", reader)
    yield 0.4
    check("the names line opens the details", reader.details_slide.get_reveal_child() and p.says(reader.details, "thandi@mokoena.example"))
    p.press("Show all names, addresses and the exact time", reader)
    yield 0.3
    check("... and closes them", not reader.details_slide.get_reveal_child())
    folds = [w for w in t.r.find(reader.above, lambda w: isinstance(w, Gtk.Button)) if w.get_mapped()]
    check(f"the older ones are folded above it: {len(folds)}", len(folds) == 2)
    folds[0].emit("clicked")
    check("a click opens an older one", (yield from soon(lambda: reader.pm and reader.pm.subject == "Sunday lunch at ours?" and not reader.above.get_visible())))

    # ------------------------------------------------ pictures
    yield from t.open("The Garden Post")
    check("pictures wait for you", p.says(reader.notes, "Pictures are off") and not reader.body.allow_remote)
    p.press("Show pictures", reader)
    yield 0.4
    check("Show pictures shows them once", reader.body.allow_remote and not p.says(reader.notes, "Pictures are off") and not cfg.get("trusted_senders"))
    yield from t.open("Only words")
    yield from t.open("The Garden Post")
    yield from p.choose(p.button("More about pictures", reader), "Always show pictures from The Garden Post")
    yield 0.4
    check("Always show pictures from them", cfg.get("trusted_senders") == ["news@garden.example"] and reader.body.allow_remote)
    yield from t.open("Only words")
    yield from t.open("The Garden Post")
    check("... the next time they're there at once", reader.body.allow_remote and not p.says(reader.notes, "Pictures are off"))
    cfg.set("trusted_senders", [])
    yield from t.open("Only words")
    yield from t.open("The Garden Post")
    yield from p.choose(p.button("More about pictures", reader), "Always show all pictures…")
    yield from p.dialog()
    check("Always show all pictures… opens that setting", win.dialog is not None and win.dialog.here == "reading")
    yield from p.shut()

    # ------------------------------------------------ newsletters
    asked, answer = [], [True]
    real, doing.one_click = doing.one_click, lambda url: (asked.append(url), answer[0])[1]
    p.press("Unsubscribe", reader)
    d = yield from p.dialog()
    yield from p.answer(d, "Cancel")
    check("Unsubscribe asks first", not asked)
    p.press("Unsubscribe", reader)
    d = yield from p.dialog()
    yield from p.answer(d, "Stop this mail")
    check("Stop this mail presses their button", (yield from p.told("Asked The Garden Post to stop", seconds=15)) and asked == ["https://garden.example/unsubscribe?id=1"])
    answer[0] = False
    p.press("Unsubscribe", reader)
    d = yield from p.dialog()
    yield from p.answer(d, "Stop this mail")
    d = yield from p.dialog()
    check("when that doesn't work it says so", d is not None and d.get_heading() == "That didn't work")
    yield from p.answer(d, "Open their page")
    check("... Open their page", t.opened.uris == ["https://garden.example/unsubscribe?id=1"])
    doing.one_click = real
    yield from t.open("Stop by mail")
    p.press("Unsubscribe", reader)
    d = yield from p.dialog()
    yield from p.answer(d, "Stop this mail")
    check("some want an email: that goes out", (yield from soon(lambda: home.sent)) and home.sent[-1]["to"] == ["stop@oldclub.example"] and b"Subject: leave me out" in home.sent[-1]["raw"])
    yield from t.open("Stop on their page")
    p.press("Unsubscribe", reader)
    d = yield from p.dialog()
    yield from p.answer(d, "Open their page")
    check("some want it on their website", t.opened.uris[-1] == "https://webclub.example/stop?id=3")

    # ------------------------------------------------ an invitation
    yield from t.go("INBOX", t.W)
    yield from t.open("Invitation: Planning", t.W)
    t.opened.paths.clear()
    p.press("Add to calendar", reader)
    yield 0.4
    ics = open(t.opened.paths[0], encoding="utf-8").read() if t.opened.paths else ""
    check("Add to calendar opens it there", t.opened.paths and t.opened.paths[0].endswith(".ics") and "Planning for next year" in ics)
    for words, part in (("Maybe", b"TENTATIVE"), ("No", b"DECLINED"), ("Yes", b"ACCEPTED")):
        n = len(work.sent)
        p.press(words, reader.notes)
        ok = yield from soon(lambda: len(work.sent) > n, 8)
        last = work.sent[-1]["raw"].replace(b"\r\n ", b"") if ok else b""
        check(f"{words} tells them", ok and work.sent[-1]["to"] == ["zanele@bluegum.example"] and b"PARTSTAT=" + part in last)
        yield 0.4
    n = len(work.sent)
    p.press("No", reader.notes)
    yield from t.undo()
    yield 2.5
    check("... and Undo in time sends nothing", len(work.sent) == n)

    # ------------------------------------------------ a doubtful message
    import json
    yield from t.go("INBOX")
    for words in ("It's fine", "Junk"):
        key = t.key("Only words")
        store.set_spam(*key, json.dumps({"label": "suspect", "why": ["it only talks about bananas"]}))
        yield from t.open("Your parcel")
        yield from t.open("Only words")
        check("a doubtful message has a warning with the reason", p.says(reader.notes, "Be careful with this one") and p.says(reader.notes, "bananas"))
        p.press(words, reader.notes)
        yield 0.6
        if words == "Junk":
            check("Junk, in the warning", (yield from soon(lambda: t.where(home, "Only words") == ["Junk"])))
            yield from t.undo()
            yield from soon(lambda: t.where(home, "Only words") == ["INBOX"] and t.item("Only words"))
        else:
            check("It's fine takes the warning away", not p.says(reader.notes, "Be careful") and "orders@karoobooks.example" in (cfg.get("spam_trusted") or []))
            cfg.set("spam_trusted", [])

    # ------------------------------------------------ one that won't come
    inbox.add(make_mail("It sticks", "Here I am", "Sam <sam@files.example>"))
    cfg.set("download_ahead", False)
    yield lambda: t.key("It sticks")
    key = t.key("It sticks")
    store.drop_bodies()
    t.svc._opened.pop(key, None)                                  # (it was fetched ahead, so forget that)
    home.break_next("UID FETCH", "no", times=6)
    win.select_key(key)
    ok = yield from soon(lambda: p.says(reader, "Couldn't get this message"), 12)
    check("a message that won't come: it says so", ok)
    with home.lock:
        home._faults.clear()
    if ok:
        p.press("Try again", reader)
        check("... Try again gets it", (yield from soon(lambda: reader.pm is not None and "Here I am" in (reader.pm.text or ""), 10)))

    # ------------------------------------------------ inside the message, with the right mouse button
    h = Hands(t.r)
    yield from h.start(win)
    menu = lambda: next((m for m in t.r.find(win, lambda w: type(w).__name__ == "Menu" and w.get_mapped())), None)

    def inside(*path, fy=0.4):
        yield from h.click(reader.body, fy=fy, which=RIGHT)
        yield from soon(menu, 4)
        pop = menu()
        if pop is None:
            raise PR.CantPress("a right-click in the message opens no menu")
        yield from p.pick(pop, *path)
    yield from t.open("A link to click")
    yield 0.7
    t.opened.uris.clear()
    yield from h.click(reader.body, fy=0.4)
    check(f"a click on a link opens it whole: {t.opened.uris}", (yield from soon(lambda: t.opened.uris == ["https://karoobooks.example/track?order=1&key=2"])))
    yield from inside()
    print("      in the message:", list(p.lines(menu())))
    t.pic("inside", menu())
    yield from p.close_menu(menu())
    yield from inside("Open the link")
    check("Open the link", (yield from soon(lambda: len(t.opened.uris) == 2 and t.opened.uris[1] == t.opened.uris[0])))
    yield from inside("Copy the link")
    check("Copy the link", (yield from t.clipboard()) == "https://karoobooks.example/track?order=1&key=2")
    yield from inside("Select everything")
    yield from inside("Copy")
    words = yield from t.clipboard()
    check(f"Select everything, and Copy: {words!r}", words.strip() == "Track your parcel")
    yield from t.open("Somebody to write to")
    yield 0.7
    yield from inside("Copy the address")
    check("Copy the address", (yield from t.clipboard()) == "lerato@school.example")
    yield from inside("Write to them")
    c = yield from p.window("ComposeWindow")
    check("Write to them", c is not None and [a for _n, a in c.to.people()] == ["lerato@school.example"] and c.subject.get_text() == "Hats")
    if c is not None:
        c.close()
        yield 0.5
    if LIKE_WINDOWS:
        yield from t.open("The Garden Post")
        t.opened.paths.clear()
        yield from more("Open in your web browser")
        check("Open in your web browser", (yield from soon(lambda: t.opened.paths)) and "December in your garden" in open(t.opened.paths[0], encoding="utf-8").read())


PARTS = {"window": window, "rows": rows, "reading": reading}
if PART not in PARTS:
    sys.exit(f"Which part? {', '.join(PARTS)}")
tests = T()
code = tests.run(PARTS[PART])
if PART == "window":
    check("menu: Quit closes the app", tests.r.app.quitting)
left = PR.left_out()
if os.environ.get("DFM_LEFT_OUT"):
    with open(os.environ["DFM_LEFT_OUT"], "a", encoding="utf-8") as out:
        out.write(f"== {PART}\n" + "".join(f"{', '.join(files)}: {words}\n" for words, files in left) + "pressed: " + " | ".join(sorted(x for x in PR.PRESSED if x)) + "\n")
sys.exit(check.done(code))
