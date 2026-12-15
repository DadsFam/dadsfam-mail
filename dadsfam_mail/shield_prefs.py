"""Preferences page: spam and scam checks, and the link to DadsFam Shield."""
import threading

from gi.repository import Adw, GLib, Gtk

from . import spam
from . import SECRET_STORE
from .ui_util import esc, open_uri


def _status_text(st):
    st = st or {}
    bits = []
    if st.get("connected") or st.get("through_pro"):
        bits.append("This website is on DadsFam Shield" + (" through PRO" if st.get("through_pro") else "") + ".")
    else:
        bits.append("Your website answered, but it isn't connected to DadsFam Shield yet, so only its own "
                    "Brain and lists are used.")
    if st.get("lists_shield_checks"):
        bits.append(f"Shield checks {st['lists_shield_checks']} public spam lists for it.")
    return " ".join(bits)


def build_spam_page(prefs, page=None):
    app = prefs.app
    cfg = app.config
    if page is None:
        page = Adw.PreferencesPage(title="Spam and Shield", icon_name="dfm-spam-symbolic")

    # checks
    g = Adw.PreferencesGroup(title="Spam and scam checks",
                             description="New mail in your Inbox is checked the moment it arrives. "
                                         "Mail from people you've written to is never treated as spam.")
    page.add(g)
    on = Adw.SwitchRow(title="Check new mail for spam and scams", active=cfg.get("spam_check"))
    on.connect("notify::active", lambda r, *_: cfg.set("spam_check", r.get_active()))
    g.add(on)
    mv = Adw.SwitchRow(title="Move mail that is surely spam to Junk",
                       subtitle="Only when the checks agree it's spam. You get an Undo button every time.",
                       active=cfg.get("spam_move"))
    mv.connect("notify::active", lambda r, *_: cfg.set("spam_move", r.get_active()))
    g.add(mv)

    own = Adw.ActionRow(title="Your own filter")
    own.set_subtitle_lines(3)

    def own_text():
        s, h = app.store.spam_totals()
        if s + h == 0:
            return "Hasn't learned anything yet. Press Learn, or mark mail as Junk / Not junk."
        ready = "Ready." if spam.OwnFilter(app.store).ready() else "Needs a few more examples of each."
        return f"Learned from {s} junk and {h} real messages on this computer. {ready}"
    own.set_subtitle(own_text())
    prefs.refresh_spam_page = lambda: own.set_subtitle(own_text())
    learn = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text="Learn from what's in your Junk folders now")
    learn.set_child(Adw.ButtonContent(icon_name="dfm-spam-symbolic", label="Learn from Junk"))
    learn.add_css_class("flat")

    def do_learn(*_):
        accs = [a for a in cfg.accounts if a.enabled]
        left = [len(accs)]
        learn.set_sensitive(False)

        def done(res, err):
            left[0] -= 1
            if left[0] <= 0:
                learn.set_sensitive(True)
                own.set_subtitle(own_text())
                seeded = set(cfg.get("spam_seeded") or []) | {a.id for a in accs}
                cfg.set("spam_seeded", sorted(seeded))
                prefs.add_toast(Adw.Toast(title="Done. Your filter learned from your Junk folders."))
        for a in accs:
            app.service.seed_spam_filter(a.id, callback=done)
        if not accs:
            learn.set_sensitive(True)
    learn.connect("clicked", do_learn)
    own.add_suffix(learn)
    g.add(own)

    chk = Adw.ActionRow(title="Check what's already in my Inbox",
                        subtitle="Looks at your newest Inbox mail that hasn't been checked yet")
    chk_btn = Gtk.Button(label="Check now", valign=Gtk.Align.CENTER)
    chk_btn.add_css_class("flat")

    def do_check(*_):
        if not cfg.get("spam_check"):
            prefs.add_toast(Adw.Toast(title="Switch on the spam checks first"))
            return
        total = [0, 0, 0]
        accs = [a for a in cfg.accounts if a.enabled]
        waiting = []

        def done(n, flagged):
            total[0] += 1
            total[1] += n
            total[2] += flagged
            if total[0] >= len(waiting):
                prefs.add_toast(Adw.Toast(title=f"Checked {total[1]} message(s): {total[2]} look like spam"))
        for a in accs:
            if app.service.check_spam_now(a.id, callback=done):
                waiting.append(a.id)
        if not waiting:
            prefs.add_toast(Adw.Toast(title="Everything in your Inbox is already checked"))
    chk_btn.connect("clicked", do_check)
    chk.add_suffix(chk_btn)
    g.add(chk)

    # Shield
    s = Adw.PreferencesGroup(
        title="DadsFam Shield",
        description="Link the app to your WordPress website that runs DadsFam Anti-Spam. Its Brain, fed by "
                    "DadsFam Shield's shared spam fingerprints, scam websites and public spam lists, then checks "
                    "your new mail too, just like the DadsFam Mailbox plugin does. Type your website below, for example mysite.co.za.")
    page.add(s)
    use = Adw.SwitchRow(title="Use DadsFam Shield", active=cfg.get("shield_on"))
    s.add(use)
    site = Adw.EntryRow(title="Your website", text=cfg.get("shield_site") or "")
    s.add(site)

    status = Adw.ActionRow(title="Not linked yet",
                           subtitle="Press Connect. Your browser opens your website: log in if it asks, then press "
                                    "“Yes, I approve this connection”. That's all.")
    status.set_title_lines(4)
    status.set_subtitle_lines(4)
    spin = Gtk.Spinner(valign=Gtk.Align.CENTER)
    connect = Gtk.Button(valign=Gtk.Align.CENTER)
    connect.set_child(Adw.ButtonContent(icon_name="network-transmit-receive-symbolic", label="Connect"))
    connect.add_css_class("suggested-action")
    connect.add_css_class("pill")
    status.add_suffix(spin)
    status.add_suffix(connect)

    s.add(status)

    linked_row = Adw.ActionRow(title="Linked")
    linked_row.set_subtitle_lines(3)
    retest = Gtk.Button(label="Test again", valign=Gtk.Align.CENTER)
    retest.add_css_class("pill")
    unlink = Gtk.Button(label="Unlink", valign=Gtk.Align.CENTER)
    unlink.add_css_class("pill")
    unlink.add_css_class("destructive-action")
    lspin = Gtk.Spinner(valign=Gtk.Align.CENTER)
    lbox = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
    lbox.append(lspin)
    lbox.append(retest)
    lbox.append(unlink)
    linked_row.add_suffix(lbox)
    s.add(linked_row)

    teach = Adw.SwitchRow(title="Teach my website's Brain when I mark Junk or Not junk",
                          subtitle="So your website and this app get better together",
                          active=cfg.get("shield_teach"))
    teach.connect("notify::active", lambda r, *_: cfg.set("shield_teach", r.get_active()))
    s.add(teach)

    # the old way, for websites older than WordPress 7.0
    manual = Adw.ExpanderRow(title="Other way: paste an Application Password",
                             subtitle="Only if Connect doesn't work (for example on WordPress older than 7.0)")
    user = Adw.EntryRow(title="WordPress username (an administrator)", text=cfg.get("shield_user") or "")
    manual.add_row(user)
    pw = Adw.PasswordEntryRow(title="Application Password")
    manual.add_row(pw)
    man_row = Adw.ActionRow(title="Connect with this password")
    man_btn = Gtk.Button(label="Connect", valign=Gtk.Align.CENTER)
    man_btn.add_css_class("suggested-action")
    man_row.add_suffix(man_btn)
    manual.add_row(man_row)
    for i, text in enumerate((
            "Log in to your website's WordPress admin as an administrator.",
            "Go to Users → Profile and scroll down to “Application Passwords”.",
            "Type “DadsFam Mail” as the name and press “Add New Application Password”.",
            "Copy the password it shows (it looks like abcd efgh ijkl mnop qrst uvwx) and paste it above.",
            "Press Connect on the row above."), 1):
        r = Adw.ActionRow(title=esc(f"{i}. {text}"))
        r.set_title_lines(3)
        manual.add_row(r)
    s.add(manual)

    waiting = {"approval": None}

    def has_link():
        w, u = (cfg.get("shield_site") or "").strip(), (cfg.get("shield_user") or "").strip()
        if not (w and u):
            return False
        try:
            return bool(spam.keyring.lookup(spam.shield_key(w, u), spam.KEYRING_KIND))
        except Exception:
            return False

    def show_linked():
        on = has_link()
        linked_row.set_visible(on)
        status.set_visible(not on)
        if on:
            linked_row.set_title(esc("Linked to " + (cfg.get("shield_site") or "").replace("https://", "") +
                                     ("" if cfg.get("shield_on") else " (switched off)")))
            if not linked_row.get_subtitle():
                linked_row.set_subtitle(esc("As " + (cfg.get("shield_user") or "") +
                                            ". New Inbox mail is checked by your website too."))
    show_linked()

    def busy(on, text=None):
        connect.set_sensitive(not on)
        man_btn.set_sensitive(not on)
        retest.set_sensitive(not on)
        (spin.start if on else spin.stop)()
        (lspin.start if on else lspin.stop)()
        unlink.set_sensitive(not on)
        if text is not None:
            status.set_title(esc(text))

    def fail(text):
        busy(False)
        linked_row.set_visible(False)
        status.set_visible(True)
        status.set_title(esc(text))
        status.set_subtitle("")
        return False

    def test_link(w, u, secret):
        """Check the link really works, then switch it on."""
        client = spam.ShieldClient(w, u, secret)
        busy(True, "Checking the link with your website…")

        def work():
            try:
                st = client.status()
                client.analyze("Hello, this is a quick test from DadsFam Mail to see that checks work.",
                               "DadsFam Mail test")
                GLib.idle_add(finish, st)
            except spam.ShieldError as e:
                GLib.idle_add(fail, str(e))
            except Exception as e:
                GLib.idle_add(fail, f"Something went wrong: {e}")

        def finish(st):
            busy(False)
            pw.set_text("")
            cfg.set("shield_on", True)
            if not use.get_active():
                use.set_active(True)
            linked_row.set_subtitle(esc(_status_text(st)))
            show_linked()
            prefs.add_toast(Adw.Toast(title="Linked to DadsFam Shield through your website"))
            return False
        threading.Thread(target=work, daemon=True).start()

    def keep(w, u, secret):
        try:
            spam.save_password(w, u, secret)
        except Exception as e:
            return fail(f"Couldn't save the link in the {SECRET_STORE}: {e}")
        cfg.settings["shield_site"], cfg.settings["shield_user"] = w, u
        cfg.save()
        user.set_text(u)
        site.set_text(w.replace("https://", ""))
        test_link(w, u, secret)
        return False

    def do_connect(*_):
        if waiting["approval"]:
            waiting["approval"].cancel()
            waiting["approval"] = None
        w = site.get_text().strip()
        busy(True, "Finding your website…")
        status.set_subtitle("")

        def approved(base, u, secret, err):
            waiting["approval"] = None
            if err:
                GLib.idle_add(fail, err)
            else:
                GLib.idle_add(keep, base, u, secret)

        def work():
            try:
                base, auth = spam.discover(w)
            except spam.ShieldError as e:
                GLib.idle_add(fail, str(e))
                return
            try:
                appr = spam.BrowserApproval(base, auth, approved)
            except OSError as e:
                GLib.idle_add(fail, f"Couldn't start the link on this computer: {e}")
                return
            waiting["approval"] = appr
            GLib.idle_add(opened, appr)

        def opened(appr):
            open_uri(appr.url, prefs)
            status.set_title("Waiting for you in your browser…")
            status.set_subtitle("Log in if it asks, then press “Yes, I approve this connection”. "
                                "If no browser opened, press Connect again.")
            return False
        threading.Thread(target=work, daemon=True).start()
    connect.connect("clicked", do_connect)

    def do_manual(*_):
        w, u, p = spam._norm_site(site.get_text()), user.get_text().strip(), pw.get_text().strip()
        if not w or not u or not p:
            manual.set_expanded(True)
            return fail("Fill in your website, your WordPress username and the Application Password first.")
        keep(w, u, p)
    man_btn.connect("clicked", do_manual)

    def do_retest(*_):
        w, u = cfg.get("shield_site") or "", cfg.get("shield_user") or ""
        try:
            secret = spam.keyring.lookup(spam.shield_key(w, u), spam.KEYRING_KIND)
        except Exception:
            secret = None
        if secret:
            test_link(w, u, secret)
        else:
            fail(f"The link's password is missing from the {SECRET_STORE}. Press Connect to link again.")
    retest.connect("clicked", do_retest)

    def do_unlink(*_):
        spam.forget_link(cfg)
        use.set_active(False)
        linked_row.set_subtitle("")
        status.set_title("Unlinked. Press Connect to link again.")
        status.set_subtitle("")
        show_linked()
    unlink.connect("clicked", do_unlink)

    def on_use(row, *_):
        cfg.set("shield_on", row.get_active())
        if row.get_active() and not has_link():
            status.set_title("Press Connect to link your website.")
        show_linked()
    use.connect("notify::active", on_use)

    def gone(*_):
        if waiting["approval"]:
            waiting["approval"].cancel()
            waiting["approval"] = None
    page.connect("unrealize", gone)

    priv = Adw.ActionRow(title="What gets sent",
                         subtitle="Only to your own website: the subject, the first part of the text, the links and "
                                  "the sender's address of new Inbox mail. Never mail from people you've written to. "
                                  f"The link's password is kept in the {SECRET_STORE}, and you can Unlink at any time.")
    priv.set_subtitle_lines(4)
    s.add(priv)
    lim = Adw.ActionRow(title="Good to know",
                        subtitle="Shield only links websites, so the app reaches Shield through your website. The app "
                                 "teaches your website's Brain; your website shares what it blocks with Shield.")
    lim.set_subtitle_lines(4)
    s.add(lim)

    # trusted
    t = Adw.PreferencesGroup(title="Senders you said are fine")
    page.add(t)
    trusted = cfg.get("spam_trusted") or []
    tr = Adw.ActionRow(title=f"{len(trusted)} sender(s)",
                       subtitle=esc(", ".join(trusted[:6]) + ("…" if len(trusted) > 6 else "")) if trusted else
                       "Press “It's fine” or “Not junk” on a message to add its sender")
    if trusted:
        clr = Gtk.Button(label="Clear", valign=Gtk.Align.CENTER)
        clr.add_css_class("flat")

        def do_clear(*_):
            cfg.set("spam_trusted", [])
            app.service.spam.forget_people()
            tr.set_title("0 sender(s)")
            tr.set_subtitle("")
            clr.set_visible(False)
        clr.connect("clicked", do_clear)
        tr.add_suffix(clr)
    t.add(tr)
    return page
