"""The middle of the window: what's in the open folder, what you searched for, and the buttons for a whole list."""
import time

from gi.repository import GLib, Gtk

from . import folders as F
from .msglist import MessageList
from .outbox_ui import OutboxPage
from .search import Query
from .widgets import (Beside, Item, Page, ToolRow, WrapBox, box, menu_button, picture_button, restyle, roomy, spinner, text, tool)

PAGE = 400              # rows shown at first; scrolling down shows the next lot, then asks the server for older mail
ONLY = (("all", "All", "Show all mail"), ("unread", "Unread", "Only mail you haven't read"),
        ("starred", "Starred", "Only mail with a star"), ("attach", "Files", "Only mail with files"))
LOOK_IN = (("", "Everything", "layers"), ("sender", "Who it's from", "person"), ("to", "Who it's to", "send"),
           ("subject", "The subject", "text-size"))
WHEN = ((0, "Any time"), (7, "The last 7 days"), (31, "The last month"), (183, "The last 6 months"), (366, "The last year"))
EMPTY = {"inbox": ("smile", "All done", "No mail waiting for you. Enjoy the quiet."),
         "drafts": ("pencil", "No drafts", "Messages you haven't finished yet wait here."),
         "sent": ("send", "Nothing sent yet", "A copy of everything you send comes here."),
         "trash": ("trash", "Trash is empty", "Mail you delete waits here for a while."),
         "junk": ("shield-check", "No junk", "Junk and scams end up here, away from your Inbox."),
         "archive": ("archive", "Nothing archived yet", "Archive is for mail you're done with but want to keep.")}


class ListPane(Gtk.Box):
    """win needs: open_item(item), several(items, keys), open_key_now, quick(item, what), row_menu(item), pop_out(key)"""

    def __init__(self, win):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.win, self.app = win, win.app
        self.view = ("unified", "", "")
        self.limit, self.only = PAGE, self.app.config.get("list_filter") or "all"
        if self.only not in dict((k, 1) for k, _w, _t in ONLY):
            self.only = "all"
        self.full = False               # more mail of this folder is on this computer than is shown
        self._soon = 0
        self._older = set()             # folders we asked the server for older mail of
        self._done = set()              # folders with nothing older
        # looking for something
        self.words = ""
        self.find_only, self.look_in, self.days, self.here = "all", "", 0, False
        self.found, self.looking, self._cancel, self._asked_server = None, False, None, 0

        self.append(self._head())
        self.pick_tools = self._pick_tools()
        self.append(self.pick_tools)
        self.chips = self._chips()
        self.append(self.chips)
        self.find_chips = self._find_chips()
        self.append(self.find_chips)
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=110, vexpand=True, vhomogeneous=False)
        self.append(self.stack)
        self.list = MessageList()
        self.list.set_vexpand(True)
        for sig, fn in (("open", lambda _l, it: win.open_item(it)), ("picked", self._picked), ("near-end", self._near_end),
                        ("menu", lambda _l, it, w, x, y: win.row_menu(it, w, x, y)),
                        ("quick", lambda _l, it, what: win.quick(it, what)), ("pop-out", lambda _l, it: win.pop_out(it.key))):
            self.list.connect(sig, fn)
        self.foot = box(spinner(16), text("Getting older mail…"), gap=9, css="list-foot", halign=Gtk.Align.CENTER)
        self.foot.set_visible(False)
        self.stack.add_named(box(self.list, self.foot, vertical=True), "list")
        self.nothing = Page("smile", "", "", size=84)
        self.stack.add_named(roomy(self.nothing), "empty")
        self.stack.add_named(box(spinner(32), text("Fetching your mail…", "dim", xalign=0.5), vertical=True, gap=12,
                                 valign=Gtk.Align.CENTER), "loading")
        self.outbox = OutboxPage(self.app, win)
        self.stack.add_named(self.outbox, "outbox")
        svc = self.app.service
        svc.on("messages", self._changed)
        svc.on("reminders", lambda: self.view[0] == "reminders" and self.reload_soon())
        svc.on("outbox", lambda: self.view[0] == "outbox" and self.reload_soon())
        svc.on("folders", lambda _a: self._show_title())
        svc.on("status", lambda _a: self.stack.get_visible_child_name() in ("loading", "empty") and self.reload_soon())

    # ------------------------------------------------------------ the parts above the list
    def _head(self):
        self.title = text(css="big-title", cut=True)
        self.under = text(css=("dim", "small"), cut=True)
        self.b_pick = tool("check-double", "Select", "Pick several messages (Ctrl+A picks them all)", self.start_picking)
        self.b_read = tool("mail-open", "All read", "Mark everything in this list as read", self.all_read)
        self.b_empty = tool("broom", "Empty", "Delete everything in here for good", self.empty, css=("flat", "danger"))
        self.b_done = tool("close", "Stop searching", "Back to your mail (Escape)", lambda: self.win.stop_search())
        names = box(self.title, self.under, vertical=True, hexpand=True, valign=Gtk.Align.CENTER)
        usual = Beside(names, box(self.b_pick, self.b_read, self.b_empty, self.b_done, gap=2, valign=Gtk.Align.CENTER), gap=8, least=120)
        self.n_picked = text(css="big-title", cut=True, expand=True)
        picking = Beside(self.n_picked, box(tool("check-double", "All", "Pick everything in this list (Ctrl+A)", lambda: self.list.pick_all()),
                                            tool("close", "Done", "Stop picking (Escape)", lambda: self.list.stop_picking()),
                                            gap=2, valign=Gtk.Align.CENTER), gap=8, least=120)
        self.head = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=110, vhomogeneous=True)
        self.head.add_css_class("list-head")
        self.head.add_named(usual, "usual")
        self.head.add_named(picking, "picking")
        return self.head

    def _pick_tools(self):
        """The same choices as the big page on the right, for when there's only room for the list."""
        row, w = ToolRow(), self.win
        for name, picture, words, rank in (("archive", "archive", "Archive", 0), ("delete", "trash", "Delete", 0), ("junk", "block", "Junk", 2),
                                           ("read", "mail-open", "Read", 1), ("unread", "mail", "Unread", 3), ("star", "star", "Star", 4)):
            b = tool(picture, words, None, lambda n=name: w.do(n), stacked=True)
            row.add(b, rank, lambda n=name, p=picture, t=words: Item(t, p, lambda: w.do(n)))
        row.add(menu_button("menu", "More", "More you can do with them", lambda: [row.moved(), [
            Item("Move to a folder", "folder-move", more=lambda: w.reader._move_menu()),
            Item("Save as files…", "save", lambda: w.do("save"))]], stacked=True))
        row.set_visible(False)
        return row

    def _chips(self):
        self.only_chips, group = {}, None
        for key, words, tip in ONLY:
            b = Gtk.ToggleButton(label=words, tooltip_text=tip)
            b.add_css_class("chip")
            b.set_group(group) if group else None
            group = group or b
            self.only_chips[key] = b
        self.only_chips[self.only].set_active(True)
        for key, b in self.only_chips.items():
            b.connect("toggled", self._only_picked, key)
        row = WrapBox(gap=6, row_gap=6)
        row.add_css_class("chips")
        for b in self.only_chips.values():
            row.append(b)
        return row

    def _find_chips(self):
        """Under the title while you search: where, what and when. No codes to learn."""
        def chip(sections, tip):
            b = menu_button(None, "", tip, sections, css=("flat",), arrow=True, width=230)
            b.add_css_class("chip-menu")
            b.face.words.set_visible(True)
            return b

        def choose(attr, value):
            setattr(self, attr, value)
            self._find()
        self.c_where = chip(lambda: [[Item("All mailboxes and folders", "layers", lambda: choose("here", False), on=not self.here),
                                      Item(f"Only {self._place()}", "folder", lambda: choose("here", True), on=self.here)]],
                            "Where to look")
        self.c_what = chip(lambda: [[Item(w, p, lambda k=k: choose("look_in", k), on=self.look_in == k) for k, w, p in LOOK_IN]],
                           "What your words must be in")
        self.c_when = chip(lambda: [[Item(w, "calendar", lambda d=d: choose("days", d), on=self.days == d) for d, w in WHEN]],
                           "How old the mail may be")
        row = WrapBox(gap=6, row_gap=6)
        row.add_css_class("chips")
        for b in (self.c_where, self.c_what, self.c_when):
            row.append(b)
        self.b_only = {}
        for key, words, tip in ONLY[1:]:
            b = Gtk.ToggleButton(label=words, tooltip_text=tip)
            b.add_css_class("chip")
            b.connect("toggled", self._find_only, key)
            self.b_only[key] = b
            row.append(b)
        row.set_visible(False)
        return row

    def _find_only(self, b, key):
        if getattr(self, "_setting", False):
            return
        self.find_only = key if b.get_active() else "all"
        self._setting = True
        for k, other in self.b_only.items():
            other.set_active(k == self.find_only)
        self._setting = False
        self._find()

    def _only_picked(self, b, key):
        if b.get_active() and self.only != key:
            self.only = key
            self.app.config.set("list_filter", key)
            self.limit = PAGE
            self.reload_now(top=True)

    # ------------------------------------------------------------ which folder
    def show(self, kind, account="", path=""):
        self.view = (kind, account, path)
        self.limit = PAGE
        self.list.stop_picking(tell=False)
        self.reload_now(top=True)

    def includes(self, account_id, path):
        kind, acc, p = self.view
        if self.words:
            return True
        if kind == "unified":
            return (account_id, path) in self.app.inbox_pairs()
        return kind == "folder" and acc == account_id and p == path

    def _folder(self):
        return self.app.store.folder(self.view[1], self.view[2]) if self.view[0] == "folder" else None

    def _place(self):
        """The name of what's open."""
        kind, aid, path = self.view
        return {"unified": "All inboxes", "outbox": "Outbox", "reminders": "Reminders"}.get(kind) or \
            F.name_of(self.app.store, aid, path)

    def special(self):
        return "inbox" if self.view[0] == "unified" else ((self._folder() or {}).get("special") or "")

    def pairs(self):
        kind, aid, path = self.view
        return self.app.inbox_pairs() if kind == "unified" else ([(aid, path)] if kind == "folder" else [])

    def _show_title(self):
        kind, aid, _path = self.view
        store = self.app.store
        many = len([a for a in self.app.config.accounts if a.enabled]) > 1
        unread = 0
        if self.words:
            n = len(self.found or ())
            self.title.set_label(f"“{self.words}”")
            self.under.set_label("Looking…" if self.found is None else
                                 f"{n if n < 1000 else 'More than 1000'} found" + (", still asking the mail server…" if self.looking else ""))
        else:
            self.title.set_label(self._place())
            f, bits = self._folder(), []
            unread = store.unread_count(self.pairs())
            if kind in ("unified", "folder"):
                if self.special() == "drafts":
                    n = (f or {}).get("total") or 0
                    bits.append(f"{n} draft{'s' if n != 1 else ''}" if n else "")
                elif unread:
                    bits.append(f"{unread} unread")
            if many and kind == "folder":
                a = self.app.config.account(aid)
                bits.insert(0, a.title if a else "")
            self.under.set_label("  ·  ".join(b for b in bits if b))
        self.under.set_visible(bool(self.under.get_label()))
        special, listy = self.special(), kind in ("unified", "folder")
        self.b_pick.set_visible(not self.words and kind != "outbox")
        self.b_read.set_visible(not self.words and listy and special not in ("junk", "trash", "drafts", "sent"))
        self.b_read.set_sensitive(store.unread_count(self.pairs()) > 0)
        self.b_empty.set_visible(not self.words and special in ("junk", "trash"))
        self.b_empty.set_sensitive(bool((self._folder() or {}).get("total")))
        self.b_done.set_visible(bool(self.words))
        self.chips.set_visible(not self.words and listy)
        self.find_chips.set_visible(bool(self.words))
        self.win.title_changed(self._place(), unread if listy else 0)

    # ------------------------------------------------------------ reading the rows
    def _changed(self, account_id, path):
        if self.words:
            if self.found and not self.looking:
                self._freshen()
        elif self.includes(account_id, path):
            self.reload_soon()

    def reload_soon(self):
        """Many things can change at once; show them together."""
        if not self._soon:
            self._soon = GLib.timeout_add(120, lambda: (self.reload_now(), False)[1])

    def _conversations(self):
        return bool(self.app.config.get("conversations")) and self.special() != "drafts"

    @staticmethod
    def _first(r):
        n = (r.get("from_name") or "").strip() or (r.get("from_addr") or "").split("@")[0]
        return n.split()[0].strip(",") if n else "?"

    def _group(self, rows, sent):
        """One row for a whole conversation, at the place of its newest message."""
        me = self.app.config.my_addresses()
        groups = {}
        for r in rows:
            groups.setdefault((r["account"], r.get("thread") or f"one:{r['folder']}:{r['uid']}"), []).append(r)
        out = []
        for g in groups.values():
            top = g[0]
            if len(g) > 1:
                top = dict(top, _keys=[(x["account"], x["folder"], x["uid"]) for x in g], seen=int(all(x["seen"] for x in g)),
                           flagged=int(any(x["flagged"] for x in g)), attach=int(any(x["attach"] for x in g)),
                           answered=int(any(x["answered"] for x in g)))
                if not sent:
                    names = []
                    for x in reversed(g):
                        n = "me" if (x.get("from_addr") or "").lower() in me else self._first(x)
                        if n not in names:
                            names.append(n)
                    if len(names) > 1:
                        top["_people"] = ", ".join(names[:3]) + (f" +{len(names) - 3}" if len(names) > 3 else "")
            out.append(top)
        return out

    def _tag(self, rows, places=False):
        """Say which mailbox (and in a search also which folder) a message is in."""
        accounts = {a.id: a for a in self.app.config.accounts}
        many, names = len([a for a in accounts.values() if a.enabled]) > 1, {}
        for r in rows:
            a = accounts.get(r["account"])
            words = a.title if a and (many or not places) else ""
            if places and r["folder"] != "INBOX":
                key = (r["account"], r["folder"])
                if key not in names:
                    names[key] = F.name_of(self.app.store, *key)
                words = f"{words} · {names[key]}" if words else names[key]
            r["_box"], r["_colour"] = words or "Inbox", a.color if a else "#888888"

    def reload_now(self, top=False):
        if self._soon:
            GLib.source_remove(self._soon)
            self._soon = 0
        store, (kind, aid, path) = self.app.store, self.view
        if kind == "outbox" and not self.words:
            self.outbox.fill()
            self.stack.set_visible_child_name("outbox")
            self._show_title()
            return
        tags = False
        if self.words:
            rows = list(self.found or [])
            self._tag(rows, places=True)
            tags = True
            for r in rows:
                if r["folder"] == store.special_folder(r["account"], "sent"):
                    r["_to_view"] = True
        elif kind == "reminders":
            rows = [dict(r, _back=when) for when, r in store.reminders()]
        else:
            only = "" if self.only == "all" else self.only
            rows = store.list_unified(self.pairs(), self.limit, only, whole=self._conversations())
            self.full = len(rows) >= self.limit
            open_now = self.win.open_key_now
            if only and open_now and not any((r["account"], r["folder"], r["uid"]) == open_now for r in rows) \
                    and self.list.index_of(open_now) >= 0:
                r = store.message(*open_now)          # you're reading it: it doesn't vanish because it's read now
                if r and not r["hidden"]:
                    rows.append(r)
                    rows.sort(key=lambda r: r.get("woke") or r["date"] or 0, reverse=True)
            sent = self.special() in ("sent", "drafts")
            if sent:
                for r in rows:
                    r["_to_view"] = True
            if kind == "unified":
                self._tag(rows)
                tags = len(self.pairs()) > 1
            if self._conversations():
                rows = self._group(rows, sent)
        keep = [k for it in self.list.picked() for k in it.keys] if self.list.picking() else \
            [self.win.open_key_now] if self.win.open_key_now else []
        self.list.set_rows(rows, tags, keep=keep)
        if rows:
            self.stack.set_visible_child_name("list")
        else:
            self._show_nothing()
        if top:
            self.list.to_top()
        self._show_title()
        if self.list.picking():
            self._picked(None, self.list.picked())
        if rows and len(rows) < 12 and not self.words:
            self._near_end()                 # a short list never scrolls, so ask for older mail straight away

    def _show_nothing(self):
        kind, aid, _path = self.view
        svc, n = self.app.service, self.nothing
        if self.words:
            if self.found is None or self.looking:
                self.stack.set_visible_child_name("loading")
                self.stack.get_visible_child().get_last_child().set_label("Looking…")
                return
            tips = "Check the spelling, or try fewer words."
            narrowed = self.here or self.look_in or self.days or self.find_only != "all"
            n.say("Nothing found", tips, "search", css="", buttons=[
                tool("layers", "Look everywhere", None, self._widen, css=("soft-button",))] if narrowed else [])
            self.stack.set_visible_child_name("empty")
            return
        if kind == "reminders":
            n.say("Nothing to remember", "Open a message and press Later: it goes away now and comes back when you choose.",
                  "alarm", css="", buttons=[])
            self.stack.set_visible_child_name("empty")
            return
        folders = [self.app.store.folder(a, p) for a, p in self.pairs()]
        fetched = [f for f in folders if f and f["uidvalidity"] is not None]
        if not fetched or len(fetched) < len(folders) and self.only == "all":
            states = {a: svc.state(a)[0] for a, _p in self.pairs()}
            if any(s in ("new", "ok") for s in states.values()):
                self.stack.set_visible_child_name("loading")
                self.stack.get_visible_child().get_last_child().set_label("Fetching your mail…")
                return
            if not fetched:
                a = aid or next(iter(states), "")
                if states.get(a) == "error":
                    n.say("This mailbox needs your help", svc.state(a)[1], "warning", css="bad", buttons=[
                        tool("settings", "Fix it", None, lambda: self.win.edit_account(a), css=("solid",))])
                else:
                    n.say("Can't reach the mail server", "I'll keep trying, and your mail shows up here as soon as it works.",
                          "wifi-off", css="warn", buttons=[tool("reload", "Try now", None, self.app.refresh, css=("soft-button",))])
                self.stack.set_visible_child_name("empty")
                return
        if self.only != "all":
            what = {"unread": "Nothing unread", "starred": "Nothing starred", "attach": "Nothing with files"}[self.only]
            n.say(what, "There may be other mail in here.", "check-circle" if self.only == "unread" else "filter", css="", buttons=[
                tool("rows", "Show all mail", None, lambda: self.only_chips["all"].set_active(True), css=("soft-button",))])
        else:
            picture, title, words = EMPTY.get(self.special(), ("folder", "This folder is empty", "Drag mail onto a folder to put it there."))
            n.say(title, words, picture, css="good" if self.special() in ("inbox", "junk") else "", buttons=[])
        self.stack.set_visible_child_name("empty")

    # ------------------------------------------------------------ further back
    def _near_end(self, *_):
        if self.words or self.view[0] not in ("unified", "folder"):
            return
        if self.full:
            self.limit += PAGE
            GLib.idle_add(lambda: (self.reload_now(), False)[1])
            return
        svc = self.app.service
        for pair in self.pairs():
            if pair in self._older or pair in self._done or svc.state(pair[0])[0] != "ok":
                continue
            if not svc.has_older(*pair):
                continue
            self._older.add(pair)
            svc.load_older(*pair, lambda n, err, p=pair: self._got_older(p, n, err))
        self.foot.set_visible(bool(self._older))

    def _got_older(self, pair, n, err):
        self._older.discard(pair)
        if not err and not n:
            self._done.add(pair)
        self.foot.set_visible(bool(self._older))

    # ------------------------------------------------------------ the whole list
    def all_read(self):
        svc, store = self.app.service, self.app.store
        pairs, keys, n = self.pairs(), [], 0
        for aid, path in pairs:
            keys += [(aid, path, uid) for uid, marks in store.flags(aid, path).items() if not marks[0]]
        for aid, path in pairs:
            n += svc.mark_all_read(aid, path) or 0
        if not n:
            self.win.toast("You've read everything in here")
            return
        self.reload_now()
        self.win._undo_toast("Marked as read" if n == 1 else f"{n} messages marked as read", lambda: svc.mark(keys, "seen", False))

    def empty(self):
        from .sidebar import empty_folder
        kind, aid, path = self.view
        if kind == "folder":
            empty_folder(self.win, self.app, aid, path, then=lambda: (self.win.close_message(), self.reload_now()))

    # ------------------------------------------------------------ picking several
    def start_picking(self):
        if len(self.list):
            self.list.start_picking()

    def _picked(self, _l, items):
        on = self.list.picking()
        n = len(items)
        self.head.set_visible_child_name("picking" if on else "usual")
        if on:
            self.n_picked.set_label(f"{n} picked" if n else "Pick some mail")
        self.pick_tools.set_visible(on and self.win.one_pane)
        self.pick_tools.set_sensitive(n > 0)
        self.win.several(items if on else None, [k for it in items for k in it.keys])

    # ------------------------------------------------------------ searching
    def search(self, words, now=False):
        """Called while you type. now: Enter was pressed, so ask the mail servers straight away too."""
        words = words.strip()
        if words == self.words and not now:
            return
        starting = bool(words) and not self.words
        self.words = words
        if not words:
            self.stop_search()
            return
        if starting:
            self.list.stop_picking(tell=False)
            self.head.set_visible_child_name("usual")
            self.here, self.look_in, self.days, self.find_only = False, "", 0, "all"
            self._setting = True
            for b in self.b_only.values():
                b.set_active(False)
            self._setting = False
        self._find(now)

    def query(self):
        q = Query(self.words)
        if self.look_in and q.words:
            getattr(q, self.look_in).extend(q.words)
            q.words, q.exact = [], set()
        if self.days:
            q.after = int(time.time()) - self.days * 86400
        if self.find_only != "all":
            setattr(q, {"unread": "unread", "starred": "starred", "attach": "files"}[self.find_only], True)
        return q

    def _find(self, now=False):
        """On this computer at once; the mail servers when you stop typing for a moment."""
        self._stop_looking()
        restyle(self.c_where, words=f"In {self._place()}" if self.here else "Everywhere")
        restyle(self.c_what, words=dict((k, w) for k, w, _p in LOOK_IN)[self.look_in])
        restyle(self.c_when, words=dict(WHEN)[self.days])
        for b, on in ((self.c_where, self.here), (self.c_what, self.look_in), (self.c_when, self.days)):
            (b.add_css_class if on else b.remove_css_class)("on")
        self.found = None
        self._ask(False)
        if len(self.words) > 2 or now:
            self._asked_server = GLib.timeout_add(20 if now else 900, self._ask_servers)

    def _pairs_to_search(self, servers):
        if self.here and self.view[0] in ("unified", "folder"):
            return self.pairs()
        if not servers:
            return None
        # everywhere: each mailbox's Inbox, Sent, Archive (or All mail) and the folder that's open
        out = []
        for a in self.app.config.accounts:
            if a.enabled:
                every = self.app.store.special_folder(a.id, "all")
                out += [(a.id, p) for p in ([every] if every else
                                            ["INBOX", self.app.store.special_folder(a.id, "sent"),
                                             self.app.store.special_folder(a.id, "archive")]) if p]
        return list(dict.fromkeys(out + self.pairs()))

    def _ask(self, servers):
        if self._cancel:
            self._cancel()

        def got(rows, looking):
            first = self.found is None
            self.found, self.looking = rows, looking
            self.reload_now(top=first)
        q = self.query()
        if q.empty:
            got([], False)
            return
        if servers:
            self.looking = True
            here = self._pairs_to_search(False)
            self._cancel = self.app.service.search(q, self._pairs_to_search(True), self._only_here(here, got))
        else:
            self._cancel = self.app.service.search(q, self._pairs_to_search(False), got, servers=False)
        self._show_title()

    def _only_here(self, here, got):
        """The servers are asked about a few folders, but what's on this computer counts from every folder."""
        if here is not None:
            return got
        store, q = self.app.store, self.query()

        def merge(rows, looking):
            def work():
                have = {(r["account"], r["folder"], r["uid"]) for r in rows}
                more = [r for r in store.find(q, None) if (r["account"], r["folder"], r["uid"]) not in have]
                return sorted(rows + more, key=lambda r: r["date"] or 0, reverse=True)
            words = self.words
            self.app.service.helper.submit(work, lambda found, err: found is not None and words == self.words and got(found, looking),
                                           key="search-all")
        return merge

    def _ask_servers(self):
        self._asked_server = 0
        if self.words:
            self._ask(True)
        return False

    def _widen(self):
        self.here, self.look_in, self.days, self.find_only = False, "", 0, "all"
        self._setting = True
        for b in self.b_only.values():
            b.set_active(False)
        self._setting = False
        self._find(True)

    def _stop_looking(self):
        if self._asked_server:
            GLib.source_remove(self._asked_server)
            self._asked_server = 0
        if self._cancel:
            self._cancel()
            self._cancel = None
        self.looking = False

    def stop_search(self):
        was = self.found is not None or self.words
        self._stop_looking()
        self.words, self.found = "", None
        if was:
            self.reload_now(top=True)

    def took(self, keys):
        """These messages left; a search result shows that too."""
        if self.found:
            keys = set(keys)
            self.found = [r for r in self.found if (r["account"], r["folder"], r["uid"]) not in keys]

    def _freshen(self):
        """Something changed while search results are on screen."""
        keys, words = [(r["account"], r["folder"], r["uid"]) for r in self.found or ()], self.words

        def got(rows, _err):
            if rows is not None and words == self.words and self.found is not None:
                self.found = [r for r in rows if r and not r["hidden"]]
                self.reload_now()
        self.app.service.helper.submit(lambda: [self.app.store.message(*k) for k in keys], got, key="search-fresh")
