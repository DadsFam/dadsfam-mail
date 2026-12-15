"""The message body editor: a formatting toolbar over a rich-text area, like Gmail's.

It uses WebKitGTK's editable page. Nothing in it can reach the internet: the page has a
strict content policy (no scripts from the content, no remote pictures, no network), and
the app's own small script is added as a user script. If WebKitGTK is missing, a plain
text box is used instead, and mail is sent as plain text.
"""
import html as _html
import json
import re
from html.parser import HTMLParser

from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

try:
    import gi
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit
    HAVE_WEBKIT = True
except (ValueError, ImportError):
    WebKit = None
    HAVE_WEBKIT = False

CSP = ("default-src 'none'; img-src data: cid:; style-src 'unsafe-inline'; font-src data:; "
       "script-src 'none'; connect-src 'none'; frame-src 'none'; form-action 'none'; base-uri 'none'")

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<style>
html, body {{ margin: 0; padding: 0; }}
body {{ font: 15px/1.5 "Cantarell", "Inter", "Noto Sans", sans-serif; color: {fg}; background: {bg};
       padding: 16px 18px 40px; min-height: calc(100vh - 56px); outline: none; word-wrap: break-word; }}
body:empty::before {{ content: "Write your message…"; color: {muted}; }}
blockquote {{ margin: 0 0 0 .8ex; border-left: 3px solid {accent}; padding-left: 1.2ex; color: {muted}; }}
a {{ color: {accent}; }}
ul, ol {{ padding-left: 1.6em; }}
.dfm-sig {{ color: {muted}; }}
img {{ max-width: 100%; }}
</style></head><body contenteditable="true" spellcheck="{spell}">{body}</body></html>"""

USER_JS = r"""
(function () {
  function post(name, v) {
    try { window.webkit.messageHandlers[name].postMessage(v); } catch (e) {}
  }
  document.addEventListener('input', function () { post('changed', '1'); });
  document.addEventListener('selectionchange', function () {
    var s = {};
    ['bold', 'italic', 'underline', 'insertUnorderedList', 'insertOrderedList'].forEach(function (c) {
      try { s[c] = document.queryCommandState(c); } catch (e) { s[c] = false; }
    });
    post('state', JSON.stringify(s));
  });
  // dropping files is handled by the app (they become attachments), not pasted into the text
  document.addEventListener('dragover', function (e) {
    if (e.dataTransfer && Array.prototype.indexOf.call(e.dataTransfer.types, 'Files') >= 0) e.preventDefault();
  });
  document.addEventListener('drop', function (e) {
    if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) e.preventDefault();
  });
  document.execCommand('styleWithCSS', false, false);
  document.execCommand('defaultParagraphSeparator', false, 'div');
})();
"""

ALLOWED = {"a", "b", "strong", "i", "em", "u", "s", "strike", "br", "p", "div", "span", "ul", "ol", "li",
           "blockquote", "font", "h1", "h2", "h3", "h4", "pre", "code", "hr", "table", "thead", "tbody",
           "tr", "td", "th", "img", "sub", "sup", "small", "big", "center"}
DROP_WITH_CONTENT = {"script", "style", "iframe", "object", "embed", "head", "title", "noscript", "template",
                     "svg", "math", "form", "select", "textarea", "button"}
ALLOWED_ATTRS = {"href", "src", "alt", "title", "style", "color", "size", "face", "align", "colspan",
                 "rowspan", "width", "height", "type", "class", "dir"}


class _Sanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in DROP_WITH_CONTENT:
            self.skip += 1
            return
        if self.skip or tag not in ALLOWED or (tag == "img" and getattr(self, "no_images", False)):
            return
        keep = []
        for k, v in attrs:
            k = k.lower()
            v = v or ""
            if k not in ALLOWED_ATTRS or k.startswith("on"):
                continue
            if k in ("href", "src"):
                low = v.strip().lower()
                if k == "href" and not low.startswith(("http:", "https:", "mailto:")):
                    continue
                if k == "src" and not low.startswith(("data:image/", "cid:")):
                    continue
            if k == "style" and re.search(r"(expression|url\s*\(|@import|behavior)", v, re.I):
                continue
            keep.append(f' {k}="{_html.escape(v, quote=True)}"')
        if tag == "img" and not any(k.startswith(" src=") for k in keep):
            return
        self.out.append(f"<{tag}{''.join(keep)}>")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in DROP_WITH_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in ALLOWED or tag in ("br", "img", "hr"):
            return
        self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(_html.escape(data, quote=False))


def sanitize(src, images=True):
    """Keep simple formatting from an HTML body; drop scripts, forms, remote content and handlers."""
    m = re.search(r"<body[^>]*>(.*)</body>", src or "", re.S | re.I)
    p = _Sanitizer()
    if not images:
        p.no_images = True
    p.feed(m.group(1) if m else (src or ""))
    p.close()
    return "".join(p.out)


class _Plain(HTMLParser):
    BLOCK = {"div", "p", "h1", "h2", "h3", "h4", "pre", "table", "tr", "center"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines = [""]
        self.quote = 0
        self.lists = []
        self.href = None
        self.link_text = ""

    def _nl(self):
        self.lines.append("")

    def _soft_nl(self):
        if self.lines[-1].strip() != "" or (len(self.lines) > 1 and self.lines[-2].strip() == ""):
            self._nl()

    def _write(self, text):
        if self.lines[-1] == "" and self.quote:
            self.lines[-1] = "> " * self.quote
        self.lines[-1] += text

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "br":
            self._nl()
        elif tag in self.BLOCK:
            self._soft_nl()
        elif tag == "blockquote":
            self._soft_nl()
            self.quote += 1
        elif tag in ("ul", "ol"):
            self._soft_nl()
            self.lists.append([tag, 0])
        elif tag == "li":
            self._soft_nl()
            if self.lists:
                self.lists[-1][1] += 1
                mark = "• " if self.lists[-1][0] == "ul" else f"{self.lists[-1][1]}. "
            else:
                mark = "• "
            self._write("  " * max(0, len(self.lists) - 1) + mark)
        elif tag == "a":
            self.href = a.get("href")
            self.link_text = ""
        elif tag == "hr":
            self._soft_nl()
            self._write("—" * 20)
            self._nl()

    def handle_endtag(self, tag):
        if tag in self.BLOCK or tag == "li":
            self._soft_nl()
        elif tag == "blockquote":
            self.quote = max(0, self.quote - 1)
            self._soft_nl()
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._soft_nl()
        elif tag == "a":
            if self.href and self.href.startswith(("http", "mailto:")):
                target = self.href[7:] if self.href.startswith("mailto:") else self.href
                if target.strip() != self.link_text.strip():
                    self._write(f" ({target})")
            self.href = None

    def handle_data(self, data):
        data = re.sub(r"[ \t\r\n]+", " ", data)
        if self.href is not None:
            self.link_text += data
        if data.strip() or self.lines[-1]:
            self._write(data.replace("\xa0", " "))


def html_to_plain(body_html):
    """A readable plain-text copy of the editor's HTML (lists, quotes and links kept)."""
    p = _Plain()
    p.feed(body_html or "")
    p.close()
    out = "\n".join(l.rstrip() for l in p.lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip("\n") + "\n"


def text_to_html(text):
    return "<br>".join(_html.escape(line, quote=False) for line in (text or "").split("\n"))


def wrap_for_mail(body_html):
    return ('<!DOCTYPE html><html><head><meta charset="utf-8"></head>'
            '<body style="font-family: Cantarell, Inter, Arial, sans-serif; font-size: 15px; line-height: 1.5">'
            f"{body_html}</body></html>")


def _tool(icon, tip, toggle=False, text=None):
    """A format button with its word next to the picture, so nobody has to guess what it does."""
    b = (Gtk.ToggleButton if toggle else Gtk.Button)(tooltip_text=tip)
    if text:
        b.set_child(Adw.ButtonContent(icon_name=icon, label=text))
    else:
        b.set_icon_name(icon)
    b.add_css_class("flat")
    b.add_css_class("format-button")
    b.set_focusable(False)
    return b


class RichEditor(Gtk.Box):
    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "files-dropped": (GObject.SignalFlags.RUN_FIRST, None, (object,)),
        "notice": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("rich-editor")
        self.rich = HAVE_WEBKIT
        self.native = False
        self.spell_supported = HAVE_WEBKIT
        self._loaded = False
        self._pending_html = None
        self._toggles = {}
        self.spellcheck = True
        if self.rich:
            self.append(self._toolbar())
            self.append(Gtk.Separator())
            ucm = WebKit.UserContentManager()
            ucm.add_script(WebKit.UserScript.new(USER_JS, WebKit.UserContentInjectedFrames.TOP_FRAME,
                                                 WebKit.UserScriptInjectionTime.END, None, None))
            for name in ("changed", "state"):
                ucm.register_script_message_handler(name, None)
                ucm.connect(f"script-message-received::{name}", self._on_message)
            self.web = WebKit.WebView(user_content_manager=ucm, vexpand=True, hexpand=True)
            self.web.set_size_request(-1, 380)
            s = self.web.get_settings()
            s.set_enable_javascript(True)          # needed for editing commands; content scripts are blocked
            s.set_enable_javascript_markup(False)  # <script> in the content never runs
            s.set_auto_load_images(True)
            for name in ("set_enable_developer_extras", "set_enable_webaudio", "set_enable_webgl",
                         "set_enable_media", "set_enable_page_cache", "set_enable_html5_database",
                         "set_enable_html5_local_storage"):
                fn = getattr(s, name, None)
                if fn:
                    fn(False)
            self.set_spellcheck(True)
            self.web.connect("decide-policy", self._decide)
            self.web.connect("load-changed", self._load_changed)
            self.web.connect("context-menu", self._context_menu)
            self.append(self.web)
            drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
            drop.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            drop.connect("drop", self._on_drop)
            self.add_controller(drop)
            Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self._restyle())
        else:
            self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, vexpand=True, hexpand=True,
                                     accepts_tab=False, top_margin=14, bottom_margin=14, left_margin=16,
                                     right_margin=16)
            self.text.add_css_class("compose-body")
            self.text.set_size_request(-1, 420)
            self.text.get_buffer().connect("changed", lambda *_: self.emit("changed"))
            self.append(self.text)

    # toolbar
    def _toolbar(self):
        from .widgets import WrapBox
        bar = WrapBox(spacing=2, row_spacing=2, margin_start=8, margin_end=8, margin_top=6, margin_bottom=6)
        bar.add_css_class("format-bar")
        for cmd, icon, text, tip in (("bold", "format-text-bold-symbolic", "Bold", "Bold (Ctrl+B)"),
                                     ("italic", "format-text-italic-symbolic", "Italic", "Italic (Ctrl+I)"),
                                     ("underline", "format-text-underline-symbolic", "Underline",
                                      "Underline (Ctrl+U)")):
            b = _tool(icon, tip, toggle=True, text=text)
            b.connect("clicked", self._toggle_clicked, cmd)
            self._toggles[cmd] = b
            bar.append(b)
        bar.append(self._text_menu())
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        for cmd, icon, text, tip in (("insertUnorderedList", "view-list-bullet-symbolic", "Bullets", "Bullet list"),
                                     ("insertOrderedList", "view-list-ordered-symbolic", "Numbers",
                                      "Numbered list")):
            b = _tool(icon, tip, toggle=True, text=text)
            b.connect("clicked", self._toggle_clicked, cmd)
            self._toggles[cmd] = b
            bar.append(b)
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
        clear = _tool("edit-clear-all-symbolic", "Take bold, colours and sizes off the selected words",
                      text="Plain text")
        clear.connect("clicked", lambda *_: (self.exec("removeFormat"), self.exec("formatBlock", "div")))
        bar.append(clear)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        undo = _tool("edit-undo-symbolic", "Undo (Ctrl+Z)", text="Undo")
        undo.connect("clicked", lambda *_: self.exec("undo"))
        bar.append(undo)
        redo = _tool("edit-redo-symbolic", "Redo (Ctrl+Shift+Z)", text="Redo")
        redo.connect("clicked", lambda *_: self.exec("redo"))
        bar.append(redo)
        keys = Gtk.ShortcutController()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string("<Control>k"),
                                       action=Gtk.CallbackAction.new(lambda *a: (self.ask_link(), True)[1])))
        self.add_controller(keys)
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
        sizes = Gtk.Box(spacing=4, homogeneous=True)
        for text, val in (("Small", "2"), ("Normal", "3"), ("Large", "5"), ("Huge", "6")):
            b = Gtk.Button(label=text)
            b.add_css_class("flat")
            b.connect("clicked", lambda _b, v=val: (pop.popdown(), self.exec("fontSize", v)))
            sizes.append(b)
        box.append(sizes)
        box.prepend(Gtk.Label(label="Text size", xalign=0, css_classes=["heading"]))
        box.append(Gtk.Label(label="Colour", xalign=0, css_classes=["heading"]))
        colours = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        for c, cname in (("#1e1e1e", "Black"), ("#c01c28", "Red"), ("#e66100", "Orange"), ("#c88800", "Yellow"),
                         ("#26a269", "Green"), ("#1c71d8", "Blue"), ("#813d9c", "Purple"), ("#77767b", "Grey")):
            b = Gtk.Button(tooltip_text=cname, width_request=26, height_request=26)
            b.add_css_class("swatch")
            b.add_css_class("circular")
            prov = Gtk.CssProvider()
            prov.load_from_string(f"button.swatch {{ background: {c}; min-width: 22px; min-height: 22px; }}")
            b.get_style_context().add_provider(prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            b.connect("clicked", lambda _b, col=c: (pop.popdown(), self.exec("foreColor", col)))
            colours.append(b)
        box.append(colours)
        pop.set_child(box)
        btn.set_popover(pop)
        return btn

    def _toggle_clicked(self, btn, cmd):
        self.exec(cmd)

    def _on_message(self, ucm, value):
        try:
            name_val = value.to_string() if hasattr(value, "to_string") else str(value)
        except Exception:
            name_val = ""
        if name_val.startswith("{"):
            try:
                state = json.loads(name_val)
            except ValueError:
                return
            for cmd, b in self._toggles.items():
                b.handler_block_by_func(self._toggle_clicked)
                b.set_active(bool(state.get(cmd)))
                b.handler_unblock_by_func(self._toggle_clicked)
        else:
            self.emit("changed")

    # page
    def _colors(self):
        dark = Adw.StyleManager.get_default().get_dark()
        if dark:
            return dict(fg="#e8e8ea", bg="#242428", muted="#9a9aa2", accent="#78aeed")
        return dict(fg="#1e1e22", bg="#ffffff", muted="#77767b", accent="#1c71d8")

    def _restyle(self):
        if not self._loaded:
            return
        self.get_html(lambda h: self.set_html(h))

    def set_html(self, body_html):
        if not self.rich:
            self.set_text(html_to_text_simple(body_html))
            return
        c = self._colors()
        rgba = Gdk.RGBA()
        rgba.parse(c["bg"])
        self.web.set_background_color(rgba)
        self._loaded = False
        self.web.load_html(PAGE.format(csp=CSP, body=body_html, spell="true" if self.spellcheck else "false", **c),
                           "about:blank")

    def set_text(self, text):
        if self.rich:
            self.set_html(text_to_html(text))
        else:
            self.text.get_buffer().set_text(text)

    def _load_changed(self, web, event):
        if event == WebKit.LoadEvent.FINISHED:
            self._loaded = True
            for cb in getattr(self, "_after_load", []):
                cb()
            self._after_load = []

    def when_loaded(self, cb):
        if not self.rich or self._loaded:
            cb()
        else:
            self._after_load = getattr(self, "_after_load", []) + [cb]

    def _decide(self, web, decision, kind):
        if kind in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            uri = decision.get_navigation_action().get_request().get_uri()
            if uri in ("about:blank", ""):
                return False
            decision.ignore()
            return True
        if kind == WebKit.PolicyDecisionType.RESPONSE:
            uri = decision.get_request().get_uri()
            if not uri.startswith(("about:", "data:")):
                decision.ignore()
                return True
        return False

    def _context_menu(self, web, menu, hit):
        # keep spelling suggestions, cut/copy/paste; drop "open link", "inspect" and the like
        keep = {WebKit.ContextMenuAction.CUT, WebKit.ContextMenuAction.COPY, WebKit.ContextMenuAction.PASTE,
                WebKit.ContextMenuAction.SELECT_ALL, WebKit.ContextMenuAction.SPELLING_GUESS,
                WebKit.ContextMenuAction.IGNORE_SPELLING, WebKit.ContextMenuAction.LEARN_SPELLING,
                WebKit.ContextMenuAction.NO_GUESSES_FOUND, WebKit.ContextMenuAction.UNDO,
                WebKit.ContextMenuAction.REDO}
        for item in list(menu.get_items()):
            if item.get_stock_action() not in keep:
                menu.remove(item)
        return False

    def _on_drop(self, target, value, x, y):
        files = [f.get_path() for f in value.get_files() if f.get_path()]
        if files:
            self.emit("files-dropped", files)
            return True
        return False

    # commands
    def exec(self, cmd, value=None):
        if not self.rich:
            return
        arg = "null" if value is None else json.dumps(value)
        self.run_js(f"document.body.focus(); document.execCommand({json.dumps(cmd)}, false, {arg});")
        self.emit("changed")

    def run_js(self, script, callback=None):
        def done(web, res):
            try:
                val = web.evaluate_javascript_finish(res)
                out = val.to_string() if val is not None and not val.is_undefined() else ""
            except GLib.Error as e:
                print("editor:", e.message)
                out = ""
            if callback:
                callback(out)
        self.web.evaluate_javascript(script, -1, None, None, None, done if callback else None)

    # spelling
    @staticmethod
    def spell_languages():
        langs = []
        for n in GLib.get_language_names():
            n = n.split(".")[0].split("@")[0]
            if re.match(r"^[a-z]{2,3}(_[A-Z]{2})?$", n) and n not in langs:
                langs.append(n)
        for extra in ("en_ZA", "en_GB", "en_US"):
            if extra not in langs:
                langs.append(extra)
        return langs

    def set_spellcheck(self, on):
        """Red lines under misspelled words, with suggestions on right-click."""
        self.spellcheck = bool(on)
        if not self.rich:
            return
        try:
            ctx = self.web.get_context()
            ctx.set_spell_checking_languages(self.spell_languages())
            ctx.set_spell_checking_enabled(self.spellcheck)
        except Exception as e:  # no dictionaries installed: just carry on without
            print("spellcheck:", e)
        if self._loaded:
            self.run_js(f"document.body.spellcheck = {'true' if self.spellcheck else 'false'};")

    # pictures
    PICTURE_LIMIT = 8 * 1024 * 1024

    def pick_picture(self):
        if not self.rich:
            return
        dlg = Gtk.FileDialog(title="Add a picture")
        flt = Gtk.FileFilter(name="Pictures")
        for m in ("image/png", "image/jpeg", "image/gif", "image/webp"):
            flt.add_mime_type(m)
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

    def insert_image(self, path):
        """Put a picture where the cursor is. It goes out inside the mail, not as a separate file."""
        import base64
        import mimetypes
        import os
        ctype = mimetypes.guess_type(path or "")[0] or ""
        if not path or not os.path.isfile(path) or not ctype.startswith("image/"):
            self.emit("notice", "That file isn't a picture.")
            return False
        size = os.path.getsize(path)
        if size > self.PICTURE_LIMIT:
            self.emit("notice", f"{os.path.basename(path)} is too big to put inside the message "
                                "(over 8 MB). Attach it as a file instead.")
            return False
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        alt = json.dumps(_html.escape(os.path.basename(path), quote=True))
        src = json.dumps(f"data:{ctype};base64,{b64}")
        self.run_js("document.body.focus(); document.execCommand('insertHTML', false, '<img src=\"' + "
                    f"{src} + '\" alt=\"' + {alt} + '\" style=\"max-width: 100%\"><br>');")
        self.emit("changed")
        return True

    def ask_link(self):
        if not self.rich:
            return
        dlg = Adw.AlertDialog(heading="Add a link", body="Select some words first, or the address itself is used.")
        entry = Gtk.Entry(placeholder_text="https://…", activates_default=True)
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("add", "Add link")
        dlg.set_response_appearance("add", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("add")
        dlg.set_close_response("cancel")

        def done(d, res):
            if d.choose_finish(res) != "add":
                return
            url = entry.get_text().strip()
            if not url:
                return
            if "@" in url and not url.startswith(("mailto:", "http")):
                url = "mailto:" + url
            elif not re.match(r"^(https?|mailto):", url, re.I):
                url = "https://" + url
            js_url = json.dumps(url)
            self.run_js("document.body.focus(); var s = window.getSelection();"
                        f"if (!s || s.isCollapsed) {{ document.execCommand('insertHTML', false,"
                        f" '<a href=\"' + {js_url}.replace(/\"/g, '&quot;') + '\">' +"
                        f" {js_url}.replace(/&/g,'&amp;').replace(/</g,'&lt;') + '</a>&nbsp;'); }}"
                        f" else {{ document.execCommand('createLink', false, {js_url}); }}")
            self.emit("changed")
        dlg.choose(self.get_root(), None, done)

    def focus_start(self):
        if self.rich:
            self.web.grab_focus()
            self.run_js("document.body.focus(); var r = document.createRange();"
                        "r.setStart(document.body, 0); r.collapse(true);"
                        "var s = window.getSelection(); s.removeAllRanges(); s.addRange(r);")
        else:
            self.text.grab_focus()
            buf = self.text.get_buffer()
            buf.place_cursor(buf.get_start_iter())

    # reading back
    def get_html(self, callback):
        """callback(body_html) — the editor's HTML (inner body), or escaped text without WebKit."""
        if not self.rich:
            callback(text_to_html(self.get_plain_now()))
            return
        self.run_js("document.body.innerHTML", lambda h: callback(sanitize(h)))

    def get_plain_now(self):
        if self.rich:
            return ""
        buf = self.text.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)


def html_to_text_simple(h):
    from .mime import html_to_text
    return html_to_text(h)


if not HAVE_WEBKIT:
    # No web engine (Windows): use the editor built on GTK's own text box. It has the same toolbar
    # and gives back the same simple HTML.
    try:
        from .winsupport.richtext import NativeEditor as RichEditor  # noqa: F811
    except Exception as _e:  # keep the plain text box rather than not opening at all
        print("editor: native editor unavailable:", _e)
