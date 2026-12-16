"""What you can do with messages. The main window and a message's own window share this.

A window that uses it has: app, toasts, reader, and
    keys_now()      the messages an action is about: [(account, folder, uid), ...]
    gone(keys)      called after messages left their folder
    open_key(key, from_list=True, again=False)
"""
import os
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from gi.repository import Adw, Gdk, GLib, Gtk

from . import folders as F
from . import mime
from .paths import CACHE_DIR
from .rules import is_blocked
from .search import Query
from .times import when_words
from .ui_util import open_path, open_uri
from .widgets import ask, box, text, toast, tool

DONE = {"archive": ("Archived", "{n} messages archived"), "trash": ("Moved to Trash", "{n} messages moved to Trash"),
        "junk": ("Moved to Junk", "{n} messages moved to Junk"), "inbox": ("Moved to the Inbox", "{n} messages moved to the Inbox"),
        "gone": ("Deleted for good", "{n} messages deleted for good")}


class Doing:
    def special(self, key):
        f = self.app.store.folder(key[0], key[1]) if key else None
        return (f["special"] if f else "") or ""

    def say_in(self):
        """The window where messages about this show (a message's own window closes after an action)."""
        return self

    def toast(self, words, button=None, run=None, timeout=5):
        w = self.say_in()
        return toast(w, words, button, run, timeout)

    def _undo_toast(self, words, undo, timeout=8):
        """One at a time: after five quick deletes you don't want to read five of these."""
        w = self.say_in()
        old = getattr(w, "_last_undo", None)
        if old is not None:
            old.dismiss()
        w._last_undo = toast(w, words, "Undo", undo, timeout, high=True)
        return w._last_undo

    # ------------------------------------------------------------ the one way in
    def do(self, what, *args, keys=None):
        """Carry out what a button, a key or a menu says."""
        fn = getattr(self, "act_" + what)
        keys = list(keys if keys is not None else self.keys_now())
        if not keys and what not in ("draft", "picture_settings"):
            return None
        return fn(keys, *args)

    # ------------------------------------------------------------ answering
    def _compose(self, mode):
        from .compose import ComposeWindow
        pm, key = self.reader.pm, self.reader.key
        if pm is None:
            return None
        w = ComposeWindow(self.app, mode=mode, original=pm, orig_key=key)
        w.present()
        return w

    def act_reply(self, _keys):
        return self._compose("reply")

    def act_reply_all(self, _keys):
        return self._compose("reply_all")

    def act_forward(self, _keys):
        return self._compose("forward")

    def act_draft(self, _keys):
        return self._compose("draft")

    def act_again(self, _keys):
        """Something you sent before, as the start of a new message."""
        return self._compose("again")

    # ------------------------------------------------------------ putting it somewhere else
    def _sent_off(self, ticket, keys, words=None):
        """After a move: the next message, and a moment to change your mind."""
        if not ticket:
            self.toast({"archive": "This is in the Archive already"}.get(ticket.what, "It's there already"))
            return ticket
        n = ticket.count
        one, many = DONE.get(ticket.what) or words
        self.gone(keys)
        if not n:                 # only drafts that never left this computer
            self.toast("Deleted")
            return ticket
        said = one if n == 1 else many.format(n=n)
        if ticket.what == "gone":
            self.toast(said)
        else:
            def undo():
                bad = []

                def back(_r, err):
                    if err and not bad:
                        bad.append(err)
                        self.toast(str(err))
                self.app.service.undo(ticket, back)
                self.toast("Brought back", timeout=3)
            self._undo_toast(said, undo)
        return ticket

    def act_archive(self, keys):
        return self._sent_off(self.app.service.archive(keys), keys)

    def act_delete(self, keys):
        svc = self.app.service
        for_good = [k for k in keys if k[2] > 0 and self.special(k) == "trash"]
        if not for_good:
            return self._sent_off(svc.delete(keys), keys)
        n = len(keys)
        return ask(self, "Delete this for good?" if n == 1 else f"Delete {n} messages for good?",
                   "You can't bring it back after that." if n == 1 else "You can't bring them back after that.",
                   [("no", "Keep it" if n == 1 else "Keep them", ""), ("go", "Delete for good", "danger")],
                   lambda _r: self._sent_off(svc.delete_for_good(keys), keys), start="no")

    def act_junk(self, keys):
        return self._sent_off(self.app.service.report_spam(keys), keys)

    def act_not_junk(self, keys):
        return self._sent_off(self.app.service.not_spam(keys), keys)

    def act_move(self, keys, dest):
        accounts = {k[0] for k in keys}
        if len(accounts) != 1:
            self.toast("Mail can only move to a folder of the same mailbox")
            return None
        name = F.name_of(self.app.store, keys[0][0], dest)
        return self._sent_off(self.app.service.move(keys, dest), keys, (f"Moved to {name}", "{n} messages moved to " + name))

    # ------------------------------------------------------------ reminders
    def act_later(self, keys, when):
        svc = self.app.service
        svc.remind(keys, when)
        self.gone(keys)
        said = when_words(when)
        self._undo_toast(f"It comes back {said if said.startswith(('today', 'tomorrow')) else 'on ' + said}",
                         lambda: (svc.stop_reminder(keys), self.toast("Brought back", timeout=3)))

    def act_bring_back(self, keys):
        self.app.service.stop_reminder(keys, back_on_top=True)
        self.gone(keys)
        self.toast("It's back in its folder")

    # ------------------------------------------------------------ marks
    def opened(self, keys, still):
        """A message was opened: it's read now, in a moment, or when you say so. still(): are you still looking at it?"""
        how = self.app.config.get("mark_read")

        def go():
            if still():
                self.app.service.mark(keys, "seen", True)
                self.marked(keys)
            return False
        if how == "soon":
            GLib.timeout_add(3000, go)
        elif how != "never":
            go()

    def act_read(self, keys):
        self.app.service.mark(keys, "seen", True)
        self.marked(keys)

    def act_unread(self, keys):
        """A conversation becomes unread through its newest message."""
        self.app.service.mark(self.newest(keys), "seen", False)
        self.marked(keys)

    def act_star(self, keys):
        self.app.service.mark(self.newest(keys), "flagged", True)
        self.marked(keys)

    def act_unstar(self, keys):
        self.app.service.mark(keys, "flagged", False)
        self.marked(keys)

    def newest(self, keys):
        return [self.reader.key] if self.reader.key in keys else keys[:1]

    def marked(self, keys):
        self.reader.refresh_buttons()

    # ------------------------------------------------------------ on paper, as a file, in its own window
    def act_print(self, _keys):
        if not self.reader.body.print_message(self):
            self.toast("Open a message first")

    def act_save(self, keys):
        from .saveas import Saver
        if self.reader.pm is not None and self.reader.key in keys:
            keys = [self.reader.key]             # the message you're reading, not its whole conversation
        self.saver = Saver(self, keys, self.reader.pm.raw if self.reader.pm is not None else None)
        self.saver.run()

    def act_own_window(self, _keys):
        from .msgwindow import MessageWindow
        w = MessageWindow(self.app, self.reader.key)
        w.present()
        return w

    def act_browser(self, _keys):
        """Windows: a fancy newsletter in the web browser (pictures from the internet still only when allowed)."""
        pm, b = self.reader.pm, self.reader.body
        path = os.path.join(tempfile.mkdtemp(prefix="view-", dir=CACHE_DIR), "message.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(mime.build_view_html(pm, False, b.allow_remote))
        open_path(path, self)

    def act_source(self, _keys):
        raw = self.reader.pm.raw if self.reader.pm is not None else None
        if raw:
            SourceWindow(self, raw).present()

    # ------------------------------------------------------------ links
    def follow(self, uri, pm=None, words=""):
        """A link somebody clicked in a message. words: what it says there, when the message view knows."""
        low = uri.lower()
        if low.startswith("mailto:"):
            self.write_to(uri)
            return
        if not low.startswith(("http://", "https://")):
            self.toast("DadsFam Mail doesn't open that kind of link")
            return
        said = [words] if words else []
        if pm is not None and pm.html:
            if getattr(self, "_links_of", None) is not pm:
                self._links_of, self._link_words = pm, mime.link_texts(pm.html)
            said += self._link_words.get(mime.plain_address(uri), [])
        warn = next(filter(None, (mime.link_warning(uri, w) for w in said or [""])), "")
        if not warn:
            open_uri(uri, self)
            return
        ask(self, "Careful: this link may be a trick", warn + "\n\nOnly open it if you trust who sent this.",
            [("no", "Don't open it", ""), ("open", "Open it anyway", "danger")], lambda _r: open_uri(uri, self), start="no")

    def write_to(self, uri):
        self.app.window.get().compose(mailto=uri)

    # ------------------------------------------------------------ this sender
    def act_safe(self, keys):
        self.app.service.mark_safe(*self.reader.key)
        self.reader.refresh_notes()
        self.toast("Good. I won't warn you about this sender again.")

    def act_trust_pictures(self, _keys):
        pm = self.reader.pm
        addr = (pm.from_addr if pm else "").lower()
        lst = list(self.app.config.get("trusted_senders") or [])
        if addr and addr not in lst:
            self.app.config.set("trusted_senders", lst + [addr])
            self.toast(f"Pictures from {pm.from_name} always show now")

    def act_picture_settings(self, _keys):
        self.app.window.get().settings("reading")

    def act_block(self, keys):
        pm, cfg, store = self.reader.pm, self.app.config, self.app.store
        if pm is None or not pm.from_addr or not keys:
            return
        addr = pm.from_addr.lower()
        dom = addr.rpartition("@")[2]
        everyone = dom in ("gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
                           "me.com", "aol.com", "gmx.com", "mweb.co.za", "telkomsa.net", "webmail.co.za", "vodamail.co.za")
        places = sorted({(k[0], "INBOX") for k in keys})

        def others(entry):
            return [k for k in ((r["account"], r["folder"], r["uid"]) for r in store.find(Query(f"from:{entry.lstrip('@')}"), places)
                                if is_blocked(r["from_addr"], [entry])) if k not in keys]
        more = others("@" + dom if not everyone else addr)
        too = Gtk.CheckButton(label="Also move their other mail in my Inbox", active=True, halign=Gtk.Align.CENTER) if more else None

        def go(answer):
            entry = addr if answer == "one" else "@" + dom
            before = list(cfg.get("blocked_senders") or [])
            if entry not in before:
                cfg.set("blocked_senders", before + [entry])
            going = list(keys) + (others(entry) if too is not None and too.get_active() else [])
            ticket = self.app.service.report_spam(going)
            self.gone(going)

            def undo():
                cfg.set("blocked_senders", [x for x in cfg.get("blocked_senders") or [] if x != entry or x in before])
                if ticket:
                    self.app.service.undo(ticket, lambda _r, err: err and self.toast(str(err)))
                self.toast("Not blocked any more", timeout=3)
            n = ticket.count if ticket else 0
            self._undo_toast(f"{entry} is blocked" + (f", {n} messages moved to Junk" if n > 1 else ""), undo, timeout=10)
        answers = [("no", "Cancel", "")]
        if not everyone:
            answers.append(("all", f"Block everybody at {dom}", "danger"))
        answers.append(("one", "Block this sender", "danger"))
        return ask(self, f"Block {pm.from_name}?", f"From now on mail from {addr} goes straight to Junk. This message moves there too.",
                   answers, go, start="no", extra=too)

    def act_rule(self, _keys):
        from . import rules as R
        from .rules_ui import RuleDialog
        pm, key = self.reader.pm, self.reader.key
        if pm is None:
            return None
        rule = R.new_rule()
        rule["name"] = f"Mail from {pm.from_name or pm.from_addr}"
        rule["conditions"] = [{"field": "from", "op": "contains", "value": (pm.from_addr or "").lower()}]
        rule["account"] = ""
        d = RuleDialog(self.app, rule, new=True, sample=(key, pm))
        d.present(self)
        return d

    def act_from_them(self, _keys):
        if self.reader.pm is not None:
            self.app.window.get().look_for(f"from:{self.reader.pm.from_addr}")

    # ------------------------------------------------------------ newsletters
    def act_unsubscribe(self, keys):
        pm, key = self.reader.pm, self.reader.key
        how = pm.unsubscribe() if pm is not None else None
        if not how:
            return
        who = pm.from_name
        if how[0] == "web":
            ask(self, f"Stop mail from {who}?", "They want you to do this on their website. It opens in your browser.",
                [("no", "Cancel", ""), ("go", "Open their page", "go")], lambda _r: self.follow(how[1]), start="go")
            return

        def go(_r):
            if how[0] == "mail":
                account = self.app.config.account(key[0])
                msg, to = mime.build_message(account, mime.addresses(how[1])[:1], [], [], how[2], how[3], [])
                self.app.service.queue_send(account, msg, to, at=0)
                self.toast(f"Asked {who} to stop. It can take a few days.")
                return
            self.app.service.helper.submit(lambda: one_click(how[1]), answered, prio=2)

        def answered(ok, err):
            if ok and not err:
                self.toast(f"Asked {who} to stop. It can take a few days.")
            else:
                ask(self, "That didn't work", f"The website of {who} didn't answer the way it should. You can try on their page.",
                    [("no", "Leave it", ""), ("go", "Open their page", "go")], lambda _r: self.follow(how[1]), start="go")
        ask(self, f"Stop mail from {who}?", f"DadsFam Mail asks {who} to take you off their list. It can take them a few days.",
            [("no", "Cancel", ""), ("go", "Stop this mail", "go")], go, start="go")

    # ------------------------------------------------------------ invitations
    def act_calendar(self, _keys, _inv):
        from .files import temp_copy
        pm = self.reader.pm
        data = pm.calendar.encode() if pm.calendar else next(
            (a.data for a in pm.attachments if a.filename.lower().endswith(".ics") or a.content_type == "text/calendar"), b"")
        open_path(temp_copy("Invitation.ics", data), self)

    def act_answer_invite(self, _keys, inv, what):
        from . import invites
        svc, cfg, key = self.app.service, self.app.config, self.reader.key
        account = cfg.account(key[0])
        mine = cfg.my_addresses()
        as_who = next((a for _n, a, _s in inv.guests if a.lower() in mine), None)
        msg, to = invites.answer(inv, account, what, as_who)
        n = svc.queue_send(account, msg, to)
        name, old = f"{inv.uid}/{inv.seq}", dict(cfg.get("invite_answers") or {})
        new = dict(list(old.items())[-200:])
        new[name] = what
        cfg.set("invite_answers", new)
        self.reader.refresh_notes()
        host = inv.host[0] or inv.host[1]

        def undo():
            if svc.cancel_send(n):
                cfg.set("invite_answers", old)
                self.reader.refresh_notes()
                self.toast("Nothing was sent")
            else:
                self.toast("Your answer is on its way already. You can pick another one.")
        self._undo_toast({"yes": f"Telling {host} you'll be there", "maybe": f"Telling {host} you might be there",
                          "no": f"Telling {host} you can't make it"}[what], undo)


def one_click(url):
    """Press the sender's own "unsubscribe" button for you (RFC 8058). Never follows them somewhere else."""
    class Stay(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_a, **_k):
            return None
    req = urllib.request.Request(url, data=b"List-Unsubscribe=One-Click", method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "DadsFam Mail"})
    try:
        with urllib.request.build_opener(Stay()).open(req, timeout=25) as r:
            return 200 <= r.status < 300
    except (urllib.error.URLError, OSError, ValueError) as e:
        print("unsubscribe:", type(e).__name__)
        return False


class SourceWindow(Adw.Window):
    """The message exactly as it travelled, for the curious and for helpdesks."""

    def __init__(self, parent, raw):
        super().__init__(title="The raw message", default_width=780, default_height=640, transient_for=parent)
        words = raw.decode("utf-8", "replace")

        def copy():
            Gdk.Display.get_default().get_clipboard().set(words)
            toast(self, "Copied")
        bar = Adw.HeaderBar()
        bar.pack_start(tool("copy", "Copy all", "Copy everything", copy))
        view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.CHAR, left_margin=14, right_margin=14,
                            top_margin=12, bottom_margin=12)
        view.add_css_class("native-editor")
        view.get_buffer().set_text(words[:2_000_000])
        sc = Gtk.ScrolledWindow(vexpand=True)
        sc.set_child(view)
        sheet = box(sc, vertical=True, css="sheet", margin_start=10, margin_end=10, margin_bottom=10)
        sheet.set_overflow(Gtk.Overflow.HIDDEN)
        tv = Adw.ToolbarView(content=box(text("This is what mail servers and helpdesks look at.", ("dim", "small"), xalign=0.5),
                                         sheet, vertical=True, gap=8))
        tv.add_top_bar(bar)
        self.toasts = Adw.ToastOverlay(child=tv)
        self.set_content(self.toasts)
        GLib.idle_add(lambda: (view.grab_focus(), False)[1])
