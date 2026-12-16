"""Reminders, the Outbox, invitations, unsubscribing, saving, alerts and folders in the running app.

    tests/run-gui.sh tests/gui_more.py [folder for pictures]
"""
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta

import rig as R

R.prepare()
import demo  # noqa: E402
from fakemail import make_mail  # noqa: E402

PICS = sys.argv[1] if len(sys.argv) > 1 else None
home, work = demo.personal(), demo.work()
accs = [R.account(home, "nomsa@home.example", label="Home"), R.account(work, "nomsa@bluegum.example", label="Blue Gum", color="#e66100")]
g = R.Rig(accounts=accs, settings={"theme": "light", "undo_send": 2})
check = R.Checks()
DAY = datetime.now() + timedelta(days=9)
ICS = f"""BEGIN:VCALENDAR
VERSION:2.0
METHOD:REQUEST
PRODID:-//Test//EN
BEGIN:VEVENT
UID:plan-77@bluegum.example
SEQUENCE:0
DTSTAMP:20261201T080000Z
DTSTART:{DAY:%Y%m%d}T083000Z
DTEND:{DAY:%Y%m%d}T093000Z
SUMMARY:Planning for next year
LOCATION:The stoep
ORGANIZER;CN=Zanele Nkosi:mailto:zanele@bluegum.example
ATTENDEE;CN=Nomsa Dlamini;PARTSTAT=NEEDS-ACTION;RSVP=TRUE:mailto:nomsa@bluegum.example
END:VEVENT
END:VCALENDAR
""".replace("\n", "\r\n")


def invitation():
    from email.message import EmailMessage
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "Zanele Nkosi <zanele@bluegum.example>", "nomsa@bluegum.example", "Invitation: Planning for next year"
    m["Date"], m["Message-ID"] = "Tue, 01 Dec 2026 08:00:00 +0200", "<plan-77-mail@bluegum.example>"
    m.set_content("You're invited.")
    m.add_alternative(ICS, subtype="calendar", params={"method": "REQUEST"})
    return m.as_bytes()


def script(r):
    from gi.repository import Gtk
    from dadsfam_mail import saveas
    cfg, svc, store = r.app.config, r.app.service, r.app.store
    H, W = accs[0].id, accs[1].id
    work.box("INBOX").add(invitation())
    yield 1.5
    win = r.win
    yield lambda: len(win.msglist) > 8
    yield 0.8

    def pic(name, w=None):
        if PICS:
            r.shot(f"{PICS}/{name}.png", w)

    def key(words, aid=H, folder="INBOX"):
        return next(((m["account"], m["folder"], m["uid"]) for m in store.list_messages(aid, folder) if words in m["subject"]), None)

    def open_(words, aid=H, folder="INBOX"):
        k = key(words, aid, folder)
        win.select_key(k)
        return lambda: win.reader.key == k and win.reader.pm is not None

    def cut():
        """The internet is gone: the lines drop and no new one can be made."""
        for srv in (home, work):
            srv.break_next("connect", "drop", times=10_000)
            srv.drop_everyone()
        svc.set_online(False)

    def mend():
        for srv in (home, work):
            srv._faults.clear()
        svc.set_online(True)

    def labels(w):
        return [c.get_label() for c in r.find(w, lambda c: isinstance(c, Gtk.Label) and c.get_mapped())]

    # ------------------------------------------------ put away, and back again
    yield open_("Reminder: dentist")
    k = win.reader.key
    win.do("later", int(time.time()) + 3600)
    yield 0.4
    check("a message you put away leaves the Inbox", key("Reminder: dentist") is None)
    win.show_folder("reminders")
    yield 0.8
    pic("reminders")
    check("it waits under Reminders", any("Reminder: dentist" in it.row["subject"] for it in win.msglist.items()))
    win.show_folder("unified")
    yield 0.4
    svc.remind([k], int(time.time()) + 2)
    yield lambda: key("Reminder: dentist") is not None
    yield 0.6
    check("it comes back by itself, on top", win.msglist.index_of(key("Reminder: dentist")) == 0)

    # ------------------------------------------------ an invitation
    yield open_("Invitation: Planning", W)
    yield 0.5
    pic("invitation")
    check("an invitation shows when and where", any("Planning for next year" in x for x in labels(win.reader)) and any("stoep" in x for x in labels(win.reader)))
    buttons = {c.get_label(): b for b in r.find(win.reader, lambda b: isinstance(b, Gtk.Button) and b.get_mapped()) for c in r.find(b, lambda c: isinstance(c, Gtk.Label))}
    yes = next((b for w, b in buttons.items() if w.lower().startswith("yes")), None)
    check("you can answer it there", yes is not None)
    yes.emit("clicked")
    yield lambda: len(work.sent) == 1
    sent = work.sent[0]
    check("your answer goes to the person who invites", sent["to"] == ["zanele@bluegum.example"] and b"PARTSTAT=ACCEPTED" in sent["raw"].replace(b"\r\n ", b"") and b"METHOD:REPLY" in sent["raw"].upper())

    # ------------------------------------------------ a newsletter you don't want any more
    yield open_("The Garden Post")
    yield 0.4
    how = win.reader.pm.unsubscribe()
    check("a newsletter can be stopped from here", bool(how))
    d = win.do("unsubscribe")
    yield 0.5
    pic("unsubscribe")
    check("it asks first", d is None or d.get_mapped())
    for x in r.find(win, lambda w: type(w).__name__ == "AlertDialog"):
        x.force_close()
    yield 0.4

    # ------------------------------------------------ the Outbox: no internet, then it's back
    c = win.compose()
    yield 1.5
    c.to.set_people([("Thandi", "thandi@mokoena.example")])
    c.subject.set_text("From the Outbox")
    c.editor.set_html("Hello Thandi, see you Saturday.")
    yield 0.8
    cut()
    c.send()
    yield lambda: svc.outbox_rows() and c not in r.app.get_windows()
    yield 2.6
    row = svc.outbox_rows()[0]
    check("without internet it waits in the Outbox", row["state"] == "waiting" and not home.sent)
    win.show_folder("outbox")
    yield 0.7
    pic("outbox")
    check("the Outbox says why", any("internet" in x.lower() for x in labels(win)))
    from dadsfam_mail.outbox_ui import OutboxPage
    page = r.find(win, lambda w: isinstance(w, OutboxPage))[0]
    again = page.reopen(row["id"])
    yield 1.5
    check("you can take it back to change something", again.subject.get_text() == "From the Outbox" and not svc.outbox_rows())
    again.close()
    yield lambda: again not in r.app.get_windows()
    yield 0.5
    kept = [d for d in store.local_drafts()]
    check("closing it then keeps it: nothing you wrote gets lost", len(kept) == 1 and b"Saturday" in bytes(kept[0]["raw"]))
    mend()
    yield lambda: any("From the Outbox" in s for s in home.box("Drafts").subjects())
    check("... and it goes to Drafts at your mail provider", True)
    yield lambda: key("From the Outbox", folder="Drafts")
    yield 0.5
    win.show_folder("folder", H, "Drafts")
    yield 0.5
    yield open_("From the Outbox", folder="Drafts")
    c = win.do("draft")
    yield 1.5
    c.send_at(int(time.time()) + 4) if hasattr(c, "send_at") else None
    yield lambda: svc.outbox_rows()
    check("a message can go later", svc.outbox_rows()[0]["send_at"] >= time.time() + 1)
    yield lambda: len(home.sent) == 1
    check("... and goes by itself at that time", b"see you Saturday" in home.sent[0]["raw"])
    yield lambda: not any("From the Outbox" in s for s in home.box("Drafts").subjects()) and any("From the Outbox" in s for s in home.box("Sent").subjects())
    check("then the draft is gone and a copy is in Sent", True)

    # ------------------------------------------------ saving as a file
    folder = os.path.join(os.environ["HOME"], "saved")
    os.makedirs(folder)
    win.show_folder("folder", H, "INBOX")
    yield 0.6
    yield open_("The Garden Post")
    raw = win.reader.pm.raw
    s = saveas.Saver(win, [win.reader.key], raw)
    s.fmt = "pdf"
    s.save_to(os.path.join(folder, "garden.pdf"))
    yield lambda: s.saved or s.failed
    pdf = os.path.join(folder, "garden.pdf")
    tools = bool(shutil.which("pdftotext"))                       # (not in Wine: there the file is only there to be looked at)
    words = subprocess.run(["pdftotext", pdf, "-"], capture_output=True, text=True).stdout if tools and os.path.exists(pdf) else ""
    if tools:
        check("a PDF has the message and its heading", not s.failed and "The Garden Post" in words and "mulch" in words) or print("  ", s.failed, words[:300])
    else:
        check("a PDF is made", not s.failed and os.path.getsize(pdf) > 10_000)
        if PICS:
            shutil.copy(pdf, PICS)
    if PICS and tools and os.path.exists(pdf):
        subprocess.run(["pdftoppm", "-png", "-r", "60", "-f", "1", "-l", "1", pdf, f"{PICS}/pdf"])
    keys = [(m["account"], m["folder"], m["uid"]) for m in store.list_messages(H, "INBOX")][:4]
    s = saveas.Saver(win, keys, None)
    s.fmt, s.with_files = "eml", True
    s.save_to(folder=folder)
    yield lambda: len(s.saved) + len(s.failed) == 4
    emls = [f for f in os.listdir(folder) if f.endswith(".eml")]
    check("several messages are saved as they are", len(emls) == 4 and not s.failed)
    first = store.message(*keys[0])
    want = next(m.raw for m, sub in zip(home.box("INBOX").msgs, home.box("INBOX").subjects()) if sub == first["subject"])
    check("... exactly, to the last letter", any(open(os.path.join(folder, f), "rb").read() == want for f in emls))

    # ------------------------------------------------ alerts
    told = []
    r.app._alert = lambda tag, title, words, *a, **k: told.append((title, words))
    r.app._watching = lambda: False
    home.box("INBOX").add(make_mail("Secret surprise party", "Shh", "Lerato <lerato@example.org>"))
    yield lambda: told
    check("an alert says who and what", told[0] == ("Lerato", "Secret surprise party"))
    cfg.set("alert_words", "none")
    told.clear()
    home.box("INBOX").add(make_mail("Secret number two", "Shh", "Lerato <lerato@example.org>"))
    yield lambda: told
    check("“only that there's new mail” says nothing more", not any("Lerato" in x or "Secret" in x for t in told for x in t))
    cfg.set("alert_words", "all")
    h = datetime.now().hour
    cfg.settings.update(quiet_on=True, quiet_from=h, quiet_to=(h + 2) % 24)
    told.clear()
    home.box("INBOX").add(make_mail("In the middle of the night", "Zzz", "Lerato <lerato@example.org>"))
    yield lambda: key("In the middle of the night")
    yield 0.5
    check("quiet time: no alert, but the mail is there", not told)
    cfg.settings.update(quiet_on=False)
    cfg.account(H).alerts = False
    home.box("INBOX").add(make_mail("From a quiet mailbox", "Zzz", "Lerato <lerato@example.org>"))
    yield lambda: key("From a quiet mailbox")
    yield 0.5
    check("a mailbox without alerts stays quiet", not told)
    cfg.account(H).alerts = True

    # ------------------------------------------------ folders
    got = []
    svc.make_folder(H, "Holidays & trips", "", lambda p, e: got.append((p, e)))
    yield lambda: got
    path = got[0][0]
    check("a new folder is made", not got[0][1] and "Holidays & trips" in [f["name"] for f in store.folders(H)])
    yield 0.4
    check("it's in the column at once", any("Holidays & trips" in x for x in labels(win.sidebar)))
    got.clear()
    svc.rename_folder(H, path, "Trips", lambda p, e: got.append((p, e)))
    yield lambda: got
    check("a folder gets another name", not got[0][1] and any(f["name"] == "Trips" for f in store.folders(H)))
    got.clear()
    svc.delete_folder(H, "Trips", lambda p, e: got.append((p, e)))
    yield lambda: got
    yield 0.3
    check("and it can go", not got[0][1] and "Trips" not in home.boxes and not any(f["name"] == "Trips" for f in store.folders(H)))

    # ------------------------------------------------ the mail server goes away for a while
    cut()
    yield 1.5
    pic("offline")
    win.look_for("parcel")
    yield 1
    check("without internet you can still search and read", any("parcel" in it.row["subject"] for it in win.msglist.items()))
    win.stop_search()
    yield 0.4
    mend()
    yield lambda: svc.state(H)[0] == "ok"
    check("it connects again by itself", True)


sys.exit(check.done(g.run(script)))
