"""Middle column: the list of messages (or conversations)."""
import difflib
import json

from gi.repository import Adw, Gio, GLib, GObject, Gtk, Pango, Gdk

from .ui_util import css_color_class, short_date

DRAG_PREFIX = "dadsfam-mail-keys:"
_UNSET = object()


class MessageItem(GObject.Object):
    __gtype_name__ = "DfMessageItem"

    def __init__(self, row, color, show_account):
        super().__init__()
        self.row = row
        self.color = color
        self.show_account = show_account
        self.widget = None   # the row on screen showing this item, if any

    @property
    def key(self):
        return (self.row["account"], self.row["folder"], self.row["uid"])

    @property
    def keys(self):
        """Every message this row stands for (a whole conversation when grouped)."""
        return self.row.get("_keys") or [self.key]

    @property
    def count(self):
        return len(self.keys)


def _flat_button(icon, tip):
    b = Gtk.Button(icon_name=icon, tooltip_text=tip, valign=Gtk.Align.CENTER)
    b.add_css_class("flat")
    b.add_css_class("circular")
    b.add_css_class("quick-btn")
    b.set_focusable(False)
    return b


def _chip(text, css, tip=None):
    w = Gtk.Label(valign=Gtk.Align.CENTER)
    if text:
        w.set_label(text)
    if tip:
        w.set_tooltip_text(tip)
    w.add_css_class(css)
    return w


def _icon(name, css):
    w = Gtk.Image(icon_name=name)
    w.add_css_class(css)
    return w


_AVATAR_COLORS = 14


def _initials(text):
    """Like the libadwaita avatar: the first letter of the first two words."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in (text or "")).split() if w]
    if not words:
        return "?"
    return (words[0][0] + (words[1][0] if len(words) > 1 else "")).upper()


class LightAvatar(Gtk.Label):
    """A round coloured circle with initials. Looks like the libadwaita avatar but is one label,
    so a list of 200 rows is ready about twice as fast (the libadwaita avatar was over half of what
    a row cost to make)."""

    def __init__(self, size):
        super().__init__(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, justify=Gtk.Justification.CENTER)
        self.add_css_class("light-avatar")
        self._color = None
        self._text = None
        self.set_size(size)

    def set_size(self, size):
        self._size = size
        self.set_size_request(size, size)
        for c in ("small", "big"):
            self.remove_css_class(c)
        self.add_css_class("small" if size < 36 else "big")

    def get_size(self):
        return self._size

    def set_text(self, text):
        if text == self._text:
            return
        self._text = text
        self.set_label(_initials(text))
        # the same colour for the same sender every time
        h = 0
        for ch in (text or "").lower():
            h = (h * 31 + ord(ch)) & 0xFFFFFFFF
        color = f"avatar-c{h % _AVATAR_COLORS + 1}"
        if color != self._color:
            if self._color:
                self.remove_css_class(self._color)
            self._color = color
            self.add_css_class(color)

    def get_text(self):
        return self._text


def _software():
    """Is the window drawn by the processor (Windows safe drawing)? Fades then cost several slow
    frames, so rows change at once instead."""
    try:
        from . import drawing
        return drawing.state.get("mode") == "safe" or drawing.state.get("software", False)
    except Exception:
        return False


class MessageRowWidget(Gtk.Box):
    def __init__(self, owner):
        super().__init__(spacing=10)
        self.owner = owner
        self.item = None
        self.add_css_class("message-row")
        self.stripe = Gtk.Box()
        self.stripe.add_css_class("account-stripe")
        self.append(self.stripe)

        # avatar, which turns into a tick box when you point at it or pick several
        fade = Gtk.StackTransitionType.NONE if _software() else Gtk.StackTransitionType.CROSSFADE
        self.pick_stack = Gtk.Stack(transition_type=fade, transition_duration=120, valign=Gtk.Align.START)
        self.avatar = LightAvatar(32 if MessageList.look["compact"] else 40)
        self.pick_stack.add_named(self.avatar, "avatar")
        self.check = None          # the tick box is made the first time it's needed
        self.append(self.pick_stack)

        col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        top = Gtk.Box(spacing=6)
        self.dot = Gtk.Box(valign=Gtk.Align.CENTER)
        self.dot.add_css_class("unread-dot")
        top.append(self.dot)
        self.sender = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.sender.add_css_class("sender")
        top.append(self.sender)
        # Chips and small icons that most rows don't show are made the first time a row needs
        # them: a list keeps up to 200 rows ready, and each part costs time to make and style.
        self.new_chip = self.count = self.spam_chip = None
        self.icon_reply = self.icon_attach = self.icon_star = None
        self._spacer = Gtk.Box(hexpand=True)
        top.append(self._spacer)
        self._top = top

        # the date, swapped for quick buttons while the pointer is over the row
        self.end_stack = Gtk.Stack(transition_type=fade, transition_duration=120,
                                   hhomogeneous=False, interpolate_size=True)
        self.date = Gtk.Label(xalign=1)
        self.date.add_css_class("date")
        self.end_stack.add_named(self.date, "date")
        self.q_read = self.q_star = None   # quick buttons are made the first time the pointer comes by
        top.append(self.end_stack)
        col.append(top)
        self.subject = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.subject.add_css_class("subject")
        col.append(self.subject)
        self.snippet = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, lines=1)
        self.snippet.add_css_class("snippet")
        col.append(self.snippet)
        self.append(col)
        self._color_class = None
        self._shown = {}
        self.hovered = False

        motion = Gtk.EventControllerMotion()
        self.set_has_tooltip(True)
        self.connect("query-tooltip", self._query_tooltip)
        motion.connect("enter", lambda *_: self._hover(True))
        motion.connect("leave", lambda *_: self._hover(False))
        self.add_controller(motion)

        drag = Gtk.DragSource(actions=Gdk.DragAction.MOVE)
        drag.connect("prepare", self._drag_prepare)
        drag.connect("drag-begin", self._drag_begin)
        self.add_controller(drag)

    # parts made on first use, each put in its place in the top line
    _ORDER = ("dot", "sender", "new_chip", "count", "spam_chip", "_spacer", "icon_reply", "icon_attach",
              "icon_star")
    _MAKERS = {
        "new_chip": lambda: _chip("NEW", "new-chip", "You haven't read this yet"),
        "count": lambda: _chip(None, "thread-count"),
        "spam_chip": lambda: _chip(None, "spam-chip"),
        "icon_reply": lambda: _icon("mail-replied-symbolic", "dim-label"),
        "icon_attach": lambda: _icon("mail-attachment-symbolic", "dim-label"),
        "icon_star": lambda: _icon("starred-symbolic", "star-on"),
    }

    def _part(self, name):
        w = getattr(self, name)
        if w is None:
            w = self._MAKERS[name]()
            prev = None
            for n in self._ORDER[:self._ORDER.index(name)]:
                if getattr(self, n) is not None:
                    prev = getattr(self, n)
            self._top.insert_child_after(w, prev)
            setattr(self, name, w)
        return w

    def _show_part(self, name, on):
        """Show or hide an optional part; one that was never needed isn't made just to hide it."""
        w = getattr(self, name)
        if on:
            self._part(name).set_visible(True)
        elif w is not None:
            w.set_visible(False)

    def _make_check(self):
        self.check = Gtk.CheckButton(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER,
                                     width_request=40, height_request=40, tooltip_text="Select")
        self.check.add_css_class("pick-check")
        self.check.set_focusable(False)
        self._check_handler = self.check.connect("toggled", self._on_check)
        self.pick_stack.add_named(self.check, "check")

    # pointer
    def _query_tooltip(self, _w, _x, _y, _kb, tooltip):
        # Worked out only when the pointer rests on the row: setting a tooltip on every row
        # each time the list changed was most of the cost of drawing a row.
        r = self.item.row if self.item is not None else None
        if not r:
            return False
        tip = f"{r['from_name']} <{r['from_addr']}>" if r["from_name"] else r["from_addr"]
        if not tip:
            return False
        tooltip.set_text(tip)
        return True

    def _make_quick(self):
        quick = Gtk.Box(spacing=0)
        quick.add_css_class("quick-actions")
        self.q_archive = _flat_button("dfm-archive-symbolic", "Archive")
        self.q_delete = _flat_button("user-trash-symbolic", "Delete")
        self.q_read = _flat_button("mail-unread-symbolic", "Mark as unread")
        self.q_star = _flat_button("non-starred-symbolic", "Star")
        for b, act in ((self.q_archive, "archive"), (self.q_delete, "delete"),
                       (self.q_read, "toggle-read"), (self.q_star, "toggle-star")):
            b.connect("clicked", lambda _b, a=act: self.item and self.owner.emit("quick", self.item, a))
            quick.append(b)
        self.end_stack.add_named(quick, "quick")
        self._sync_quick()

    def _sync_quick(self):
        if self.q_read is None or self.item is None:
            return
        r = self.item.row
        state = (not r["seen"], bool(r["flagged"]))
        if state == getattr(self, "_quick_state", None):
            return
        self._quick_state = state
        unread, starred = state
        self.q_read.set_icon_name("mail-read-symbolic" if unread else "mail-unread-symbolic")
        self.q_read.set_tooltip_text("Mark as read" if unread else "Mark as unread")
        self.q_star.set_icon_name("starred-symbolic" if starred else "non-starred-symbolic")
        self.q_star.set_tooltip_text("Remove star" if starred else "Star")

    def _hover(self, on):
        self.hovered = on
        if on and self.q_read is None:
            self._make_quick()
        self.end_stack.set_visible_child_name("quick" if on else "date")
        self.sync_pick()

    def sync_pick(self, selecting=None):
        if selecting is None:
            selecting = self.owner.selecting()
        picked = bool(self.item) and self.owner.is_selected(self.item)
        show_check = self.hovered or selecting
        if show_check and self.check is None:
            self._make_check()
        vis = MessageList.look["avatars"] or selecting
        if self.pick_stack.get_visible() != vis:
            self.pick_stack.set_visible(vis)
        if self.check is not None:
            active = picked and selecting
            if self.check.get_active() != active:
                self.check.handler_block(self._check_handler)
                self.check.set_active(active)
                self.check.handler_unblock(self._check_handler)
        want = "check" if show_check else "avatar"
        if self.pick_stack.get_visible_child_name() != want:
            self.pick_stack.set_visible_child_name(want)

    def _on_check(self, btn):
        if self.item:
            self.owner.toggle_pick(self.item, btn.get_active())

    # dragging onto a folder
    def _drag_prepare(self, src, x, y):
        if not self.item:
            return None
        items = self.owner.selected_items()
        if self.item not in items:
            items = [self.item]
        keys = [list(k) for it in items for k in it.keys]
        return Gdk.ContentProvider.new_for_value(DRAG_PREFIX + json.dumps(keys))

    def _drag_begin(self, src, drag):
        items = self.owner.selected_items()
        n = sum(it.count for it in items) if self.item in items else (self.item.count if self.item else 1)
        lbl = Gtk.Label(label=f"Move {n} message{'s' if n != 1 else ''}")
        lbl.add_css_class("drag-chip")
        icon = Gtk.DragIcon.get_for_drag(drag)
        icon.set_child(lbl)

    def bind(self, item):
        old = getattr(self, "item", None)
        if old is not None and old is not item and old.widget is self:
            old.widget = None
        self.item = item
        item.widget = self
        r = item.row
        in_sent = r.get("_sent_view")
        who = r.get("_people") or (r["to_addrs"] if in_sent else (r["from_name"] or r["from_addr"]
                                                                   or "Unknown sender"))
        if in_sent and not r.get("_people"):
            who = "To: " + (who or "(no recipient)")
        set_ = self._set
        set_("sender", who, self.sender.set_label)
        set_("count", item.count, self._show_count)
        set_("avatar", r["from_name"] or r["from_addr"] or "?", self.avatar.set_text)
        set_("subject", r["subject"] or "(no subject)", self.subject.set_label)
        snip = r["snippet"] or ""
        set_("snippet", (snip, MessageList.look["previews"]),
             lambda v: (self.snippet.set_label(v[0]), self.snippet.set_visible(bool(v[0]) and v[1])))
        set_("date", short_date(r["date"]), self.date.set_label)
        unread = not r["seen"]
        set_("unread", unread, self._show_unread)
        set_("attach", bool(r["attach"]), lambda on: self._show_part("icon_attach", on))
        set_("star", bool(r["flagged"]), lambda on: self._show_part("icon_star", on))
        set_("reply", bool(r["answered"]), lambda on: self._show_part("icon_reply", on))
        lab = ""
        if r.get("spam"):
            try:
                verdict = json.loads(r["spam"])
            except ValueError:
                verdict = {}
            if isinstance(verdict, dict) and verdict.get("taught") != "ham":
                lab = verdict.get("label") or ""
        if lab not in ("spam", "suspect") or r.get("folder") != "INBOX":
            lab = ""
        set_("spam", lab, self._show_spam)
        self._sync_quick()
        set_("color", (item.color, item.show_account), self._show_stripe)
        self.sync_pick()

    # Each part of the row is only touched when what it shows changes: swapping a style class
    # makes GTK work out the row's whole look again, which was most of the cost of a row.
    def _set(self, key, value, apply):
        if self._shown.get(key, _UNSET) != value:
            self._shown[key] = value
            apply(value)

    def _show_unread(self, unread):
        self.dot.set_visible(unread)
        self._show_part("new_chip", unread)
        (self.add_css_class if unread else self.remove_css_class)("unread")

    def _show_count(self, n):
        if n > 1:
            self._part("count").set_label(str(n))
        self._show_part("count", n > 1)

    def _show_spam(self, lab):
        self._show_part("spam_chip", bool(lab))
        if self.spam_chip is None:
            return
        if lab:
            self.spam_chip.set_label("Spam?" if lab == "spam" else "Suspicious")
        for c in ("spam", "suspect"):
            if c != lab:
                self.spam_chip.remove_css_class(c)
        if lab:
            self.spam_chip.add_css_class(lab)

    def _show_stripe(self, v):
        color, show = v
        name = css_color_class(self.stripe, color)
        if name != self._color_class:
            if self._color_class:
                self.stripe.remove_css_class(self._color_class)
            self._color_class = name
            self.stripe.add_css_class(name)
        self.stripe.set_visible(show)

    def unbind(self):
        it = getattr(self, "item", None)
        if it is not None and it.widget is self:
            it.widget = None
        self.item = None


class MessageList(Gtk.Box):
    __gsignals__ = {
        "open": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "multi": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "reached-end": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "context": (GObject.SignalFlags.RUN_FIRST, None, (object, float, float)),
        "quick": (GObject.SignalFlags.RUN_FIRST, None, (object, str)),
        "pop-out": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    # Appearance: shared by every list (set from Preferences > Appearance)
    look = {"previews": True, "avatars": True, "compact": False}

    def apply_look(self, previews, avatars, compact):
        MessageList.look = {"previews": bool(previews), "avatars": bool(avatars), "compact": bool(compact)}
        (self.view.add_css_class if compact else self.view.remove_css_class)("compact-list")
        for w in list(self._widgets):
            w.avatar.set_size(32 if compact else 40)
            if w.item is not None:
                w.bind(w.item)

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.model = Gio.ListStore(item_type=MessageItem)
        self.selection = Gtk.MultiSelection(model=self.model)
        self.selection.connect("selection-changed", self._on_sel)
        self._widgets = set()   # emptied as GTK tears rows down, so it never grows
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup)
        factory.connect("teardown", self._teardown)
        self._spare = []        # rows GTK let go of, kept to be used again (making a row is slow)
        factory.connect("bind", lambda f, li: li.get_child().bind(li.get_item()))
        factory.connect("unbind", lambda f, li: li.get_child().unbind())
        self.view = Gtk.ListView(model=self.selection, factory=factory, show_separators=True)
        self.view.add_css_class("navigation-sidebar")
        self.view.add_css_class("message-list")
        # double-click (or Enter) opens the message in a window of its own
        self.view.connect("activate", self._on_activate)
        self.scroller = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.scroller.set_child(self.view)
        self.scroller.get_vadjustment().connect("value-changed", self._on_scroll)
        self.append(self.scroller)
        self._muting = False
        self._picking = False
        click = Gtk.GestureClick(button=3)
        click.connect("pressed", self._on_right_click)
        self.view.add_controller(click)
        self._end_fired = False
        self._last_single = None

    # GTK keeps about 130 rows ready around what is on screen, so the pool holds two views' worth
    SPARE_ROWS = 300

    def _setup(self, factory, li):
        if self._spare:
            w = self._spare.pop()
            w.avatar.set_size(32 if MessageList.look["compact"] else 40)
        else:
            w = MessageRowWidget(self)
        self._widgets.add(w)
        li.set_child(w)
        # GTK has already taken the child off the list item by the time it says the row is gone,
        # so the list item remembers its row here (without this, no row was ever used again)
        li._dfm_row = w

    def _teardown(self, factory, li):
        w = li.get_child() or getattr(li, "_dfm_row", None)
        if w is None:
            return
        try:
            li._dfm_row = None
        except Exception:
            pass
        self._widgets.discard(w)
        if w.item is not None:
            w.unbind()
        if len(self._spare) < self.SPARE_ROWS:
            w.hovered = False
            w.end_stack.set_visible_child_name("date")
            if li.get_child() is w:
                li.set_child(None)
            if w.get_parent() is None:
                self._spare.append(w)

    # selection helpers
    def selected_positions(self):
        bits = self.selection.get_selection()
        out = []
        n = bits.get_size()
        if n == 0:
            return out
        ok, it, pos = Gtk.BitsetIter.init_first(bits)
        while ok:
            out.append(pos)
            ok, pos = it.next()
        return out

    def selected_items(self):
        return [self.model.get_item(i) for i in self.selected_positions()]

    def selecting(self):
        return self._picking or len(self.selected_positions()) > 1

    def is_selected(self, item):
        i = self.index_of(item.key)
        return i >= 0 and self.selection.is_selected(i)

    def toggle_pick(self, item, on):
        i = self.index_of(item.key)
        if i < 0:
            return
        starting = not self._picking
        self._picking = True
        self._muting = True
        if starting:
            # ticking a box starts a fresh pick; the open message isn't part of it
            self.selection.unselect_all()
        if on:
            self.selection.select_item(i, False)
        else:
            self.selection.unselect_item(i)
        self._muting = False
        if not self.selected_positions():
            self._picking = False
        self._sync_widgets()
        self._emit_selection()

    def select_all(self):
        self._picking = True
        self._muting = True
        self.selection.select_all()
        self._muting = False
        self._sync_widgets()
        self._emit_selection()

    def clear_selection(self):
        self._picking = False
        self._muting = True
        self.selection.unselect_all()
        self._muting = False
        self._sync_widgets()

    def _sync_widgets(self):
        selecting = self.selecting()
        for w in list(self._widgets):
            if w.item is not None:
                w.sync_pick(selecting)

    # rows
    @staticmethod
    def _sig(row, color, show_account):
        """What a row shows; when it hasn't changed the row isn't redrawn."""
        return (row["account"], row["folder"], row["uid"], row.get("seen"), row.get("flagged"),
                row.get("answered"), row.get("attach"), row.get("subject"), row.get("snippet"),
                row.get("spam"), row.get("date"), row.get("_people"), tuple(row.get("_keys") or ()),
                row.get("_sent_view"), color, show_account)

    def _reindex(self, rows=None):
        """Where each message sits in the list. Worked out from the rows themselves (the list holds
        them in the same order): asking GTK for every item one by one took most of a second on big lists."""
        idx = {}
        if rows is None:
            for i in range(self.model.get_n_items()):
                for k in self.model.get_item(i).keys:
                    idx.setdefault(k, i)
        else:
            setd = idx.setdefault
            for i, r in enumerate(rows):
                ks = r.get("_keys")
                if ks:
                    for k in ks:
                        setd(k, i)
                else:
                    setd((r["account"], r["folder"], r["uid"]), i)
        self._index = idx

    def set_rows(self, rows, colors, show_account, keep_key=None, keep_keys=None):
        """Show these rows. Only the rows that changed are replaced, so a sync that finds one new
        message doesn't redraw thousands of rows (that was the lag with big mailboxes)."""
        n_old = self.model.get_n_items()
        old_sigs = getattr(self, "_sigs", [])
        new_sigs = [self._sig(r, colors.get(r["account"], "#3584e4"), show_account) for r in rows]
        want = set(keep_keys or ())
        if keep_key:
            want.add(keep_key)
        self._muting = True
        if len(old_sigs) != n_old:
            ops = [("replace", 0, n_old, 0, len(new_sigs))]
        elif old_sigs == new_sigs:
            ops = []
        else:
            # Line the old and new lists up by which message each row is, so new mail at the top or a
            # changed flag touches only those rows and everything else stays as it is.
            old_ids = [sg[:3] + (sg[12],) for sg in old_sigs]
            new_ids = [sg[:3] + (sg[12],) for sg in new_sigs]
            sm = difflib.SequenceMatcher(None, old_ids, new_ids, autojunk=False)
            ops = sm.get_opcodes()
            changes = [k for k, op in enumerate(ops) if op[0] != "equal"]
            if len(changes) > 1:
                # GTK redraws the rows on screen once per change, so several changes go in as one
                a, b = changes[0], changes[-1]
                mid = ("merge", ops[a][1], ops[b][2], ops[a][3], ops[b][4], ops[a:b + 1])
                ops = ops[:a] + [mid] + ops[b + 1:]
        for op in reversed(ops):
            tag, i1, i2, j1, j2 = op[:5]
            if tag == "merge":
                items = []
                for sub in op[5]:
                    if sub[0] == "equal":
                        for i, j in zip(range(sub[1], sub[2]), range(sub[3], sub[4])):
                            it = self.model.get_item(i)
                            it.row = rows[j]
                            it.color = colors.get(rows[j]["account"], "#3584e4")
                            it.show_account = show_account
                            items.append(it)
                    else:
                        items += [MessageItem(r, colors.get(r["account"], "#3584e4"), show_account)
                                  for r in rows[sub[3]:sub[4]]]
                self.model.splice(i1, i2 - i1, items)
                continue
            if tag == "equal":
                # same messages: redraw only the rows that changed and are on screen
                for i, j in zip(range(i1, i2), range(j1, j2)):
                    if old_sigs[i] == new_sigs[j]:
                        continue
                    it = self.model.get_item(i)
                    it.row = rows[j]
                    it.color = colors.get(rows[j]["account"], "#3584e4")
                    it.show_account = show_account
                    w = it.widget
                    if w is not None and getattr(w, "item", None) is it:
                        w.bind(it)
                continue
            items = [MessageItem(r, colors.get(r["account"], "#3584e4"), show_account) for r in rows[j1:j2]]
            self.model.splice(i1, i2 - i1, items)
        self._sigs = new_sigs
        self._reindex(rows)
        # keep the same selection without touching it when nothing it covers moved
        sel_now = set(self.selected_positions())
        sel_want = set()
        for k in want:
            i = self._index.get(k)
            if i is not None:
                sel_want.add(i)
        if sel_now != sel_want:
            self.selection.unselect_all()
            for i in sorted(sel_want):
                self.selection.select_item(i, False)
        if self._picking and not self.selected_positions():
            self._picking = False
        self._muting = False
        self._end_fired = False
        self._sync_widgets()

    def scroll_top(self):
        self.scroller.get_vadjustment().set_value(0)

    def selected_item(self):
        pos = self.selected_positions()
        return self.model.get_item(pos[0]) if len(pos) == 1 else None

    def index_of(self, key):
        i = getattr(self, "_index", {}).get(key)
        if i is not None and i < self.model.get_n_items():
            return i
        return -1

    def item_for(self, key):
        i = self.index_of(key)
        return self.model.get_item(i) if i >= 0 else None

    def select_index(self, i):
        n = self.model.get_n_items()
        self._picking = False
        if n == 0:
            self.selection.unselect_all()
            return
        i = max(0, min(i, n - 1))
        self.selection.select_item(i, True)
        try:
            self.view.scroll_to(i, Gtk.ListScrollFlags.FOCUS, None)
        except (AttributeError, TypeError):
            pass

    def refresh_item(self, key, **changes):
        i = self.index_of(key)
        if i < 0:
            return
        it = self.model.get_item(i)
        it.row.update(changes)
        if i < len(getattr(self, "_sigs", [])):
            self._sigs[i] = self._sig(it.row, it.color, it.show_account)
        # Redraw the row in place. Newer GTK doesn't redraw a row when the same item is put back
        # in the list, so read/unread only showed after clicking the folder again.
        w = it.widget
        if w is not None and getattr(w, "item", None) is it:
            w.bind(it)

    def _on_sel(self, *_):
        if self._muting:
            return
        if self._picking and len(self.selected_positions()) <= 1:
            self._picking = False     # a plain click leaves "pick several" mode
        self._sync_widgets()
        self._emit_selection()

    def _emit_selection(self):
        items = self.selected_items()
        if len(items) == 1 and not self._picking:
            self.emit("open", items[0])
        elif len(items) >= 1 and (self._picking or len(items) > 1):
            self.emit("multi", items)
        elif not items:
            self.emit("multi", [])

    def _on_activate(self, view, pos):
        it = self.model.get_item(pos)
        if it is not None and not self.selecting():
            self.emit("pop-out", it)

    def _on_scroll(self, adj):
        if adj.get_upper() <= adj.get_page_size():
            return
        if adj.get_value() + adj.get_page_size() >= adj.get_upper() - 200:
            if not self._end_fired:
                self._end_fired = True
                self.emit("reached-end")
        else:
            self._end_fired = False

    def _on_right_click(self, gesture, n, x, y):
        picked = self.view.pick(x, y, Gtk.PickFlags.DEFAULT)
        w = picked
        while w is not None and not isinstance(w, MessageRowWidget):
            w = w.get_parent()
        if w is None:
            return
        item = getattr(w, "item", None)
        if item is None:
            return
        pos = self.index_of(item.key)
        if pos >= 0 and not self.selection.is_selected(pos):
            self.select_index(pos)
        self.emit("context", item, x, y)


def parse_drag(value):
    if isinstance(value, str) and value.startswith(DRAG_PREFIX):
        try:
            return [tuple(k) for k in json.loads(value[len(DRAG_PREFIX):])]
        except ValueError:
            return []
    return []
