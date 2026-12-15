"""Shows an email's HTML without a web engine (WebKitGTK doesn't exist on Windows).

The HTML is turned into formatted text: headings, bold, italics, links you can click,
lists, quotes, centred blocks, simple tables and pictures. Nothing in the mail can run,
and pictures from the internet are only fetched after "Show pictures".
"""
import base64
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

from gi.repository import Gdk, GLib, GObject, Gtk, Pango

SKIP = {"script", "style", "head", "title", "noscript", "template", "svg", "math", "object", "embed",
        "iframe", "select", "textarea", "button", "form", "audio", "video", "canvas", "map"}
VOID = {"br", "img", "hr", "meta", "link", "input", "wbr", "col", "area", "base", "source", "param", "track"}
BLOCK = {"p", "div", "section", "article", "header", "footer", "main", "aside", "nav", "address",
         "figure", "figcaption", "dl", "dt", "dd", "center", "table", "tbody", "thead", "tfoot", "caption",
         "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "ul", "ol", "li", "fieldset", "legend"}
INLINE_TAGS = {"b": "bold", "strong": "bold", "i": "italic", "em": "italic", "cite": "italic",
               "u": "underline", "ins": "underline", "s": "strike", "strike": "strike", "del": "strike",
               "small": "small", "big": "large", "code": "mono", "tt": "mono", "kbd": "mono", "samp": "mono",
               "sup": "sup", "sub": "sub", "mark": "mark"}
HEADINGS = {"h1": "h1", "h2": "h2", "h3": "h3", "h4": "bold", "h5": "bold", "h6": "bold"}
MAX_TEXT = 1_500_000
MAX_IMAGES = 80
MAX_IMAGE_BYTES = 6 * 1024 * 1024
MAX_WIDTH = 640

_fetch_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mail-pictures")
_parse_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mail-layout")
BIG_HTML = 40_000          # bigger mails are laid out off the main thread so the window never stalls
BIG_PICTURES = 150_000     # so are mails with big pictures inside them (decoding a photo is slow)


class _Recorder:
    """Stands in for the view while a big mail is parsed in the background: it notes what to show,
    and the view replays it on the main thread in one quick pass."""
    def __init__(self):
        self.ops = []
        self.buffer = self
        self._n_links = 0
        self._n_pics = 0

    def get_end_iter(self):
        return None

    def insert_with_tags_by_name(self, _it, text, *tags):
        ops = self.ops
        if ops and ops[-1][0] == "t" and ops[-1][2] == tags:
            ops[-1] = ("t", ops[-1][1] + text, tags)      # same look as the text before: one insert
        else:
            ops.append(("t", text, tags))

    def link_tag(self, href):
        name = f"link-{self._n_links}"
        self._n_links += 1
        self.ops.append(("l", name, href))
        return name

    def add_picture(self, texture, w, h, link=None, tags=()):
        n = self._n_pics
        self._n_pics += 1
        self.ops.append(("p", n, texture, w, h, link, tuple(tags)))
        return n

    def fetch(self, url, pic, w, h):
        self.ops.append(("f", url, pic, w, h))


def _style(attrs):
    out = {}
    for part in (attrs.get("style") or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            out[k.strip().lower()] = v.strip().lower()
    return out


def _px(value):
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(px)?\s*$", str(value or ""))
    return int(float(m.group(1))) if m else None


def _texture(data):
    try:
        return Gdk.Texture.new_from_bytes(GLib.Bytes.new(data))
    except Exception:
        return None


class _Renderer(HTMLParser):
    def __init__(self, view, images, allow_remote):
        super().__init__(convert_charrefs=True)
        self.v = view
        self.buf = view.buffer
        self.images = images                  # cid -> bytes
        self.allow_remote = allow_remote
        self.inline = []                      # stack of (tag, [text tags])
        self.skip = 0                         # depth inside something we don't show
        self.skip_tag = None
        self.pre = 0
        self.quote = 0
        self.center = []                      # stack of tags that centred their content
        self.lists = []                       # [kind, counter]
        self.links = []                       # stack of link tag names (or None)
        self.n_images = 0
        self.pending_space = False
        self.size = 0
        self.at_line_start = True
        self.trail = 0                        # newlines at the end of the text so far
        self.cell_in_row = 0

    # writing
    def _tags(self, link=True):
        tags = []
        for entry in self.inline:
            tags.extend(entry[1])
        if link and self.links and self.links[-1]:
            tags += ["link", self.links[-1]]
        if self.quote:
            tags.append(f"quote{min(self.quote, 3)}")
        if self.center:
            tags.append("center")
        if self.lists:
            tags.append(f"indent{min(len(self.lists), 4)}")
        return tags

    def _insert(self, text, extra=(), link=True):
        if not text or self.size > MAX_TEXT:
            return
        self.size += len(text)
        self.buf.insert_with_tags_by_name(self.buf.get_end_iter(), text, *self._tags(link), *extra)
        stripped = text.rstrip("\n")
        if stripped:
            self.trail = len(text) - len(stripped)
        else:
            self.trail += len(text)
        self.at_line_start = self.trail > 0

    def _break(self, lines=1):
        """Start the next text on a new line; lines=2 leaves an empty line before it."""
        self.pending_space = False
        if self.size == 0:
            return
        while self.trail < lines:
            self._insert("\n")

    # parser
    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if self.skip:
            if tag not in VOID:
                self.skip += 1
            return
        st = _style(a)
        hidden = (tag in SKIP or "hidden" in a or st.get("display") == "none" or st.get("visibility") == "hidden"
                  or st.get("max-height") in ("0", "0px") or st.get("mso-hide") == "all")
        if hidden:
            if tag not in VOID:
                self.skip = 1
            return
        if tag == "br":
            self._insert("\n")
            return
        if tag == "hr":
            self._break(1)
            self._insert("—" * 24 + "\n", ("rule",))
            return
        if tag == "img":
            self._image(a, st)
            return
        if tag in ("td", "th"):
            if not self.at_line_start:
                self._insert("    ")
            self.cell_in_row += 1
        elif tag == "tr":
            self._break(1)
            self.cell_in_row = 0
        elif tag in BLOCK:
            self._break(2 if tag in ("p", "h1", "h2", "h3", "blockquote", "ul", "ol", "table", "pre") else 1)
        if tag == "blockquote":
            self.quote += 1
        if tag == "pre":
            self.pre += 1
        if tag in ("ul", "ol"):
            self.lists.append([tag, 0])
        if tag == "li":
            if self.lists:
                self.lists[-1][1] += 1
                mark = "•  " if self.lists[-1][0] == "ul" else f"{self.lists[-1][1]}.  "
            else:
                mark = "•  "
            self._insert(mark, ("bullet",))
        if tag == "a":
            href = a.get("href", "").strip()
            name = None
            if re.match(r"^(https?:|mailto:)", href, re.I):
                name = self.v.link_tag(href)
            self.links.append(name)
        centered = (tag == "center" or a.get("align", "").lower() == "center"
                    or st.get("text-align") == "center")
        if centered and tag not in VOID:
            self.center.append(tag)
        tags = []
        if tag in INLINE_TAGS:
            tags.append(INLINE_TAGS[tag])
        if tag in HEADINGS:
            tags.append(HEADINGS[tag])
        if tag == "pre":
            tags.append("mono")
        if tag == "font" and a.get("size", "").strip() in ("1", "-1", "-2"):
            tags.append("small")
        if tag == "font" and a.get("size", "").strip() in ("5", "6", "7", "+2", "+3"):
            tags.append("large")
        fw = st.get("font-weight", "")
        if fw in ("bold", "bolder") or (fw.isdigit() and int(fw) >= 600):
            tags.append("bold")
        if st.get("font-style") == "italic":
            tags.append("italic")
        if "underline" in st.get("text-decoration", ""):
            tags.append("underline")
        fs = _px(st.get("font-size", "").replace("pt", ""))
        if fs and "font-size" in st:
            if fs >= 26:
                tags.append("h1")
            elif fs >= 20:
                tags.append("h2")
            elif fs <= 11:
                tags.append("small")
        if tag not in VOID:
            # font-size:0 is a layout trick (it hides the gaps between side-by-side columns):
            # its own loose text is hidden, but anything inside that sets a size of its own shows.
            fsv = st.get("font-size")
            if fsv is not None:
                mute = fsv in ("0", "0px", "0pt", "0em", "0%")
            else:
                mute = bool(self.inline) and self.inline[-1][2]
            self.inline.append((tag, tags, mute))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if self.skip:
            self.skip -= 1
            return
        if tag in VOID:
            return
        # close up to the matching open tag (mail HTML is often badly nested)
        idx = None
        for i in range(len(self.inline) - 1, -1, -1):
            if self.inline[i][0] == tag:
                idx = i
                break
        if idx is None:
            return
        del self.inline[idx:]
        if tag == "a" and self.links:
            self.links.pop()
        if self.center and self.center[-1] == tag:
            self.center.pop()
        if tag == "blockquote":
            self.quote = max(0, self.quote - 1)
        if tag == "pre":
            self.pre = max(0, self.pre - 1)
        if tag in ("ul", "ol") and self.lists:
            self.lists.pop()
        if tag in ("td", "th"):
            return
        if tag == "tr":
            self._break(1)
        elif tag in BLOCK:
            self._break(2 if tag in ("p", "h1", "h2", "h3", "blockquote", "ul", "ol", "table", "pre") else 1)

    def handle_data(self, data):
        if self.skip or not data:
            return
        if self.inline and self.inline[-1][2]:
            return                                  # loose text inside a font-size:0 wrapper
        if self.pre:
            self._insert(data)
            return
        text = re.sub(r"[ \t\r\n\f]+", " ", data.replace("‌", "").replace("­", ""))
        if not text.strip():
            if text and not self.at_line_start:
                self.pending_space = True
            return
        if self.at_line_start:
            text = text.lstrip()
        elif self.pending_space and not text.startswith(" "):
            self._insert(" ", link=False)
        self.pending_space = text.endswith(" ")
        if self.pending_space:
            text = text.rstrip(" ")
        self._insert(text)

    # pictures
    def _image(self, a, st):
        src = a.get("src", "").strip()
        w = _px(a.get("width")) or _px(st.get("width"))
        h = _px(a.get("height")) or _px(st.get("height"))
        if (w is not None and w <= 3) or (h is not None and h <= 3):
            return                                         # tracking dot
        if self.n_images >= MAX_IMAGES:
            return
        data = None
        low = src.lower()
        if low.startswith("cid:"):
            data = self.images.get(src[4:].strip("<>"))
        elif low.startswith("data:image/") and ";base64," in low:
            try:
                data = base64.b64decode(src.split(",", 1)[1], validate=False)
            except Exception:
                data = None
        elif low.startswith(("http://", "https://")):
            if not self.allow_remote:
                return
            self.n_images += 1
            pic = self.v.add_picture(None, w, h, self._link_now(), self._tags(link=False))
            self._placed()
            self.v.fetch(src, pic, w, h)
            return
        if not data:
            alt = a.get("alt", "").strip()
            if alt and len(alt) < 80:
                self._insert(f"[{alt}]", ("dim",))
            return
        tex = _texture(data)
        if tex is None:
            return
        self.n_images += 1
        self.v.add_picture(tex, w, h, self._link_now(), self._tags(link=False))
        self._placed()

    def _placed(self):
        self.size += 1
        self.trail = 0
        self.at_line_start = False
        self.pending_space = False

    def _link_now(self):
        return self.links[-1] if self.links else None


class HtmlView(Gtk.ScrolledWindow):
    """Read-only view of a message body. Emits "link" with the address when a link is clicked."""
    __gsignals__ = {"link": (GObject.SignalFlags.RUN_FIRST, None, (str,))}

    def __init__(self):
        super().__init__(vexpand=True, hexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.text = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                 left_margin=22, right_margin=22, top_margin=18, bottom_margin=22,
                                 pixels_below_lines=2, pixels_inside_wrap=1)
        self.text.add_css_class("html-view")
        self.buffer = self.text.get_buffer()
        self._make_tags()
        self.set_child(self.text)
        self._links = {}
        self._gen = 0
        self._pending = None
        click = Gtk.GestureClick(button=1)
        click.connect("released", self._on_click)
        self.text.add_controller(click)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        self.text.add_controller(motion)
        self._hover_link = False

    def _make_tags(self):
        b = self.buffer
        # Created first so every other look (links, quotes) wins over them. They give the words
        # a colour of their own: in dark mode the theme would otherwise draw them white on the
        # white page, so only the blue links showed.
        b.create_tag("ink-light", foreground="#1e1e22")
        b.create_tag("ink-dark", foreground="#e8e8ea")
        b.create_tag("bold", weight=Pango.Weight.BOLD)
        b.create_tag("italic", style=Pango.Style.ITALIC)
        b.create_tag("underline", underline=Pango.Underline.SINGLE)
        b.create_tag("strike", strikethrough=True)
        b.create_tag("small", scale=0.85)
        b.create_tag("large", scale=1.2)
        b.create_tag("h1", scale=1.6, weight=Pango.Weight.BOLD, pixels_below_lines=6)
        b.create_tag("h2", scale=1.35, weight=Pango.Weight.BOLD, pixels_below_lines=4)
        b.create_tag("h3", scale=1.15, weight=Pango.Weight.BOLD)
        b.create_tag("mono", family="Consolas, Cascadia Mono, monospace")
        b.create_tag("sup", rise=6 * Pango.SCALE, scale=0.75)
        b.create_tag("sub", rise=-3 * Pango.SCALE, scale=0.75)
        b.create_tag("mark", background="#fff3a0")
        b.create_tag("link", foreground="#1c71d8", underline=Pango.Underline.SINGLE)
        b.create_tag("dim", foreground="#77767b", scale=0.9)
        b.create_tag("rule", foreground="#c0bfbc", justification=Gtk.Justification.CENTER)
        b.create_tag("bullet", foreground="#5e5c64")
        b.create_tag("center", justification=Gtk.Justification.CENTER)
        for i in range(1, 4):
            b.create_tag(f"quote{i}", left_margin=22 + 18 * i, foreground="#5e5c64",
                         paragraph_background="#f6f5f4")
        for i in range(1, 5):
            b.create_tag(f"indent{i}", left_margin=22 + 22 * i)
        b.create_tag("plain-quote", foreground="#77767b")

    # links
    def link_tag(self, href):
        name = f"link-{len(self._links)}"
        self._links[name] = href
        self.buffer.create_tag(name)
        return name

    def _link_at(self, x, y):
        bx, by = self.text.window_to_buffer_coords(Gtk.TextWindowType.WIDGET, int(x), int(y))
        ok, it = self.text.get_iter_at_location(bx, by)
        if not ok:
            return None
        for tag in it.get_tags():
            name = tag.get_property("name") or ""
            if name in self._links:
                return self._links[name]
        return None

    def _on_click(self, gesture, n, x, y):
        if self.buffer.get_has_selection():
            return
        href = self._link_at(x, y)
        if href:
            self.emit("link", href)

    def _on_motion(self, ctl, x, y):
        over = self._link_at(x, y) is not None
        if over != self._hover_link:
            self._hover_link = over
            self.text.set_cursor_from_name("pointer" if over else "text")

    # pictures
    def add_picture(self, texture, w, h, link=None, tags=()):
        buf = self.buffer
        end = buf.get_end_iter()
        anchor = buf.create_child_anchor(end)
        if tags:
            a = buf.get_iter_at_child_anchor(anchor)
            b = a.copy()
            b.forward_char()
            for t in tags:
                buf.apply_tag_by_name(t, a, b)
        pic = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.CONTAIN)
        pic.add_css_class("mail-picture")
        pic._want = (w, h)
        if texture is not None:
            self._set_texture(pic, texture)
        else:
            pic.set_size_request(min(w or 120, MAX_WIDTH), min(h or 40, 600))
        if link and link in self._links:
            href = self._links[link]
            g = Gtk.GestureClick(button=1)
            g.connect("released", lambda *_: self.emit("link", href))
            pic.add_controller(g)
            pic.set_cursor_from_name("pointer")
            pic.set_tooltip_text(href if len(href) < 120 else href[:117] + "…")
        if self._pending is not None:
            self._pending.append((pic, anchor))      # attached once the new page is on screen
        else:
            self.text.add_child_at_anchor(pic, anchor)
        return pic

    def _set_texture(self, pic, texture):
        w, h = pic._want
        tw, th = texture.get_width(), texture.get_height()
        if not w and not h:
            w, h = tw, th
        elif w and not h:
            h = int(th * w / max(1, tw))
        elif h and not w:
            w = int(tw * h / max(1, th))
        if w > MAX_WIDTH:
            h = int(h * MAX_WIDTH / w)
            w = MAX_WIDTH
        pic.set_paintable(texture)
        pic.set_size_request(max(1, w), max(1, h))

    def fetch(self, url, pic, w, h):
        gen = self._gen

        def work():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 DadsFam-Mail"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    ctype = (r.headers.get("Content-Type") or "").lower()
                    if ctype and not ctype.startswith("image/"):
                        return
                    data = r.read(MAX_IMAGE_BYTES + 1)
                if len(data) > MAX_IMAGE_BYTES:
                    return
            except Exception:
                return
            if gen != self._gen:
                return                      # another message is showing now
            # pictures are decoded here, off the main thread: a big photo took the window
            # tens of milliseconds to decode and made scrolling stutter while a mail loaded
            GLib.idle_add(done, _texture(data))

        def done(tex):
            if gen == self._gen:
                if tex is not None:
                    self._set_texture(pic, tex)
                else:
                    pic.set_size_request(1, 1)
            return False
        _fetch_pool.submit(work)

    # showing
    def clear(self):
        self._gen += 1
        self._job = None
        self._links = {}
        tt = self.buffer.get_tag_table()
        dead = []
        tt.foreach(lambda tag: dead.append(tag) if (tag.get_property("name") or "").startswith("link-") else None)
        self.text.set_buffer(Gtk.TextBuffer.new(tt))      # drops the old page (and its pictures) in one go
        for tag in dead:
            tt.remove(tag)
        self.buffer = self.text.get_buffer()
        self.get_vadjustment().set_value(0)

    def _begin(self):
        """Fill a new page off screen: a buffer the view isn't showing takes text far faster."""
        self.clear()
        self.buffer = Gtk.TextBuffer.new(self.buffer.get_tag_table())
        self._pending = []

    def _finish(self):
        self._trim()
        buf = self.buffer
        ink = "ink-dark" if self.text.has_css_class("dark") else "ink-light"
        buf.apply_tag_by_name(ink, buf.get_start_iter(), buf.get_end_iter())
        self.text.set_buffer(self.buffer)
        pending, self._pending = self._pending or [], None
        for pic, anchor in pending:
            self.text.add_child_at_anchor(pic, anchor)

    def show_html(self, html_src, images=None, allow_remote=False):
        self.text.remove_css_class("dark")
        self.text.add_css_class("paper-light")
        m = re.search(r"<body[^>]*>(.*)</body>", html_src or "", re.S | re.I)
        body = m.group(1) if m else (html_src or "")
        pictures = sum(len(v) for v in (images or {}).values() if isinstance(v, (bytes, bytearray)))
        if len(body) < BIG_HTML and pictures < BIG_PICTURES:
            self._begin()
            self._feed(_Renderer(self, images or {}, allow_remote), body)
            self._finish()
            return
        # big newsletter: lay it out in the background, show it when it's ready
        self.clear()
        self._job = job = object()
        images = dict(images or {})

        def work():
            rec = _Recorder()
            self._feed(_Renderer(rec, images, allow_remote), body)
            GLib.idle_add(self._replay, job, rec.ops)
        _parse_pool.submit(work)

    @staticmethod
    def _feed(renderer, body):
        try:
            renderer.feed(body)
            renderer.close()
        except Exception as e:  # never fail to show something
            print("html view:", e)

    def _replay(self, job, ops):
        if job is not getattr(self, "_job", None):
            return False                    # another message was opened meanwhile
        self._job = None
        self._begin()
        buf = self.buffer
        tt = buf.get_tag_table()
        pics = {}
        for op in ops:
            kind = op[0]
            if kind == "t":
                buf.insert_with_tags_by_name(buf.get_end_iter(), op[1], *op[2])
            elif kind == "l":
                if tt.lookup(op[1]) is None:
                    buf.create_tag(op[1])
                self._links[op[1]] = op[2]
            elif kind == "p":
                pics[op[1]] = self.add_picture(op[2], op[3], op[4], op[5], op[6])
            elif kind == "f" and op[2] in pics:
                self.fetch(op[1], pics[op[2]], op[3], op[4])
        self._finish()
        return False

    def show_text(self, text, dark=False):
        self._begin()
        (self.text.add_css_class if dark else self.text.remove_css_class)("dark")
        (self.text.remove_css_class if dark else self.text.add_css_class)("paper-light")
        buf = self.buffer
        link_re = re.compile(r"(https?://[^\s<>\"]+[^\s<>\".,;:!?)\]'])")
        for line in (text or "")[:MAX_TEXT].split("\n"):
            extra = ("plain-quote",) if line.startswith(">") else ()
            pos = 0
            for m in link_re.finditer(line):
                if m.start() > pos:
                    buf.insert_with_tags_by_name(buf.get_end_iter(), line[pos:m.start()], *extra)
                name = self.link_tag(m.group(1))
                buf.insert_with_tags_by_name(buf.get_end_iter(), m.group(1), "link", name, *extra)
                pos = m.end()
            buf.insert_with_tags_by_name(buf.get_end_iter(), line[pos:] + "\n", *extra)
        self._finish()

    def _trim(self):
        buf = self.buffer
        end = buf.get_end_iter()
        start = end.copy()
        while start.backward_char() and start.get_char() in "\n ":
            pass
        if not start.is_end():
            start.forward_char()
            if start.compare(end) < 0:
                buf.delete(start, end)

    def get_plain(self):
        b = self.buffer
        return b.get_text(b.get_start_iter(), b.get_end_iter(), False).replace("￼", "")
