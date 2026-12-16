"""The Junk and scams page in Settings: the checks, blocked senders, and the link to DadsFam Shield."""
import threading

from gi.repository import Adw, GLib, Gtk

from . import SECRET_STORE, spam
from . import rules as R
from .setrows import button
from .ui_util import open_uri
from .widgets import Note, box, busy, spinner, text


def fill_junk(p):
    app, cfg = p.app, p.cfg
    on = [a for a in cfg.accounts if a.enabled]
    p.group("Checking new mail", "Every new message is looked at the moment it comes in. Mail from people you've written to is never treated as junk.")
    p.switch("Look for junk and scams", "Doubtful mail gets a warning above it, with the reasons", "spam_check", also="spam phishing check")
    p.switch("Move sure junk away by itself", "Only when the checks agree. It goes to Junk, and you can undo it.", "spam_move", also="spam automatic")

    def check():
        if not cfg.get("spam_check"):
            p.dialog.toast("Switch on “Look for junk and scams” first")
            return
        total, waiting = [0, 0, 0], []

        def done(n, bad):
            total[0] += 1
            total[1] += n
            total[2] += bad
            if total[0] >= len(waiting):
                n, bad = total[1:]
                p.dialog.toast(f"Looked at {n} message{'s' if n != 1 else ''}: " + (f"{bad} look{'s' if bad == 1 else ''} like junk" if bad else "nothing bad"), timeout=7)
        for a in on:
            if app.service.check_spam_now(a.id, callback=done):
                waiting.append(a.id)
        if not waiting:
            p.dialog.toast("Everything in your Inbox has been looked at already")
    p.row("Look at my Inbox now", "The newest messages that haven't been looked at yet", "search", run=check, arrow=True, also="scan check spam")

    p.group("Your own junk filter", "It learns from what you mark as Junk and Not junk, on this computer only.")
    own = p.row("What it knows", "", "sparkle", also="learn bayes training")
    b = button("sparkle", "Learn now", lambda: learn(), "Learn from what's in your Junk folders", css=("flat",))
    own.add_suffix(b)

    def say():
        s, h = app.store.spam_totals()
        own.set_subtitle("Nothing yet. Let it learn from your Junk folders, or mark some mail as Junk." if s + h == 0 else
                         f"It learned from {s} junk and {h} real messages. " + ("It's ready." if spam.OwnFilter(app.store).ready() else "It needs a few more of each."))

    def learn():
        left = [len(on)]
        busy(b, True)
        b.set_sensitive(False)

        def done(_res, err, aid):
            left[0] -= 1
            if not err:
                cfg.set("spam_seeded", sorted(set(cfg.get("spam_seeded") or []) | {aid}))
            if left[0] <= 0:
                busy(b, False)
                b.set_sensitive(True)
                say()
                p.dialog.toast("Your filter learned from your Junk folders")
        for a in on:
            app.service.seed_spam_filter(a.id, callback=lambda r, e, x=a.id: done(r, e, x))
        if not on:
            busy(b, False)
            b.set_sensitive(True)
    say()

    # ------------------------------------------------------------ blocked and trusted
    p.group("Blocked senders", "Mail from them goes straight to Junk.")

    def add(row):
        who = R.normalise_block(row.get_text())
        if "." not in who.rpartition("@")[2] or " " in who:
            p.dialog.toast("Type an email address, or @ and a company, like @example.com")
            return
        lst = list(cfg.get("blocked_senders") or [])
        if who not in lst:
            cfg.set("blocked_senders", lst + [who])
        p.refresh()

    def free(who):
        was = list(cfg.get("blocked_senders") or [])
        cfg.set("blocked_senders", [x for x in was if x != who])
        p.refresh()

        def back():
            cfg.set("blocked_senders", was)
            p.refresh()
        p.dialog.toast(f"{who} isn't blocked any more", "Undo", back, timeout=8)
    p.entry("Block an address, or @ and a whole company", run=add, apply=True, also="blocked senders blacklist")
    blocked = sorted(cfg.get("blocked_senders") or [])
    for who in blocked[:300]:
        p.row(who, "Everybody there" if "@" not in who[1:] else "", "person-off", [button("close", "Let through", lambda w=who: free(w), css=("flat",), size=14)], also="blocked")

    p.group("Senders you said are fine", "Their mail is never called junk.")
    trusted = sorted(cfg.get("spam_trusted") or [])

    def untrust(who):
        cfg.set("spam_trusted", [x for x in cfg.get("spam_trusted") or [] if x != who])
        app.service.spam.forget_people()
        p.refresh()
    for who in trusted[:300]:
        p.row(who, "", "person-check", [button("close", "Take away", lambda w=who: untrust(w), css=("flat",), size=14)], also="trusted fine allow whitelist")
    if not trusted:
        p.row("Nobody yet", "Press “It's fine” or “Not junk” on a message to add its sender.", "person-check", also="trusted allow whitelist")
    _shield(p)


# ---------------------------------------------------------------- DadsFam Shield
def _status_words(st):
    st = st or {}
    if st.get("connected") or st.get("through_pro"):
        out = "Your website is on DadsFam Shield" + (" through PRO" if st.get("through_pro") else "") + "."
    else:
        out = "Your website answers, but it isn't on DadsFam Shield yet, so only its own Brain and lists are used."
    if st.get("lists_shield_checks"):
        out += f" Shield looks in {st['lists_shield_checks']} public junk lists for it."
    return out


def _shield(p):
    app, cfg = p.app, p.cfg
    p.group("DadsFam Shield", "For people with their own WordPress website that has the DadsFam Anti-Spam plugin. Your website's Brain, "
            "fed by everything Shield learns, then looks at your new mail too.")
    waiting = {"approval": None}
    holder = box(vertical=True, gap=10)
    p.groups[-1].add(holder)
    note = Note("shield", "info", "", "")
    wheel = spinner(20)
    wheel.set_visible(False)
    site = Gtk.Entry(text=(cfg.get("shield_site") or "").replace("https://", ""), placeholder_text="Your website, like mysite.co.za", hexpand=True)
    b_link = button("link", "Connect", lambda: connect(), css=("solid",))
    b_test = button("reload", "Test again", lambda: test())
    b_off = button("close", "Unlink", lambda: unlink(), css=("flat", "danger"), size=15)
    note.side.append(wheel)
    note.side.append(b_test)
    note.side.append(b_off)
    ask_row = box(site, b_link, gap=8)
    site.connect("activate", lambda *_: connect())
    holder.append(note)
    holder.append(ask_row)
    p.found.append(("dadsfam shield wordpress website anti-spam brain connect link", "DadsFam Shield", "Let your own website check your mail too", site))

    def has_link():
        w, u = (cfg.get("shield_site") or "").strip(), (cfg.get("shield_user") or "").strip()
        try:
            return bool(w and u and spam.keyring.lookup(spam.shield_key(w, u), spam.KEYRING_KIND))
        except Exception:
            return False

    def show(title="", words="", kind="info", work=False):
        linked = has_link()
        if not title:
            name = (cfg.get("shield_site") or "").replace("https://", "")
            if linked and cfg.get("shield_on"):
                title, words, kind = f"Linked to {name}", words or f"As {cfg.get('shield_user')}. Your website looks at new mail too.", "good"
            elif linked:
                title, words = f"Linked to {name}, but switched off", "Switch it on below."
            else:
                title, words = "Not linked", "Type your website and press Connect. Your browser opens your website: log in if it asks, then press “Yes, I approve this connection”."
        note.say(title, words, kind, {"good": "shield-check", "bad": "shield-alert"}.get(kind, "shield"))
        wheel.set_visible(work)
        ask_row.set_visible(not linked)
        b_link.set_sensitive(not work)
        b_test.set_visible(linked and not work)
        b_off.set_visible(linked and not work)
        return False

    def fail(words):
        return show("That didn't work", str(words), "bad")

    def check_link(w, u, secret):
        client = spam.ShieldClient(w, u, secret)
        show("Testing the link…", "", work=True)

        def work():
            try:
                st = client.status()
                client.analyze("Hello, this is a quick test from DadsFam Mail to see that checks work.", "DadsFam Mail test")
                GLib.idle_add(good, st)
            except spam.ShieldError as e:
                GLib.idle_add(fail, str(e))
            except Exception as e:
                GLib.idle_add(fail, f"Something went wrong: {e}")

        def good(st):
            cfg.set("shield_on", True)
            use.set_active(True)
            show(words=_status_words(st))
            p.dialog.toast("Your website looks at your new mail too now")
            return False
        threading.Thread(target=work, daemon=True).start()

    def keep(w, u, secret):
        try:
            spam.save_password(w, u, secret)
        except Exception as e:
            return fail(f"The link couldn't be saved in the {SECRET_STORE}: {e}")
        cfg.set_many({"shield_site": w, "shield_user": u})
        check_link(w, u, secret)
        return False

    def stop_waiting():
        if waiting["approval"]:
            waiting["approval"].cancel()
            waiting["approval"] = None

    def connect():
        stop_waiting()
        w = site.get_text().strip()
        if not w:
            site.grab_focus()
            return
        show("Looking for your website…", "", work=True)

        def approved(base, u, secret, err):
            waiting["approval"] = None
            GLib.idle_add(fail, err) if err else GLib.idle_add(keep, base, u, secret)

        def opened(appr):
            open_uri(appr.url, p.dialog)
            show("Waiting for you in your browser…", "Log in if it asks, then press “Yes, I approve this connection”. If no browser opened, press Connect again.", work=True)
            b_link.set_sensitive(True)
            return False

        def work():
            try:
                base, auth = spam.discover(w)
                waiting["approval"] = appr = spam.BrowserApproval(base, auth, approved)
                GLib.idle_add(opened, appr)
            except spam.ShieldError as e:
                GLib.idle_add(fail, str(e))
            except OSError as e:
                GLib.idle_add(fail, f"The link couldn't be started on this computer: {e}")
        threading.Thread(target=work, daemon=True).start()

    def test():
        w, u = cfg.get("shield_site") or "", cfg.get("shield_user") or ""
        try:
            secret = spam.keyring.lookup(spam.shield_key(w, u), spam.KEYRING_KIND)
        except Exception:
            secret = None
        check_link(w, u, secret) if secret else fail(f"The link's password isn't in the {SECRET_STORE} any more. Press Connect to link again.")

    def unlink():
        spam.forget_link(cfg)
        use.set_active(False)
        show()
        p.dialog.toast("Unlinked")
    p.on_close = [stop_waiting]

    def flip(on):
        if on and not has_link():
            site.grab_focus()
        show()
    use = p.switch("Let my website look at new mail", "", "shield_on", run=flip, also="dadsfam shield")
    p.switch("Teach my website too", "When you mark mail as Junk or Not junk here, your website's Brain learns from it as well", "shield_teach", also="brain learn dadsfam shield")
    p.row("What is sent", "Only to your own website: the subject, the first part of the text, the links and the sender's address of new Inbox mail. Never mail from "
          "people you've written to.", "info", also="privacy dadsfam shield")

    fold = p.fold("Connect doesn't work?", "Paste an Application Password instead, for instance with WordPress older than 7.0", "key", also="application password wordpress")
    user, pw = Adw.EntryRow(title="WordPress user name (an administrator)", text=cfg.get("shield_user") or ""), Adw.PasswordEntryRow(title="Application Password")
    steps = text("1. Log in to your website's WordPress as an administrator.\n2. Open Users, Profile, and go down to “Application Passwords”.\n"
                 "3. Type “DadsFam Mail” as the name and press “Add New Application Password”.\n4. Copy the password it shows and paste it in the box above.", "dim", wrap=True)
    for side in ("start", "end", "top", "bottom"):
        getattr(steps, f"set_margin_{side}")(14)
    go = p.dress(Adw.ActionRow(), "Then")

    def manual():
        w, u, s = spam._norm_site(site.get_text()), user.get_text().strip(), pw.get_text().strip()
        if not (w and u and s):
            fail("Fill in your website, your WordPress user name and the Application Password first.")
        else:
            pw.set_text("")
            keep(w, u, s)
    go.add_suffix(button("link", "Connect with this password", manual))
    for r in (user, pw, steps, go):
        fold.add_row(r)
    show()
