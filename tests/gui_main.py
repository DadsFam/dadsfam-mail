"""Reading, sorting and finding mail in the running app, against the pretend mail server.

    tests/run-gui.sh tests/gui_main.py [folder for pictures]
"""
import sys

import rig as R

R.prepare()
import demo  # noqa: E402
from fakemail import make_mail  # noqa: E402

PICS = sys.argv[1] if len(sys.argv) > 1 else None
home, work = demo.personal(), demo.work()
accs = [R.account(home, "nomsa@home.example", label="Home"), R.account(work, "nomsa@bluegum.example", label="Blue Gum", color="#e66100")]
g = R.Rig(accounts=accs, settings={"theme": "light", "undo_send": 0})
check = R.Checks()


def script(r):
    from dadsfam_mail import doing
    from gi.repository import Adw, Gtk
    win, cfg, svc, store = None, r.app.config, r.app.service, r.app.store
    H, W = accs[0].id, accs[1].id
    yield 1.5
    win = r.win
    yield lambda: len(win.msglist) > 8
    yield 0.8

    def pic(name, w=None):
        if PICS:
            r.shot(f"{PICS}/{name}.png", w)

    def key(words, aid=H, folder="INBOX"):
        return next(((m["account"], m["folder"], m["uid"]) for m in store.list_messages(aid, folder) if words in m["subject"]), None)

    def at(srv, words, box="INBOX"):
        return any(words in x for x in srv.box(box).subjects())

    def toast_words():
        return [w.get_label() for w in r.find(win.toasts, lambda w: isinstance(w, Gtk.Label) and w.get_mapped()) if "toast" in str([p.get_css_name() for p in up(w)])]

    def up(w):
        out = []
        while w is not None:
            out.append(w)
            w = w.get_parent()
        return out

    def press_undo():
        b = [w for w in r.find(win.toasts, lambda w: isinstance(w, Gtk.Button) and w.get_mapped()) if any(p.get_css_name() == "toast" for p in up(w))
             and any(isinstance(c, Gtk.Label) and c.get_label() == "Undo" for c in r.find(w, lambda c: True))]
        if b:
            b[0].emit("clicked")
        return bool(b)

    def flags(srv, words, box="INBOX"):
        b = srv.box(box)
        return next((m.flags for m, subject in zip(b.msgs, b.subjects()) if words in subject), ())

    # ------------------------------------------------ opening marks as read, straight away, also at the server
    k = key("Your parcel is on its way")
    win.select_key(k)
    yield lambda: win.reader.pm is not None and win.reader.key == k
    check("a message opens", "88213" in (win.reader.pm.text or ""))
    yield lambda: "\\Seen" in flags(home, "Your parcel")
    check("it counts as read here and at the mail server", store.message(*k)["seen"] == 1)
    cfg.set("mark_read", "never")
    k2 = key("Reminder: dentist")
    win.select_key(k2)
    yield lambda: win.reader.key == k2 and win.reader.pm is not None
    yield 1
    check("“when I say so”: opening doesn't mark it", store.message(*k2)["seen"] == 0)
    win.do("read")
    yield lambda: "\\Seen" in flags(home, "Reminder: dentist")
    win.do("unread")
    yield lambda: "\\Seen" not in flags(home, "Reminder: dentist")
    check("read and unread reach the mail server", True)
    cfg.set("mark_read", "now")

    # ------------------------------------------------ delete, and the next one opens
    n = len(win.msglist)
    i = win.msglist.index_of(k2)
    win.do("delete")
    yield 0.3
    check("a deleted message leaves the list at once", key("Reminder: dentist") is None and len(win.msglist) == n - 1)
    check("... and the next one opens by itself", win.open_key_now is not None and win.msglist.index_of(win.open_key_now) == min(i, n - 2))
    pic("deleted")
    yield lambda: at(home, "Reminder: dentist", "Trash")
    yield 0.6
    check("it is in Trash at the mail server", not at(home, "Reminder: dentist"))
    check("there's an Undo", press_undo())
    yield lambda: at(home, "Reminder: dentist") and key("Reminder: dentist")
    check("Undo brings it back, here and there", not at(home, "Reminder: dentist", "Trash"))
    check("... still unread", "\\Seen" not in flags(home, "Reminder: dentist"))
    cfg.set("after_delete", "list")
    win.select_key(key("Swimming lessons"))
    yield lambda: win.reader.pm is not None
    win.do("archive")
    yield 0.4
    check("“back to the list”: nothing opens after archiving", win.open_key_now is None)
    yield lambda: at(home, "Swimming lessons", "Archive")
    yield 0.6
    press_undo()
    yield lambda: at(home, "Swimming lessons")
    cfg.set("after_delete", "next")

    # ------------------------------------------------ several at once
    win.msglist.start_picking()
    items = win.msglist.items()[2:6]
    names = [it.row["subject"] for it in items]
    keys4 = [x for it in items for x in it.keys]
    for it in items:
        win.msglist.pick(it, True)
    yield 0.6
    pic("several")
    check("several can be picked", set(win.keys_now()) == set(keys4))
    win.do("archive")
    yield lambda: not any(store.message(*x) and not store.message(*x)["hidden"] for x in keys4)
    yield 0.5
    check("archiving them all works", not win.msglist.picking() and not any(key(nm, a) for nm in names for a in (H,)))
    check("one Undo for all", press_undo())
    yield lambda: all(any(key(nm, a) for a in (H, W)) for nm in names)
    check("all of them are back", True)

    # ------------------------------------------------ dragging to a folder; quick buttons; star
    k = key("Invoice INV-2207")
    win._on_dropped(None, [k], H, "Receipts")
    yield lambda: at(home, "Invoice INV-2207", "Receipts") and key("Invoice INV-2207", folder="Receipts") is not None
    check("mail dropped on a folder goes there", key("Invoice INV-2207") is None and key("Invoice INV-2207", folder="Receipts") is not None)
    win._on_dropped(None, [key("Photos from the beach")], W, "INBOX")
    yield 0.2
    check("... but not to another mailbox", at(home, "Photos from the beach") and key("Photos from the beach") is not None)
    it = win.msglist.item_for(key("Your electricity usage"))
    win.quick(it, "star")
    yield lambda: "\\Flagged" in flags(home, "Your electricity usage")
    check("the star button on a line works", store.message(*it.key)["flagged"] == 1)
    from dadsfam_mail import widgets
    real = widgets.Menu.popup
    widgets.Menu.popup = lambda m: (m.set_autohide(False), real(m))       # without a mouse the screen closes it at once
    win.select_key(it.key)
    yield lambda: win.reader.key == it.key
    win.row_menu(it, win.msglist, 120, 200)
    yield 0.6
    pops = r.find(win, lambda w: isinstance(w, Gtk.Popover) and w.get_mapped())
    if pops:
        pic("right-click", pops[-1].get_first_child())
    words = [c.get_label() for p in pops for c in r.find(p, lambda c: isinstance(c, Gtk.Label))]
    check("the right-click menu has what you can do", all(w in words for w in ("Reply", "Forward", "Archive", "Delete", "Move to a folder", "Remind me later"))) or print("   menus:", len(pops), words)
    for p in pops:
        p.popdown()
    yield 0.3

    # ------------------------------------------------ junk, and blocking
    win.select_key(key("Weekly parkrun results, week 40"))
    yield lambda: win.reader.pm is not None and "parkrun" in win.reader.pm.subject
    win.do("junk")
    yield lambda: at(home, "week 40", "Junk")
    learned = sum(store.spam_totals())
    check("junk goes to Junk and teaches the filter", learned >= 1)
    yield 0.6
    press_undo()
    yield lambda: at(home, "week 40")
    yield 0.3
    check("Undo also takes the lesson back", sum(store.spam_totals()) == learned - 1)
    win.select_key(key("Weekly parkrun results, week 40"))
    yield lambda: win.reader.pm is not None and "parkrun" in win.reader.pm.subject
    many = sum("parkrun" in s for s in home.box("INBOX").subjects())
    d = win.do("block")
    yield 0.6
    pic("block")
    d.emit("response", "one")
    d.force_close()
    yield lambda: sum("parkrun" in s for s in home.box("Junk").subjects()) == many
    yield 0.6
    check(f"blocking a sender moves their {many} messages", cfg.get("blocked_senders") and not any("parkrun" in s for s in home.box("INBOX").subjects()))
    press_undo()
    yield lambda: sum("parkrun" in s for s in home.box("INBOX").subjects()) == many
    check("... and Undo unblocks them and brings everything back", not cfg.get("blocked_senders"))

    # ------------------------------------------------ new mail comes in by itself
    told = []
    r.app._alert = lambda *a: told.append(a)
    home.box("INBOX").add(make_mail("Come for coffee?", "Saturday at ten?", "Lerato <lerato@example.org>"))
    yield lambda: key("Come for coffee?")
    yield 0.6
    check("new mail shows up without asking", win.msglist.index_of(key("Come for coffee?")) == 0)

    # ------------------------------------------------ looking for something
    win.look_for("geyser")
    yield lambda: not win.listpane.searching or len(win.msglist) >= 2 if hasattr(win.listpane, "searching") else len(win.msglist) >= 2
    yield 1.2
    got = {it.row["subject"] for it in win.msglist.items()}
    check("search finds words in the subject and inside", any("Invoice INV-2207" in s for s in got) and any("Geyser booking" in s for s in got))
    pic("search")
    win.look_for("from:naidoo is:read")
    yield 1.5
    got = {it.row["subject"] for it in win.msglist.items()}
    check("from: and is: work", got and all("Grade 4" in s or "Term dates" in s for s in got)) or print("   found:", got)
    win.stop_search()
    yield 0.6
    check("closing the search shows the folder again", len(win.msglist) > 8)

    # ------------------------------------------------ its own window
    k = key("Grade 4 outing")
    win.pop_out(k)
    yield 1.2
    own = [w for w in r.app.get_windows() if w is not win]
    check("a message opens in its own window", own and own[0].reader.pm is not None and "Grade 4" in own[0].reader.pm.subject)
    print("   windows:", own, [(w.reader.pm is not None, w.reader.key, w.get_title()) for w in own if hasattr(w, "reader")])
    if own:
        pic("own-window", own[0])
        own[0].do("archive")
        yield lambda: at(home, "Grade 4 outing", "Archive")
        yield 0.8
        check("after archiving there, that window closes", own[0] not in r.app.get_windows())
        press_undo()
        yield lambda: at(home, "Grade 4 outing")

    # ------------------------------------------------ all read
    win.show_folder("folder", W, "INBOX")
    yield 0.8
    win.listpane.all_read()
    yield lambda: all("\\Seen" in m.flags for m in work.box("INBOX").msgs)
    check("All read marks everything in the folder", store.unread_count([(W, "INBOX")]) == 0)

    # ------------------------------------------------ something sent before, used again
    win.show_folder("folder", H, "Sent")
    yield lambda: key("Geyser booking", folder="Sent")
    win.select_key(key("Geyser booking", folder="Sent"))
    yield lambda: win.reader.pm is not None and "Geyser" in win.reader.pm.subject
    c = win.do("again")
    yield 1.5
    check("“Use it again” starts a new message with the same people and subject", c.subject.get_text() == "Geyser booking" and c.to.people() and not c.reply and c.draft_key is None)
    c.close()
    yield lambda: c not in r.app.get_windows()
    yield 0.4
    check("... and closing it unchanged keeps nothing", not store.local_drafts())


sys.exit(check.done(g.run(script)))
