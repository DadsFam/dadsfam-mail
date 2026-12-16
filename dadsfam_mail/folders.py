"""Folder names and pictures, in one place, and the little list you pick a folder from."""
from gi.repository import Gtk

from .engine import SPECIAL_ORDER
from .widgets import box, icon, text

NAMES = {"inbox": "Inbox", "sent": "Sent", "drafts": "Drafts", "trash": "Trash", "junk": "Junk", "archive": "Archive",
         "all": "All mail", "starred": "Starred"}
ICONS = {"inbox": "inbox", "sent": "send", "drafts": "pencil", "trash": "trash", "junk": "block", "archive": "archive",
         "all": "layers", "starred": "star"}


def parts(f):
    """The folder's place, without the INBOX in front that some servers put there."""
    path, delim = f["path"], f["delim"]
    p = path.split(delim) if delim else [path]
    return p[1:] if len(p) > 1 and p[0].upper() == "INBOX" else p


def name(f):
    if not f:
        return ""
    return NAMES.get(f["special"]) or parts(f)[-1]


def place(f):
    """Clients › Protea Lodge"""
    return NAMES.get(f["special"]) or " › ".join(parts(f))


def picture(f):
    return ICONS.get((f or {}).get("special") or "", "folder")


def name_of(store, account_id, path):
    f = store.folder(account_id, path)
    return name(f) if f else (path or "").lstrip("\\").capitalize()


def ordered(folders):
    """(the main folders in their usual order, all the others as a tree: [(folder, depth)])"""
    main, rest, seen = [], [], set()
    for f in sorted(folders, key=lambda f: SPECIAL_ORDER.index(f["special"]) if f["special"] in SPECIAL_ORDER else 99):
        if f["special"] and f["special"] not in seen and f["selectable"]:
            seen.add(f["special"])
            main.append(f)
        else:
            rest.append(f)
    rest.sort(key=lambda f: [p.lower() for p in parts(f)])
    return main, [(f, min(len(parts(f)) - 1, 3)) for f in rest]


class FolderPicker(Gtk.Box):
    """Type a few letters or click. pick(path). new(): adds a line to make a folder first."""

    def __init__(self, store, account_id, pick, exclude=(), new=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=4, margin_end=4, margin_top=4,
                         margin_bottom=4)
        self._pick, self._new = pick, new
        self.find = self.start_here = Gtk.SearchEntry(placeholder_text="Find a folder")
        self.find.connect("search-changed", lambda *_: self.list.invalidate_filter())
        self.find.connect("activate", self._first)
        self.append(self.find)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self.list.add_css_class("nav-list")
        self.list.connect("row-activated", lambda _l, row: self._done(row))
        main, rest = ordered(store.folders(account_id))
        for f, depth in [(f, 0) for f in main] + rest:
            if f["path"] in exclude or not f["selectable"]:
                continue
            row = Gtk.ListBoxRow()
            row.path, row.words = f["path"], place(f).lower()
            inner = box(icon(picture(f), 17), text(name(f), cut=True, expand=True), gap=11)
            if depth:
                inner.add_css_class(f"depth-{depth}")
            row.set_child(inner)
            row.set_tooltip_text(place(f) if depth else None)
            self.list.append(row)
        self.list.set_filter_func(lambda r: all(w in r.words for w in self.find.get_text().lower().split()))
        self.list.set_placeholder(text("No folder with that name", "dim", xalign=0.5))
        sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                                max_content_height=340, min_content_height=120)
        sc.set_child(self.list)
        self.append(sc)
        if new:
            b = Gtk.Button()
            b.set_child(box(icon("folder-add", 17), text("Make a new folder…", expand=True), gap=11))
            b.connect("clicked", lambda *_: (self._close(), new()))
            holder = box(b, vertical=True, css="menu-list")
            self.append(holder)

    def _close(self):
        pop = self.get_ancestor(Gtk.Popover)
        if pop is not None:
            pop.popdown()

    def _done(self, row):
        self._close()
        self._pick(row.path)

    def _first(self, *_):
        row = self.list.get_first_child()
        while row is not None:
            if isinstance(row, Gtk.ListBoxRow) and row.get_child_visible():
                self._done(row)
                return
            row = row.get_next_sibling()
