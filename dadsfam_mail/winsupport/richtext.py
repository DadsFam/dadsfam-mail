"""The message editor where there's no web engine (Windows), made from GTK's own text box.

It has the same buttons as the one on Linux (editor.FormatBar) and gives back the same simple HTML."""
import base64
import html as _html
import re
from html.parser import HTMLParser

from gi.repository import Gdk, GdkPixbuf, GLib, GObject, Gtk, Pango

from .. import appearance, editor as E
from ..clean import FONTS, html_to_plain, sanitize, text_to_html
from ..widgets import Item, Menu

CHAR_TAGS = ("bold", "italic", "underline", "strike")
SIZES = {"size-small": 0.82, "size-large": 1.3, "size-huge": 1.7}
SIZE_CSS = {"size-small": "13px", "size-large": "20px", "size-huge": "26px"}
FONT_SIZE = {"1": "size-small", "2": "size-small", "4": "size-large", "5": "size-large",
             "6": "size-huge", "7": "size-huge"}
PARA_TAGS = ("quote", "li-ul", "li-ol", "sig")
PREFIX = "li-prefix"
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


def _no_colour(c):
    """Plain black stays "no colour", so it can be read in the dark look too; nearly white words can't be read at all
    without the dark block they came from."""
    return appearance.light_of(c) < 0.03 or appearance.contrast(c, "#ffffff") < 1.9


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
        self.runs = []            # (text, frozenset(char tags)) or ("\ufffc", data_uri, alt, width)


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
        self.rows = []            # how many lines there were when each open table row began
        self.cells = []           # for each open cell: [nothing in it yet, a new line when more follows]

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

    # A row of a table stays on one line, also when its cells hold paragraphs (Word writes them like that).
    def _open_line(self):
        if self.cells:
            if self.cells[-1][0]:
                return
            self.cells[-1][1] = False
        self._newline()

    def _close_line(self):
        if not self.cells:
            self._newline()
        elif not self.cells[-1][0]:
            self.cells[-1][1] = True

    def _content(self):
        if self.cells and self.cells[-1][1]:
            self._newline()
        for c in self.cells:
            c[:] = False, False

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if self.skip:
            if tag not in ("br", "img", "hr", "meta", "link", "input", "wbr"):
                self.skip += 1
            return
        if tag in SKIP or _style(a).get("display") == "none":
            self.skip = 1
            return
        if tag in ("br", "img", "hr"):
            self._content()
        if tag == "br":
            self._newline(force=True)
            return
        if tag == "hr":
            self._newline()
            self._cur().runs.append(("—" * 20, frozenset()))
            self._newline()
            return
        if tag == "img":
            src = a.get("data-far") or a.get("src", "")
            if src[:40].lower().startswith(("http://", "https://")) or \
                    (src[:40].lower().startswith("data:image/") and ";base64," in src[:60].lower()):
                w = re.match(r"\d+", a.get("width", ""))
                self._cur().runs.append(("\ufffc", src, a.get("alt", ""), int(w.group()) if w else 0))
            elif a.get("alt", "").strip():
                self._cur().runs.append((f"[{a['alt'].strip()[:60]}]", self._chars()))
            return
        if tag in BLOCK or tag in ("li", "tr"):
            self._open_line()
        if tag == "tr":
            self.rows.append(len(self.lines))
        elif tag in ("td", "th"):
            if self.lines[-1].runs:
                if self.rows and len(self.lines) > self.rows[-1]:          # the cell before took several lines
                    self._newline()
                else:
                    self._cur().runs.append(("    ", self._chars()))
            self.cells.append([True, False])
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
            if col and not _no_colour(col):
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
        if col and not _no_colour(col):
            chars.add("colour:" + col)
        mark = _colour_hex(st.get("background-color") or st.get("background"))
        if tag == "mark":
            mark = mark or "#fff3a3"
        if mark and tag in ("span", "font", "mark", "b", "i", "u", "strong", "em") and mark != "#ffffff":
            chars.add("marker:" + mark)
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
            if t in ("td", "th") and self.cells:
                self.cells.pop()
            elif t == "tr" and self.rows:
                self.rows.pop()
        del self.stack[idx:]
        if tag in BLOCK or tag in ("li", "tr"):
            self._close_line()

    def handle_data(self, data):
        if self.skip or not data:
            return
        if self.pre:
            self._content()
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
        self._content()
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

    def result(self, keep_last=False):
        lines = self.lines
        while lines and not lines[-1].runs and len(lines) > 1:
            lines.pop()
        if keep_last:
            lines.append(_Line(set()))
        return lines


class NativeEditor(Gtk.Box):
    __gtype_name__ = "DfmNativeEditor"
    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "notice": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }
    native = rich = True
    spell_supported = spellcheck = False

    def __init__(self, small=False, hint="Write your message…", bar=True):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self._typing = set()          # character tags the next typed letters get
        self._mark_offset = -1        # where the cursor was when _typing was last worked out
        self._busy = 0                # >0 while the editor itself changes the text
        self._pictures = {}           # texture -> [data uri, alt, width shown]
        self._links = {}              # tag name -> address
        self.small = small
        self.bar = E.FormatBar(self, small) if bar else None
        if self.bar is not None:
            self.append(self.bar)
        side, top = (14, 12) if small else (20, 14)
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, vexpand=True, hexpand=True, accepts_tab=False, top_margin=top,
                                 bottom_margin=12 if small else 30, left_margin=side, right_margin=side, pixels_below_lines=2)
        self.text.add_css_class("native-editor")
        self.text.update_property([Gtk.AccessibleProperty.LABEL], ["Your message"])
        self.buf = self.text.get_buffer()
        self.buf.set_enable_undo(True)
        self._make_tags()
        self.buf.connect("insert-text", self._before_insert)
        self.buf.connect_after("insert-text", self._after_insert)
        self.buf.connect("changed", self._on_changed)
        self.buf.connect("mark-set", self._on_mark)
        self.buf.connect("paste-done", lambda *_: self._renumber())

        self.hint = Gtk.Label(label=hint, xalign=0, yalign=0, can_target=False, halign=Gtk.Align.START, valign=Gtk.Align.START,
                              margin_start=side, margin_top=top)
        self.hint.add_css_class("dim")
        scroller = Gtk.ScrolledWindow(vexpand=True, hexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroller.set_child(self.text)
        overlay = Gtk.Overlay()
        overlay.set_child(scroller)
        overlay.add_overlay(self.hint)
        overlay.set_size_request(-1, 110 if small else 150)
        self.append(overlay)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.text.add_controller(keys)
        click = Gtk.GestureClick(button=1)
        click.connect("released", self._on_click)
        self.text.add_controller(click)
        right = Gtk.GestureClick(button=3)
        right.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        right.connect("pressed", self._on_right_click)
        self.text.add_controller(right)
        self.restyle()

    # ---------- setup ----------
    def _make_tags(self):
        b = self.buf
        b.create_tag("bold", weight=Pango.Weight.BOLD)
        b.create_tag("italic", style=Pango.Style.ITALIC)
        b.create_tag("underline", underline=Pango.Underline.SINGLE)
        b.create_tag("strike", strikethrough=True)
        for name, scale in SIZES.items():
            b.create_tag(name, scale=scale)
        b.create_tag("quote", left_margin=42, pixels_above_lines=1)
        b.create_tag("li-ul", left_margin=42)
        b.create_tag("li-ol", left_margin=42)
        b.create_tag("sig")
        b.create_tag(PREFIX, editable=False)
        b.create_tag("link-look", underline=Pango.Underline.SINGLE)

    def restyle(self):
        """The colours of now: light, dark, or another main colour."""
        from ..ui_util import app_config
        p = appearance.palette(app_config("accent") or "", appearance.is_dark())
        table = self.buf.get_tag_table()
        for name, c in (("quote", p["muted"]), ("sig", p["muted"]), (PREFIX, p["muted"]), ("link-look", p["accent_text"])):
            table.lookup(name).set_property("foreground", c)
        self.dark = appearance.is_dark()
        for name in self.buf_tag_names():
            if name.startswith("colour:"):
                table.lookup(name).set_property("foreground", self._shown_colour(name[7:]))
            elif name.startswith("marker:") and self.dark:
                table.lookup(name).set_property("foreground", "#1b1b24")
        family = FONTS.get(app_config("write_font") or "", FONTS[""])[1].split(",")[0].strip("'")
        size = int(app_config("write_size") or 15)
        attrs = f"textview.native-editor {{ font-family: \"{family}\", \"Segoe UI\", sans-serif; font-size: {size / 14.67:.3f}em; }}"
        if getattr(self, "_font", None) is None:
            self._font = Gtk.CssProvider()
            self.text.get_style_context().add_provider(self._font, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5)
        self._font.load_from_string(attrs) if hasattr(self._font, "load_from_string") else self._font.load_from_data(attrs, -1)

    def _shown_colour(self, c):
        """In the dark look a dark colour is shown lighter; the mail itself keeps the one you picked."""
        return appearance.readable(c, "#24252f", "#ffffff", 4.5) if self.dark else c

    # ---------- tags ----------
    def _colour_tag(self, hexval):
        name = "colour:" + hexval
        if not self.buf.get_tag_table().lookup(name):
            self.buf.create_tag(name, foreground=self._shown_colour(hexval))
        return name

    def _marker_tag(self, hexval):
        name = "marker:" + hexval
        if not self.buf.get_tag_table().lookup(name):
            t = self.buf.create_tag(name, background=hexval)
            if self.dark:
                t.set_property("foreground", "#1b1b24")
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
        if key.startswith("marker:"):
            return self._marker_tag(key[7:])
        if key.startswith("link:"):
            return self._link_tag(key[5:])
        return key

    @staticmethod
    def _is_char_tag(name):
        return name in CHAR_TAGS or name in SIZES or name.startswith(("colour:", "marker:", "link:")) or name == "link-look"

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
        if self.bar is not None:
            self.bar.show_state({"bold": "bold" in self._typing, "italic": "italic" in self._typing, "underline": "underline" in self._typing,
                                 "insertUnorderedList": "li-ul" in para, "insertOrderedList": "li-ol" in para})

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
        if ctrl and keyval in (Gdk.KEY_v, Gdk.KEY_V):
            self.paste(only_words=bool(state & Gdk.ModifierType.SHIFT_MASK))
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
            c = _colour_hex(value)
            self._apply_char([self._colour_tag(c)] if c else [], remove_group=(lambda n: n.startswith("colour:"),))
        elif cmd == "hiliteColor":
            c = _colour_hex(value)
            self._apply_char([self._marker_tag(c)] if c else [], remove_group=(lambda n: n.startswith("marker:"),))
        elif cmd == "insertText":
            self.buf.delete_selection(True, True)
            self.buf.insert_interactive_at_cursor(value or "", -1, True)
            self.text.grab_focus()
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
        b = self.buf
        sel = b.get_selection_bounds()
        cur = b.get_iter_at_mark(b.get_insert())
        url = self._link_at(sel[0] if sel else cur) or ""
        if url:                                       # inside a link: the whole link
            tag = b.get_tag_table().lookup(self._link_tag(url))
            s, e = (sel[0] if sel else cur).copy(), (sel[0] if sel else cur).copy()
            if not s.starts_tag(tag):
                s.backward_to_tag_toggle(tag)
            if not e.ends_tag(tag):
                e.forward_to_tag_toggle(tag)
            sel = (s, e)
        s, e = sel or (cur, cur)
        marks = b.create_mark(None, s, True), b.create_mark(None, e, False)

        def put(words, address):
            s, e = b.get_iter_at_mark(marks[0]), b.get_iter_at_mark(marks[1])
            for m in marks:
                b.delete_mark(m)
            b.begin_user_action()
            self._busy += 1
            try:
                b.delete(s, e)
                tags = [self._link_tag(address), "link-look"] if address else []
                b.insert_with_tags_by_name(s, words, *tags)
                if address and not url:
                    b.insert(s, " ")
                b.place_cursor(s)
            finally:
                self._busy -= 1
                b.end_user_action()
            self._typing = {n for n in self._typing if not n.startswith("link")}
            self.hint.set_visible(False)
            self.emit("changed")
            self.text.grab_focus()
        E.ask_for_link(self.get_root(), " ".join(b.get_text(s, e, False).split()), url, put)

    # ---------- the right mouse button ----------
    def _on_right_click(self, gesture, _n, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        b = self.buf
        bx, by = self.text.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        ok, it = self.text.get_iter_at_location(bx, by)
        picture = it.get_paintable() if ok else None
        link = self._link_at(it) if ok else None
        some = b.get_has_selection()
        clip = self.get_clipboard()

        def size(w):
            old = b.get_iter_at_mark(at)
            nxt = old.copy()
            nxt.forward_char()
            src, alt, _w = self._pictures[picture]
            b.begin_user_action()
            b.delete(old, nxt)
            if w:
                self._insert_picture_at(old, src, alt, w)
            b.end_user_action()
            self.emit("changed")
        sizes = []
        if picture in self._pictures:
            at = b.create_mark(None, it, True)
            sizes = ["Picture"] + [Item(n, "image", lambda w=w: size(w)) for n, w in (("Small", 180), ("Medium", 360), ("Big", 560))] + \
                [Item("Take it out", "trash", lambda: size(0), danger=True)]
        if link and not some:
            b.place_cursor(it)
        Menu([sizes, [Item("Change the link…", "link", self.ask_link)] if link else [],
              [Item("Cut", "cut", lambda: b.cut_clipboard(clip, True), keys="Ctrl+X", enabled=some),
               Item("Copy", "copy", lambda: b.copy_clipboard(clip), keys="Ctrl+C", enabled=some),
               Item("Paste", "paste", self.paste, keys="Ctrl+V"),
               Item("Paste only the words", "paste-in", lambda: self.paste(True), keys="Ctrl+Shift+V")],
              [Item("Pick everything", "select", lambda: b.select_range(b.get_start_iter(), b.get_end_iter()), keys="Ctrl+A")]],
             width=240).open_at(self.text, x, y)

    def paste(self, only_words=False):
        """With its formatting when it has some; a copied picture goes in as a picture."""
        clip = self.get_clipboard()
        fm = clip.get_formats()
        if not only_words and fm.contain_mime_type("text/html"):
            clip.read_async(["text/html"], 0, None, self._pasted_html)
        elif not only_words and fm.contain_gtype(Gdk.Texture) and not fm.contain_gtype(GObject.TYPE_STRING):
            def got(c, res):
                try:
                    tex = c.read_texture_finish(res)
                    data, kind, w, _h = E.light_picture(tex.save_to_png_bytes().get_data())
                except (GLib.Error, ValueError, AttributeError):
                    self.emit("notice", "That picture couldn't be pasted.")
                    return
                self._put_picture(data, kind, w, "Picture")
            clip.read_texture_async(None, got)
        else:
            self._paste_words()

    def _paste_words(self):
        def got(c, res):
            try:
                words = c.read_text_finish(res) or ""
            except GLib.Error:
                return
            if words:
                self.insert_html(text_to_html(words, links=False))
        self.get_clipboard().read_text_async(None, got)

    def _pasted_html(self, clip, res):
        try:
            stream, _kind = clip.read_finish(res)
            parts = []
            while True:
                part = stream.read_bytes(1 << 16, None).get_data()
                if not part:
                    break
                parts.append(part)
            raw = b"".join(parts)
        except (GLib.Error, AttributeError):
            self._paste_words()
            return
        page = raw.decode("utf-16", "replace") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", "replace")
        m = re.search(r"<!--StartFragment-->(.*)<!--EndFragment-->", page, re.S)      # how Windows wraps copied pages
        clean = sanitize(m.group(1) if m else page)
        if html_to_plain(clean).strip() or "<img" in clean:
            self.insert_html(clean)
        else:
            self._paste_words()

    # ---------- pictures ----------
    def pick_picture(self):
        E.choose_pictures(self.get_root(), self.insert_image)

    @staticmethod
    def _texture_for(data, wide):
        """A picture as wide as it will be shown (the whole picture still goes out in the mail)."""
        loader = GdkPixbuf.PixbufLoader()
        try:
            loader.write(data)
            loader.close()
            pb = loader.get_pixbuf()
        except GLib.Error:
            return None
        if pb is None:
            return None
        if pb.get_width() > wide:
            pb = pb.scale_simple(wide, max(1, round(pb.get_height() * wide / pb.get_width())), GdkPixbuf.InterpType.BILINEAR)
        return Gdk.Texture.new_for_pixbuf(pb)

    def _insert_picture_at(self, it, src, alt, wide=0):
        wide = min(int(wide or MAX_SHOW_WIDTH), MAX_SHOW_WIDTH)
        if src.startswith("http"):                            # it stays where it is; a grey tile stands in for it
            pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, max(24, min(wide, 220)), 56)
            pb.fill(0xd9dbe6ff)
            tex = Gdk.Texture.new_for_pixbuf(pb)
        else:
            try:
                tex = self._texture_for(base64.b64decode(src.split(",", 1)[1]), wide)
            except (ValueError, IndexError):
                return False
        if tex is None:
            return False
        self._pictures[tex] = [src, alt or "Picture", wide]
        self._busy += 1
        try:
            self.buf.insert_paintable(it, tex)
        finally:
            self._busy -= 1
        return True

    def insert_image(self, path):
        html, problem = E.picture_from(path)
        if problem:
            self.emit("notice", problem)
            return False
        self.insert_html(html + "<br>")
        return True

    def _put_picture(self, data, kind, w, alt):
        self.insert_html(E.picture_html(data, kind, w, alt) + "<br>")

    def insert_html(self, html):
        """Put some (clean) HTML where the cursor is."""
        r = _Reader()
        r.feed(html)
        r.close()
        lines = r.result(keep_last=html.rstrip().endswith("<br>"))
        b = self.buf
        b.begin_user_action()
        try:
            b.delete_selection(True, True)
            after = self._write_lines(lines, b.get_iter_at_mark(b.get_insert()))
            b.place_cursor(after)
            self._renumber()
        finally:
            b.end_user_action()
        self.hint.set_visible(b.get_char_count() == 0)
        self.emit("changed")
        self.text.grab_focus()
        self.text.scroll_mark_onscreen(b.get_insert())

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
                    if run[0] == "\ufffc" and len(run) == 4:
                        self._insert_picture_at(cur, *run[1:])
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
            r.feed(sanitize(body_html or "", "far"))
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
        self.set_html(text_to_html(text))

    def when_loaded(self, cb):
        cb()

    def set_spellcheck(self, on):
        pass                         # GTK's own text box has no spell checker

    def focus_start(self):
        self.text.grab_focus()
        self.buf.place_cursor(self.buf.get_start_iter())

    def focus_text(self):
        self.text.grab_focus()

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

    def set_signature(self, sig_html, only_if=None):
        """Replace the signature that's there (maybe another mailbox's), or add it after what you wrote.
        only_if: the one that may be replaced; you may have changed it by hand."""
        b = self.buf
        old = self._sig_lines()
        if old and only_if is not None:
            s, e = self._line_bounds(old[0], False)[0], self._line_bounds(old[-1], False)[1]
            was = "".join(("•" if "li-ul" in line.para else "") + "".join(run[0] for run in line.runs) for line in self._read(only_if))
            if re.sub(r"\s+", "", b.get_slice(s, e, False)) != re.sub(r"\s+", "", was):
                return False
        if not sig_html:
            return self.remove_signature()
        lines, cursor = self._read(sig_html), b.get_iter_at_mark(b.get_insert()).get_offset()
        b.begin_user_action()
        try:
            if old:                                           # in its place: the empty lines above it stay
                b.delete(self._line_bounds(old[0], False)[0], self._line_bounds(old[-1], False)[1])
                s, e = self._line_bounds(old[0])
                at = s.get_offset()
                b.remove_all_tags(s, e)
                self._write_lines(lines, b.get_iter_at_offset(at))
            else:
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
                else:                                         # under what you wrote, with an empty line between
                    s, e = self._line_bounds(b.get_line_count() - 1, with_newline=False)
                    self._busy += 1
                    b.insert(b.get_end_iter(), "\n" if b.get_char_count() and not b.get_text(s, e, True).strip() else "\n\n")
                    self._busy -= 1
                    it = b.get_end_iter()
                at = it.get_offset()
                after = self._write_lines(lines, it)
                if quote:
                    self._busy += 1
                    b.insert(after, "\n")
                    self._busy -= 1
            if cursor <= at:                                  # you go on writing where you were
                b.place_cursor(b.get_iter_at_offset(cursor))
        finally:
            b.end_user_action()
        self.emit("changed")
        return bool(old)

    @staticmethod
    def _read(body):
        r = _Reader()
        r.feed(sanitize(body or ""))
        r.close()
        return r.result()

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
                    src, alt, wide = self._pictures.get(paintable, (None, None, 0))
                    if src:
                        wide = wide if src.startswith("http") else min(wide, paintable.get_intrinsic_width())
                        seg.append(f'<img src="{_html.escape(src, quote=True)}" alt="{_html.escape(alt, quote=True)}" width="{wide}">')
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
            if n.startswith("marker:"):
                style.append(f"background-color: {n[7:]}")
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
                inner, k = "", i
                while k < j:
                    m = k
                    while m < j and ("li-ul" in rows[m][0] or "li-ol" in rows[m][0]) == ("li-ul" in rows[k][0] or "li-ol" in rows[k][0]):
                        m += 1
                    inner += body(rows[k:m]) if rows[k][0] & {"li-ul", "li-ol"} else "<br>".join(h for _p, h in rows[k:m])
                    k = m
                out.append(f'<div class="dfm-sig">{inner}</div>')
            elif "quote" in para:
                j = group(i, lambda p: "quote" in p and "sig" not in p)
                out.append(f'<blockquote type="cite">{body(rows[i:j])}</blockquote>')
            else:
                j = group(i, lambda p: "quote" not in p and "sig" not in p)
                out.append(body(rows[i:j]))
            i = j
        return "".join(out)

    def get_html(self, callback):
        callback(self.get_html_now())

    def get_html_now(self):
        return sanitize(self._build_html(), "back")

    def get_picked(self, callback):
        b = self.buf
        sel = b.get_selection_bounds()
        callback(text_to_html(b.get_text(sel[0], sel[1], False).replace("\ufffc", "")) if sel else "")
