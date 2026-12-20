"""Reading a message: the big buttons, the rest of the conversation, who it's from, its files and its text."""
import json
from datetime import datetime

from gi.repository import GLib, Gtk

from . import files, invites, mime
from .bodyview import HAVE_WEBKIT, BodyView
from .folders import FolderPicker
from .logo import AnimatedLogo
from .times import DAYS, sections as time_sections, when_words
from .ui_util import long_date
from .widgets import (Avatar, Item, Note, Page, ToolRow, WrapBox, box, empty, icon, line, menu_button, picture_button,
                      restyle, roomy, slide, spinner, text, tool)

SHOW_FOLDS = 2          # this many messages of the conversation on each side; the rest behind a button


def message_when(ts):
    """14:32 · Yesterday, 14:32 · Tue 15 Dec, 14:32 · 3 Jan 2025, 14:32"""
    t, now = datetime.fromtimestamp(ts or 0), datetime.now()
    days = (now.date() - t.date()).days
    clock = t.strftime("%H:%M")
    if days == 0:
        return f"Today, {clock}"
    if days == 1:
        return f"Yesterday, {clock}"
    if t.year == now.year:
        return f"{DAYS[t.weekday()][:3]} {t.day} {t.strftime('%b')}, {clock}"
    return f"{t.day} {t.strftime('%b %Y')}, {clock}"


def to_words(people, mine):
    """To you, Thandi and 2 others"""
    if not people:
        return "Sent without naming anybody"
    others = [p for p in people if p[1].lower() not in mine]
    you = [("you", "you")] if len(others) < len(people) else []
    return "To " + mime.names_of(you + others, 2)


def tile_button(picture, words, run, danger=False):
    """A big button for a page with few things on it."""
    b = Gtk.Button()
    b.add_css_class("tile-button")
    if danger:
        b.add_css_class("danger")
    b.set_child(box(icon(picture, 24), text(words, "strong", xalign=0.5), vertical=True, gap=7, halign=Gtk.Align.CENTER))
    b.connect("clicked", lambda *_: run())
    return b


class Fold(Gtk.Button):
    """Another message of the conversation, folded to one line."""

    def __init__(self, row, open_it):
        super().__init__(tooltip_text="Show this message")
        self.add_css_class("fold")
        dot = box(css="new-dot", valign=Gtk.Align.CENTER)
        if not row["seen"]:
            dot.add_css_class("on")
        who = text(row["from_name"] or row["from_addr"] or "Unknown sender", "who", cut=True)
        who.set_max_width_chars(22)
        inner = box(dot, Avatar(28, row["from_name"], row["from_addr"]), who,
                    text(" ".join((row["snippet"] or row["subject"] or "").split()), ("dim", "small"), cut=True, expand=True), gap=9)
        if row["attach"]:
            inner.append(icon("paperclip", 14, "dim"))
        inner.append(text(message_when(row["date"]), ("dim", "small")))
        self.set_child(inner)
        self.connect("clicked", lambda *_: open_it((row["account"], row["folder"], row["uid"])))


class Folds(Gtk.Box):
    """The messages above or below the open one."""

    def __init__(self, older, open_it):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.older, self._open = older, open_it
        self.list = box(vertical=True, css="folds")
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                         max_content_height=190)
        self.scroll.set_child(self.list)
        self.append(self.scroll)
        self.set_visible(False)

    def show_rows(self, rows, every=False):
        empty(self.list)
        self.set_visible(bool(rows))
        if not rows:
            return
        near = rows if every or len(rows) <= SHOW_FOLDS + 1 else (rows[-SHOW_FOLDS:] if self.older else rows[:SHOW_FOLDS])
        hidden = len(rows) - len(near)
        more = None
        if hidden:
            new = sum(1 for r in rows if r not in near and not r["seen"])
            more = Gtk.Button(halign=Gtk.Align.START)
            more.add_css_class("fold-more")
            words = f"{hidden} {'earlier' if self.older else 'later'} messages" + (f", {new} unread" if new else "")
            more.set_child(box(icon("layers", 16), text(words), gap=9))
            more.connect("clicked", lambda *_: self.show_rows(rows, every=True))
        if more and self.older:
            self.list.append(more)
        for r in near:
            self.list.append(Fold(r, self._open))
        if more and not self.older:
            self.list.append(more)
        if self.older:
            GLib.idle_add(self._to_end)

    def _to_end(self):
        adj = self.scroll.get_vadjustment()
        adj.set_value(adj.get_upper())
        return False


class Reader(Gtk.Box):
    """owner: the window this is in. It does what the buttons say (see doing.py)."""

    def __init__(self, app, owner, own_window=False):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.app, self.owner, self.own_window = app, owner, own_window
        self.key = self.pm = self.row = None
        self.rows = []                  # the whole conversation, oldest first
        self._wait = 0
        self._invite = None
        self._no_pictures_note = set()
        self.doubt = False              # the sender checks say this mail's From may be fake

        self.bar = self._toolbar()
        self.append(self.bar)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120, vexpand=True, vhomogeneous=False)
        self.append(self.stack)
        self.logo = AnimatedLogo(size=92, glow=True)
        self.nothing = Page(title="Nothing open", words="Pick a message on the left to read it here.", top=self.logo)
        self.stack.add_named(roomy(self.nothing), "empty")
        self.stack.add_named(roomy(self._several_page()), "several")
        self.stack.add_named(self._message_page(), "message")
        self.clear()
        GLib.timeout_add(1200, self.body.warm_up)

    # ------------------------------------------------------------ the big buttons
    def _toolbar(self):
        o, bar = self.owner, ToolRow()

        def add(picture, words, tip, name, rank, css=("flat",), menu=None):
            b = tool(picture, words, tip, lambda: o.do(name), css, stacked=True)
            bar.add(b, rank, lambda: Item(b.face.words.get_label(), b.picture, lambda: o.do(b.what), enabled=b.get_sensitive(),
                                          danger="danger" in css, more=menu))
            b.what, b.picture = name, picture
            return b
        self.b_back = bar.add(tool("back", "Back", "Back to the list (Alt+Left)", None, stacked=True))      # (the window decides)
        self.b_back.set_visible(False)
        self.b_draft = add("pencil", "Keep writing", "Open this draft to finish it", "draft", 0, ("solid",))
        self.b_reply = add("reply", "Reply", "Answer the sender (Ctrl+R)", "reply", 0)
        self.b_all = add("reply-all", "Reply all", "Answer everybody (Ctrl+Shift+R)", "reply_all", 6)
        self.b_forward = add("pass-on", "Forward", "Send it on to somebody else (Ctrl+L)", "forward", 3)
        bar.add(line())
        self.b_archive = add("archive", "Archive", "Put it away in the Archive (A)", "archive", 2)
        self.b_delete = add("trash", "Delete", "Move it to Trash (Delete)", "delete", 0, ("flat", "danger"))
        self.b_junk = add("block", "Junk", "It's junk or a scam: move it to Junk and learn from it (!)", "junk", 5)
        self.b_move = menu_button("folder-move", "Move", "Move it to another folder", self._move_menu, stacked=True)
        bar.add(self.b_move, 4, lambda: Item("Move to a folder", "folder-move", more=lambda: self._move_menu(),
                                             enabled=self.b_move.get_sensitive()))
        bar.add(line())
        self.b_unread = add("mail", "Unread", "Mark it as unread (U)", "unread", 7)
        self.b_star = add("star", "Star", "Star it, so it's easy to find (S)", "star", 9)
        self.b_later = menu_button("alarm", "Later", "Put it away now and bring it back when you choose", self._later_menu, stacked=True)
        bar.add(self.b_later, 8, lambda: Item("Remind me later", "alarm", more=self._later_menu))
        self.b_more = menu_button("menu", "More", "More you can do with it", self._more_menu, stacked=True)
        bar.add(self.b_more)
        return bar

    def _account(self):
        return self.key[0] if self.key else None

    def _move_menu(self):
        keys = self.owner.keys_now()
        if not keys:
            return []
        aid, paths = keys[0][0], {k[1] for k in keys}

        def new():
            self.owner.make_folder(aid, then=lambda path: self.owner.do("move", path, keys=keys))
        return FolderPicker(self.app.store, aid, lambda path: self.owner.do("move", path, keys=keys),
                            exclude=paths if len(paths) == 1 else (), new=new)

    def _later_menu(self):
        keys = self.owner.keys_now()
        return [["Bring it back to me"]] + time_sections(lambda t: self.owner.do("later", t, keys=keys), self.owner,
                                                         "Remind me", "Remind me then") if keys else []

    def _more_menu(self):
        o, pm = self.owner, self.pm
        have = pm is not None
        first = self.bar.moved()
        mine = have and (o.special(self.key) == "sent" or (pm.from_addr or "").lower() in o.app.config.my_addresses())
        second = [Item("Use it again", "copy", lambda: o.do("again"), under="A new message with the same words and files") if mine else None,
                  None if self.own_window else Item("Open in its own window", "split", lambda: o.do("own_window")),
                  Item("Find words in it", "page-search", lambda: self.find(), keys="Ctrl+Shift+F" if not self.own_window else "Ctrl+F",
                       enabled=have),
                  Item("Print…", "print", lambda: o.do("print"), keys="Ctrl+P", enabled=have),
                  Item("Save as a file…", "save", lambda: o.do("save"), keys="Ctrl+S")]
        if not HAVE_WEBKIT and have and pm.html:
            second.insert(2, Item("Open in your web browser", "globe", lambda: o.do("browser")))
        who = pm.from_name if have else "this sender"
        third = [Item("Make a rule for mail like this…", "filter", lambda: o.do("rule"), enabled=have),
                 Item("Find all mail from them", "search", lambda: o.do("from_them"), enabled=have) if not self.own_window else None,
                 Item("Block this sender…", "person-off", lambda: o.do("block"), danger=True, enabled=have, under=who if have else "")]
        fourth = [Item("Show the raw message", "code", lambda: o.do("source"), enabled=have)]
        return [first, second, third, fourth]

    # ------------------------------------------------------------ several picked
    def _several_page(self):
        o = self.owner
        self.several = Page("check-double", "", "What would you like to do with them?", css=())
        tiles = WrapBox(gap=10, row_gap=10, centre=True, halign=Gtk.Align.CENTER, margin_top=14)
        self.tiles = {}
        for name, picture, words, danger in (("archive", "archive", "Archive", False), ("delete", "trash", "Delete", True),
                                             ("junk", "block", "Junk", True), ("read", "mail-open", "Mark as read", False),
                                             ("unread", "mail", "Mark as unread", False), ("star", "star", "Star", False),
                                             ("save", "save", "Save as files", False)):
            self.tiles[name] = tile_button(picture, words, lambda n=name: o.do(n), danger)
            tiles.append(self.tiles[name])
        mv = Gtk.MenuButton()
        mv.add_css_class("tile-menu")
        mv.set_child(box(icon("folder-move", 24), text("Move", "strong", xalign=0.5), vertical=True, gap=7, halign=Gtk.Align.CENTER))

        def fill(b):
            from .widgets import Menu
            b.set_popover(Menu(self._move_menu()))
        mv.set_create_popup_func(fill)
        self.tiles["move"] = mv
        tiles.append(mv)
        self.several.insert_child_after(tiles, self.several.words)
        self.several.say("", self.several.words.get_label(),
                         buttons=[tool("close", "Stop picking", "Escape", lambda: o.stop_picking(), css=("flat",))])
        return self.several

    def show_several(self, n_rows, keys):
        self._stop_wait()
        self.key = self.pm = self.row = None
        self.body.clear()
        self.bar.set_visible(False)
        n = len(keys)
        what = f"{n_rows} conversation{'s' if n_rows != 1 else ''}" if n != n_rows else f"{n} message{'s' if n != 1 else ''}"
        self.several.say(f"{what} picked" if n_rows else "Pick the messages you want",
                         ("What would you like to do with them?" if n == n_rows else f"{n} messages in all. What would you like to do?")
                         if n_rows else "Click the round boxes in the list. Or press Ctrl+A for all of them.")
        in_junk = bool(keys) and all(self.owner.special(k) == "junk" for k in keys)
        for name, w in self.tiles.items():
            w.set_sensitive(bool(keys))
        self.tiles["move"].set_visible(len({k[0] for k in keys}) <= 1)
        self.tiles["junk"].set_visible(not in_junk)
        self.stack.set_visible_child_name("several")

    # ------------------------------------------------------------ the page with a message
    def _message_page(self):
        page = box(vertical=True)
        self.subject = text(css="subject", wrap=True, select=True, expand=True)
        self.subject.set_lines(3)
        self.subject.set_ellipsize(3)
        self.count = text(css="badge")
        self.count.set_valign(Gtk.Align.CENTER)
        top = box(self.subject, self.count, gap=10, margin_start=20, margin_end=20, margin_top=10, margin_bottom=4)
        page.append(top)
        self.above = Folds(True, self._open_other)
        page.append(self.above)

        self.avatar = Avatar(44)
        self.from_name = text(css="from-name", cut=True, select=True)
        self.badge = box(gap=4, css="badge", valign=Gtk.Align.CENTER)
        self.badge.picture = icon("shield-check", 13)
        self.badge.words = text()
        self.badge.append(self.badge.picture)
        self.badge.append(self.badge.words)
        self.to_button = Gtk.Button(tooltip_text="Show all names, addresses and the exact time", halign=Gtk.Align.START)
        self.to_button.add_css_class("to-line")
        self.to_button.add_css_class("link-like")
        self.to_button.add_css_class("quiet-link")
        self.to_text = text(cut=True)
        self.to_arrow = icon("chevron-down", 12)
        self.to_button.set_child(box(self.to_text, self.to_arrow, gap=5))
        self.to_button.connect("clicked", lambda *_: self._toggle_details())
        self.stop_button = tool("bell-off", "Unsubscribe", "Ask them to stop sending you this", lambda: self.owner.do("unsubscribe"),
                                css=("link-like",), size=14)
        self.stop_button.set_valign(Gtk.Align.CENTER)
        self.when = text(css=("dim", "small"), xalign=1)
        self.when.set_valign(Gtk.Align.CENTER)
        self.when.set_hexpand(True)
        head = box(self.avatar,
                   box(box(self.from_name, self.badge, self.when, gap=9),
                       box(self.to_button, self.stop_button, gap=6), vertical=True, gap=1, hexpand=True,
                       valign=Gtk.Align.CENTER), gap=12, css="msg-head")
        page.append(head)
        self.details = Gtk.Grid(column_spacing=14, row_spacing=3, margin_start=76, margin_end=20, margin_bottom=10)
        self.details_slide = slide(self.details)
        page.append(self.details_slide)

        self.notes = box(vertical=True, gap=8, margin_start=16, margin_end=16, margin_bottom=8)
        page.append(self.notes)
        self.files = WrapBox(gap=8, row_gap=8, margin_start=16, margin_end=16, margin_bottom=10)
        self.files_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                               max_content_height=136)
        self.files_scroll.set_child(self.files)
        page.append(self.files_scroll)
        page.append(self._find_bar())

        self.body = BodyView()
        self.body.connect("link", lambda b, uri: self.owner.follow(uri, self.pm, b.link_words))
        self.body.connect("found", self._found)
        self.space = Gtk.Stack(vexpand=True, vhomogeneous=False, margin_start=8, margin_end=8, margin_bottom=8)
        self.space.add_named(self.body, "body")
        self.waiting = text("Getting the message…", "dim", xalign=0.5)
        self.space.add_named(box(spinner(30), self.waiting, vertical=True, gap=12, valign=Gtk.Align.CENTER,
                                 halign=Gtk.Align.CENTER), "wait")
        self.trouble = Page("cloud-off", "", "", css="warn", size=80)
        self.space.add_named(roomy(self.trouble), "error")
        page.append(self.space)
        self.below = Folds(False, self._open_other)
        self.below.set_margin_bottom(6)
        page.append(self.below)
        return page

    def _open_other(self, key):
        self.owner.open_key(key, from_list=False)

    def _toggle_details(self):
        show = not self.details_slide.get_reveal_child()
        self.details_slide.set_reveal_child(show)
        self.to_arrow.set_from_icon_name(f"dfm-chevron-{'up' if show else 'down'}-symbolic")

    # ------------------------------------------------------------ words in this message
    def _find_bar(self):
        self.find_entry = Gtk.SearchEntry(placeholder_text="Find in this message", width_chars=7, max_width_chars=30)
        self.find_said = text(css=("dim", "small"))
        self.find_entry.connect("search-changed", lambda e: self.body.find(e.get_text()))
        self.find_entry.connect("activate", lambda e: self.body.find(e.get_text(), again=True))
        self.find_entry.connect("next-match", lambda e: self.body.find(e.get_text(), again=True))
        self.find_entry.connect("previous-match", lambda e: self.body.find(e.get_text(), False, again=True))
        self.find_entry.connect("stop-search", lambda *_: self.stop_finding())
        row = box(self.find_entry,
                  picture_button("chevron-up", "The one before", lambda: self.body.find(self.find_entry.get_text(), False, again=True)),
                  picture_button("chevron-down", "The next one", lambda: self.body.find(self.find_entry.get_text(), again=True)),
                  self.find_said, box(hexpand=True), picture_button("close", "Stop finding", self.stop_finding), gap=4, css="find-bar",
                  margin_start=12, margin_end=12)
        self.find_slide = slide(row)
        return self.find_slide

    def find(self):
        if self.pm is None:
            return
        self.find_slide.set_reveal_child(True)
        self.find_entry.grab_focus()
        self.find_entry.select_region(0, -1)
        if self.find_entry.get_text():
            self.body.find(self.find_entry.get_text())

    def stop_finding(self):
        if self.find_slide.get_reveal_child():
            self.find_slide.set_reveal_child(False)
            self.body.find_clear()
            self.find_said.set_label("")
            return True
        return False

    def _found(self, _b, at, n):
        if self.find_entry.get_text():
            self.find_said.set_label("Not in this message" if not n else (f"{at} of {n}" if at else f"{n} found"))

    # ------------------------------------------------------------ showing
    def clear(self):
        self._stop_wait()
        was = self.key is not None
        self.key = self.pm = self.row = self._invite = None
        self.rows = []
        self.bar.set_visible(False)
        if was:
            self.body.clear()
        self.stack.set_visible_child_name("empty")

    def _stop_wait(self):
        if self._wait:
            GLib.source_remove(self._wait)
            self._wait = 0

    def expect(self, key, row, rows):
        """This message is coming: what the list knows about it shows straight away."""
        self._stop_wait()
        self.key, self.pm, self.row, self._invite = key, None, row or {}, None
        self.rows = rows or []
        r = self.row
        self.stop_finding()
        self.subject.set_label(r.get("subject") or "(no subject)")
        self.count.set_visible(len(self.rows) > 1)
        self.count.set_label(f"{len(self.rows)} messages")
        self._show_folds()
        self._who(r.get("from_name") or "", r.get("from_addr") or "", mime.addresses(r.get("to_addrs")) + mime.addresses(r.get("cc_addrs")),
                  r.get("date") or 0)
        self.badge.set_visible(False)
        self.stop_button.set_visible(False)
        self.details_slide.set_reveal_child(False)
        self.to_arrow.set_from_icon_name("dfm-chevron-down-symbolic")
        empty(self.notes)
        self.notes.set_visible(False)
        self.files_scroll.set_visible(False)
        self.bar.set_visible(True)
        self.refresh_buttons()
        self.stack.set_visible_child_name("message")
        # most messages are here in a blink; only say "getting it" when it takes a moment
        self._wait = GLib.timeout_add(160, self._say_wait)

    def _say_wait(self):
        self._wait = 0
        self.waiting.set_label("Getting the message…")
        self.space.set_visible_child_name("wait")
        return False

    def progress(self, key, so_far, total):
        if key == self.key and self.pm is None and total > 400_000:
            self.waiting.set_label(f"Getting the message… {mime.human_size(so_far)} of {mime.human_size(total)}")

    def failed(self, key, error):
        if key != self.key:
            return
        self._stop_wait()
        gone = getattr(error, "kind", "") == "gone"
        self.trouble.say("This message is gone" if gone else "Couldn't get this message", str(error),
                         picture="mail-off" if gone else "cloud-off",
                         buttons=[] if gone else [tool("reload", "Try again", None, lambda: self.owner.open_key(key, again=True),
                                                       css=("soft-button",))])
        self.space.set_visible_child_name("error")

    def show(self, key, pm):
        if key != self.key:
            return
        self._stop_wait()
        self.pm = pm
        self.row = self.app.store.message(*key) or self.row or {}
        self.subject.set_label(pm.subject)
        self._who(pm.from_name, pm.from_addr, pm.to + pm.cc, pm.date)
        self._fill_details(pm)
        self._sender_check(pm)
        self._fill_notes()
        self._fill_files()
        allow = self.app.config.get("remote_images") == "always" or self._trusted(pm)
        self.body.show_message(pm, allow and self.owner.special(key) != "junk")
        self.space.set_visible_child_name("body")
        self.refresh_buttons()

    def look_changed(self):
        self.body.again()

    def _mine(self):
        return self.app.config.my_addresses()

    def _who(self, name, addr, people, date):
        self.avatar.set_person(name, addr)
        self.from_name.set_label(name or addr or "Unknown sender")
        self.from_name.set_tooltip_text(addr or None)
        words = to_words(people, self._mine())
        self.to_text.set_label(words)
        self.to_text.set_width_chars(min(len(words), 12))          # “To you” is never cut short
        self.when.set_label(message_when(date))
        self.when.set_tooltip_text(long_date(date))

    def _fill_details(self, pm):
        empty(self.details)
        rows = [("From", mime.fmt_addresses(pm.from_)), ("To", mime.fmt_addresses(pm.to)), ("Cc", mime.fmt_addresses(pm.cc)),
                ("Bcc", mime.fmt_addresses(pm.bcc)), ("Sent", long_date(pm.date))]
        if pm.reply_to and [a.lower() for _n, a in pm.reply_to] != [a.lower() for _n, a in pm.from_]:
            rows.append(("Replies go to", mime.fmt_addresses(pm.reply_to)))
        n = 0
        for k, v in rows:
            if v:
                what = text(k, ("dim", "small"))
                what.set_valign(Gtk.Align.START)
                self.details.attach(what, 0, n, 1, 1)
                self.details.attach(text(v, "small", wrap=True, select=True, expand=True), 1, n, 1, 1)
                n += 1

    def _show_folds(self):
        at = next((i for i, r in enumerate(self.rows) if (r["account"], r["folder"], r["uid"]) == self.key), None)
        if at is None:
            self.above.show_rows([])
            self.below.show_rows([])
            return
        self.above.show_rows(self.rows[:at])
        self.below.show_rows(self.rows[at + 1:])

    def update_conversation(self, rows):
        """Something in the conversation changed (a new answer came, or one was read)."""
        def look(rs):
            return [(r["account"], r["folder"], r["uid"], r["seen"], r["attach"]) for r in rs]
        if look(rows) != look(self.rows):
            self.rows = rows
            self.count.set_visible(len(rows) > 1)
            self.count.set_label(f"{len(rows)} messages")
            self._show_folds()

    def refresh_buttons(self):
        """Unread, Star, Junk and Keep writing follow the message's state."""
        if self.key is None:
            return
        r = self.app.store.message(*self.key) or self.row or {}
        special = self.owner.special(self.key)
        draft = special == "drafts"
        self.b_draft.set_visible(draft)
        for b in (self.b_reply, self.b_all, self.b_forward, self.b_later, self.b_junk):
            b.set_visible(not draft)
        self.b_later.set_visible(not draft and special != "sent")
        self.b_junk.set_visible(not draft and special != "sent")
        have = self.pm is not None
        for b in (self.b_draft, self.b_reply, self.b_forward):
            b.set_sensitive(have)
        others = {a.lower() for _n, a in (self.pm.to + self.pm.cc if have else ())} - self._mine()
        others -= {(self.pm.from_addr if have else "").lower()}
        self.b_all.set_sensitive(have and bool(others))

        def set_to(b, picture, words, tip, what):
            if b.what != what:
                b.what, b.picture = what, picture
                restyle(b, picture, words, tip)
        if special == "junk":
            set_to(self.b_junk, "check-circle", "Not junk", "It's real mail: move it back to the Inbox", "not_junk")
        else:
            set_to(self.b_junk, "block", "Junk", "It's junk or a scam: move it to Junk and learn from it (!)", "junk")
        if r.get("seen", 1):
            set_to(self.b_unread, "mail", "Unread", "Mark it as unread (U)", "unread")
        else:
            set_to(self.b_unread, "mail-open", "Read", "Mark it as read (Shift+I)", "read")
        if r.get("flagged"):
            set_to(self.b_star, "star-solid", "Starred", "Take the star off (S)", "unstar")
        else:
            set_to(self.b_star, "star", "Star", "Star it, so it's easy to find (S)", "star")
        self.b_archive.set_sensitive(special not in ("archive", "all"))
        self.b_delete.set_tooltip_text("Delete it for good" if special == "trash" else "Move it to Trash (Delete)")

    # ------------------------------------------------------------ is it really from them?
    def _trusted(self, pm):
        """A sender whose pictures always show, unless this mail only pretends to come from them."""
        return (pm.from_addr or "").lower() in (self.app.config.get("trusted_senders") or []) and not self.doubt

    def _sender_check(self, pm):
        from . import spam
        try:
            sig = spam.header_signals(pm.msg, pm.from_name, pm.from_addr)
        except Exception as e:
            print("sender check:", e)
            sig = {}
        # (anybody can write a trusted sender's address on a mail: when the checks say it's fake, it isn't trusted)
        self.doubt = bool(sig.get("spoof")) or sig.get("auth") == "fail"
        b, dom = self.badge, (pm.from_addr or "").rpartition("@")[2]
        if sig.get("spoof"):
            look = ("bad", "shield-alert", "Be careful", sig["spoof"])
        elif sig.get("auth") == "pass" and self.app.service.spam.server_writes(self.key[0], sig.get("by")):
            look = ("good", "shield-check", "Verified", f"Your mail server checked that this really came from {dom}.")
        elif sig.get("auth") == "fail":
            look = ("warn", "shield-alert", "Not verified", f"This says it's from {dom}, but {dom}'s checks failed, so it may be "
                    "fake. Be careful with its links and files.")
        else:
            b.set_visible(False)
            return
        for c in ("good", "warn", "bad"):
            b.remove_css_class(c)
        b.add_css_class(look[0])
        b.picture.set_from_icon_name(f"dfm-{look[1]}-symbolic")
        b.words.set_label(look[2])
        b.set_tooltip_text(look[3])
        b.set_visible(True)

    # ------------------------------------------------------------ the coloured strips
    def _fill_notes(self):
        empty(self.notes)
        pm, key, r = self.pm, self.key, self.row or {}
        special = self.owner.special(key)
        junk = special == "junk"
        v = {}
        try:
            v = json.loads(r.get("spam") or "{}") or {}
        except ValueError:
            pass
        flagged = not junk and v.get("label") in ("spam", "suspect") and v.get("taught") != "ham"
        if flagged:
            bad = v["label"] == "spam"
            why = "\n".join("• " + w for w in v.get("why") or [])
            self.notes.append(Note("shield-alert", "bad" if bad else "warn",
                                   "This looks like junk or a scam. Don't click its links and don't answer."
                                   if bad else "Be careful with this one: something about it isn't right.", why,
                                   [tool("block", "Junk", "Move it to Junk", lambda: self.owner.do("junk"), css=("danger-solid",)),
                                    tool("check", "It's fine", "Don't warn me about this sender again",
                                         lambda: self.owner.do("safe"), css=("soft-button",))]))
        elif r.get("woke"):
            self.notes.append(Note("alarm", "info", "You asked to be reminded of this"))
        back = next((t for t, m in self.app.store.reminders() if (m["account"], m["folder"], m["uid"]) == key), None)
        if back:
            said = when_words(back)
            self.notes.append(Note("alarm", "info", f"This comes back {said if said.startswith(('today', 'tomorrow')) else 'on ' + said}", "",
                                   [tool(None, "Bring it back now", None, lambda: self.owner.do("bring_back"), css=("soft-button",))]))
        if not flagged and not junk:
            self._invitation(pm)
        self.stop_button.set_visible(not flagged and not junk and bool(pm.unsubscribe()))
        if pm.html and mime.has_remote_content(pm.html) and not (
                self.app.config.get("remote_images") == "always" or self._trusted(pm)):
            self._pictures_note(junk)
        self.notes.set_visible(self.notes.get_first_child() is not None)

    def _pictures_note(self, junk):
        pm = self.pm
        note = None

        def show(always=False):
            self.body.show_message(pm, True)
            self.notes.remove(note)
            self.notes.set_visible(self.notes.get_first_child() is not None)
            if always:
                self.owner.do("trust_pictures")
        buttons = [tool("image", "Show pictures", None, show, css=("soft-button",))]
        if not junk and pm.from_addr:
            buttons.append(menu_button(None, "", "More about pictures", lambda: [[
                Item(f"Always show pictures from {pm.from_name}", "check", lambda: show(True)),
                Item("Always show all pictures…", "settings", lambda: self.owner.do("picture_settings"))]],
                css=("flat", "icon-only"), arrow=True, width=300))
        note = Note("image", "", "", "Pictures are off, so the sender can't see that you opened this.", buttons)
        self.notes.append(note)

    def _invitation(self, pm):
        inv = self._invite = invites.find(pm)
        if inv is None:
            return
        when = inv.when()
        words = "\n".join(x for x in (f"{when}{f' ({inv.repeats.lower()})' if inv.repeats else ''}", inv.place,
                                      f"From {inv.host[0] or inv.host[1]}" if inv.host[1] else "") if x)
        add = tool("calendar", "Add to calendar", "Open it in your calendar", lambda: self.owner.do("calendar", inv), css=("flat",))
        if inv.cancelled:
            self.notes.append(Note("calendar", "warn", f"Cancelled: {inv.about}", words))
            return
        if inv.method == "REPLY":
            said = {"ACCEPTED": "is coming", "DECLINED": "can't make it", "TENTATIVE": "might come"}
            g = inv.guests[0] if inv.guests else None
            if g and g[2] in said:
                self.notes.append(Note("calendar", "good" if g[2] == "ACCEPTED" else "info",
                                       f"{g[0] or pm.from_name} {said[g[2]]}", f"{inv.about}\n{when}"))
            return
        answered = (self.app.config.get("invite_answers") or {}).get(f"{inv.uid}/{inv.seq}")
        note = Note("calendar", "info", inv.about, words)
        if inv.over:
            note.say(inv.about, words + "\nThis is over already.")
        elif inv.wants_answer and inv.host[1].lower() not in self._mine():
            buttons = {}
            for what, picture, label in (("yes", "check", "Yes"), ("maybe", "help", "Maybe"), ("no", "close", "No")):
                b = tool(picture, label, {"yes": "Say you'll be there", "maybe": "Say you might be there",
                                          "no": "Say you can't make it"}[what], None,
                         css=("solid" if what == answered else "soft-button",), size=15)
                b.connect("clicked", lambda _b, w=what: self.owner.do("answer_invite", inv, w))
                buttons[what] = b
                note.side.append(b)
        if not inv.over:
            note.body.append(box(add, margin_top=2))
        self.notes.append(note)

    def refresh_notes(self):
        if self.pm is not None:
            self.row = self.app.store.message(*self.key) or self.row          # (“It's fine” changes what's known about it)
            self._fill_notes()

    # ------------------------------------------------------------ files
    def _fill_files(self):
        self.files.clear()
        atts = self.pm.visible_attachments
        if self._invite is not None:
            atts = [a for a in atts if not (a.filename.lower().endswith(".ics") or a.content_type == "text/calendar")]
        self.files_scroll.set_visible(bool(atts))
        for a in atts:
            self.files.append(files.FileCard(a, lambda: self.owner))
        if len(atts) > 1:
            every = tool("download", "Save all", f"Save all {len(atts)} files", lambda: files.save_all(self.owner, atts),
                         css=("soft-button",))
            every.set_valign(Gtk.Align.CENTER)
            self.files.append(every)
