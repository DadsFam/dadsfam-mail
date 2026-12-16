"""The Outbox on screen: mail that waits for its time or the internet, and mail that couldn't be sent."""
import time

from gi.repository import Gtk

from . import mime
from .times import sections as time_sections, when_words
from .widgets import Item, Page, ask, box, empty, icon, menu_button, roomy, spinner, text, tool


def state_words(row, online=True):
    """(what's happening, look) for one message in the Outbox."""
    now = time.time()
    state, at = row["state"], row["send_at"] or 0
    if state == "sending":
        return "Sending it now…", ""
    if state == "failed":
        return row["error"] or "The mail server didn't take it.", "bad"
    if state == "unsure":
        return row["error"] or "It may have gone out, but the connection broke at the last moment.", "warn"
    if at > now + 90:
        w = when_words(at)
        return f"Goes out {w if w.startswith(('today', 'tomorrow')) else 'on ' + w}", ""
    if row["kind"] == "network" or not online:
        return "Waiting for the internet. It goes by itself.", ""
    if row["kind"] == "later":
        return f"{row['error'] or 'The mail server is busy.'} I'll try again by myself.", "warn"
    return "Goes out in a moment", ""


class OutboxPage(Gtk.Box):
    def __init__(self, app, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        self.app, self.win = app, win
        self.cards = box(vertical=True, gap=10, margin_start=14, margin_end=14, margin_top=4, margin_bottom=14)
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.scroll.set_child(self.cards)
        self.append(self.scroll)
        self.nothing = Page("outbox", "Nothing waiting", "Mail you send passes through here. It's all gone out.", css="good", size=84)
        self.rest = roomy(self.nothing)
        self.append(self.rest)
        self._shown = None

    def fill(self):
        rows = self.app.service.outbox_rows()
        look = [(r["id"], state_words(r, self.app.service.online)) for r in rows]
        if look == self._shown:
            return
        self._shown = look
        empty(self.cards)
        self.scroll.set_visible(bool(rows))
        self.rest.set_visible(not rows)
        for r in rows:
            self.cards.append(self._card(r))

    def _card(self, r):
        words, look = state_words(r, self.app.service.online)
        account, n, svc = self.app.config.account(r["account"]), r["id"], self.app.service
        people = mime.names_of([tuple(p) for p in r["meta"].get("people") or []] or [("", a) for a in r["rcpts"]], 3)
        face = spinner(20) if r["state"] == "sending" else icon({"bad": "warning", "warn": "help"}.get(look, "clock"), 20,
                                                                 f"{look}-text" if look else "accent-text")
        face.set_valign(Gtk.Align.START)
        body = box(text(r["subject"] or "(no subject)", "strong", cut=True), text(f"To {people}", "small", cut=True),
                   text(words, ("small", f"{look}-text" if look else "dim"), wrap=True), vertical=True, gap=2, hexpand=True)
        if account and len(self.app.config.accounts) > 1:
            body.append(text(f"From {account.title}", ("small", "dim"), cut=True))
        buttons = box(gap=6, margin_top=8)
        if r["state"] != "sending":
            again = r["state"] in ("failed", "unsure")
            buttons.append(tool("send", "Send again" if again else "Send now", None, lambda: self._send(r), css=("solid" if again else "soft-button",)))
            buttons.append(tool("pencil", "Change it", "Open it to change something", lambda: self.reopen(n), css=("soft-button",)))
            buttons.append(menu_button("menu", "", "More", lambda: [
                [Item("Send it later", "clock", more=lambda: time_sections(lambda t: self._at(n, t), self.win, "Send later", "Send it then"))],
                [Item("Don't send it…", "trash", lambda: self._drop(r), danger=True)]], css=("flat", "icon-only")))
            body.append(buttons)
        card = box(face, body, gap=12, css="out-card")
        if look:
            card.add_css_class(look)
        return card

    def _send(self, r):
        if r["state"] == "unsure":
            ask(self.win, "Send it again?", "It may have arrived already. Then they get it twice.",
                [("no", "Wait", ""), ("go", "Send it again", "go")], lambda _a: self.app.service.send_now(r["id"]), start="no")
        else:
            self.app.service.send_now(r["id"])

    def _at(self, n, when):
        row = self.app.service.store.out(n)
        if row and self.app.store.update_out(n, only_state=row["state"], state="waiting", send_at=int(when), next_try=0, tries=0,
                                             error="", kind="", meta=dict(row["meta"], later=True)):
            self.app.service.emit("outbox")
            self.app.service.clock.ring()

    def reopen(self, n):
        """Out of the Outbox and back on your desk."""
        from .compose import ComposeWindow
        row = self.app.service.cancel_send(n)
        if row is None:
            self.win.toast("It's on its way already")
            return None
        w = ComposeWindow(self.app, again=row)
        w.present()
        return w

    def _drop(self, r):
        ask(self.win, "Don't send this message?", f"“{r['subject'] or 'No subject'}” is deleted and nobody gets it.",
            [("no", "Keep it", ""), ("go", "Delete it", "danger")],
            lambda _a: self.app.service.cancel_send(r["id"]) or self.win.toast("It's on its way already"), start="no")
