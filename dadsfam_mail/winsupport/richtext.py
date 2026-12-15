"""The message editor used where WebKitGTK is missing (Windows).

It looks and works like the WebKit editor: the same big toolbar (bold, italic, underline,
size and colour, bullets, numbers, quote, link, picture, plain text, undo, redo), and it
gives back the same kind of simple HTML, so mail goes out formatted just the same.
"""
import base64
import html as _html
import mimetypes
import os
import re
from html.parser import HTMLParser

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango



class _EditorModule:
    """The editor module, looked up when first used (it imports this file itself)."""

    def __getattr__(self, name):
        from .. import editor
        return getattr(editor, name)


_ed = _EditorModule()

CHAR_TAGS = ("bold", "italic", "underline", "strike")
SIZES = {"size-small": 0.82, "size-large": 1.3, "size-huge": 1.7}
SIZE_CSS = {"size-small": "13px", "size-large": "20px", "size-huge": "26px"}
FONT_SIZE = {"1": "size-small", "2": "size-small", "4": "size-large", "5": "size-large",
             "6": "size-huge", "7": "size-huge"}
PARA_TAGS = ("quote", "li-ul", "li-ol", "sig")
PREFIX = "li-prefix"
DEFAULT_COLOUR = "#1e1e1e"
MAX_SHOW_WIDTH = 560
SKIP = {"script", "style", "head", "title", "noscript", "template", "svg", "math", "object", "embed",
        "iframe", "select", "textarea", "button", "form"}
BLOCK = {"p", "div", "section", "article", "header", "footer", "main", "aside", "address", "figure",
         "center", "table", "tbody", "thead", "tfoot", "caption", "h1", "h2", "h3", "h4", "h5", "h6",
         "pre", "dl", "dt", "dd", "ul", "ol", "blockquote"}


def _colour_hex(value):
    v = (value or "").strip().lower()
    if re.fullmatch(r"#[0-9a-f]{6}", v):
        return v
    if re.fullmatch(r"#[0-9a-f]{3}", v):
        return "#" + "".join(c * 2 for c in v[1:])
    m = re.fullmatch(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*[\d.]+\s*)?\)", v)
    if m:
        return "#%02x%02x%02x" % tuple(min(255, int(x)) for x in m.groups())
    names = {"red": "#c01c28", "blue": "#1c71d8", "green": "#26a269", "orange": "#e66100",
             "purple": "#813d9c", "grey": "#77767b", "gray": "#77767b"}
    return names.get(v)


def _style(attrs):
    out = {}
    for part in (attrs.get("style") or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip().lower()
    return out


class _Line:
    __slots__ = ("para", "runs")

    def __init__(self, para):
        self.para = para          # set of paragraph tag names
        self.runs = []            # (text, frozenset(char tags)) or ("￼", data_uri, alt)


class _Reader(HTMLParser):
    """Turns (already cleaned) mail HTML into lines of formatted runs."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = [_Line(set())]
        self.stack = []           # (tag, char tags added, para tags added)
        self.skip = 0
        self.quote = 0
        self.sig = 0
        self.lists = []           # "ul" / "ol"
        self.in_li = 0
        self.pre = 0
        self.space = False

    def _para(self):
        p = set()
        if self.quote:
            p.add("quote")
        if self.sig:
            p.add("sig")
        if self.in_li and self.lists:
            p.add("li-" + self.lists[-1])
        return p

    def _chars(self):
        out = set()
        for _, c, _p in self.stack:
            out |= c
        return frozenset(out)

    def _cur(self):
        line = self.lines[-1]
        if not line.runs:
            line.para = self._para()
        return line

    def _newline(self, force=False):
        line = self.lines[-1]
        if force or line.runs:
            if force and not line.runs:
                line.para = self._para()
            self.lines.append(_Line(self._para()))
        self.space = False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if self.skip:
            if tag not in ("br", "img", "hr", "meta", "link", "input", "wbr"):
                self.skip += 1
            return
        if tag in SKIP or _style(a).get("display") == "none":
            self.skip = 1
            return
        if tag == "br":
            self._newline(force=True)
            return
        if tag == "hr":
            self._newline()
            self._cur().runs.append(("—" * 20, frozenset()))
            self._newline()
            return
        if tag == "img":
            src = a.get("src", "")
            if src.lower().startswith("data:image/") and ";base64," in src.lower():
                self._cur().runs.append(("￼", src, a.get("alt", "")))
            elif a.get("alt", "").strip():
                self._cur().runs.append((f"[{a['alt'].strip()[:60]}]", self._chars()))
            return
        if tag in BLOCK or tag == "li" or tag in ("tr",):
            self._newline()
        if tag in ("td", "th") and self.lines[-1].runs:
            self._cur().runs.append(("    ", self._chars()))
        st = _style(a)
        chars = set()
        if tag in ("b", "strong", "h1", "h2", "h3", "h4", "th"):
            chars.add("bold")
        if tag in ("i", "em", "cite"):
            chars.add("italic")
        if tag in ("u", "ins"):
            chars.add("underline")
        if tag in ("s", "strike", "del"):
            chars.add("strike")
        if tag in ("h1", "h2"):
            chars.add("size-huge" if tag == "h1" else "size-large")
        if tag == "small":
            chars.add("size-small")
        if tag == "big":
            chars.add("size-large")
        if tag == "font":
            sz = FONT_SIZE.get(a.get("size", "").strip())
            if sz:
                chars.add(sz)
            col = _colour_hex(a.get("color"))
            if col:
                chars.add("colour:" + col)
        fw = st.get("font-weight", "")
        if fw in ("bold", "bolder") or (fw.isdigit() and int(fw) >= 600):
            chars.add("bold")
        if st.get("font-style") == "italic":
            chars.add("italic")
        if "underline" in st.get("text-decoration", ""):
            chars.add("underline")
        if "line-through" in st.get("text-decoration", ""):
            chars.add("strike")
        m = re.match(r"(\d+(?:\.\d+)?)(px|pt)", st.get("font-size", ""))
        if m:
            px = float(m.group(1)) * (1.33 if m.group(2) == "pt" else 1)
            if px <= 13:
                chars.add("size-small")
            elif px >= 24:
                chars.add("size-huge")
            elif px >= 18:
                chars.add("size-large")
        col = _colour_hex(st.get("color"))
        if col:
            chars.add("colour:" + col)
        if tag == "a":
            href = a.get("href", "").strip()
            if re.match(r"^(https?:|mailto:)", href, re.I):
                chars.add("link:" + href)
        para = set()
        if tag == "blockquote":
            self.quote += 1
            para.add("quote")
        if "dfm-sig" in a.get("class", "").split():
            self.sig += 1
            para.add("sig")
        if tag in ("ul", "ol"):
            self.lists.append(tag)
        if tag == "li":
            self.in_li += 1
        if tag == "pre":
            self.pre += 1
        self.stack.append((tag, frozenset(chars), frozenset(para)))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in ("br", "img", "hr"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip:
            self.skip -= 1
            return
        idx = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                idx = i
                break
        if idx is None:
            return
        for t, _c, para in reversed(self.stack[idx:]):
            if t == "blockquote":
                self.quote = max(0, self.quote - 1)
            if "sig" in para:
                self.sig = max(0, self.sig - 1)
            if t in ("ul", "ol") and self.lists:
                self.lists.pop()
            if t == "li":
                self.in_li = max(0, self.in_li - 1)
            if t == "pre":
                self.pre = max(0, self.pre - 1)
        del self.stack[idx:]
        if tag in BLOCK or tag in ("li", "tr"):
            self._newline()

    def handle_data(self, data):
        if self.skip or not data:
            return
        if self.pre:
            parts = data.split("\n")
            for i, part in enumerate(parts):
                if i:
                    self._newline(force=True)
                if part:
                    self._cur().runs.append((part, self._chars()))
            return
        text = re.sub(r"[ \t\r\n\f]+", " ", data)
        if not text.strip():
            if self.lines[-1].runs:
                self.space = True
            return
        line = self._cur()
        if not line.runs:
            text = text.lstrip()
        elif self.space and not text.startswith(" "):
            line.runs.append((" ", frozenset(k for k in self._chars() if not k.startswith("link:"))))
        self.space = text.endswith(" ")
        if self.space:
            text = text.rstrip(" ")
        if text:
            line.runs.append((text, self._chars()))

    def result(self):
        lines = self.lines
        while lines and not lines[-1].runs and len(lines) > 1:
            lines.pop()
        return lines


def _tool(icon, tip, toggle=False, text=None):
    return _ed._tool(icon, tip, toggle=toggle, text=text)


class NativeEditor(Gtk.Box):
    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "files-dropped": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "notice": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }
    PICTURE_LIMIT = 8 * 1024 * 1024

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("rich-editor")
        self.rich = True
        self.native = True
        self.spell_supported = False
        self.spellcheck = False
        self._toggles = {}
        self._typing = set()          # character tags the next typed letters get
        self._mark_offset = -1        # where the cursor was when _typing was last worked out
        self._busy = 0                # >0 while the editor itself changes the text
        self._pictures = {}           # texture -> (data uri, alt)
        self._links = {}              # tag name -> address
        self._colours = {}            # tag name -> hex

        self.append(self._toolbar())
        self.append(Gtk.Separator())
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, vexpand=True, hexpand=True,
                                 accepts_tab=False, top_margin=16, bottom_margin=40, left_margin=18,
                                 right_margin=18, pixels_below_lines=2)
        self.text.add_css_class("compose-body")
        self.text.add_css_class("native-editor")
        self.buf = self.text.get_buffer()
        self.buf.set_enable_undo(True)
        self._make_tags()
        self.buf.connect("insert-text", self._before_insert)
        self.buf.connect_after("insert-text", self._after_insert)
        self.buf.connect("changed", self._on_changed)
        self.buf.connect("mark-set", self._on_mark)

        self.hint = Gtk.Label(label="Write your message…", xalign=0, yalign=0, can_target=False,
                              halign=Gtk.Align.START, valign=Gtk.Align.START, margin_start=20, margin_top=16)
        self.hint.add_css_class("dim-label")
        scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.set_child(self.text)
        overlay = Gtk.Overlay()
        overlay.set_child(scroller)
        overlay.add_overlay(self.hint)
        overlay.set_size_request(-1, 380)
        self.append(overlay)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.text.add_controller(keys)
        click = Gtk.GestureClick(button=1)
        click.connect("released", self._on_click)
        self.text.add_controller(click)

        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        drop.connect("drop", self._on_drop)
        self.add_controller(drop)
        self._after_load = []

    # ---------- setup ----------
    def _make_tags(self):
        b = self.buf
        b.create_tag("bold", weight=Pango.Weight.BOLD)
        b.create_tag("italic", style=Pango.Style.ITALIC)
        b.create_tag("underline", underline=Pango.Underline.SINGLE)
        b.create_tag("strike", strikethrough=True)
        for name, scale in SIZES.items():
            b.create_tag(name, scale=scale)
        b.create_tag("quote", left_margin=40, foreground="#77767b", pixels_above_lines=1)
        b.create_tag("li-ul", left_margin=40)
        b.create_tag("li-ol", left_margin=40)
        b.create_tag("sig", foreground="#77767b")
        b.create_tag(PREFIX, editable=False, foreground="#5e5c64")
        b.create_tag("link-look", foreground="#3584e4", underline=Pango.Underline.SINGLE)

    def _toolbar(self):
        from ..widgets import WrapBox
        bar = WrapBox(spacing=2, row_spacing=2, margin_start=8, margin_end=8, margin_top=6, margin_bottom=6)
        bar.add_css_class("format-bar")
        for cmd, icon, text, tip in (("bold", "format-text-bold-symbolic", "Bold", "Bold (Ctrl+B)"),
                                     ("italic", "format-text-italic-symbolic", "Italic", "Italic (Ctrl+I)"),
                                     ("underline", "format-text-underline-symbolic", "Underline",
                                      "Underline (Ctrl+U)")):
            btn = _tool(icon, tip, toggle=True, text=text)
            btn.connect("clicked", self._toggle_clicked, cmd)
            self._toggles[cmd] = btn
            bar.append(btn)
        bar.append(self._text_menu())
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        for cmd, icon, text, tip in (("insertUnorderedList", "view-list-bullet-symbolic", "Bullets", "Bullet list"),
                                     ("insertOrderedList", "view-list-ordered-symbolic", "Numbers",
                                      "Numbered list")):
            btn = _tool(icon, tip, toggle=True, text=text)
            btn.connect("clicked", self._toggle_clicked, cmd)
            self._toggles[cmd] = btn
            bar.append(btn)
        q = _tool("format-indent-more-symbolic", "Show these lines as a quote", text="Quote")
        q.connect("clicked", lambda *_: self.exec("formatBlock", "blockquote"))
        bar.append(q)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        link = _tool("insert-link-symbolic", "Add a link (Ctrl+K)", text="Link")
        link.connect("clicked", lambda *_: self.ask_link())
        bar.append(link)
        pic = _tool("insert-image-symbolic", "Put a picture inside the message", text="Picture")
        pic.connect("clicked", lambda *_: self.pick_picture())
        self.picture_btn = pic
        bar.append(pic)
        clear = _tool("edit-clear-all-symbolic", "Take bold, colours, sizes, lists and quotes off the selected words",
                      text="Plain text")
        clear.connect("clicked", lambda *_: self.exec("removeFormat"))
        bar.append(clear)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        undo = _tool("edit-undo-symbolic", "Undo (Ctrl+Z)", text="Undo")
        undo.connect("clicked", lambda *_: self.exec("undo"))
        bar.append(undo)
        redo = _tool("edit-redo-symbolic", "Redo (Ctrl+Y)", text="Redo")
        redo.connect("clicked", lambda *_: self.exec("redo"))
        bar.append(redo)
        return bar

    def _text_menu(self):
        btn = Gtk.MenuButton(tooltip_text="Make words bigger, smaller or a different colour",
                             always_show_arrow=True)
        btn.set_child(Adw.ButtonContent(icon_name="format-text-rich-symbolic", label="Size and colour"))
        btn.add_css_class("flat")
        btn.add_css_class("format-button")
        btn.set_focusable(False)
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_start=10, margin_end=10,
                      margin_top=10, margin_bottom=10)
        box.append(Gtk.Label(label="Text size", xalign=0, css_classes=["heading"]))
        sizes = Gtk.Box(spacing=4, homogeneous=True)
        for text, val in (("Small", "2"), ("Normal", "3"), ("Large", "5"), ("Huge", "6")):
            b = Gtk.Button(label=text)
            b.add_css_class("flat")
            b.connect("clicked", lambda _b, v=val: (pop.popdown(), self.exec("fontSize", v)))
            sizes.append(b)
        box.append(sizes)
        box.append(Gtk.Label(label="Colour", xalign=0, css_classes=["heading"]))
        colours = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        for c, cname in (("#1e1e1e", "Normal colour"), ("#c01c28", "Red"), ("#e66100", "Orange"),
                         ("#c88800", "Yellow"), ("#26a269", "Green"), ("#1c71d8", "Blue"), ("#813d9c", "Purple"),
                         ("#77767b", "Grey")):
            b = Gtk.Button(tooltip_text=cname, width_request=30, height_request=30)
            b.add_css_class("swatch")
            b.add_css_class("circular")
            prov = Gtk.CssProvider()
            prov.load_from_string(f"button.swatch {{ background: {c}; min-width: 26px; min-height: 26px; }}")
            b.get_style_context().add_provider(prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            b.connect("clicked", lambda _b, col=c: (pop.popdown(), self.exec("foreColor", col)))
            colours.append(b)
        box.append(colours)
        pop.set_child(box)
        btn.set_popover(pop)
        return btn

    # ---------- tags ----------
    def _colour_tag(self, hexval):
        name = "colour:" + hexval
        if not self.buf.get_tag_table().lookup(name):
            self.buf.create_tag(name, foreground=hexval)
            self._colours[name] = hexval
        return name

    def _link_tag(self, url):
        for name, u in self._links.items():
            if u == url:
                return name
        name = f"link:{len(self._links)}"
        self.buf.create_tag(name)
        self._links[name] = url
        return name

    def _tag_for(self, key):
        """Turn a reader key (bold, colour:#hex, link:url) into a buffer tag name."""
        if key.startswith("colour:"):
            return self._colour_tag(key[7:])
        if key.startswith("link:"):
            return self._link_tag(key[5:])
        return key

    @staticmethod
    def _is_char_tag(name):
        return (name in CHAR_TAGS or name in SIZES or name.startswith("colour:") or name.startswith("link:")
                or name == "link-look")

    def _char_tags_at(self, it):
        return {t.get_property("name") for t in it.get_tags()
                if self._is_char_tag(t.get_property("name") or "")}

    def _para_tags_of_line(self, line):
        it = self.buf.get_iter_at_line(line)
        it = it[1] if isinstance(it, tuple) else it
        names = set()
        end = it.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        probe = it.copy()
        while True:
            for t in probe.get_tags():
                n = t.get_property("name") or ""
                if n in PARA_TAGS:
                    names.add(n)
            if names or probe.compare(end) >= 0:
                break
            if not probe.forward_char():
                break
        return names

    def _line_bounds(self, line, with_newline=True):
        start = self.buf.get_iter_at_line(line)
        start = start[1] if isinstance(start, tuple) else start
        end = start.copy()
        if not end.ends_line():
            end.forward_to_line_end()
        if with_newline:
            end.forward_char()
        return start, end

    def _sel_lines(self):
        b = self.buf
        s, e = b.get_selection_bounds() or (b.get_iter_at_mark(b.get_insert()),) * 2
        first, last = s.get_line(), e.get_line()
        if last > first and e.starts_line():
            last -= 1
        return first, last

    # ---------- typing ----------
    def _before_insert(self, buf, it, text, length):
        self._ins_offset = it.get_offset()

    def _after_insert(self, buf, it, text, length):
        if self._busy:
            return
        start = buf.get_iter_at_offset(self._ins_offset)
        end = it.copy()
        self._busy += 1
        try:
            for name in list(self._char_tags_at(start)) + list(self._char_tags_at(end)):
                buf.remove_tag_by_name(name, start, end)
            # anything typed inside a link stays plain unless the link carries on
            for name in self._typing:
                buf.apply_tag_by_name(name, start, end)
            buf.remove_tag_by_name(PREFIX, start, end)
            if "\n" not in text:
                line = start.get_line()
                para = self._para_tags_of_line(line)
                if para:
                    ls, le = self._line_bounds(line)
                    for p in para:
                        buf.apply_tag_by_name(p, ls, le)
        finally:
            self._busy -= 1

    def _on_mark(self, buf, it, mark):
        if mark is not buf.get_insert() or self._busy:
            return
        # Windows' text input sets the cursor again where it already is (between key presses);
        # only a real move may reset the style picked with Bold, Italic and so on.
        if it.get_offset() == self._mark_offset:
            return
        self._mark_offset = it.get_offset()
        prev = it.copy()
        if prev.backward_char() and prev.get_char() not in ("\n", "￼"):
            tags = self._char_tags_at(prev)
        elif not it.ends_line():
            tags = self._char_tags_at(it) - {n for n in self._char_tags_at(it) if n.startswith("link")}
        else:
            tags = set()
        self._typing = tags
        self._sync_buttons()

    def _sync_buttons(self):
        para = self._para_tags_of_line(self.buf.get_iter_at_mark(self.buf.get_insert()).get_line())
        state = {"bold": "bold" in self._typing, "italic": "italic" in self._typing,
                 "underline": "underline" in self._typing,
                 "insertUnorderedList": "li-ul" in para, "insertOrderedList": "li-ol" in para}
        for cmd, b in self._toggles.items():
            b.handler_block_by_func(self._toggle_clicked)
            b.set_active(bool(state.get(cmd)))
            b.handler_unblock_by_func(self._toggle_clicked)

    def _on_changed(self, buf):
        self.hint.set_visible(buf.get_char_count() == 0)
        if not self._busy:
            self.emit("changed")

    def _on_key(self, ctl, keyval, keycode, state):
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and keyval in (Gdk.KEY_b, Gdk.KEY_B):
            self.exec("bold")
            return True
        if ctrl and keyval in (Gdk.KEY_i, Gdk.KEY_I):
            self.exec("italic")
            return True
        if ctrl and keyval in (Gdk.KEY_u, Gdk.KEY_U):
            self.exec("underline")
            return True
        if ctrl and keyval in (Gdk.KEY_k, Gdk.KEY_K):
            self.ask_link()
            return True
        if ctrl and keyval in (Gdk.KEY_y, Gdk.KEY_Y):
            self.exec("redo")
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_ISO_Enter) and not ctrl:
            return self._enter()
        if keyval == Gdk.KEY_BackSpace and not ctrl:
            return self._backspace()
        return False

    def _enter(self):
        b = self.buf
        b.begin_user_action()
        try:
            if b.get_has_selection():
                b.delete_selection(True, True)
            cur = b.get_iter_at_mark(b.get_insert())
            line = cur.get_line()
            para = self._para_tags_of_line(line)
            kind = "li-ul" if "li-ul" in para else "li-ol" if "li-ol" in para else None
            if kind:
                ls, le = self._line_bounds(line, with_newline=False)
                body = b.get_text(ls, le, False)
                if not re.sub(r"^(• |\d+\. )", "", body).strip():
                    self._unlist_line(line)       # Enter on an empty item ends the list
                    self._renumber()
                    return True
            self._busy += 1
            try:
                b.insert(cur, "\n")
            finally:
                self._busy -= 1
            new_line = line + 1
            ns, ne = self._line_bounds(new_line)
            for p in PARA_TAGS:
                b.remove_tag_by_name(p, ns, ne)
            for p in para:
                b.apply_tag_by_name(p, ns, ne)
            if kind:
                self._add_prefix(new_line, kind)
                self._renumber()
            self.text.scroll_mark_onscreen(b.get_insert())
        finally:
            b.end_user_action()
        return True

    def _backspace(self):
        b = self.buf
        if b.get_has_selection():
            return False
        cur = b.get_iter_at_mark(b.get_insert())
        line = cur.get_line()
        para = self._para_tags_of_line(line)
        if not ({"li-ul", "li-ol"} & para):
            return False
        ls, _ = self._line_bounds(line, with_newline=False)
        prefix_end = ls.copy()
        while prefix_end.has_tag(b.get_tag_table().lookup(PREFIX)) and prefix_end.forward_char():
            pass
        if cur.get_offset() > prefix_end.get_offset():
            return False
        b.begin_user_action()
        self._unlist_line(line)
        self._renumber()
        b.end_user_action()
        return True

    # ---------- lists ----------
    def _prefix_range(self, line):
        ls, le = self._line_bounds(line, with_newline=False)
        tag = self.buf.get_tag_table().lookup(PREFIX)
        pe = ls.copy()
        while pe.compare(le) < 0 and pe.has_tag(tag):
            pe.forward_char()
        return ls, pe

    def _add_prefix(self, line, kind):
        b = self.buf
        ps, pe = self._prefix_range(line)
        if ps.compare(pe) != 0:
            b.delete(ps, pe)
        ls, _ = self._line_bounds(line)
        self._busy += 1
        try:
            b.insert_with_tags_by_name(ls, "• " if kind == "li-ul" else "1. ", PREFIX)
        finally:
            self._busy -= 1
        ls, le = self._line_bounds(line)
        b.remove_tag_by_name("li-ul", ls, le)
        b.remove_tag_by_name("li-ol", ls, le)
        b.apply_tag_by_name(kind, ls, le)

    def _unlist_line(self, line):
        b = self.buf
        ps, pe = self._prefix_range(line)
        if ps.compare(pe) != 0:
            self._busy += 1
            try:
                b.delete(ps, pe)
            finally:
                self._busy -= 1
        ls, le = self._line_bounds(line)
        b.remove_tag_by_name("li-ul", ls, le)
        b.remove_tag_by_name("li-ol", ls, le)

    def _renumber(self):
        b = self.buf
        n = 0
        self._busy += 1
        try:
            for line in range(b.get_line_count()):
                para = self._para_tags_of_line(line)
                if "li-ol" in para:
                    n += 1
                    ps, pe = self._prefix_range(line)
                    want = f"{n}. "
                    if b.get_text(ps, pe, False) != want:
                        b.delete(ps, pe)
                        ps, _ = self._line_bounds(line)
                        b.insert_with_tags_by_name(ps, want, PREFIX, "li-ol")
                else:
                    n = 0
        finally:
            self._busy -= 1

    def _toggle_list(self, kind):
        first, last = self._sel_lines()
        b = self.buf
        all_on = all(kind in self._para_tags_of_line(line) for line in range(first, last + 1))
        b.begin_user_action()
        for line in range(first, last + 1):
            if all_on:
                self._unlist_line(line)
            else:
                self._add_prefix(line, kind)
        self._renumber()
        b.end_user_action()
        self._sync_buttons()
        self.emit("changed")

    def _toggle_quote(self):
        first, last = self._sel_lines()
        b = self.buf
        all_on = all("quote" in self._para_tags_of_line(line) for line in range(first, last + 1))
        s, _ = self._line_bounds(first)
        _, e = self._line_bounds(last)
        (b.remove_tag_by_name if all_on else b.apply_tag_by_name)("quote", s, e)
        self.emit("changed")

    # ---------- formatting ----------
    def _apply_char(self, names, remove_group=()):
        """Put tags on the selected words, or on what is typed next if nothing is selected."""
        b = self.buf
        bounds = b.get_selection_bounds()
        if bounds:
            s, e = bounds
            for g in remove_group:
                for n in list(self.buf_tag_names()):
                    if g(n):
                        b.remove_tag_by_name(n, s, e)
            for n in names:
                b.apply_tag_by_name(n, s, e)
            self.emit("changed")
        else:
            for g in remove_group:
                self._typing = {n for n in self._typing if not g(n)}
            self._typing |= set(names)
        self.text.grab_focus()

    def buf_tag_names(self):
        out = []
        self.buf.get_tag_table().foreach(lambda t: out.append(t.get_property("name") or ""))
        return out

    def _toggle_char(self, name):
        b = self.buf
        bounds = b.get_selection_bounds()
        if bounds:
            s, e = bounds
            tag = b.get_tag_table().lookup(name)
            it = s.copy()
            all_on = True
            while it.compare(e) < 0:
                if it.get_char() not in ("\n",) and not it.has_tag(tag):
                    all_on = False
                    break
                it.forward_char()
            (b.remove_tag if all_on else b.apply_tag)(tag, s, e)
            self.emit("changed")
            if all_on:
                self._typing.discard(name)
            else:
                self._typing.add(name)
        else:
            self._typing ^= {name}
        self._sync_buttons()
        self.text.grab_focus()

    def _remove_format(self):
        b = self.buf
        bounds = b.get_selection_bounds()
        if not bounds:
            self._typing = set()
            self._sync_buttons()
            return
        s, e = bounds
        for n in self.buf_tag_names():
            if self._is_char_tag(n):
                b.remove_tag_by_name(n, s, e)
        first, last = self._sel_lines()
        b.begin_user_action()
        for line in range(first, last + 1):
            self._unlist_line(line)
            ls, le = self._line_bounds(line)
            b.remove_tag_by_name("quote", ls, le)
        self._renumber()
        b.end_user_action()
        self._sync_buttons()
        self.emit("changed")

    def _toggle_clicked(self, btn, cmd):
        self.exec(cmd)

    def exec(self, cmd, value=None):
        """The same commands the WebKit editor takes."""
        if cmd in CHAR_TAGS:
            self._toggle_char(cmd)
        elif cmd == "insertUnorderedList":
            self._toggle_list("li-ul")
        elif cmd == "insertOrderedList":
            self._toggle_list("li-ol")
        elif cmd == "formatBlock":
            if value == "blockquote":
                self._toggle_quote()
        elif cmd == "removeFormat":
            self._remove_format()
        elif cmd == "fontSize":
            name = FONT_SIZE.get(str(value))
            self._apply_char([name] if name else [], remove_group=(lambda n: n in SIZES,))
        elif cmd == "foreColor":
            hexval = _colour_hex(value)
            names = [] if (not hexval or hexval == DEFAULT_COLOUR) else [self._colour_tag(hexval)]
            self._apply_char(names, remove_group=(lambda n: n.startswith("colour:"),))
        elif cmd == "undo":
            if self.buf.get_can_undo():
                self.buf.undo()
        elif cmd == "redo":
            if self.buf.get_can_redo():
                self.buf.redo()

    # ---------- links ----------
    def _link_at(self, it):
        for t in it.get_tags():
            n = t.get_property("name") or ""
            if n in self._links:
                return self._links[n]
        return None

    def _on_click(self, gesture, n, x, y):
        state = gesture.get_current_event_state()
        if not (state & Gdk.ModifierType.CONTROL_MASK):
            return
        bx, by = self.text.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        ok, it = self.text.get_iter_at_location(bx, by)
        url = self._link_at(it) if ok else None
        if url:
            from ..ui_util import open_uri
            open_uri(url, self.get_root())

    def ask_link(self):
        dlg = Adw.AlertDialog(heading="Add a link", body="Select some words first, or the address itself is used.")
        entry = Gtk.Entry(placeholder_text="https://…", activates_default=True)
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("add", "Add link")
        dlg.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("add")
        dlg.set_close_response("cancel")
        b = self.buf
        sel = b.get_selection_bounds()
        marks = (b.create_mark(None, sel[0], True), b.create_mark(None, sel[1], False)) if sel else None

        def done(d, res):
            try:
                if d.choose_finish(res) != "add":
                    return
                url = entry.get_text().strip()
                if not url:
                    return
                if "@" in url and not url.startswith(("mailto:", "http")):
                    url = "mailto:" + url
                elif not re.match(r"^(https?|mailto):", url, re.I):
                    url = "https://" + url
                tag = self._link_tag(url)
                if marks:
                    s, e = b.get_iter_at_mark(marks[0]), b.get_iter_at_mark(marks[1])
                    if s.compare(e) != 0:
                        b.apply_tag_by_name(tag, s, e)
                        b.apply_tag_by_name("link-look", s, e)
                        self.emit("changed")
                        return
                cur = b.get_iter_at_mark(b.get_insert())
                self._busy += 1
                try:
                    b.insert_with_tags_by_name(cur, url, tag, "link-look")
                    b.insert(b.get_iter_at_mark(b.get_insert()), " ")
                finally:
                    self._busy -= 1
                self._typing = {n for n in self._typing if not n.startswith("link")}
                self.emit("changed")
            finally:
                if marks:
                    for m in marks:
                        b.delete_mark(m)
                self.text.grab_focus()
        dlg.choose(self.get_root(), None, done)

    # ---------- pictures ----------
    def pick_picture(self):
        dlg = Gtk.FileDialog(title="Add a picture")
        flt = Gtk.FileFilter(name="Pictures")
        for m in ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"):
            flt.add_mime_type(m)
        for pat in ("*.png", "*.jpg", "*.jpeg", "*.gif", "*.webp", "*.bmp"):
            flt.add_pattern(pat)
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(flt)
        dlg.set_filters(store)
        dlg.set_default_filter(flt)

        def done(d, res):
            try:
                files = d.open_multiple_finish(res)
            except GLib.Error:
                return
            for i in range(files.get_n_items()):
                self.insert_image(files.get_item(i).get_path())
        dlg.open_multiple(self.get_root(), None, done)

    def _texture_for(self, data):
        """A picture sized to fit the editor (the full picture still goes out in the mail)."""
        loader = GdkPixbuf.PixbufLoader()
        try:
            loader.write(data)
            loader.close()
            pb = loader.get_pixbuf()
        except GLib.Error:
            return None
        if pb is None:
            return None
        if pb.get_width() > MAX_SHOW_WIDTH:
            h = max(1, int(pb.get_height() * MAX_SHOW_WIDTH / pb.get_width()))
            pb = pb.scale_simple(MAX_SHOW_WIDTH, h, GdkPixbuf.InterpType.BILINEAR)
        return Gdk.Texture.new_for_pixbuf(pb)

    def _insert_picture_at(self, it, data_uri, alt):
        try:
            data = base64.b64decode(data_uri.split(",", 1)[1], validate=False)
        except Exception:
            return False
        tex = self._texture_for(data)
        if tex is None:
            return False
        self._pictures[tex] = (data_uri, alt or "picture")
        self._busy += 1
        try:
            self.buf.insert_paintable(it, tex)
        finally:
            self._busy -= 1
        return True

    def insert_image(self, path):
        ctype = mimetypes.guess_type(path or "")[0] or ""
        if not path or not os.path.isfile(path) or not ctype.startswith("image/"):
            self.emit("notice", "That file isn't a picture.")
            return False
        if os.path.getsize(path) > self.PICTURE_LIMIT:
            self.emit("notice", f"{os.path.basename(path)} is too big to put inside the message "
                                "(over 8 MB). Attach it as a file instead.")
            return False
        with open(path, "rb") as f:
            raw = f.read()
        uri = f"data:{ctype};base64,{base64.b64encode(raw).decode()}"
        b = self.buf
        b.begin_user_action()
        if b.get_has_selection():
            b.delete_selection(True, True)
        cur = b.get_iter_at_mark(b.get_insert())
        if not cur.starts_line():
            self._busy += 1
            b.insert(cur, "\n")
            self._busy -= 1
        ok = self._insert_picture_at(b.get_iter_at_mark(b.get_insert()), uri, os.path.basename(path))
        if ok:
            self._busy += 1
            b.insert(b.get_iter_at_mark(b.get_insert()), "\n")
            self._busy -= 1
        b.end_user_action()
        if not ok:
            self.emit("notice", f"{os.path.basename(path)} couldn't be opened as a picture.")
            return False
        self.emit("changed")
        return True

    def _on_drop(self, target, value, x, y):
        files = [f.get_path() for f in value.get_files() if f.get_path()]
        if files:
            self.emit("files-dropped", files)
            return True
        return False

    # ---------- loading ----------
    def _write_lines(self, lines, it):
        """Insert parsed lines at `it`. Returns the iter after the text."""
        b = self.buf
        mark = b.create_mark(None, it, False)
        self._busy += 1
        try:
            for i, line in enumerate(lines):
                cur = b.get_iter_at_mark(mark)
                line_start = cur.get_offset()
                kind = "li-ul" if "li-ul" in line.para else "li-ol" if "li-ol" in line.para else None
                if kind:
                    b.insert_with_tags_by_name(cur, "• " if kind == "li-ul" else "1. ", PREFIX)
                for run in line.runs:
                    cur = b.get_iter_at_mark(mark)
                    if len(run) == 3:
                        self._insert_picture_at(cur, run[1], run[2])
                    else:
                        text, keys = run
                        names = [self._tag_for(k) for k in keys]
                        if any(k.startswith("link:") for k in keys):
                            names.append("link-look")
                        b.insert_with_tags_by_name(cur, text, *names)
                if i < len(lines) - 1:
                    b.insert(b.get_iter_at_mark(mark), "\n")
                end = b.get_iter_at_mark(mark)
                s = b.get_iter_at_offset(line_start)
                if i == len(lines) - 1:
                    end2 = end.copy()
                    end2.forward_char()  # include the newline that follows, if any
                    end = end2 if end2.get_offset() > end.get_offset() and end.get_char() == "\n" else end
                for p in line.para:
                    b.apply_tag_by_name(p, s, end)
        finally:
            self._busy -= 1
        out = b.get_iter_at_mark(mark)
        b.delete_mark(mark)
        return out

    def set_html(self, body_html):
        r = _Reader()
        try:
            r.feed(_ed.sanitize(body_html or ""))
            r.close()
        except Exception as e:
            print("editor:", e)
        lines = r.result()
        b = self.buf
        b.begin_irreversible_action()
        self._busy += 1
        try:
            b.set_text("")
        finally:
            self._busy -= 1
        self._write_lines(lines, b.get_start_iter())
        self._renumber()
        b.end_irreversible_action()
        self._mark_offset = -1        # new text: work the style out afresh
        b.place_cursor(b.get_start_iter())
        self.hint.set_visible(b.get_char_count() == 0)
        self.emit("changed")

    def set_text(self, text):
        self.set_html(_ed.text_to_html(text))

    def when_loaded(self, cb):
        cb()

    def set_spellcheck(self, on):
        self.spellcheck = False      # Windows has no spell checker for this editor yet

    def focus_start(self):
        self.text.grab_focus()
        self.buf.place_cursor(self.buf.get_start_iter())

    # ---------- signature ----------
    def _sig_lines(self):
        return [ln for ln in range(self.buf.get_line_count()) if "sig" in self._para_tags_of_line(ln)]

    def remove_signature(self):
        b = self.buf
        lines = self._sig_lines()
        if not lines:
            return False
        first, last = lines[0], lines[-1]
        # the two empty lines put before it go too
        while first > 0:
            s, e = self._line_bounds(first - 1, with_newline=False)
            if b.get_text(s, e, True).strip() or (self._para_tags_of_line(first - 1) - {"sig"}):
                break
            first -= 1
            if lines[0] - first >= 2:
                break
        if last + 1 < b.get_line_count() - 1:
            s, e = self._line_bounds(last + 1, with_newline=False)
            if not b.get_text(s, e, True).strip() and not self._para_tags_of_line(last + 1):
                last += 1
        s, _ = self._line_bounds(first)
        _, e = self._line_bounds(last)
        b.begin_user_action()
        b.delete(s, e)
        b.end_user_action()
        self.emit("changed")
        return True

    def set_signature(self, sig_html):
        """Replace the signature that's there (maybe another mailbox's), or add it after what you wrote."""
        b = self.buf
        b.begin_user_action()
        try:
            had = self.remove_signature()
            r = _Reader()
            r.feed(_ed.sanitize(sig_html))
            r.close()
            lines = r.result()
            quote = [ln for ln in range(b.get_line_count()) if "quote" in self._para_tags_of_line(ln)]
            if quote:
                at_line = quote[0]
                # keep the "On ... wrote:" line with the quote
                if at_line > 0:
                    s, e = self._line_bounds(at_line - 1, with_newline=False)
                    if b.get_text(s, e, True).rstrip().endswith(":"):
                        at_line -= 1
                it, _ = self._line_bounds(at_line)
                lines.append(_Line(set()))
            else:
                it = b.get_end_iter()
                if b.get_char_count() and not it.starts_line():
                    self._busy += 1
                    b.insert(it, "\n")
                    self._busy -= 1
                    it = b.get_end_iter()
            after = self._write_lines(lines, it)
            if quote:
                self._busy += 1
                b.insert(after, "\n")
                self._busy -= 1
        finally:
            b.end_user_action()
        self.emit("changed")
        return had

    # ---------- reading back ----------
    def _line_html(self, line):
        b = self.buf
        s, e = self._line_bounds(line, with_newline=False)
        out = []
        it = s.copy()
        prefix = b.get_tag_table().lookup(PREFIX)
        while it.compare(e) < 0:
            nxt = it.copy()
            if not nxt.forward_to_tag_toggle(None) or nxt.compare(e) > 0:
                nxt = e.copy()
            if nxt.compare(it) <= 0:
                nxt = it.copy()
                nxt.forward_char()
            if it.has_tag(prefix):
                it = nxt
                continue
            names = self._char_tags_at(it)
            seg = []
            p = it.copy()
            text_start = p.copy()
            while p.compare(nxt) < 0:
                paintable = p.get_paintable()
                if paintable is not None:
                    seg.append(_html.escape(b.get_text(text_start, p, False)))
                    src, alt = self._pictures.get(paintable, (None, None))
                    if src:
                        seg.append(f'<img src="{_html.escape(src, quote=True)}" alt="{_html.escape(alt, quote=True)}"'
                                   ' style="max-width: 100%">')
                    p.forward_char()
                    text_start = p.copy()
                else:
                    p.forward_char()
            seg.append(_html.escape(b.get_text(text_start, nxt, False)))
            piece = "".join(seg).replace("  ", " &nbsp;")
            if piece:
                out.append(self._wrap(piece, names))
            it = nxt
        return "".join(out)

    def _wrap(self, piece, names):
        for n in ("strike", "underline", "italic", "bold"):
            if n in names:
                t = {"bold": "b", "italic": "i", "underline": "u", "strike": "s"}[n]
                piece = f"<{t}>{piece}</{t}>"
        style = []
        for n in names:
            if n in SIZE_CSS:
                style.append(f"font-size: {SIZE_CSS[n]}")
            if n.startswith("colour:"):
                style.append(f"color: {n[7:]}")
        if style:
            piece = f'<span style="{"; ".join(style)}">{piece}</span>'
        for n in names:
            if n in self._links:
                piece = f'<a href="{_html.escape(self._links[n], quote=True)}">{piece}</a>'
        return piece

    def _build_html(self):
        b = self.buf
        rows = []
        for line in range(b.get_line_count()):
            rows.append((self._para_tags_of_line(line), self._line_html(line)))
        while rows and not rows[-1][1] and len(rows) > 1:
            rows.pop()
        out = []
        i = 0
        n = len(rows)

        def group(i, key):
            j = i
            while j < n and key(rows[j][0]):
                j += 1
            return j

        def body(rs):
            res = []
            k = 0
            while k < len(rs):
                para, h = rs[k]
                kind = "ul" if "li-ul" in para else "ol" if "li-ol" in para else None
                if kind:
                    m = k
                    items = []
                    while m < len(rs) and (("li-" + kind) in rs[m][0]):
                        items.append(f"<li>{rs[m][1] or '<br>'}</li>")
                        m += 1
                    res.append(f"<{kind}>{''.join(items)}</{kind}>")
                    k = m
                else:
                    res.append(f"<div>{h or '<br>'}</div>")
                    k += 1
            return "".join(res)

        while i < n:
            para = rows[i][0]
            if "sig" in para:
                j = group(i, lambda p: "sig" in p)
                inner = "<br>".join(h for _p, h in rows[i:j])
                out.append(f'<div class="dfm-sig">{inner}</div>')
            elif "quote" in para:
                j = group(i, lambda p: "quote" in p and "sig" not in p)
                out.append(f"<blockquote>{body(rows[i:j])}</blockquote>")
            else:
                j = group(i, lambda p: "quote" not in p and "sig" not in p)
                out.append(body(rows[i:j]))
            i = j
        return "".join(out)

    def get_html(self, callback):
        callback(_ed.sanitize(self._build_html()))

    def get_html_now(self):
        return _ed.sanitize(self._build_html())

    def get_plain_now(self):
        b = self.buf
        return b.get_text(b.get_start_iter(), b.get_end_iter(), False).replace("￼", "")
