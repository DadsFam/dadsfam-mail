"""The list of mail: one row for a message or a whole conversation.

Rows are made once and used again, parts that most rows don't need are made the first time a row does need them,
and an update only touches the rows that changed. That keeps a mailbox of any size quick, also where the
processor has to draw everything itself.
"""
import difflib
import json
from datetime import datetime, timedelta

from gi.repository import Gdk, Gio, GLib, GObject, Gtk, Pango

from . import WINDOWS
from .times import short_when
from .ui_util import css_color_class, short_date
from .widgets import Avatar, box, icon, picture_button, restyle, text

DRAG_PREFIX = "dadsfam-mail-keys:"
OWN_DRAG = WINDOWS                          # GTK's own dragging isn't safe there: winsupport/dragging.py
_UNSET = object()


def day_names(now=None):
    """[(starts at, heading)], newest first: where one heading ends and the next begins."""
    now = now or datetime.now()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = today - timedelta(days=today.weekday())
    out = [(today + timedelta(days=1), "Later"), (today, "Today"), (today - timedelta(days=1), "Yesterday"),
           (monday, "Earlier this week"), (monday - timedelta(days=7), "Last week")]
    month = today.replace(day=1)
    out.append((month, "Earlier this month"))
    for _ in range(14):
        month = (month - timedelta(days=1)).replace(day=1)
        out.append((month, month.strftime("%B") + ("" if month.year == now.year else f" {month.year}")))
    out.append((datetime(1970, 1, 2), "Older"))
    keep, low = [], None
    for start, name in out:
        if low is None or start < low:
            keep.append((start.timestamp(), name))
            low = start
    return keep


class MessageItem(GObject.Object):
    __gtype_name__ = "DfMessageItem"

    def __init__(self, row, show_account):
        super().__init__()
        self.row = row
        self.show_account = show_account
        self.widget = None            # the row on screen that shows this one, if any

    @property
    def key(self):
        return self.row["account"], self.row["folder"], self.row["uid"]

    @property
    def keys(self):
        """Every message this row stands for (a whole conversation when they're grouped)."""
        return self.row.get("_keys") or [self.key]

    @property
    def count(self):
        return len(self.keys)


def _plain_drawing():
    """Is the window drawn by the processor (Windows' safe drawing)? Fades then cost several slow frames."""
    try:
        from . import drawing
        return drawing.state.get("mode") == "safe" or drawing.state.get("software", False)
    except Exception:
        return False


def verdict_of(row):
    """spam | suspect | "" for a message that sits in the Inbox."""
    if not row.get("spam") or row.get("folder") != "INBOX":
        return ""
    try:
        v = json.loads(row["spam"])
    except ValueError:
        return ""
    if not isinstance(v, dict) or v.get("taught") == "ham":
        return ""
    return v.get("label") if v.get("label") in ("spam", "suspect") else ""


class MailRow(Gtk.Box):
    _MARKS = ("woke", "danger", "reply", "file", "star")          # in this order, right of the subject
    _MAKE = {"woke": lambda: icon("alarm", 15, ("mark",), "You asked to be reminded of this"),
             "danger": lambda: icon("shield-alert", 15, ("mark",)),
             "reply": lambda: icon("reply", 15, ("mark",), "You answered this"),
             "file": lambda: icon("paperclip", 15, ("mark",), "Has files with it"),
             "star": lambda: icon("star-solid", 15, ("mark", "star"), "Starred")}

    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.owner = owner
        self.item = None
        self.day = None
        self.body = box(gap=9, css="mail-row")
        self.append(self.body)
        self.dot = box(valign=Gtk.Align.CENTER, css="new-dot")
        self.body.append(self.dot)

        # the round picture, which turns into a tick box when you point at it or pick several
        fade = Gtk.StackTransitionType.NONE if _plain_drawing() else Gtk.StackTransitionType.CROSSFADE
        self.face = Gtk.Stack(transition_type=fade, transition_duration=110, valign=Gtk.Align.CENTER)
        self.avatar = Avatar(MessageList.avatar_size())
        self.face.add_named(self.avatar, "person")
        self.tick = None
        self.body.append(self.face)

        self.who = text(css="who", cut=True, expand=True)
        self.when = text(css="when", xalign=1)
        self.end = Gtk.Stack(transition_type=fade, transition_duration=110, hhomogeneous=False, vhomogeneous=False)
        self.end.add_named(self.when, "when")
        self.count = None
        self.top = box(self.who, self.end, gap=6)
        self.about = text(css="about", cut=True, expand=True)
        self.marks = {}
        self.mid = box(self.about, gap=5)
        self.bit = text(css="bit", cut=True, expand=True, lines=1)
        self.tag = None
        self.low = box(self.bit, gap=8)
        self.body.append(box(self.top, self.mid, self.low, vertical=True, gap=1, hexpand=True, valign=Gtk.Align.CENTER))
        self.quick = None
        self._shown = {}
        self.over = False

        move = Gtk.EventControllerMotion()
        move.connect("enter", lambda *_: self._hover(True))
        move.connect("leave", lambda *_: self._hover(False))
        self.body.add_controller(move)
        self.body.set_has_tooltip(True)
        self.body.connect("query-tooltip", self._tip)
        if OWN_DRAG:
            from .winsupport.dragging import carry
            carry(self)
        else:
            drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
            drag.connect("prepare", self._drag_prepare)
            drag.connect("drag-begin", self._drag_begin)
            self.body.add_controller(drag)

    # ------------------------------------------------------------ what it shows
    def _set(self, key, value, show):
        """Only touch a part when what it shows changes: that's most of what a row costs."""
        if self._shown.get(key, _UNSET) != value:
            self._shown[key] = value
            show(value)

    def bind(self, item):
        old = self.item
        if old is not None and old is not item and old.widget is self:
            old.widget = None
        self.item = item
        item.widget = self
        r = item.row
        out = r.get("_to_view")
        who = r.get("_people") or (r["to_addrs"] if out else (r["from_name"] or r["from_addr"] or "Unknown sender"))
        if out and not r.get("_people"):
            who = "To: " + (_names(who) or "nobody yet")
        s = self._set
        s("day", r.get("_day") or "", self._show_day)
        s("who", who, self.who.set_label)
        s("count", item.count, self._show_count)
        face = (_names(r["to_addrs"]), _first_addr(r["to_addrs"])) if out else (r["from_name"], r["from_addr"])
        s("person", face, lambda v: self.avatar.set_person(*v))
        s("about", r["subject"] or "(no subject)", self.about.set_label)
        s("bit", (r["snippet"] or "") if MessageList.look["previews"] else "", self._show_bit)
        s("when", short_date(r["date"]), self.when.set_label)
        s("unread", not r["seen"], lambda on: (self.body.add_css_class if on else self.body.remove_css_class)("unread"))
        s("reply", bool(r["answered"]), lambda on: self._mark("reply", on))
        s("file", bool(r["attach"]), lambda on: self._mark("file", on))
        s("star", bool(r["flagged"]), lambda on: self._mark("star", on))
        s("woke", bool(r.get("woke")), lambda on: self._mark("woke", on))
        s("danger", verdict_of(r), self._show_danger)
        back = r.get("_back")
        tag = ("back", short_when(back), "") if back else \
            (("box", r.get("_box") or "", r.get("_colour") or "") if item.show_account else None)
        s("tag", tag, self._show_tag)
        self._sync_quick()
        self.sync_pick()

    def unbind(self):
        if self.item is not None and self.item.widget is self:
            self.item.widget = None
        self.item = None

    def _show_day(self, words):
        if words and self.day is None:
            self.day = text(css=("section-title", "day"))
            self.prepend(self.day)
        if self.day is not None:
            self.day.set_label(words)
            self.day.set_visible(bool(words))

    def _show_count(self, n):
        if n > 1 and self.count is None:
            self.count = text(css="thread-count")
            self.count.set_valign(Gtk.Align.CENTER)
            self.top.insert_child_after(self.count, self.who)
        if self.count is not None:
            self.count.set_label(str(n))
            self.count.set_visible(n > 1)

    def _show_bit(self, words):
        self.bit.set_label(words)
        self.low.set_visible(bool(words) or self._shown.get("tag") not in (None, _UNSET))

    def _mark(self, name, on):
        w = self.marks.get(name)
        if w is None:
            if not on:
                return None
            w = self.marks[name] = self._MAKE[name]()
            before = [self.marks[n] for n in self._MARKS[:self._MARKS.index(name)] if n in self.marks]
            self.mid.insert_child_after(w, before[-1] if before else self.about)
        w.set_visible(on)
        return w

    def _show_danger(self, label):
        w = self._mark("danger", bool(label))
        if w is not None and label:
            w.remove_css_class("danger")
            w.remove_css_class("careful")
            w.add_css_class("danger" if label == "spam" else "careful")
            w.set_tooltip_text("This looks like junk or a scam" if label == "spam" else "Be careful with this one")

    def _show_tag(self, tag):
        """In All inboxes: which mailbox it came to. In Reminders: when it comes back."""
        if tag and self.tag is None:
            self.tag = box(gap=5, css="mail-tag", valign=Gtk.Align.CENTER)
            self.tag.dot = box(css="dot", valign=Gtk.Align.CENTER)
            self.tag.clock = icon("alarm", 13)
            self.tag.words = text(cut=True)
            self.tag.words.set_max_width_chars(14)
            for w in (self.tag.dot, self.tag.clock, self.tag.words):
                self.tag.append(w)
            self.tag.colour = None
            self.low.append(self.tag)
        if self.tag is None:
            return
        self.tag.set_visible(bool(tag))
        if tag:
            kind, words, colour = tag
            self.tag.words.set_label(words)
            self.tag.clock.set_visible(kind == "back")
            self.tag.dot.set_visible(kind == "box")
            if colour:
                name = css_color_class(self.tag.dot, colour)
                if name != self.tag.colour:
                    if self.tag.colour:
                        self.tag.dot.remove_css_class(self.tag.colour)
                    self.tag.colour = name
                    self.tag.dot.add_css_class(name)
            self.low.set_visible(True)

    def restyle(self):
        """The look changed in Settings."""
        self.avatar.set_size(MessageList.avatar_size())
        if self.item is not None:
            self.bind(self.item)

    # ------------------------------------------------------------ the pointer
    def _tip(self, _w, _x, _y, _kb, tip):
        # worked out only when the pointer rests on a row; setting it on every row cost more than drawing it
        r = self.item.row if self.item is not None else None
        if not r:
            return False
        words = f"{r['from_name']} <{r['from_addr']}>" if r["from_name"] else r["from_addr"]
        if not words:
            return False
        tip.set_text(words)
        return True

    def _make_quick(self):
        self.q_read = picture_button("mail", "Mark as unread", lambda: self._quick("read"), ("flat", "quick"), 17)
        self.q_star = picture_button("star", "Star", lambda: self._quick("star"), ("flat", "quick"), 17)
        self.quick = box(picture_button("archive", "Archive", lambda: self._quick("archive"), ("flat", "quick"), 17),
                         picture_button("trash", "Delete", lambda: self._quick("delete"), ("flat", "quick", "danger"), 17),
                         self.q_read, self.q_star, gap=1, css="quick-box")          # (it doesn't make the line any higher)
        c = self.quick.get_first_child()
        while c is not None:
            c.set_focusable(False)
            c = c.get_next_sibling()
        self.end.add_named(self.quick, "quick")
        self._quick_state = None
        self._sync_quick()

    def _quick(self, what):
        if self.item is not None:
            self.owner.emit("quick", self.item, what)

    def _sync_quick(self):
        if self.quick is None or self.item is None:
            return
        state = (not self.item.row["seen"], bool(self.item.row["flagged"]))
        if state != self._quick_state:
            self._quick_state = state
            unread, star = state
            restyle(self.q_read, "mail-open" if unread else "mail", tip="Mark as read" if unread else "Mark as unread")
            restyle(self.q_star, "star-solid" if star else "star", tip="Take the star off" if star else "Star")

    def _hover(self, on):
        self.over = on
        quick = on and not self.owner.picking()
        if quick and self.quick is None:
            self._make_quick()
        self.end.set_visible_child_name("quick" if quick else "when")
        self.sync_pick()

    def sync_pick(self, picking=None):
        if picking is None:
            picking = self.owner.picking()
        tick = self.over or picking
        if tick and self.tick is None:
            self.tick = Gtk.CheckButton(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, tooltip_text="Pick this one")
            self.tick.add_css_class("pick")
            self.tick.set_focusable(False)
            self._ticked = self.tick.connect("toggled", lambda b: self.item and self.owner.pick(self.item, b.get_active()))
            self.face.add_named(self.tick, "tick")
        show = MessageList.look["avatars"] or picking
        if self.face.get_visible() != show:
            self.face.set_visible(show)
        if self.tick is not None:
            on = picking and self.item is not None and self.owner.is_picked(self.item)
            if self.tick.get_active() != on:
                self.tick.handler_block(self._ticked)
                self.tick.set_active(on)
                self.tick.handler_unblock(self._ticked)
        want = "tick" if tick else "person"
        if self.face.get_visible_child_name() != want:
            self.face.set_visible_child_name(want)

    # ------------------------------------------------------------ dragging onto a folder
    def _dragged(self):
        items = self.owner.picked()
        return items if self.item in items else [self.item]

    def _drag_prepare(self, _src, _x, _y):
        if self.item is None:
            return None
        keys = [list(k) for it in self._dragged() for k in it.keys]
        return Gdk.ContentProvider.new_for_value(DRAG_PREFIX + json.dumps(keys))

    def _drag_begin(self, _src, drag):
        if self.item is None:
            return
        n = sum(it.count for it in self._dragged())
        Gtk.DragIcon.get_for_drag(drag).set_child(text(f"Move {n} message{'s' if n != 1 else ''}", "drag-note"))


def _first_addr(line):
    import re
    m = re.search(r"[^\s<>,;\"]+@[^\s<>,;\"]+", line or "")
    return m.group(0) if m else ""


def _names(line):
    """"Thandi Mokoena <t@x>, b@y" -> "Thandi Mokoena, b@y"."""
    import re
    return re.sub(r'\s*<[^<>]*@[^<>]*>', "", line or "").replace('"', "").strip(" ,")


class MessageList(Gtk.Box):
    __gsignals__ = {
        "open": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "picked": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "near-end": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "menu": (GObject.SignalFlags.RUN_FIRST, None, (object, object, float, float)),
        "quick": (GObject.SignalFlags.RUN_FIRST, None, (object, str)),
        "pop-out": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }
    look = {"previews": True, "avatars": True, "compact": False, "days": True}       # shared by every list
    SPARE_ROWS = 300         # GTK keeps about 130 rows ready around what's on screen; this holds two views' worth

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.model = Gio.ListStore(item_type=MessageItem)
        self.selection = Gtk.MultiSelection(model=self.model)
        self.selection.connect("selection-changed", self._on_selected)
        self._rows_made = set()
        self._spare = []
        self._sigs, self._index = [], {}
        self._quiet = False
        self._picking = False
        self._end_told = False
        made = Gtk.SignalListItemFactory()
        made.connect("setup", self._setup)
        made.connect("teardown", self._teardown)
        made.connect("bind", lambda _f, li: li.get_child().bind(li.get_item()))
        made.connect("unbind", lambda _f, li: li.get_child().unbind())
        self.view = Gtk.ListView(model=self.selection, factory=made)
        self.view.add_css_class("mail-list")
        self.view.update_property([Gtk.AccessibleProperty.LABEL], ["Messages"])
        self.view.connect("activate", self._on_activate)
        self.scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.scroller.set_child(self.view)
        self.scroller.get_vadjustment().connect("value-changed", self._on_scroll)
        self.append(self.scroller)
        right = Gtk.GestureClick(button=3)
        right.connect("pressed", self._on_right_click)
        self.view.add_controller(right)
        hold = Gtk.GestureLongPress(touch_only=True)
        hold.connect("pressed", lambda _g, x, y: self._on_right_click(None, 1, x, y))
        self.view.add_controller(hold)

    @classmethod
    def avatar_size(cls):
        return 32 if cls.look["compact"] else 40

    @classmethod
    def set_look(cls, previews, avatars, compact, days):
        cls.look = {"previews": bool(previews), "avatars": bool(avatars), "compact": bool(compact), "days": bool(days)}

    def restyle(self):
        for w in list(self._rows_made):
            w.restyle()

    # ------------------------------------------------------------ rows are used again
    def _setup(self, _f, li):
        if self._spare:
            w = self._spare.pop()
            w.avatar.set_size(self.avatar_size())
        else:
            w = MailRow(self)
        self._rows_made.add(w)
        li.set_child(w)
        # GTK has taken the child off by the time it says the row is gone, so it's remembered here too
        li._dfm_row = w

    def _teardown(self, _f, li):
        w = li.get_child() or getattr(li, "_dfm_row", None)
        if w is None:
            return
        li._dfm_row = None
        self._rows_made.discard(w)
        w.unbind()
        if len(self._spare) < self.SPARE_ROWS:
            w.over = False
            w.end.set_visible_child_name("when")
            if li.get_child() is w:
                li.set_child(None)
            if w.get_parent() is None:
                self._spare.append(w)

    # ------------------------------------------------------------ picking
    def positions(self):
        bits = self.selection.get_selection()
        out = []
        if bits.get_size():
            ok, it, pos = Gtk.BitsetIter.init_first(bits)
            while ok:
                out.append(pos)
                ok, pos = it.next()
        return out

    def picked(self):
        return [self.model.get_item(i) for i in self.positions()]

    def picking(self):
        """Are several being picked? (Then every row shows its tick box.)"""
        return self._picking or self.selection.get_selection().get_size() > 1

    def is_picked(self, item):
        i = self.index_of(item.key)
        return i >= 0 and self.selection.is_selected(i)

    def start_picking(self):
        """The Select button: tick boxes on every row."""
        self._picking = True
        self._silently(self.selection.unselect_all)
        self._sync_rows()
        self._tell()

    def pick(self, item, on):
        i = self.index_of(item.key)
        if i < 0:
            return
        starting = not self._picking
        self._picking = True
        if starting and self.selection.get_selection().get_size() <= 1:
            self._silently(self.selection.unselect_all)       # the open message isn't part of a fresh pick
        self._silently(lambda: self.selection.select_item(i, False) if on else self.selection.unselect_item(i))
        self._sync_rows()
        self._tell()

    def pick_all(self):
        self._picking = True
        self._silently(self.selection.select_all)
        self._sync_rows()
        self._tell()

    def stop_picking(self, tell=True):
        self._picking = False
        self._silently(self.selection.unselect_all)
        self._sync_rows()
        if tell:
            self._tell()

    def _silently(self, fn):
        was, self._quiet = self._quiet, True
        try:
            fn()
        finally:
            self._quiet = was

    def _sync_rows(self):
        on = self.picking()
        for w in list(self._rows_made):
            if w.item is not None:
                w.sync_pick(on)

    def _on_selected(self, *_):
        if self._quiet:
            return
        self._sync_rows()
        self._tell()

    def _tell(self):
        items = self.picked()
        if len(items) == 1 and not self._picking:
            self.emit("open", items[0])
        else:
            self.emit("picked", items)

    # ------------------------------------------------------------ filling it
    @staticmethod
    def _sig(r, show_account):
        """Everything a row shows. When it hasn't changed, the row isn't touched."""
        return (r["account"], r["folder"], r["uid"], tuple(r.get("_keys") or ()), r["seen"], r["flagged"], r["answered"],
                r["attach"], r["subject"], r["snippet"], r["spam"], r["date"], r.get("woke"), r.get("_people"),
                r.get("_to_view"), r.get("_day"), r.get("_box"), r.get("_colour"), r.get("_back"), show_account)

    def set_rows(self, rows, show_account=False, keep=()):
        """Show these rows. keep: the messages that must stay selected."""
        if self.look["days"]:
            names, at = day_names(), 0
            last = None
            for r in rows:
                t = r.get("_back") or r.get("woke") or r["date"] or 0
                if r.get("_back"):
                    r["_day"] = None
                    continue
                while at < len(names) - 1 and t < names[at][0]:
                    at += 1
                name = names[at][1]
                r["_day"] = name if name != last else None
                last = name
        old, new = self._sigs, [self._sig(r, show_account) for r in rows]
        n = self.model.get_n_items()
        if len(old) != n:
            self._silently(lambda: self.model.splice(0, n, [MessageItem(r, show_account) for r in rows]))
        elif old != new:
            self._silently(lambda: self._change(old, new, rows, show_account))
        self._sigs = new
        self._reindex(rows)
        want = {self._index[k] for k in keep if k in self._index}
        if set(self.positions()) != want:
            def again():
                self.selection.unselect_all()
                for i in sorted(want):
                    self.selection.select_item(i, False)
            self._silently(again)
        self._end_told = False
        self._sync_rows()

    def _change(self, old, new, rows, show_account):
        """Turn the old list into the new one, touching as little as possible: the same start and end stay, and
        in between only what really came, went or changed is replaced."""
        ids_old, ids_new = [s[:4] for s in old], [s[:4] for s in new]
        a, most = 0, min(len(old), len(new))
        while a < most and ids_old[a] == ids_new[a]:
            a += 1
        z = 0
        while z < most - a and ids_old[-1 - z] == ids_new[-1 - z]:
            z += 1

        def update(i, j):
            if old[i] != new[j]:
                it = self.model.get_item(i)
                it.row, it.show_account = rows[j], show_account
                if it.widget is not None and it.widget.item is it:
                    it.widget.bind(it)
        for i in range(a):
            update(i, i)
        for k in range(1, z + 1):
            update(len(old) - k, len(new) - k)
        i2, j2 = len(old) - z, len(new) - z
        if a == i2 and a == j2:
            return
        mid_old, mid_new = ids_old[a:i2], ids_new[a:j2]
        if len(mid_old) * len(mid_new) > 400_000:
            self.model.splice(a, i2 - a, [MessageItem(r, show_account) for r in rows[a:j2]])
            return
        # GTK redraws once per change, so everything in between goes in as one; messages that stay keep their row
        stay = {}
        for tag, p1, p2, q1, _q2 in difflib.SequenceMatcher(None, mid_old, mid_new, autojunk=False).get_opcodes():
            if tag == "equal":
                for k in range(p2 - p1):
                    stay[a + q1 + k] = a + p1 + k
        items = []
        for j in range(a, j2):
            i = stay.get(j)
            if i is None:
                items.append(MessageItem(rows[j], show_account))
            else:
                it = self.model.get_item(i)
                it.row, it.show_account = rows[j], show_account
                items.append(it)
        self.model.splice(a, i2 - a, items)

    def _reindex(self, rows):
        """Where each message sits, worked out from the rows: asking GTK one by one is slow on big lists."""
        idx = {}
        for i, r in enumerate(rows):
            for k in r.get("_keys") or ((r["account"], r["folder"], r["uid"]),):
                idx.setdefault(k, i)
        self._index = idx

    # ------------------------------------------------------------ finding and moving around
    def index_of(self, key):
        i = self._index.get(key, -1)
        return i if 0 <= i < self.model.get_n_items() else -1

    def item_for(self, key):
        i = self.index_of(key)
        return self.model.get_item(i) if i >= 0 else None

    def __len__(self):
        return self.model.get_n_items()

    def items(self):
        return [self.model.get_item(i) for i in range(self.model.get_n_items())]

    def select_index(self, i, focus=False):
        n = self.model.get_n_items()
        self._picking = False
        if not n:
            self.selection.unselect_all()
            return
        i = max(0, min(i, n - 1))
        self.selection.select_item(i, True)
        if focus:
            self.view.grab_focus()
        try:
            self.view.scroll_to(i, Gtk.ListScrollFlags.FOCUS if focus else Gtk.ListScrollFlags.NONE, None)
        except (AttributeError, TypeError):
            pass

    def unselect(self):
        """Nothing is open any more (so a click on the same row opens it again)."""
        self._picking = False
        self._silently(self.selection.unselect_all)
        self._sync_rows()

    def change(self, key, **what):
        """Show a change at once, before the store has told everybody about it."""
        it = self.item_for(key)
        if it is None:
            return
        it.row.update(what)
        i = self.index_of(key)
        if i < len(self._sigs):
            self._sigs[i] = self._sig(it.row, it.show_account)
        if it.widget is not None and it.widget.item is it:
            it.widget.bind(it)

    def to_top(self):
        self.scroller.get_vadjustment().set_value(0)

    # ------------------------------------------------------------ events
    def _on_activate(self, _v, pos):
        it = self.model.get_item(pos)
        if it is not None and not self.picking():
            self.emit("pop-out", it)

    def _on_scroll(self, adj):
        if adj.get_upper() <= adj.get_page_size():
            return
        if adj.get_value() + adj.get_page_size() >= adj.get_upper() - 600:
            if not self._end_told:
                self._end_told = True
                self.emit("near-end")
        else:
            self._end_told = False

    def _on_right_click(self, _g, _n, x, y):
        w = self.view.pick(x, y, Gtk.PickFlags.DEFAULT)
        while w is not None and not isinstance(w, MailRow):
            w = w.get_parent()
        if w is None or w.item is None:
            return
        i = self.index_of(w.item.key)
        if i >= 0 and not self.selection.is_selected(i):
            self.select_index(i)
        self.emit("menu", w.item, self.view, x, y)


def parse_drag(value):
    if isinstance(value, str) and value.startswith(DRAG_PREFIX):
        try:
            return [tuple(k) for k in json.loads(value[len(DRAG_PREFIX):])]
        except ValueError:
            return []
    return []
