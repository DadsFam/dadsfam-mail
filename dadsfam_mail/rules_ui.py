"""Rules: the page in Settings, and the window where you make one."""
import re

from gi.repository import Adw, Gdk, GLib, Gtk

from . import folders as F
from . import rules as R
from .setrows import Part, button
from .widgets import (Avatar, Item, Note, WrapBox, box, empty, icon, menu_button, name_it, picture_button, spinner, text)

RECENT, LAST = "recent_rule_folders", "rule_last_account"


# ---------------------------------------------------------------- folders for a rule
def folder_label(app, account_id, path):
    f = app.store.folder(account_id, path) if account_id else None
    return F.place(f) if f else path


def folder_entries(app, account_id):
    """Every folder a rule can use: dicts with name, value (what the rule keeps), place and the mailboxes that have it.
    A rule for every mailbox keeps the folder's own name, so it works in each of them."""
    out, seen = [], {}
    for a in [a for a in app.config.accounts if a.enabled and (not account_id or a.id == account_id)]:
        for f in sorted(app.store.folders(a.id), key=lambda f: f["path"].lower()):
            if not f["selectable"] or f["special"] in ("inbox", "trash", "junk", "drafts", "sent", "all", "starred"):
                continue
            value = f["path"] if account_id else (f["path"].split(f["delim"])[-1] if f["delim"] else f["path"])
            e = seen.get(value.lower())
            if e is None:
                e = seen[value.lower()] = {"name": F.name(f), "value": value, "place": F.place(f), "where": []}
                out.append(e)
            if not any(x == a.id for x, _t, _p in e["where"]):
                e["where"].append((a.id, a.title, f["path"]))
    return out


def remember_folder(app, account_id, value):
    if value:
        old = [r for r in (app.config.get(RECENT) or []) if isinstance(r, dict)
               and not (r.get("account", "") == (account_id or "") and r.get("value", "").lower() == value.lower())]
        app.config.set(RECENT, ([{"account": account_id or "", "value": value}] + old)[:20])


def describe(rule, app):
    acc = app.config.account(rule.get("account")) if rule.get("account") else None
    return R.describe(rule, folder_label=lambda f: folder_label(app, rule.get("account"), f) if acc else f,
                      account_title=acc.title if acc else None)


class FolderButton(Gtk.MenuButton):
    """Shows the folder; pressing it opens a list you can search by typing. A folder that isn't there yet is made
    the first time the rule needs it."""

    def __init__(self, dialog, value=""):
        super().__init__(hexpand=True, tooltip_text="Pick the folder", popover=Gtk.Popover(has_arrow=False))
        self.dialog, self.value = dialog, value or ""
        self.words = text("", cut=True, expand=True)
        self.set_child(box(icon("folder", 17), self.words, icon("chevron-down", 13), gap=9))
        self.set_create_popup_func(lambda *_: self._fill())
        self.show_value()

    def show_value(self):
        aid = self.dialog.account_id()
        self.words.set_label((folder_label(self.dialog.app, aid, self.value) if aid else self.value) or "Pick a folder")
        (self.words.remove_css_class if self.value else self.words.add_css_class)("dim")

    def pick(self, value, where=()):
        aid = self.dialog.account_id()
        if not aid and len(where) == 1 and self.dialog.narrow_to(where[0][0]):
            aid, value = where[0][0], where[0][2]          # only one mailbox has it, so the rule is for that one
        self.value = value
        remember_folder(self.dialog.app, aid, value)
        self.popdown()
        self.show_value()
        self.dialog.changed()

    def _fill(self):
        app, aid = self.dialog.app, self.dialog.account_id()
        recent = [r["value"].lower() for r in (app.config.get(RECENT) or []) if isinstance(r, dict) and r.get("account", "") == aid]
        entries = sorted(folder_entries(app, aid), key=lambda e: (recent.index(e["value"].lower()) if e["value"].lower() in recent else 99,
                                                                  e["place"].lower()))
        find = Gtk.SearchEntry(placeholder_text="Find a folder, or type a new name", margin_start=4, margin_end=4, margin_top=4)
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lst.add_css_class("nav-list")
        rows = []
        many = sum(1 for a in app.config.accounts if a.enabled) > 1
        for e in entries:
            under = ", ".join(t for _a, t, _p in e["where"]) if many and not aid else ""
            place = e["place"] if e["place"] != e["name"] else ""
            row = Gtk.ListBoxRow(child=box(icon("history" if e["value"].lower() in recent else "folder", 17),
                                           box(text(e["name"], cut=True), text("  ·  ".join(x for x in (place, under) if x), ("dim", "small"), cut=True)
                                               if place or under else None, vertical=True, hexpand=True, valign=Gtk.Align.CENTER, margin_top=3, margin_bottom=3),
                                           icon("check", 15, "accent-text") if e["value"].lower() == self.value.lower() else None, gap=11))
            row.entry = e
            row.words = f"{e['name']} {e['place']} {under}".lower()
            rows.append(row)
            lst.append(row)
        new_words = text("", cut=True, expand=True)
        new = Gtk.ListBoxRow(child=box(icon("folder-add", 17), new_words, gap=11))
        new.entry = None
        lst.append(new)

        def typed():
            return find.get_text().strip()

        def shows(r):
            q = typed().lower()
            if r is new:
                return bool(q) and not any(x.entry["name"].lower() == q or x.entry["value"].lower() == q for x in rows)
            return all(w in r.words for w in q.split())

        def rank(r):
            q = typed().lower()
            if r is new:
                return 9
            return 0 if not q or r.entry["name"].lower().startswith(q) else 1

        def again(*_):
            new_words.set_label(f"Make a new folder called “{typed()}”")
            lst.invalidate_filter()
            lst.invalidate_sort()

        def go(_l, row):
            self.pick(row.entry["value"] if row.entry else typed(), row.entry["where"] if row.entry else ())

        def first(*_):
            hits = sorted((r for r in rows + [new] if shows(r)), key=rank)
            if hits:
                go(lst, hits[0])
        order = {r: i for i, r in enumerate(rows + [new])}
        lst.set_filter_func(shows)
        lst.set_sort_func(lambda a, b: ((rank(a), order[a]) > (rank(b), order[b])) - ((rank(a), order[a]) < (rank(b), order[b])))
        lst.connect("row-activated", go)
        lst.set_placeholder(text("No folders yet. Type a name to make one.", "dim", xalign=0.5, wrap=True))
        find.connect("search-changed", again)
        find.connect("activate", first)
        down = Gtk.EventControllerKey()
        down.connect("key-pressed", lambda _c, k, *_: k == Gdk.KEY_Down and lst.child_focus(Gtk.DirectionType.TAB_FORWARD))
        find.add_controller(down)
        again()
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, max_content_height=330, child=lst)
        pop = self.get_popover()
        pop.set_child(box(find, sc, vertical=True, gap=6, width_request=330))
        self._find, self._list, self._rows = find, lst, rows
        GLib.idle_add(lambda: (find.grab_focus(), False)[1])


# ---------------------------------------------------------------- the lines of a rule
def drop(choices, value, tip, run):
    d = Gtk.DropDown.new_from_strings([words for _k, words in choices])
    d.keys = [k for k, _w in choices]
    d.set_selected(d.keys.index(value) if value in d.keys else 0)
    d.set_tooltip_text(tip)
    d.set_valign(Gtk.Align.CENTER)
    d.value = lambda: d.keys[d.get_selected()]
    d.connect("notify::selected", lambda *_: run())
    return d


class Condition(Gtk.Box):
    def __init__(self, dialog, cond):
        super().__init__(margin_top=9, margin_bottom=9, margin_start=12, margin_end=8)
        self.dialog = dialog
        self.field = drop(R.FIELDS, cond.get("field"), "What to look at", self._shape)
        self.op = drop(R.OPS, cond.get("op"), "How to look", dialog.changed)
        self.header = Gtk.Entry(text=cond.get("header") or "", width_chars=12, placeholder_text="List-Id", tooltip_text="The name of the line, like List-Id",
                                valign=Gtk.Align.CENTER)
        self.entry = Gtk.Entry(text=cond.get("value") or "", hexpand=True, width_chars=16, valign=Gtk.Align.CENTER)
        self.away = picture_button("close", "Take this line away", lambda: dialog.remove(self), size=15)
        self.away.set_valign(Gtk.Align.CENTER)
        row = WrapBox(gap=8, row_gap=7, fill_last=True, hexpand=True)
        for w in (self.field, self.header, self.op, self.entry):
            row.append(w)
        self.append(row)
        self.append(self.away)
        self.header.connect("changed", lambda *_: dialog.changed())
        self.entry.connect("changed", lambda *_: dialog.changed())
        self._shape(first=True)

    def _shape(self, first=False):
        f = self.field.value()
        flag = f in R.FLAG_FIELDS
        self.op.set_visible(not flag)
        self.entry.set_visible(not flag)
        self.header.set_visible(f == "header")
        self.entry.set_placeholder_text({"header": "Empty means: the line is there", "from": "A name or an address", "to": "A name or an address",
                                         "people": "A name or an address", "from_domain": "takealot.com"}.get(f, "A word or a few words"))
        name_it(self.entry, "What to look for")
        if not first:
            self.dialog.changed()

    def set(self, cond):
        self.field.set_selected(self.field.keys.index(cond["field"]))
        self.op.set_selected(self.op.keys.index(cond.get("op", "contains")))
        self.header.set_text(cond.get("header", ""))
        self.entry.set_text(cond.get("value", ""))

    def value(self):
        d = {"field": self.field.value(), "op": self.op.value(), "value": self.entry.get_text().strip()}
        if d["field"] == "header":
            d["header"] = self.header.get_text().strip().rstrip(":")
        return d


class Action(Gtk.Box):
    def __init__(self, dialog, act):
        super().__init__(margin_top=9, margin_bottom=9, margin_start=12, margin_end=8)
        self.dialog = dialog
        self.do = drop(R.ACTIONS, act.get("do"), "What to do with it", self._shape)
        self.folder = FolderButton(dialog, act.get("folder") or "")
        self.away = picture_button("close", "Take this line away", lambda: dialog.remove(self), size=15)
        self.away.set_valign(Gtk.Align.CENTER)
        row = WrapBox(gap=8, row_gap=7, fill_last=True, hexpand=True)
        self.fill = box(hexpand=True)
        for w in (self.do, self.folder, self.fill):
            row.append(w)
        self.append(row)
        self.append(self.away)
        self._shape(first=True)

    def _shape(self, first=False):
        place = self.do.value() in ("move", "copy")
        self.folder.set_visible(place)
        self.fill.set_visible(not place)
        if not first:
            self.dialog.changed()

    def value(self):
        d = {"do": self.do.value()}
        if d["do"] in ("move", "copy"):
            d["folder"] = self.folder.value.strip()
        return d


# ---------------------------------------------------------------- one rule
def default_account(app, sample=None):
    """The mailbox a new rule is for: the message's own, the one you're looking at, the one of your last rule."""
    ids = {a.id for a in app.config.accounts}
    if sample and sample[0] and sample[0][0] in ids:
        return sample[0][0]
    win = app.window.window if app.window else None
    view = win.listpane.view if win is not None else ("", "", "")
    if view[0] == "folder" and view[1] in ids:
        return view[1]
    last = app.config.get(LAST)
    if isinstance(last, str) and (last == "" or last in ids):
        return last
    on = [a for a in app.config.accounts if a.enabled]
    return on[0].id if len(on) == 1 else ""


def like_this(pm):
    """Ways to say "mail like this one": [(words, condition)]"""
    addr = (pm.from_addr or "").lower()
    out = [(f"From {pm.from_name or addr}", {"field": "from", "op": "contains", "value": addr})] if addr else []
    dom = addr.rpartition("@")[2]
    if dom and dom not in ("gmail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com", "live.com"):
        out.append((f"From anybody at {dom}", {"field": "from_domain", "op": "is", "value": dom}))
    lid = re.search(r"<([^<>\s]+)>", str(pm.msg.get("List-Id") or ""))
    if lid:
        out.append(("From this mailing list", {"field": "header", "header": "List-Id", "op": "contains", "value": lid.group(1)}))
    subject = re.sub(r"^((re|fw|fwd|aw)\s*:\s*)+", "", pm.subject or "", flags=re.I).strip()
    words = re.sub(r"[\s#:–-]*\d[\d\s/.,:-]*$", "", subject).strip()           # "Invoice 4471" -> "Invoice"
    if words and words != "(no subject)":
        out.append((f"With “{words[:28]}{'…' if len(words) > 28 else ''}” in the subject", {"field": "subject", "op": "contains", "value": words[:60].lower()}))
    return out


class RuleDialog(Adw.Dialog):
    def __init__(self, app, rule, new=False, on_saved=None, sample=None):
        super().__init__(title="New rule" if new else "Change the rule", content_width=680, content_height=740, width_request=340, height_request=360)
        self.app, self.new, self.on_saved = app, new, on_saved
        self.rule = R.upgrade(rule)
        self._chose_box = not new or bool(self.rule.get("account"))       # never change the mailbox you picked yourself
        self._look_id = self._timer = 0
        self.lines = {Condition: [], Action: []}
        hb = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        no = Gtk.Button(label="Cancel")
        no.connect("clicked", lambda *_: self.close())
        hb.pack_start(no)
        self.b_save = Gtk.Button(label="Save rule")
        self.b_save.add_css_class("suggested-action")
        self.b_save.connect("clicked", self._save)
        hb.pack_end(self.b_save)

        # which mailbox comes first in the code, because the folder buttons ask for it
        self.boxes = [("", "All my mailboxes")] + [(a.id, a.title) for a in app.config.accounts]
        self.account = Part.dress(Adw.ComboRow(), "In")
        self.account.add_prefix(icon("mailbox", 20))
        self.account.set_model(Gtk.StringList.new([w for _i, w in self.boxes]))
        aid = self.rule.get("account") or (default_account(app, sample) if new else "")
        self._quiet = True
        self.account.set_selected(next((n for n, b in enumerate(self.boxes) if b[0] == aid), 0))
        self._quiet = False
        self.account.connect("notify::selected", self._box_changed)

        col = box(vertical=True, gap=8, margin_start=18, margin_end=18, margin_top=4, margin_bottom=26)
        if sample:
            chips = WrapBox(gap=7, row_gap=7)
            first = None
            for words, cond in like_this(sample[1]):
                c = Gtk.ToggleButton(label=words, group=first)
                c.add_css_class("chip")
                c.get_child().set_ellipsize(3)
                first = first or c
                chips.append(c)
                c.connect("toggled", lambda b, x=cond: b.get_active() and self._like(x))
            if first is not None:
                col.append(text("Mail like this one", "section-title"))
                col.append(chips)
            self.first_chip = first
        col.append(self._heading("When a new message comes in and"))
        self.match = drop([("all", "all of these are true"), ("any", "any one of these is true")], self.rule.get("match"), "All of them, or just one", self.changed)
        self.match.set_halign(Gtk.Align.START)
        col.append(self.match)
        self.holders = {Condition: self._sheet(), Action: self._sheet()}
        col.append(self.holders[Condition])
        col.append(button("plus", "Look at something else too", lambda: self.add(Condition, {"field": "subject", "op": "contains", "value": ""}), css=("flat",), size=15))
        col.get_last_child().set_halign(Gtk.Align.START)
        col.append(self._heading("then"))
        col.append(self.holders[Action])
        col.append(button("plus", "Do something else too", lambda: self.add(Action, {"do": "read"}), css=("flat",), size=15))
        col.get_last_child().set_halign(Gtk.Align.START)

        more = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, margin_top=10)
        more.add_css_class("boxed-list")
        if len(app.config.accounts) > 1:
            more.append(self.account)
        self.name = Adw.EntryRow(title="Name of the rule (I make one up when it's empty)")
        self.name.set_text(self.rule.get("name") or "")
        more.append(self.name)
        self.stop = Part.dress(Adw.SwitchRow(), "Skip my other rules for it", "When this rule moved a message, the rules below it leave it alone")
        self.stop.set_active(self.rule.get("stop", True))
        more.append(self.stop)
        self.now = Part.dress(Adw.SwitchRow(), "Also do it with what's in my Inbox now", "Only this rule, and you can undo it")
        self.now.set_active(new)
        more.append(self.now)
        col.append(more)
        self.looks = Note("search", "info", "", "")
        self.looks.set_margin_top(10)
        col.append(self.looks)

        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, child=Adw.Clamp(child=col, maximum_size=680))
        tv = Adw.ToolbarView(content=sc)
        tv.add_top_bar(hb)
        self.set_child(tv)
        for c in self.rule["conditions"] or [{"field": "from"}]:
            self.add(Condition, c, quiet=True)
        for a in self.rule["actions"] or [{"do": "move"}]:
            self.add(Action, a, quiet=True)
        self.changed()

    def present(self, parent=None):
        Adw.Dialog.present(self, parent)
        if self.new:
            GLib.timeout_add(250, lambda: (self.lines[Condition][0].entry.grab_focus(), False)[1])

    @staticmethod
    def _heading(words):
        w = text(words, "strong")
        w.set_margin_top(12)
        return w

    @staticmethod
    def _sheet():
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        lst.add_css_class("boxed-list")
        return lst

    # ------------------------------------------------------------ lines
    def add(self, kind, value, quiet=False):
        w = kind(self, value)
        self.lines[kind].append(w)
        self.holders[kind].append(Gtk.ListBoxRow(child=w, activatable=False, focusable=False))
        self._tidy()
        if not quiet:
            self.changed()
            GLib.idle_add(lambda: ((w.entry if kind is Condition else w.do).grab_focus(), False)[1])

    def remove(self, w):
        kind = type(w)
        if len(self.lines[kind]) > 1:
            self.lines[kind].remove(w)
            self.holders[kind].remove(w.get_parent())
            self._tidy()
            self.changed()

    def _tidy(self):
        for lines in self.lines.values():
            for w in lines:
                w.away.set_visible(len(lines) > 1)
        self.match.set_visible(len(self.lines[Condition]) > 1)

    def _like(self, cond):
        self.lines[Condition][0].set(cond)
        name = self.name.get_text()
        if self.new and (not name or name == self.rule.get("name")):
            self.name.set_text("")

    # ------------------------------------------------------------ mailbox
    def account_id(self):
        return self.boxes[self.account.get_selected()][0]

    def _box_changed(self, *_):
        if not self._quiet:
            self._chose_box = True
        for a in self.lines[Action]:
            a.folder.show_value()
        self.changed()

    def narrow_to(self, aid):
        """You picked a folder only one mailbox has: the rule is for that mailbox then."""
        if self._chose_box or self.account_id() or sum(1 for a in self.app.config.accounts if a.enabled) < 2:
            return False
        self._quiet = True
        self.account.set_selected(next(n for n, b in enumerate(self.boxes) if b[0] == aid))
        self._quiet = False
        return True

    # ------------------------------------------------------------ is it right?
    def current(self):
        r = dict(self.rule)
        r.update(account=self.account_id(), match=self.match.value(), conditions=[c.value() for c in self.lines[Condition]],
                 actions=[a.value() for a in self.lines[Action]], stop=self.stop.get_active(), enabled=True)
        return r

    @staticmethod
    def problem(r):
        if not any(c["field"] in R.FLAG_FIELDS or c["value"] or (c["field"] == "header" and c.get("header")) for c in r["conditions"]):
            return "Type what to look for."
        if any(a["do"] in ("move", "copy") and not a.get("folder") for a in r["actions"]):
            return "Pick the folder it must go to."
        return ""

    def changed(self):
        if not hasattr(self, "looks"):
            return
        r = self.current()
        why = self.problem(r)
        self.b_save.set_sensitive(not why)
        self._look_id += 1
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        empty(self.looks.side)
        if why:
            self._found(None)
            self.looks.say("", why, "info", "bulb")
            return

        def go(n=self._look_id):
            self._timer = 0
            self.app.service.helper.submit(lambda: self._search(r), lambda got, err: n == self._look_id and not err and self._show(r, got), key="rule")
            return False
        self._timer = GLib.timeout_add(250, go)

    def _search(self, r):
        """(in the background) What it would catch in the Inboxes."""
        n, some = 0, []
        for a in self.app.config.accounts:
            if a.enabled and r["account"] in ("", a.id):
                for row in self.app.store.list_messages(a.id, "INBOX", limit=5000):
                    if R.matches(r, row, a.id, a.email):
                        n += 1
                        if len(some) < 4:
                            some.append(row)
        return n, some

    def _found(self, rows):
        old = getattr(self, "_list", None)
        if old is not None:
            self.looks.body.remove(old)
        self._list = None
        if rows:
            self._list = box(vertical=True, gap=6, margin_top=8)
            for m in rows:
                who = m["from_name"] or m["from_addr"] or "?"
                self._list.append(box(Avatar(24, m["from_name"], m["from_addr"]), text(who, "strong", cut=True), text(m["subject"] or "(no subject)", "dim", cut=True, expand=True), gap=8))
            self.looks.body.append(self._list)

    def _show(self, r, got):
        n, rows = got
        self._found(rows)
        used = {c["field"] for c in r["conditions"]}
        if n:
            self.looks.say(f"It catches {n} message{'s' if n != 1 else ''} in your Inbox now" + (", like these" if n > len(rows) else ""), "", "good", "check-circle")
        elif "header" in used:
            self.looks.say("I can only see hidden header lines when a message arrives", "So I can't show you now what it catches.", "info", "info")
        else:
            self.looks.say("Nothing in your Inbox matches now", "It still catches new mail that does." + (" (Here I only looked at the first words of each message.)" if used & {"body", "any"} else ""), "info", "info")

    # ------------------------------------------------------------ saving
    def _save(self, *_):
        r = self.current()
        if self.problem(r):
            return
        cfg = self.app.config
        first = next((c for c in r["conditions"] if c["value"]), None)
        r["name"] = self.name.get_text().strip() or (f"“{first['value']}”" if first else dict(R.FIELDS)[r["conditions"][0]["field"]])
        rules = R.upgrade_all(cfg.get("rules") or [])
        at = next((i for i, x in enumerate(rules) if x["id"] == r["id"]), None)
        if at is None:
            rules.append(r)
        else:
            r["enabled"] = rules[at].get("enabled", True) or self.now.get_active()
            rules[at] = r
        cfg.set("rules", rules)
        if self.new:
            cfg.set(LAST, r["account"])
        for a in r["actions"]:
            remember_folder(self.app, r["account"], a.get("folder"))
        win = self.app.window.get()
        self.close()
        if self.on_saved:
            self.on_saved()
        elif win.dialog is not None:
            win.dialog.refresh_rules()
        if self.now.get_active():
            run_now(self.app, [r["id"]], "The rule is saved. ", account=r["account"])
        else:
            win.toast("The rule is saved. It sorts new mail as it comes in.")


def run_now(app, only=None, before="", account="", say=None):
    """Run rules on what's in the Inboxes, and offer to undo it."""
    win = app.window.get()
    say = say or win.toast
    on = [a for a in app.config.accounts if a.enabled and account in ("", a.id)]
    left, count, tickets, bad = [len(on)], [0], [], []

    def undo():
        for t in tickets:
            app.service.undo(t, lambda _r, err: err and say(str(err)))
        say("Brought back")

    def done(got, err):
        left[0] -= 1
        if err:
            bad.append(err)
        else:
            count[0] += got[0]
            tickets.extend(got[1])
        if left[0] == 0:
            n = count[0]
            words = f"{before}{n} message{'s' if n != 1 else ''} sorted" if n else f"{before}Nothing in your Inbox matched." if not bad else f"{before}{bad[0]}"
            say(words, "Undo" if tickets else None, undo if tickets else None, timeout=10 if tickets else 5)
    for a in on:
        app.service.run_rules(a.id, done, only)
    if not on:
        say("Add a mailbox first")


# ---------------------------------------------------------------- the page in Settings
IDEAS = (("Newsletters in their own folder", "newspaper mailing lists", "layers",
          {"name": "Newsletters", "match": "any", "conditions": [{"field": "header", "header": "List-Id", "op": "contains", "value": ""},
                                                                 {"field": "header", "header": "List-Unsubscribe", "op": "contains", "value": ""}],
           "actions": [{"do": "move", "folder": "Newsletters"}]}),
         ("Invoices and receipts together", "", "file-sheet",
          {"name": "Invoices", "match": "any", "conditions": [{"field": "subject", "op": "contains", "value": w} for w in ("invoice", "receipt", "faktuur")],
           "actions": [{"do": "move", "folder": "Invoices"}]}),
         ("A star on mail that's only for me", "", "star",
          {"name": "Only for me", "match": "all", "conditions": [{"field": "only_me", "op": "contains", "value": ""}], "actions": [{"do": "star"}]}))


def fill_rules(p):
    app, cfg = p.app, p.cfg
    rules = R.upgrade_all(cfg.get("rules") or [])

    def save(new):
        cfg.set("rules", new)
        p.refresh()

    def edit(rule, new=False):
        RuleDialog(app, dict(rule), new=new, on_saved=p.refresh).present(p.dialog)

    def flip(rid, on):
        cfg.set("rules", [dict(r, enabled=on) if r["id"] == rid else r for r in R.upgrade_all(cfg.get("rules") or [])])

    def move(i, by):
        new = list(rules)
        new[i], new[i + by] = new[i + by], new[i]
        save(new)

    def delete(r):
        was = R.upgrade_all(cfg.get("rules") or [])
        save([x for x in was if x["id"] != r["id"]])
        p.dialog.toast(f"“{r['name'] or 'The rule'}” is gone", "Undo", lambda: save(was), timeout=8)

    def copy(r):
        new = dict(r, id=R.new_rule()["id"], name=f"{r['name']} (copy)")
        i = next((n for n, x in enumerate(rules) if x["id"] == r["id"]), len(rules) - 1)
        save(rules[:i + 1] + [new] + rules[i + 1:])
        edit(new)
    p.group("Your rules", "They sort new mail the moment it comes in. The top one goes first.", also="filter sort automatic folder")
    for i, r in enumerate(rules):
        sw = Gtk.Switch(active=r.get("enabled", True), tooltip_text="On or off")
        name_it(sw, f"{r['name']} is on")
        sw.connect("notify::active", lambda s, _p, x=r["id"]: flip(x, s.get_active()))

        def more(r=r, i=i):
            return [[Item("Change…", "sliders", lambda: edit(r)), Item("Make another one like it", "copy", lambda: copy(r)),
                     Item("Do it with my Inbox now", "play", lambda: run_now(app, [r["id"]], account=r["account"], say=p.dialog.toast))],
                    [Item("Higher in the list", "up", lambda: move(i, -1), enabled=i > 0), Item("Lower in the list", "down", lambda: move(i, 1), enabled=i < len(rules) - 1)],
                    [Item("Delete", "trash", lambda: delete(r), danger=True)]]
        p.row(r.get("name") or "A rule without a name", describe(r, app), "filter",
              [sw, menu_button("more", "More", "Change, move or delete this rule", more, width=250)], run=lambda r=r: edit(r), also="rule filter")
    if not rules:
        p.row("No rules yet", "Say what must happen with which mail, and I do it from then on. You can also open a message and pick “Make a rule for mail like this”.", "filter")
    p.buttons(button("plus", "New rule", lambda: edit(R.new_rule(), True), css=("solid", "pill")),
              button("play", "Sort my Inbox now", lambda: run_now(app, say=p.dialog.toast), "Run every rule on what's in your Inboxes", css=("soft-button", "pill")) if rules else None)
    have = {r.get("name") for r in rules}
    ideas = [x for x in IDEAS if x[3]["name"] not in have]
    if ideas and len(rules) < 6:
        p.group("Ready-made ideas", "Pick one, look it over and save it.")
        for title, also, picture, rule in ideas:
            p.row(title, "", picture, run=lambda x=rule: edit(dict(R.new_rule(), **x), True), arrow=True, also=also + " rule")

    p.group("Your other computers", also="backup")

    def share(on):
        if on:
            app.service.share_rules_now()
            p.dialog.toast("Your other computers get your rules from now on")
    p.switch("The same rules on every computer",
             "Add the same mailbox on another computer, and it has your rules and blocked senders too. They travel in a hidden folder of your own "
             "mailbox. Passwords never do.", "sync_rules", run=share, also="sync share laptop")


__all__ = ["RuleDialog", "fill_rules", "run_now", "spinner"]
