"""Rules and their Undo, questions before sending, files, junk and trash, recovery after a crash, the update bar, the
welcome page and Evolution, in the running app.

    tests/run-gui.sh tests/gui_rest.py [folder for pictures]
"""
import json
import os
import sys
import threading
import time

import rig as R

PART = os.environ.get("DFM_PART", "")
R.prepare()
import demo  # noqa: E402

PICS = sys.argv[1] if len(sys.argv) > 1 else None
home, work = demo.personal(), demo.work()
accs = [R.account(home, "nomsa@home.example", label="Home"), R.account(work, "nomsa@bluegum.example", label="Blue Gum", color="#e66100")]
H = accs[0].id


def windows(r, kind):
    return [w for w in r.app.get_windows() if type(w).__name__ == kind]


def words_in(r, root):
    from gi.repository import Gtk
    return " | ".join(w.get_label() for w in r.find(root, lambda w: isinstance(w, Gtk.Label) and w.get_mapped()))


def button(r, words, root):
    from gi.repository import Gtk
    return next((b for b in r.find(root, lambda w: isinstance(w, (Gtk.Button, Gtk.MenuButton)) and w.get_mapped())
                 if b.get_label() == words or r.find(b, lambda w: isinstance(w, Gtk.Label) and w.get_label() == words)), None)


def question(r, win):
    """The open question on a window, as (heading, body, {words: press})."""
    from gi.repository import Adw
    d = win.get_visible_dialog()
    if not isinstance(d, Adw.AlertDialog):
        return None
    return d.get_heading(), d.get_body(), d


# ---------------------------------------------------------------------------------------------------------
def main(r):
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
    yield 1.5
    win, store, cfg, svc = r.win, r.app.store, r.app.config, r.app.service
    yield lambda: len(win.msglist) > 8 and svc.checked_at()

    def pic(name, w=None):
        if PICS:
            r.shot(f"{PICS}/{name}.png", w)

    def compose(**kw):
        return win.compose(**kw)

    # ------------------------------------------------ a rule: what it catches, saving it, running it, Undo
    from dadsfam_mail.rules_ui import RuleDialog
    n = len([s for s in home.box("INBOX").subjects() if "parkrun" in s])
    d = RuleDialog(r.app, {"id": "r1", "name": "", "account": H, "match": "all", "conditions": [{"field": "subject", "op": "contains", "value": "parkrun"}],
                           "actions": [{"do": "move", "folder": "Family"}], "stop": True, "enabled": True}, new=True)
    d.present(win)
    yield 1
    yield lambda: d.looks.title.get_label()
    yield 0.2
    check(f"the rule window says what it would catch: {d.looks.title.get_label()!r}", str(n) in words_in(r, d.looks))
    pic("rule", None)
    d._save()
    yield lambda: len([s for s in home.box("Family").subjects() if "parkrun" in s]) == n
    check("saving it also sorts what's there already", not any("parkrun" in s for s in home.box("INBOX").subjects()))
    yield 0.7
    b = button(r, "Undo", win)
    check("with an Undo", b is not None)
    b.emit("clicked")
    yield lambda: len([s for s in home.box("INBOX").subjects() if "parkrun" in s]) == n
    check("that brings every one of them back", not any("parkrun" in s for s in home.box("Family").subjects()))
    from fakemail import make_mail
    home.box("INBOX").add(make_mail("Weekly parkrun results, week 41", "New", sender="Vaal Runners <results@vaal.example>"))
    yield lambda: any("week 41" in s for s in home.box("Family").subjects())
    check("new mail goes there by itself", True)
    cfg.set("rules", [])

    # ------------------------------------------------ questions before something goes out that you'd be sorry about
    c = compose()
    yield 1.2
    c.to.add("", "thandi@mokoena.example")
    c.editor.set_html("<div>Hi, the report is attached.</div>")
    yield 0.4
    c.send()
    yield 0.6
    q = question(r, c)
    check(f"no subject: it asks ({q and q[0]})", bool(q) and "subject" in q[0].lower())
    q[2].get_extra_child().set_text("The report")
    q[2].emit("response", "go")
    q[2].force_close()
    yield 0.7
    q = question(r, c)
    check(f"“attached”, but no file: it asks ({q and q[0]})", bool(q) and "file" in q[0].lower() and c.subject.get_text() == "The report")
    q[2].force_close()
    yield 0.4

    # ------------------------------------------------ files: dropping them, a folder, and photos that are too big
    from gi.repository import GdkPixbuf, GLib
    folder = r.home / "files"
    folder.mkdir(exist_ok=True)
    (folder / "a folder").mkdir(exist_ok=True)
    (folder / "list.txt").write_text("milk")
    for i in (1, 2):
        noise = GLib.Bytes.new(os.urandom(3600 * 27) * 300)
        GdkPixbuf.Pixbuf.new_from_bytes(noise, GdkPixbuf.Colorspace.RGB, False, 8, 3600, 2700, 3600 * 3).savev(str(folder / f"photo {i}.jpg"), "jpeg", ["quality"], ["97"])
    paths = [str(folder / x) for x in ("list.txt", "a folder", "photo 1.jpg", "photo 2.jpg")]
    c._dropped(None, Gdk.FileList.new_from_list([Gio.File.new_for_path(p) for p in paths]), 0, 0)
    yield 1
    check(f"dropped files are added, a folder isn't: {[f.name for f in c.files]}", [f.name for f in c.files] == ["list.txt", "photo 1.jpg", "photo 2.jpg"])
    was = sum(f.size for f in c.files)
    check(f"big photos: there's an offer to make them smaller ({was / 1e6:.0f} MB)", c.big_slide.get_reveal_child() and c.b_smaller.get_visible())
    pic("big-photos", c)
    c.make_smaller()
    yield lambda: sum(f.size for f in c.files) < was / 2
    yield 0.4
    check(f"and then they are ({sum(f.size for f in c.files) / 1e6:.1f} MB), while yours stay as they were",
          (folder / "photo 1.jpg").stat().st_size > 2_000_000 and len(c.files) == 3)
    c.send()
    yield 0.3
    check("now it goes without a question", question(r, c) is None)
    yield lambda: any("The report" in m["raw"].decode("utf-8", "replace") for m in home.sent)
    yield 0.8

    # ------------------------------------------------ many people at once
    c = compose()
    yield 1
    c.subject.set_text("Party")
    for i in range(13):
        c.to.add("", f"guest{i}@party.example")
    c.editor.set_html("<div>Come!</div>")
    yield 0.3
    c.send()
    yield 0.5
    q = question(r, c)
    check(f"13 people: it offers to hide their addresses ({q and q[0]})", bool(q) and "13" in q[0])
    q[2].emit("response", "hide")
    q[2].force_close()
    yield lambda: any(b"Subject: Party" in m["raw"] for m in home.sent)
    m = next(m for m in home.sent if b"Subject: Party" in m["raw"])
    check("hidden: all 13 get it and nobody sees the others", len(m["to"]) == 13 and b"guest3@" not in m["raw"])
    yield 1

    # ------------------------------------------------ the Junk folder and emptying
    def go(path):
        win.sidebar.list.select_row(win.sidebar.rows[("folder", H, path)])
        return lambda: len(win.msglist) > 0 and all(i.row["folder"] == path for i in win.msglist.items())
    yield go("Junk")
    yield 0.6
    pic("junk")
    it = win.msglist.items()[0]
    words = it.row["subject"]
    check(f"the Junk folder shows its mail: {words}", words in home.box("Junk").subjects())
    win.select_key(it.key)
    yield lambda: win.reader.pm is not None
    win.do("not_junk")
    yield lambda: words in home.box("INBOX").subjects()
    check("“Not junk” puts a message back in the Inbox", words not in home.box("Junk").subjects())
    home.box("Trash").add(make_mail("Old thing", "x"))
    svc.sync_folder(H, "Trash", True)
    yield go("Trash")
    check("Trash shows what was thrown away", any(i.row["subject"] == "Old thing" for i in win.msglist.items()))
    win.listpane.empty()
    yield 0.6
    q = question(r, win)
    check(f"emptying Trash asks first ({q and q[0]})", bool(q) and "Old thing" in home.box("Trash").subjects())
    q[2].emit("response", "go")
    q[2].force_close()
    yield lambda: not home.box("Trash").subjects()
    check("and then it's empty", True)
    yield 0.6

    # ------------------------------------------------ the update bar
    from dadsfam_mail import updater as U
    opened = []
    import dadsfam_mail.ui_util as UI
    real = UI.open_uri
    UI.open_uri = lambda uri, *_a: opened.append(uri)
    tag = "v99.1.0"
    rel = {"tag_name": tag, "assets": [{"name": U.asset_name("rpm", "99.1.0"), "browser_download_url": f"{U.DOWNLOAD_PREFIX}{tag}/{U.asset_name('rpm', '99.1.0')}", "size": 5},
                                       {"name": "SHA256SUMS", "browser_download_url": f"{U.DOWNLOAD_PREFIX}{tag}/SHA256SUMS", "size": 5}]}
    info = U.read_release(json.dumps(rel), "rpm")
    check("a newer version is recognised", info and info["version"] == "99.1.0" and info["package"] and info["sums"])
    check("the same or an older one isn't", U.read_release(json.dumps(dict(rel, tag_name="v1.0.0")), "rpm") is None)
    kind_was, U.install_kind = U.install_kind, lambda: "manual"           # (an installed copy would really go and fetch it)
    win.updates._checked(info, None, True, None)
    yield 0.6
    check(f"a bar tells about it: {win.updates.banner.get_title()}", win.updates.banner.get_revealed() and "99.1.0" in win.updates.banner.get_title())
    pic("update-bar")
    win.updates._pressed()
    check(f"from a plain folder it opens the download page: {opened}", opened == [info["page"]])
    win.updates.banner.set_revealed(False)
    win.updates.state, win.updates.info = "idle", None
    UI.open_uri = real
    U.install_kind = kind_was

    # ------------------------------------------------ small windows
    for name, fn in (("shortcuts", r.app.shortcuts), ("about", r.app.about), ("whats-new", win.whats_new)):
        fn()
        yield 0.9
        d = win.get_visible_dialog()
        check(f"{name} opens", d is not None)
        pic(name)
        d.force_close() if d else None
        yield 0.5
    # ------------------------------------------------ printing (the print window itself belongs to the system)
    yield go("INBOX")
    win.select_key(next((x["account"], x["folder"], x["uid"]) for x in store.list_messages(H, "INBOX") if "Garden" in x["subject"]))
    yield lambda: win.reader.pm is not None and "Garden" in win.reader.pm.subject
    seen = []

    def close_it():
        for w in Gtk.Window.list_toplevels():
            if "Print" in type(w).__name__ or "print" in (w.get_title() or "").lower():
                seen.append(w.get_title())
                w.emit("response", int(Gtk.ResponseType.CANCEL)) if isinstance(w, Gtk.Dialog) else w.close()
                return False
        return len(seen) == 0
    if sys.platform == "win32":
        threading.Thread(target=_press_cancel, args=(seen,), daemon=True).start()      # Windows' own window; the app waits for it
    else:
        GLib.timeout_add(300, close_it)
    win.do("print")
    yield 2.5
    check(f"Print opens the print window: {seen}", bool(seen))


def _press_cancel(seen):
    import ctypes
    user, name = ctypes.windll.user32, ctypes.create_unicode_buffer(200)
    end = time.time() + 20
    while time.time() < end and not seen:
        time.sleep(0.2)
        box = user.FindWindowW("#32770", None)
        if box:
            user.GetWindowTextW(box, name, 200)
            time.sleep(1)
            seen.append(name.value)
            user.PostMessageW(box, 0x0111, 2, 0)                    # its Cancel button


# ---------------------------------------------------------------------------------------------------------
def crash(r):
    """Type something and then stop dead, like a power cut."""
    yield 1.5
    win = r.win
    yield lambda: len(win.msglist) > 8
    c = win.compose()
    yield 1.2
    c.to.add("", "thandi@mokoena.example")
    c.subject.set_text("Before the power went")
    c.editor.set_html("<div>All of this <b>matters</b>.</div>")
    (r.home / "note.txt").write_text("hi")
    c.add_paths([str(r.home / "note.txt")])
    yield 4.5
    sys.stdout.flush()
    os._exit(7)


def after(r):
    yield 3.2
    win = r.win
    b = button(r, "Open it", win)
    check("after a crash it says the message was kept", b is not None)
    if PICS:
        r.shot(f"{PICS}/kept.png")
    b.emit("clicked")
    yield 1.6
    c = windows(r, "ComposeWindow")[0]
    got = []
    c.editor.get_html(got.append)
    yield lambda: bool(got)
    check("everything is in it: people, subject, words and file",
          [p[1] for p in c.to.people()] == ["thandi@mokoena.example"] and c.subject.get_text() == "Before the power went"
          and "<b>matters</b>" in got[0] and [f.name for f in c.files] == ["note.txt"])
    c._gone_for_good()
    yield 0.5
    check("thrown away, it doesn't come back", not r.app.service.unfinished())


# ---------------------------------------------------------------------------------------------------------
def evolution_files(base):
    src = base / ".config" / "evolution" / "sources"
    src.mkdir(parents=True)
    (base / ".config" / "evolution" / "mail").mkdir()
    sig = base / ".local" / "share" / "evolution" / "signatures"
    sig.mkdir(parents=True)
    (sig / "sig1").write_text("<p>Nomsa Dlamini<br>082 555 0134</p>")
    (src / "acc1.source").write_text(
        "[Data Source]\nDisplayName=Family mail\nEnabled=true\n[Mail Account]\nBackendName=imapx\nIdentityUid=id1\n"
        f"[Authentication]\nHost=127.0.0.1\nPort={home.imap_port}\nUser=nomsa@home.example\nMethod=plain\n[Security]\nMethod=ssl-on-alternate-port\n")
    (src / "id1.source").write_text("[Data Source]\nDisplayName=Family mail\nParent=acc1\n[Mail Identity]\nName=Nomsa Dlamini\nAddress=nomsa@home.example\n"
                                    "SignatureUid=sig1\n[Mail Submission]\nTransportUid=tr1\n")
    (src / "tr1.source").write_text(f"[Data Source]\nDisplayName=x\n[Mail Transport]\nBackendName=smtp\n[Authentication]\nHost=127.0.0.1\nPort={home.smtp_port}\n"
                                    "User=nomsa@home.example\n[Security]\nMethod=ssl-on-alternate-port\n")
    (src / "sig1.source").write_text("[Data Source]\nDisplayName=My signature\n[Mail Signature]\nMimeType=text/html\n")
    (base / ".config" / "evolution" / "mail" / "filters.xml").write_text(
        '<?xml version="1.0"?><filteroptions><ruleset><rule enabled="true" grouping="all" source="incoming"><title>Parkrun</title><partset>'
        '<part name="subject"><value name="subject-type" type="option" value="contains"/><value name="subject" type="string"><string>parkrun</string></value></part>'
        '</partset><actionset><part name="move-to-folder"><value name="folder" type="folder"><folder uri="folder://acc1/Family"/></value></part></actionset></rule>'
        '</ruleset></filteroptions>')


def welcome(r):
    from gi.repository import Adw, Gtk
    yield 1.5
    win, cfg = r.win, r.app.config
    check("without a mailbox you see the welcome page", win.pages.get_visible_child_name() == "welcome")
    if PICS:
        r.shot(f"{PICS}/welcome.png")
    b = button(r, "Add your first mailbox", win)
    b.emit("clicked")
    yield 0.8
    d = win.get_visible_dialog()
    check("its button opens the add window", type(d).__name__ == "AccountDialog")
    d.force_close()
    yield 0.5
    win.import_evolution()
    yield 1
    d = win.get_visible_dialog()
    check(f"Evolution: it finds the mailbox and the rule: {words_in(r, d)[:170]}", d.found and len(d.found.accounts) == 1 and d.found.rule_count == 1)
    if PICS:
        r.shot(f"{PICS}/evolution-1.png")
    d._go()
    yield 0.9
    if PICS:
        r.shot(f"{PICS}/evolution-2.png")
    d._connect_one(d.chosen[0])
    yield 1
    a = next(x for x in (win.get_visible_dialog(), *r.find(d, lambda w: type(w).__name__ == "AccountDialog"), *[w for w in Gtk.Window.list_toplevels()])
             if type(x).__name__ == "AccountDialog") if type(win.get_visible_dialog()).__name__ == "AccountDialog" else None
    if a is None:
        kids = d.get_dialogs() if hasattr(d, "get_dialogs") else None
        a = next((x for x in (kids or []) if type(x).__name__ == "AccountDialog"), None)
    check("Connect opens the mailbox window, filled in", a is not None and a.imap_host.get_text() == "127.0.0.1")
    a.password.set_text("secret")
    a.untrusted.set_active(True)
    a._connect()
    yield lambda: a.closed
    yield 0.6
    check("one password, and it's connected", len(cfg.accounts) == 1 and "082 555 0134" in (cfg.accounts[0].signature or ""))
    d._finish()
    yield 1
    said = words_in(r, d)
    check(f"it says what came over: {said[:140]}", "1 mailbox" in said and "1 rule" in said and "1 signature" in said)
    if PICS:
        r.shot(f"{PICS}/evolution-3.png")
    rule = (cfg.get("rules") or [{}])[0]
    check(f"the rule works here: {rule.get('conditions')} {rule.get('actions')} for {rule.get('account')!r} of {[a.id for a in cfg.accounts]}", rule.get("actions") == [{"do": "move", "folder": "Family"}]
          and rule.get("account") in ("", cfg.accounts[0].id))
    d.close()
    yield 0.8
    check("and the mail is there", win.pages.get_visible_child_name() == "mail")
    yield lambda: len(win.msglist) > 3


def damaged(r):
    """The settings file is rubbish, as after a power cut."""
    yield 1.5
    win = r.win
    yield lambda: len(win.msglist) > 3
    yield 1.5
    said = words_in(r, win)
    check("both mailboxes are still there", len(r.app.config.accounts) == 2 and win.pages.get_visible_child_name() == "mail")
    check("it says what happened", "settings file was damaged" in said)
    if PICS:
        r.shot(f"{PICS}/damaged.png")


check = R.Checks()
if PART == "damaged":
    g = R.Rig(accounts=accs, settings={"theme": "light"})
    from dadsfam_mail import config as C
    C.Config()                                   # the last time it started well
    C.CONFIG_FILE.write_bytes(b"\0" * 4000)
    sys.exit(check.done(g.run(damaged)))
elif PART in ("crash", "after"):
    if PART == "crash":
        g = R.Rig(accounts=accs, settings={"theme": "light"})
    else:
        g = R.Rig(settings={"theme": "light"})
    sys.exit(check.done(g.run(crash if PART == "crash" else after)))
elif PART == "welcome":
    g = R.Rig(settings={"theme": "light"})
    evolution_files(g.home)
    sys.exit(check.done(g.run(welcome)))
g = R.Rig(accounts=accs, settings={"theme": "light", "undo_send": 2})
sys.exit(check.done(g.run(main)))
