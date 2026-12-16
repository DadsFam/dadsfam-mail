"""Adding, changing and removing a mailbox in the running app, against the pretend mail server.

    tests/run-gui.sh tests/gui_accounts.py
"""
import sys
import time

import rig as R

R.prepare()
import demo  # noqa: E402

home, work = demo.personal(), demo.work()
first = R.account(work, "nomsa@bluegum.example", label="Blue Gum", color="#e66100")
g = R.Rig(accounts=[first], settings={"theme": "light"})
check = R.Checks()


def script(r):
    from dadsfam_mail import keyring, oauth, providers
    from dadsfam_mail.config import CONFIG_FILE
    from gi.repository import Adw
    yield 1.5
    win, cfg, svc = r.win, r.app.config, r.app.service
    say = lambda d: (d.trouble.get_visible(), d.trouble.title.get_label() if hasattr(d.trouble, "title") else "", d.trouble.words.get_label())

    # -------------------------------------------------- an address nobody knows: the servers have to be typed
    was = providers.find_out
    providers.find_out = lambda email: (providers.BY_KEY["domain"], None)
    win.add_account()
    yield 0.8
    d = win.get_visible_dialog()
    d.first.set_text("no-address")
    d._next()
    check("a half address is pointed out", d.first_note.get_visible())
    d.first.set_text("nomsa@bluegum.example")
    d._next()
    check("a mailbox that's here already isn't added again", "already" in d.first_note.words.get_label())
    d.first.set_text("nomsa@home.example")
    d._next()
    yield lambda: hasattr(d, "password")
    yield 0.5
    check("your name is filled in already", d.name.get_text() == "Nomsa Dlamini")
    d._connect()
    check("no password: it says so", say(d)[0] and "password" in say(d)[2])
    d.password.set_text("secret")
    d._connect()
    yield lambda: not d.working
    check("servers that can't be found open the box to type them", d.adv.get_expanded() and say(d)[0])
    d.imap_host.set_text("127.0.0.1")
    d.imap_port.set_value(home.imap_port)
    d.smtp_host.set_text("127.0.0.1")
    d.smtp_port.set_value(home.smtp_port)
    d.password.set_text("wrong")
    d._connect()
    yield lambda: not d.working
    check("a certificate nobody vouches for is refused", say(d)[0] and "certificate" in say(d)[2].lower())
    d.untrusted.set_active(True)
    d._connect()
    yield lambda: not d.working
    check("a wrong password is called that", say(d)[0] and "password" in say(d)[2].lower())
    check("nothing is kept of a mailbox that didn't connect", len(cfg.accounts) == 1 and not keyring.lookup(d.account.id, "password"))
    d.password.set_text("secret")
    d._connect()
    yield lambda: d.closed
    a = cfg.accounts[-1]
    check("the mailbox is added", len(cfg.accounts) == 2 and a.email == "nomsa@home.example")
    check("its password is in the keyring and not in the settings file", keyring.lookup(a.id, "password") == "secret" and "nomsa@home.example" in CONFIG_FILE.read_text() and '"secret"' not in CONFIG_FILE.read_text())
    if check.bad:
        import json
        print([k for k, v in json.loads(CONFIG_FILE.read_text())["settings"].items() if "secret" in k or "secret" in str(v)], "nomsa@home.example" in CONFIG_FILE.read_text())
    yield lambda: svc.state(a.id)[0] == "ok"
    yield lambda: len(r.app.store.list_messages(a.id, "INBOX")) > 3
    check("its mail comes in and it's the one you see", win.sidebar.current[:2] == ("folder", a.id))
    yield 0.5

    # -------------------------------------------------- changing only words: no new connection
    box_ = svc.box(a.id)
    win.edit_account(a.id)
    yield 0.8
    d = win.get_visible_dialog()
    d.label.set_text("Home")
    d.name.set_text("Nomsa D")
    d._connect()
    yield lambda: d.closed
    yield 0.3
    check("a new name is saved", cfg.account(a.id).label == "Home" and cfg.account(a.id).display_name == "Nomsa D")
    check("... without connecting again", svc.box(a.id) is box_)
    # -------------------------------------------------- a wrong new password is never saved
    win.edit_account(a.id)
    yield 0.8
    d = win.get_visible_dialog()
    d.password.set_text("wrong")
    d._connect()
    yield lambda: not d.working
    check("a wrong new password is refused and the old one stays", say(d)[0] and keyring.lookup(a.id, "password") == "secret")
    d.close()
    yield 0.4
    # -------------------------------------------------- other addresses, and which folder is which
    win.edit_account(a.id)
    yield 0.8
    d = win.get_visible_dialog()
    row = next(x for x in r.find(d, lambda w: isinstance(w, Adw.EntryRow)) if x.get_title() == "Add an address")
    row.set_text("info@home.example")
    row.emit("apply")
    check("another address is added", d.account.aliases == ["info@home.example"] and cfg.account(a.id).aliases == [])
    sent = d.roles["sent"]
    there = next(i for i, f in enumerate(sent[1]) if f["path"] == "Family")
    sent[0].set_selected(there + 1)
    d._connect()
    yield lambda: d.closed
    check("... and kept when you save", cfg.account(a.id).aliases == ["info@home.example"])
    yield lambda: svc.state(a.id)[0] == "ok" and r.app.store.special_folder(a.id, "sent") == "Family"
    check("Sent is the folder you picked", True)
    yield 0.4
    # -------------------------------------------------- closing while it's still trying
    home.delay = getattr(home, "delay", 0)
    win.add_account()
    yield 0.6
    d = win.get_visible_dialog()
    d._picked(providers.BY_KEY["other"])
    yield 0.5
    d.email.set_text("late@home.example")
    d.name.set_text("Late")
    d.password.set_text("secret")
    d.imap_host.set_text("127.0.0.1"); d.imap_port.set_value(home.imap_port)
    d.smtp_host.set_text("127.0.0.1"); d.smtp_port.set_value(home.smtp_port)
    d.untrusted.set_active(True)
    d._connect()
    d.close()
    yield 2
    check("closing the window halfway adds nothing", len(cfg.accounts) == 2 and not keyring.lookup(d.account.id, "password"))
    providers.find_out = was

    # -------------------------------------------------- Google's own page
    asked = []

    def stuck(kind, config, hint, open_uri, timeout=300, stop=None):
        asked.append((kind, hint))
        while not stop.is_set():
            time.sleep(0.02)
        asked.append("stopped")
        raise oauth.OAuthStopped("You stopped the sign-in.")
    oauth.interactive_sign_in, real = stuck, oauth.interactive_sign_in
    win.add_account()
    yield 0.6
    d = win.get_visible_dialog()
    d._picked(providers.BY_KEY["gmail"])
    yield 0.5
    check("the big button says what happens", d.go.face.words.get_label() == "Sign in with Google")
    d.email.set_text("ayesha@gmial.com")
    d.name.set_text("Ayesha")
    d._connect()
    check("a slip in the address is asked about once", "gmail.com" in say(d)[2])
    d.email.set_text("ayesha@gmail.com")
    d._connect()
    check("without Google's codes it says what's missing", "Client ID" in say(d)[2] and not asked)
    d.codes[0].set_text("GOCSPX-abcdefghijk")
    d.codes[1].set_text("1234-abc.apps.googleusercontent.com")
    d._connect()
    yield lambda: asked
    check("the two codes are put right when they were swapped", cfg.get("google_client_id") == "1234-abc.apps.googleusercontent.com" and oauth.google_secret(cfg) == "GOCSPX-abcdefghijk")
    check("the sign-in page is asked for", asked[0] == ("oauth-google", "ayesha@gmail.com") and d.working)
    d.close()
    yield lambda: "stopped" in asked
    check("closing the window stops waiting for the browser", len(cfg.accounts) == 2)
    oauth.interactive_sign_in = real
    yield 0.5

    # -------------------------------------------------- switching one off, and taking one away
    win.settings("boxes")
    yield 0.8
    from dadsfam_mail.preferences import remove_account
    rows = lambda: [x.get_title() for x in r.find(win.dialog.parts["boxes"].page, lambda w: isinstance(w, Adw.ActionRow))]
    check("both mailboxes are in Settings", "Home" in rows() and "Blue Gum" in rows())
    cfg.move_account(a.id, -1)
    win.on_accounts_changed()
    yield 0.4
    check("the order can be changed", rows().index("Home") < rows().index("Blue Gum"))
    remove_account(r.app, cfg.account(a.id), win.dialog)
    yield 0.6
    q = win.get_visible_dialog() if not isinstance(win.get_visible_dialog(), type(win.dialog)) else None
    ask_ = next(iter(r.find(win, lambda w: isinstance(w, Adw.AlertDialog))), None)
    check("it asks before it removes a mailbox", ask_ is not None)
    ask_.emit("response", "go")
    ask_.force_close()
    yield lambda: len(cfg.accounts) == 1
    yield 0.8
    check("the mailbox, its mail here and its password are gone", not r.app.store.list_messages(a.id, "INBOX") and not keyring.lookup(a.id, "password"))
    check("... but not at the mail provider", len(home.box("INBOX").msgs) > 3)
    check("Settings shows it at once", "Home" not in rows())


code = g.run(script)
sys.exit(check.done(code))
