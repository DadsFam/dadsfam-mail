"""The rules wizard: “When a new message arrives that … then …”, like Outlook and Gmail."""
import re

from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from . import rules as R
from .sidebar import FOLDER_NAMES
from .ui_util import esc, label


def folder_label(app, account_id, path):
    f = app.store.folder(account_id, path) if account_id else None
    if not f:
        return path
    return FOLDER_NAMES.get(f["special"], f["path"].split(f["delim"])[-1] if f["delim"] else f["path"])


def folder_choices(app, account_id):
    """[(shown name, value to save)] for the folder picker."""
    return [(c["name"], c["value"]) for c in folder_entries(app, account_id)]


def folder_entries(app, account_id):
    """Every folder a rule can move mail to, as dicts with the name, the value to save, the full path
    and which mailboxes have it. For a rule on all mailboxes the value is the folder's own name, so it
    works in each mailbox that has (or gets) a folder by that name."""
    out, by_value = [], {}
    accounts = [account_id] if account_id else [a.id for a in app.config.accounts if a.enabled]
    for aid in accounts:
        acc = app.config.account(aid)
        title = acc.title if acc else aid
        for f in sorted(app.store.folders(aid), key=lambda f: f["path"].lower()):
            if not f["selectable"] or f["special"] in ("inbox", "trash", "junk", "drafts", "sent", "all"):
                continue
            leaf = f["path"].split(f["delim"])[-1] if f["delim"] else f["path"]
            shown = FOLDER_NAMES.get(f["special"], leaf)
            value = f["path"] if account_id else leaf
            path = f["path"].replace(f["delim"], " › ") if f["delim"] else f["path"]
            e = by_value.get(value.lower())
            if e is not None:
                if title not in e["mailboxes"]:
                    e["mailboxes"].append(title)
                    e["accounts"].append((aid, f["path"]))
                continue
            e = {"name": shown, "value": value, "path": path, "mailboxes": [title], "accounts": [(aid, f["path"])]}
            by_value[value.lower()] = e
            out.append(e)
    return out


RECENT_KEY = "recent_rule_folders"


def recent_folders(app, account_id):
    return [r["value"] for r in (app.config.get(RECENT_KEY) or [])
            if isinstance(r, dict) and r.get("account", "") == (account_id or "")]


def remember_folder(app, account_id, value):
    if not value:
        return
    old = [r for r in (app.config.get(RECENT_KEY) or []) if isinstance(r, dict)
           and not (r.get("account", "") == (account_id or "") and r.get("value", "").lower() == value.lower())]
    app.config.set(RECENT_KEY, ([{"account": account_id or "", "value": value}] + old)[:20])


def _matches(query, *texts):
    hay = " ".join(t for t in texts if t).lower()
    return all(w in hay for w in query.lower().split())


class FolderPicker(Gtk.Button):
    """One big button showing the folder; pressing it opens a list you can search by typing.
    Recent folders come first, each shows which mailbox it is in, and a folder that doesn't exist
    yet can be made by typing its name."""

    def __init__(self, dialog, value=""):
        super().__init__(hexpand=True, tooltip_text="Choose the folder to move the mail to")
        self.dialog = dialog
        self._value = value or ""
        self.add_css_class("folder-picker")
        box = Gtk.Box(spacing=8)
        box.append(Gtk.Image(icon_name="folder-symbolic"))
        self.lbl = Gtk.Label(xalign=0, hexpand=True, ellipsize=Pango.EllipsizeMode.END)
        box.append(self.lbl)
        box.append(Gtk.Image(icon_name="pan-down-symbolic"))
        self.set_child(box)
        self.connect("clicked", lambda *_: self.open())
        self._show()

    # same calls as the text box this replaces
    def get_text(self):
        return self._value

    def set_text(self, value):
        self._value = (value or "").strip()
        self._show()
        self.dialog.changed()

    def _show(self):
        if not self._value:
            self.lbl.set_label("Choose a folder…")
            self.lbl.add_css_class("dim-label")
            return
        self.lbl.remove_css_class("dim-label")
        aid = self.dialog.account_id() if hasattr(self.dialog, "acc_row") else ""
        name = folder_label(self.dialog.app, aid, self._value) if aid else self._value
        self.lbl.set_label(name)

    def open(self):
        app, aid = self.dialog.app, self.dialog.account_id()
        entries = folder_entries(app, aid)
        recent = recent_folders(app, aid)
        rank = {v.lower(): i for i, v in enumerate(recent)}
        entries.sort(key=lambda e: (rank.get(e["value"].lower(), 999), e["path"].lower()))
        pop = Gtk.Popover(position=Gtk.PositionType.BOTTOM)
        pop.set_parent(self)
        pop.connect("closed", lambda p: GLib.idle_add(p.unparent))
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=8, margin_bottom=8,
                        margin_start=8, margin_end=8, width_request=440)
        search = Gtk.SearchEntry(placeholder_text="Type part of the folder name…")
        outer.append(search)
        lst = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, activate_on_single_click=True)
        lst.add_css_class("boxed-list")
        new_row = Adw.ActionRow(activatable=True)
        new_row.add_prefix(Gtk.Image(icon_name="folder-new-symbolic"))
        new_row.set_visible(False)
        new_row._value = None
        lst.append(new_row)
        rows = []
        header_recent = None
        for e in entries:
            if header_recent is None and e["value"].lower() in rank:
                header_recent = True
            row = Adw.ActionRow(title=esc(e["name"]), activatable=True)
            where = ", ".join(e["mailboxes"])
            sub = e["path"] if e["path"] != e["name"] else ""
            row.set_subtitle(esc(f"{sub}  ·  {where}" if sub else where))
            row.add_prefix(Gtk.Image(icon_name="document-open-recent-symbolic" if e["value"].lower() in rank
                                     else "folder-symbolic"))
            if e["value"].lower() == self._value.lower():
                row.add_suffix(Gtk.Image(icon_name="object-select-symbolic"))
            row._value = e["value"]
            row._entry = e
            rows.append(row)
            lst.append(row)
        empty = label("No folder has that name yet.", css=("dim-label",))
        empty.set_visible(False)
        sc = Gtk.ScrolledWindow(propagate_natural_height=True, max_content_height=380, min_content_height=120,
                                hscrollbar_policy=Gtk.PolicyType.NEVER)
        sc.set_child(lst)
        outer.append(sc)
        outer.append(empty)
        hint = label("Recent folders are at the top. A folder that doesn't exist yet is made the first time "
                     "the rule moves mail.", css=("dim-label", "caption"), wrap=True)
        outer.append(hint)
        pop.set_child(outer)

        order = {id(r): i for i, r in enumerate(rows)}

        def score(r):
            q = search.get_text().strip().lower()
            if not q or not hasattr(r, "_entry"):
                return 0
            name = r._entry["name"].lower()
            if name.startswith(q):
                return 1
            words = re.split(r"[\s›/._-]+", f"{name} {r._entry['path'].lower()}")
            if all(any(w.startswith(qw) for w in words) for qw in q.split()):
                return 2
            return 3

        def sort(a, b):
            if a is new_row or b is new_row:     # "make a new folder" goes under the folders that match
                return 1 if a is new_row else -1
            ka, kb = (score(a), order.get(id(a), 0)), (score(b), order.get(id(b), 0))
            return (ka > kb) - (ka < kb)

        lst.set_sort_func(sort)

        def refilter(*_):
            q = search.get_text().strip()
            lst.invalidate_sort()
            shown = 0
            for r in rows:
                e = r._entry
                ok = not q or _matches(q, e["name"], e["path"], " ".join(e["mailboxes"]))
                r.set_visible(ok)
                shown += ok
            exact = any(r._entry["value"].lower() == q.lower() or r._entry["name"].lower() == q.lower()
                        for r in rows) if q else True
            new_row.set_visible(bool(q) and not exact)
            if q and not exact:
                new_row.set_title(esc(f"Make a new folder called “{q}”"))
                new_row.set_subtitle("It is made the first time this rule moves mail")
                new_row._value = q
            empty.set_visible(shown == 0 and not q)

        def pick(_lst, row):
            v = getattr(row, "_value", None)
            if not v:
                return
            e = getattr(row, "_entry", None)
            where = aid
            if (not aid and e and len(e["accounts"]) == 1 and hasattr(self.dialog, "narrow_to")
                    and self.dialog.narrow_to(e["accounts"][0][0])):
                where, v = e["accounts"][0]       # the folder is in one mailbox only: the rule goes there
            self.set_text(v)
            remember_folder(app, where, v)
            pop.popdown()

        def first_visible():
            if new_row.get_visible() and not any(r.get_visible() for r in rows):
                return new_row
            shown = sorted((r for r in rows if r.get_visible()), key=lambda r: (score(r), order[id(r)]))
            return shown[0] if shown else (new_row if new_row.get_visible() else None)

        def on_enter(*_):
            r = first_visible()
            if r is not None:
                pick(lst, r)

        def on_key(_c, keyval, *_):
            if keyval in (Gdk.KEY_Down, Gdk.KEY_KP_Down):
                r = first_visible()
                if r is not None:
                    r.grab_focus()
                    return True
            return False

        search.connect("search-changed", refilter)
        search.connect("activate", on_enter)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", on_key)
        search.add_controller(keys)
        lst.connect("row-activated", pick)
        self._pop, self._search, self._rows, self._new_row = pop, search, rows, new_row
        refilter()
        pop.popup()
        search.grab_focus()


def describe(rule, app):
    acc = app.config.account(rule.get("account")) if rule.get("account") else None
    return R.describe(rule, folder_label=lambda f: folder_label(app, rule.get("account"), f) if acc else f,
                      account_title=acc.title if acc else None)


class _ConditionRow(Gtk.Box):
    def __init__(self, dialog, cond):
        super().__init__(spacing=6, margin_top=6, margin_bottom=6, margin_start=12, margin_end=6)
        self.dialog = dialog
        self.field = Gtk.DropDown.new_from_strings([t for _, t in R.FIELDS])
        keys = [k for k, _ in R.FIELDS]
        self.field.set_selected(keys.index(cond.get("field")) if cond.get("field") in keys else 0)
        self.field.set_tooltip_text("Which part of the message to look at")
        self.op = Gtk.DropDown.new_from_strings([t for _, t in R.OPS])
        okeys = [k for k, _ in R.OPS]
        self.op.set_selected(okeys.index(cond.get("op")) if cond.get("op") in okeys else 0)
        self.entry = Gtk.Entry(text=cond.get("value") or "", hexpand=True,
                               placeholder_text="type a word, a name or an address")
        self.header = Gtk.Entry(text=cond.get("header") or "", width_chars=10,
                                placeholder_text="header, like List-Id",
                                tooltip_text="The name of the header line, like List-Id or X-Spam-Flag")
        rm = Gtk.Button(tooltip_text="Remove this condition", valign=Gtk.Align.CENTER)
        rm.set_child(Adw.ButtonContent(icon_name="list-remove-symbolic", label="Remove"))
        rm.add_css_class("flat")
        rm.connect("clicked", lambda *_: dialog.remove_condition(self))
        for w in (self.field, self.header, self.op, self.entry, rm):
            self.append(w)
        self.header.connect("changed", lambda *_: dialog.changed())
        self.field.connect("notify::selected", lambda *_: self._sync())
        self.op.connect("notify::selected", lambda *_: dialog.changed())
        self.entry.connect("changed", lambda *_: dialog.changed())
        self._sync(first=True)

    def _sync(self, first=False):
        fld = self.value()["field"]
        flag = fld in R.FLAG_FIELDS
        self.op.set_visible(not flag)
        self.entry.set_visible(not flag)
        self.header.set_visible(fld == "header")
        self.entry.set_placeholder_text("leave empty for “the line is there”" if fld == "header"
                                        else "type a word, a name or an address")
        if not first:
            self.dialog.changed()

    def value(self):
        d = {"field": R.FIELDS[self.field.get_selected()][0], "op": R.OPS[self.op.get_selected()][0],
             "value": self.entry.get_text().strip()}
        if d["field"] == "header":
            d["header"] = self.header.get_text().strip().rstrip(":")
        return d


class _ActionRow(Gtk.Box):
    def __init__(self, dialog, action):
        super().__init__(spacing=6, margin_top=6, margin_bottom=6, margin_start=12, margin_end=6)
        self.dialog = dialog
        self.do = Gtk.DropDown.new_from_strings([t for _, t in R.ACTIONS])
        keys = [k for k, _ in R.ACTIONS]
        self.do.set_selected(keys.index(action.get("do")) if action.get("do") in keys else 0)
        self.folder = FolderPicker(dialog, action.get("folder") or "")
        rm = Gtk.Button(tooltip_text="Remove this action", valign=Gtk.Align.CENTER)
        rm.set_child(Adw.ButtonContent(icon_name="list-remove-symbolic", label="Remove"))
        rm.add_css_class("flat")
        rm.connect("clicked", lambda *_: dialog.remove_action(self))
        self.spacer = Gtk.Box(hexpand=True)
        for w in (self.do, self.folder, self.spacer, rm):
            self.append(w)
        self.do.connect("notify::selected", lambda *_: self._sync())
        self._sync(first=True)

    def _sync(self, first=False):
        move = self.value()["do"] in ("move", "copy")
        self.folder.set_visible(move)
        self.spacer.set_visible(not move)
        if not first:
            self.dialog.changed()

    def value(self):
        d = {"do": R.ACTIONS[self.do.get_selected()][0]}
        if d["do"] in ("move", "copy"):
            d["folder"] = self.folder.get_text().strip()
        return d


LAST_ACCOUNT_KEY = "rule_last_account"


def default_account(app, sample=None):
    """Pick the mailbox a new rule is for, so it rarely needs changing:
    the message's own mailbox, else the one you're looking at, else the one you used for your last rule,
    else your only mailbox. Returns (account id or "" for every mailbox, why in plain words)."""
    ids = {a.id for a in app.config.accounts}
    enabled = [a for a in app.config.accounts if a.enabled]
    if sample and sample[0] and sample[0][0] in ids:
        return sample[0][0], "The mailbox this message is in"
    lazy = getattr(app, "window", None)
    win = lazy.window if getattr(lazy, "created", False) else None
    view = getattr(win, "view", None)
    if view and view[0] == "folder" and view[1] in ids:
        return view[1], "The mailbox you're looking at"
    last = app.config.get(LAST_ACCOUNT_KEY)
    if isinstance(last, str) and (last == "" or last in ids):
        return last, ("Same as your last rule" if last else "Every mailbox, like your last rule")
    if len(enabled) == 1:
        return enabled[0].id, "Your only mailbox"
    return "", "Every mailbox you have"


class RuleDialog(Adw.Dialog):
    """Add or change one rule."""

    def __init__(self, app, rule, new=False, on_saved=None, sample=None):
        super().__init__(title="New rule" if new else "Change rule", content_width=680, content_height=720)
        self.app, self.new, self.on_saved = app, new, on_saved
        self.rule = R.upgrade(rule)
        self._acc_touched = False         # you chose the mailbox yourself: never change it for you
        self._acc_setting = False
        tv = Adw.ToolbarView()
        hb = Adw.HeaderBar(show_end_title_buttons=False, show_start_title_buttons=False)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", lambda *_: self.close())
        hb.pack_start(cancel)
        self.save_btn = Gtk.Button(label="Save rule")
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.connect("clicked", self._save)
        hb.pack_end(self.save_btn)
        tv.add_top_bar(hb)
        page = Adw.PreferencesPage()
        tv.set_content(page)
        self.set_child(tv)

        g = Adw.PreferencesGroup(title="1. Which mailboxes",
                                 description="Already picked for you. Change it only if you want to.")
        page.add(g)
        self.accounts = [None] + [a for a in app.config.accounts]
        self.acc_row = Adw.ComboRow(title="Use this rule in", model=Gtk.StringList.new(
            ["Every mailbox"] + [a.title for a in app.config.accounts]))
        self.acc_row.add_prefix(Gtk.Image(icon_name="network-server-symbolic"))
        self._acc_ids = [""] + [a.id for a in app.config.accounts]
        if new and not self.rule.get("account"):
            aid, why = default_account(app, sample)
        else:
            aid = self.rule.get("account") or ""
            why = "Every mailbox you have" if not aid else ""
        self._set_account(aid, why)
        self.acc_row.connect("notify::selected", self._acc_changed)
        g.add(self.acc_row)
        # the name is optional and filled in for you, so it waits at the end
        self.name = Adw.EntryRow(title="Rule name (optional, made for you if empty)",
                                 text=self.rule.get("name") or "")

        w = Adw.PreferencesGroup(title="2. When a new message arrives…")
        page.add(w)
        self.match_row = Adw.ComboRow(title="Use it when", model=Gtk.StringList.new(
            ["ALL of these are true", "ANY of these is true"]))
        self.match_row.set_selected(1 if self.rule.get("match") == "any" else 0)
        self.match_row.connect("notify::selected", lambda *_: self.changed())
        w.add(self.match_row)
        self.cond_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.cond_list.add_css_class("boxed-list")
        self.cond_list.set_margin_top(8)
        w.add(self.cond_list)
        add_c = Gtk.Button(halign=Gtk.Align.START, margin_top=8)
        add_c.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add another condition"))
        add_c.add_css_class("flat")
        add_c.connect("clicked", lambda *_: self.add_condition({"field": "subject", "op": "contains", "value": ""}))
        w.add(add_c)
        self.conds = []

        t = Adw.PreferencesGroup(title="3. …do this")
        page.add(t)
        self.act_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.act_list.add_css_class("boxed-list")
        t.add(self.act_list)
        add_a = Gtk.Button(halign=Gtk.Align.START, margin_top=8)
        add_a.set_child(Adw.ButtonContent(icon_name="list-add-symbolic", label="Add another action"))
        add_a.add_css_class("flat")
        add_a.connect("clicked", lambda *_: self.add_action({"do": "read"}))
        t.add(add_a)
        self.acts = []

        o = Adw.PreferencesGroup(title="4. Name and options")
        page.add(o)
        o.add(self.name)
        self.stop_row = Adw.SwitchRow(title="Stop after this rule",
                                      subtitle="When this rule moves a message, later rules leave it alone",
                                      active=self.rule.get("stop", True))
        o.add(self.stop_row)
        self.now_row = Adw.SwitchRow(title="Also sort what's already in my Inbox",
                                     subtitle="Runs the rule once on mail you already have", active=new)
        o.add(self.now_row)

        p = Adw.PreferencesGroup(title="Check before you save")
        page.add(p)
        self.preview = Adw.ActionRow(title="Working out which mail it catches…")
        self.preview.set_title_lines(3)
        self.preview.set_subtitle_lines(4)
        p.add(self.preview)
        self.summary = Adw.ActionRow(title="")
        self.summary.set_title_lines(4)
        self.summary.add_css_class("dim-label")
        p.add(self.summary)

        for c in self.rule["conditions"] or [{"field": "from", "op": "contains", "value": ""}]:
            self.add_condition(c, sync=False)
        for a in self.rule["actions"] or [{"do": "move", "folder": ""}]:
            self.add_action(a, sync=False)
        self._preview_id = 0
        self.changed()

    # rows
    def _wrap(self, box):
        row = Gtk.ListBoxRow(activatable=False)
        row.set_child(box)
        return row

    def add_condition(self, cond, sync=True):
        r = _ConditionRow(self, cond)
        self.conds.append(r)
        self.cond_list.append(self._wrap(r))
        if sync:
            self.changed()
            r.entry.grab_focus()

    def remove_condition(self, r):
        if len(self.conds) <= 1:
            r.entry.set_text("")
            return
        self.conds.remove(r)
        self.cond_list.remove(r.get_parent())
        self.changed()

    def add_action(self, act, sync=True):
        r = _ActionRow(self, act)
        self.acts.append(r)
        self.act_list.append(self._wrap(r))
        if sync:
            self.changed()

    def remove_action(self, r):
        if len(self.acts) <= 1:
            return
        self.acts.remove(r)
        self.act_list.remove(r.get_parent())
        self.changed()

    def _set_account(self, aid, why=""):
        self._acc_setting = True
        self.acc_row.set_selected(self._acc_ids.index(aid) if aid in self._acc_ids else 0)
        self._acc_setting = False
        self.acc_row.set_subtitle(esc(why))

    def _acc_changed(self, *_):
        if not self._acc_setting:
            self._acc_touched = True
            self.acc_row.set_subtitle("")
        self.changed()

    def narrow_to(self, aid):
        """A folder that only one mailbox has was picked while the rule was for every mailbox:
        point the rule at that mailbox (unless you chose the mailbox yourself)."""
        if self._acc_touched or self.account_id() or aid not in self._acc_ids:
            return False
        if sum(1 for a in self.app.config.accounts if a.enabled) < 2:
            return False
        self._set_account(aid, "Matched to the folder you picked")
        return True

    def account_id(self):
        i = self.acc_row.get_selected()
        a = self.accounts[i] if 0 <= i < len(self.accounts) else None
        return a.id if a else ""

    def current(self):
        r = dict(self.rule)
        r["account"] = self.account_id()
        r["match"] = "any" if self.match_row.get_selected() == 1 else "all"
        r["conditions"] = [c.value() for c in self.conds]
        r["actions"] = [a.value() for a in self.acts]
        r["stop"] = self.stop_row.get_active()
        r["enabled"] = True
        return r

    def problem(self, r):
        conds = [c for c in r["conditions"] if c["field"] in R.FLAG_FIELDS or c["value"]
                 or (c["field"] == "header" and c.get("header"))]
        if not conds:
            return "Type what to look for in step 2."
        for a in r["actions"]:
            if a["do"] in ("move", "copy") and not a.get("folder"):
                return f"Choose the folder to {a['do']} it to in step 3."
        return ""

    def changed(self):
        for a in getattr(self, "acts", []):
            a.folder._show()
        r = self.current()
        why = self.problem(r)
        self.save_btn.set_sensitive(not why)
        self.summary.set_title(esc(describe(r, self.app)))
        self._preview_id += 1
        pid = self._preview_id
        GLib.timeout_add(250, lambda: (self._preview(pid, why), False)[1])

    def _preview(self, pid, why):
        if pid != self._preview_id:
            return
        if why:
            self.preview.set_title(esc(why))
            self.preview.set_subtitle("")
            return
        r = self.current()
        hits = []
        for a in self.app.config.accounts:
            if not a.enabled or (r["account"] and r["account"] != a.id):
                continue
            for row in self.app.store.list_messages(a.id, "INBOX", limit=3000):
                if R.matches(r, row, a.id, a.email):
                    hits.append(row)
        if hits:
            names = [f"• {(h['from_name'] or h['from_addr'] or '?')}: {h['subject'] or '(no subject)'}" for h in hits[:3]]
            self.preview.set_title(esc(f"It catches {len(hits)} message{'s' if len(hits) != 1 else ''} "
                                       "in your Inbox right now, like:"))
            self.preview.set_subtitle(esc("\n".join(names)))
        else:
            self.preview.set_title("Nothing in your Inbox matches right now. It will still catch new mail that does.")
            body = any(c["field"] in ("body", "any") for c in r["conditions"])
            self.preview.set_subtitle("Message text is checked in full when new mail arrives; this preview only "
                                      "sees the first lines." if body else "")

    def _save(self, *_):
        r = self.current()
        if self.problem(r):
            return
        first = next((c for c in r["conditions"] if c["value"]), None)
        r["name"] = self.name.get_text().strip() or (f"“{first['value']}”" if first else "My rule")
        rules = R.upgrade_all(self.app.config.get("rules") or [])
        for idx, x in enumerate(rules):
            if x["id"] == r["id"]:
                rules[idx] = r
                break
        else:
            rules.append(r)
        self.app.config.set("rules", rules)
        if self.new:
            self.app.config.set(LAST_ACCOUNT_KEY, r["account"] or "")
        for a in r["actions"]:
            if a["do"] == "move" and a.get("folder"):
                remember_folder(self.app, r["account"], a["folder"])
        run_now = self.now_row.get_active()
        self.close()
        if self.on_saved:
            self.on_saved()
        win = self.app.window.get()
        if run_now:
            left, moved = [0], [0]

            def done(n, err):
                left[0] -= 1
                moved[0] += n or 0
                if left[0] <= 0 and not moved[0]:
                    win.toast("Rule saved. Nothing in your Inbox matched; it will sort new mail as it arrives.")
            for a in self.app.config.accounts:
                if a.enabled and (not r["account"] or r["account"] == a.id):
                    left[0] += 1
                    self.app.service.run_rules(a.id, callback=done)
            if not left[0]:
                win.toast("Rule saved")
        else:
            win.toast("Rule saved. It will sort new mail as it arrives.")
