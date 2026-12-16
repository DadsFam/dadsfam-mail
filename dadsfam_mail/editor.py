"""Where you type a message. On Linux that's a web page you can write in, on Windows GTK's own text box
(winsupport/richtext.py). Both have the same buttons and give back the same simple HTML.

Nothing in the page can reach the internet: no scripts from the content, no pictures from elsewhere, no network.
Only the small script below runs, and everything that goes in or out passes through clean.py."""
import base64
import html as _html
import json
import os
import re

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk

from . import appearance
from .clean import FONTS, html_to_plain, sanitize, text_to_html, wrap_for_mail  # noqa: F401  (used through here too)
from .widgets import Item, Menu, ToolRow, box, line, menu_button, name_it, text, toggle, tool

try:
    import gi
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit
    HAVE_WEBKIT = True
except (ValueError, ImportError):
    WebKit = None
    HAVE_WEBKIT = False

COLOURS = (("", "Normal"), ("#b3231c", "Red"), ("#b64c05", "Orange"), ("#1a7a48", "Green"), ("#1a5fd0", "Blue"),
           ("#7a2fb0", "Purple"), ("#5d6070", "Grey"))
MARKERS = (("", "None"), ("#fff3a3", "Yellow"), ("#c9f2d0", "Green"), ("#cfe4ff", "Blue"), ("#ffd3e2", "Pink"))
SIZES = (("Small", "2"), ("Normal", "3"), ("Large", "5"), ("Huge", "6"))
PICTURE_LIMIT = 25 * 1024 * 1024
PICTURE_WIDE = 1600                       # wider than this helps nobody inside a letter

CSP = ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; font-src data:; script-src 'none'; connect-src 'none'; "
       "frame-src 'none'; form-action 'none'; base-uri 'none'")
PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{csp}"><style>
:root {{ {vars} }}
html, body {{ margin: 0; padding: 0; background: transparent; }}
body {{ font: {size}px/1.5 {font}; color: var(--text); padding: {pad}; min-height: calc(100vh - {less}px); outline: none;
  overflow-wrap: anywhere; caret-color: var(--accent); }}
body.empty::before {{ content: "{hint}"; color: var(--muted); position: absolute; pointer-events: none; }}
blockquote {{ margin: 0 0 0 4px; padding-left: 12px; border-left: 3px solid var(--line); color: var(--muted); }}
a {{ color: var(--accent); }}
ul, ol {{ padding-left: 1.7em; margin: .3em 0; }}
p {{ margin: 0 0 .9em; }}
.dfm-sig, .dfm-head {{ color: var(--muted); }}
.paper {{ background: #fff; color: #1b1b24; border-radius: 10px; padding: 10px 12px; }}
blockquote.paper {{ padding-left: 14px; }}
img {{ max-width: 100%; height: auto; border-radius: 3px; }}
::selection {{ background: var(--pick); }}
td, th {{ overflow-wrap: normal; }}
</style></head><body contenteditable="true" spellcheck="{spell}">{body}</body></html>"""

SCRIPT = r"""
(function () {
  var D = document, waiting = 0;
  function tell(kind, v) {
    try { window.webkit.messageHandlers.dfm.postMessage(JSON.stringify([kind, v === undefined ? '' : v])); } catch (e) {}
  }
  function blank() {
    var b = D.body;
    b.classList.toggle('empty', !b.textContent.trim() && !b.querySelector('img,li,blockquote,table,hr') &&
      b.querySelectorAll('br,div,p').length < 3);
  }
  function up(node, test) {
    while (node && node !== D.body) { if (node.nodeType === 1 && test(node)) return node; node = node.parentNode; }
    return null;
  }
  function state() {
    waiting = 0;
    var s = {}, sel = window.getSelection();
    ['bold', 'italic', 'underline', 'insertUnorderedList', 'insertOrderedList'].forEach(function (c) {
      try { s[c] = D.queryCommandState(c); } catch (e) { s[c] = false; }
    });
    s.quote = !!(sel.anchorNode && up(sel.anchorNode, function (n) { return n.nodeName === 'BLOCKQUOTE'; }));
    tell('state', s);
  }
  D.addEventListener('input', function () { blank(); tell('changed'); });
  D.addEventListener('selectionchange', function () { if (!waiting) waiting = setTimeout(state, 40); });
  D.addEventListener('paste', function (e) {
    var c = e.clipboardData;
    if (!c) return;
    var pictures = [], i;
    for (i = 0; i < (c.items || []).length; i++)
      if (c.items[i].kind === 'file' && /^image\//.test(c.items[i].type)) pictures.push(c.items[i].getAsFile());
    var html = c.getData('text/html');
    if (html && html.replace(/<[^>]*>/g, '').trim()) { e.preventDefault(); tell('paste', html); return; }
    if (pictures.length) {
      e.preventDefault();
      pictures.forEach(function (f) {
        var r = new FileReader();
        r.onload = function () { tell('picture', r.result); };
        r.readAsDataURL(f);
      });
    }
  });
  ['dragover', 'drop'].forEach(function (what) {
    D.addEventListener(what, function (e) {
      var t = e.dataTransfer;
      if (t && Array.prototype.indexOf.call(t.types, 'Files') >= 0) e.preventDefault();   // the window takes care of files
    });
  });
  D.addEventListener('contextmenu', function (e) {
    window.dfmPicture = e.target.nodeName === 'IMG' ? e.target : null;
    window.dfmLink = up(e.target, function (n) { return n.nodeName === 'A'; });
  });
  D.addEventListener('click', function (e) {
    var a = up(e.target, function (n) { return n.nodeName === 'A'; });
    if (a && e.ctrlKey) { e.preventDefault(); tell('open', a.href); }
  });
  D.addEventListener('keydown', function (e) {
    if (e.key !== 'Enter' || e.shiftKey || e.ctrlKey || e.altKey) return;
    var sel = window.getSelection(), q = sel.anchorNode && up(sel.anchorNode, function (n) {
      return n.nodeName === 'BLOCKQUOTE' && n.getAttribute('type') === 'cite'; });
    if (q) { e.preventDefault(); D.execCommand('insertNewlineInQuotedContent'); }          // answer in between the lines
  });
  D.execCommand('styleWithCSS', false, false);
  D.execCommand('defaultParagraphSeparator', false, 'div');
  blank();
})();
"""


# ---------------------------------------------------------------- the buttons above the text
class FormatBar(ToolRow):
    """Bold, colours, lists ... The editor does the work: exec(command, value), ask_link(), pick_picture()."""
    __gtype_name__ = "DfmFormatBar"

    def __init__(self, editor, small=False):
        super().__init__(gap=1)
        self.remove_css_class("toolrow")
        self.add_css_class("format-bar")
        self.editor, self.toggles = editor, {}
        for cmd, picture, words, tip, rank in (("bold", "bold", "Bold", "Bold (Ctrl+B)", 0), ("italic", "italic", "Italic", "Italic (Ctrl+I)", 0),
                                               ("underline", "underline", "Underline", "Underline (Ctrl+U)", 2)):
            self._toggle(cmd, picture, words, tip, rank)
        self.look = menu_button("text-size", "Size and colour", "Make words bigger, smaller or another colour", self._look_menu, arrow=True, size=17)
        self.add(self.look)
        if not small:
            self.add(line())
            self._toggle("insertUnorderedList", "list", "Bullets", "A list with dots", 1)
            self._toggle("insertOrderedList", "list-numbers", "Numbers", "A list with numbers", 3)
            self._button("quote", "Quote", "Show these lines as a quote", lambda: editor.exec("formatBlock", "blockquote"), 6)
        self.add(line())
        self._button("link", "Link", "Put in a web address people can click (Ctrl+K)", lambda: editor.ask_link(), 1)
        self._button("image", "Picture", "Put a picture between the words", lambda: editor.pick_picture(), 1)
        if not small:
            self.smile = menu_button("smile", "Smiley", "Put in a smiley or another little picture", self._smileys, size=17)
            self.add(self.smile, 4)
            self.add(line())
        self._button("text-clear", "Clear", "Take the bold, colours and sizes off the words you picked", lambda: editor.exec("removeFormat"), 5)
        if not small:
            self._button("undo", "Undo", "Undo (Ctrl+Z)", lambda: editor.exec("undo"), 7)
            self._button("redo", "Redo", "Redo (Ctrl+Shift+Z)", lambda: editor.exec("redo"), 8)
        self.more = self.add(menu_button("menu", "More", "More buttons", lambda: [self.moved()], size=17))

    def _quiet(self, b):
        b.set_focus_on_click(False)          # the words you picked stay picked
        return b

    def _button(self, picture, words, tip, run, rank=0):
        b = self._quiet(tool(picture, words, tip, run, size=17))
        return self.add(b, rank, lambda: Item(words, picture, run))

    def _toggle(self, cmd, picture, words, tip, rank=0):
        b = self._quiet(toggle(picture, words, tip, size=17))
        b.connect("clicked", lambda *_: self.editor.exec(cmd))
        self.toggles[cmd] = b
        return self.add(b, rank, lambda: Item(words, picture, lambda: self.editor.exec(cmd), on=b.get_active()))

    def show_state(self, state):
        for cmd, b in self.toggles.items():
            if b.get_active() != bool(state.get(cmd)):
                b.set_active(bool(state.get(cmd)))         # ("clicked" isn't sent for this)

    def _look_menu(self):
        pop = Gtk.Popover(has_arrow=False)
        col = box(vertical=True, gap=8, margin_start=10, margin_end=10, margin_top=8, margin_bottom=10)

        def use(cmd, value):
            pop.popdown()
            self.editor.exec(cmd, value)
        col.append(text("Size", "section-title"))
        sizes = box(gap=4, homogeneous=True)
        for (words, v), scale in zip(SIZES, (0.85, 1.0, 1.22, 1.5)):
            b = Gtk.Button()
            lb = Gtk.Label()
            lb.set_markup(f"<span size='{int(scale * 100)}%'>{words}</span>")
            b.set_child(lb)
            b.add_css_class("flat")
            b.connect("clicked", lambda _b, v=v: use("fontSize", v))
            sizes.append(b)
        col.append(sizes)
        for title, cmd, rows in (("Colour of the words", "foreColor", COLOURS), ("Highlighter", "hiliteColor", MARKERS)):
            col.append(text(title, "section-title"))
            row = box(gap=7)
            for c, name in rows:
                b = Gtk.Button(tooltip_text=name, valign=Gtk.Align.CENTER)
                name_it(b, f"{title}: {name}")
                b.add_css_class("swatch")
                if c:
                    _paint(b, c)
                else:
                    b.set_child(text("A" if cmd == "foreColor" else "×", "strong", xalign=0.5))
                b.connect("clicked", lambda _b, v=c: use(cmd, v))
                row.append(b)
            col.append(row)
        pop.set_child(col)
        return pop

    def _smileys(self):
        pop = Gtk.EmojiChooser()
        pop.connect("emoji-picked", lambda _p, e: self.editor.exec("insertText", e))
        return pop


_painted = set()


def _paint(widget, colour):
    name = "swatch-" + colour.strip("#")
    if name not in _painted:
        prov = Gtk.CssProvider()
        css = f"button.swatch.{name} {{ background: {colour}; }}"
        prov.load_from_string(css) if hasattr(prov, "load_from_string") else prov.load_from_data(css, -1)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 4)
        _painted.add(name)
    widget.add_css_class(name)


# ---------------------------------------------------------------- what both editors need
def ask_for_link(parent, words, address, done):
    """done(words, address), with address "" to take the link out."""
    from .widgets import ask
    e_words = Gtk.Entry(text=words, placeholder_text="What people see")
    e_addr = Gtk.Entry(text=address, placeholder_text="www.example.com", activates_default=True)
    form = box(text("Words", "section-title"), e_words, text("Web address, or somebody's email address", "section-title"), e_addr,
               vertical=True, gap=6)

    def go(answer):
        url = "" if answer == "out" else tidy_address(e_addr.get_text())
        if url or answer == "out":
            done(e_words.get_text().strip() or re.sub(r"^(mailto:|https?://)", "", url), url)
    d = ask(parent, "Change this link" if address else "Put in a link", "",
            [("no", "Cancel", "")] + ([("out", "Take the link out", "danger")] if address else []) + [("go", "Done", "go")], go, start="go", extra=form)
    d.set_focus(e_addr if words or address else e_words)

    def copied(clip, res):
        """You most likely copied the address a moment ago."""
        try:
            got = (clip.read_text_finish(res) or "").strip()
        except GLib.Error:
            return
        if re.match(r"https?://\S{3,1900}$", got) and not e_addr.get_text():
            e_addr.set_text(got)
            e_addr.select_region(0, -1)
    if not address:
        Gdk.Display.get_default().get_clipboard().read_text_async(None, copied)
    return d


def tidy_address(url):
    url = "".join((url or "").split())
    if not url:
        return ""
    if re.match(r"(https?://|mailto:|tel:)\S", url, re.I):
        return url
    if re.match(r"[a-z][a-z0-9+.-]*:(?!\d)", url, re.I):              # javascript:, file: and the like
        return ""
    return ("mailto:" if "@" in url and "/" not in url else "https://") + url


def choose_pictures(parent, use):
    """use(path) for every picture somebody picks"""
    dlg = Gtk.FileDialog(title="Pick a picture", accept_label="Put it in")
    flt = Gtk.FileFilter(name="Pictures")
    for m in ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp"):
        flt.add_mime_type(m)
    for s in ("png", "jpg", "jpeg", "gif", "webp", "bmp"):
        flt.add_suffix(s)
    some = Gio.ListStore.new(Gtk.FileFilter)
    some.append(flt)
    dlg.set_filters(some)
    folder = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
    if folder and os.path.isdir(folder):
        dlg.set_initial_folder(Gio.File.new_for_path(folder))

    def done(d, res):
        try:
            files = d.open_multiple_finish(res)
        except GLib.Error:
            return
        for i in range(files.get_n_items()):
            path = files.get_item(i).get_path()
            if path:
                use(path)
    dlg.open_multiple(parent, None, done)


def light_picture(data, wide=PICTURE_WIDE, quality="86"):
    """(bytes, kind, width, height), smaller when it's bigger than anyone needs. Turned photos come out the right way
    up. ValueError when it isn't a picture."""
    loader = GdkPixbuf.PixbufLoader()
    try:
        loader.write(data)
        loader.close()
        anim, pb = loader.get_animation(), loader.get_pixbuf()
        kind = (loader.get_format().get_name() or "").lower()
    except GLib.Error as e:
        try:
            loader.close()
        except GLib.Error:
            pass
        raise ValueError(str(e))
    if pb is None:
        raise ValueError("no picture")
    w, h = pb.get_width(), pb.get_height()
    if anim is not None and not anim.is_static_image() and kind == "gif":
        return data, "image/gif", w, h                         # it moves: leave it alone
    turned = pb.apply_embedded_orientation() or pb
    moved = (turned.get_width(), turned.get_height()) != (w, h) or (pb.get_option("orientation") or "1") != "1"
    if max(w, h) <= wide and len(data) < 700_000 and not moved and kind in ("png", "jpeg", "gif"):
        return data, f"image/{kind}", w, h
    pb, w, h = turned, turned.get_width(), turned.get_height()
    part = min(1.0, wide / max(w, h))
    if part < 1:
        w, h = max(1, round(w * part)), max(1, round(h * part))
        pb = pb.scale_simple(w, h, GdkPixbuf.InterpType.HYPER if max(w, h) < 400 else GdkPixbuf.InterpType.BILINEAR)
    flat = not pb.get_has_alpha()
    ok, out = pb.save_to_bufferv("jpeg" if flat else "png", ["quality"] if flat else [], [quality] if flat else [])
    if not ok or (len(out) >= len(data) and part == 1 and not moved and kind in ("png", "jpeg")):
        return data, f"image/{kind}", pb.get_width(), pb.get_height()
    return bytes(out), "image/jpeg" if flat else "image/png", w, h


def picture_from(path):
    """(html for a picture file, problem)"""
    name = os.path.basename(path or "")
    try:
        if os.path.getsize(path) > PICTURE_LIMIT:
            return "", f"{name} is too big to put between the words. Attach it as a file."
        with open(path, "rb") as f:
            data, kind, w, _h = light_picture(f.read())
    except (OSError, ValueError, TypeError):
        return "", f"{name or 'That file'} isn't a picture I can show."
    return picture_html(data, kind, w, os.path.splitext(name)[0]), ""


def picture_html(data, kind, w, alt="Picture"):
    return (f'<img src="data:{kind};base64,{base64.b64encode(data).decode()}" alt="{_html.escape(alt)}" width="{min(w, 560)}">')


class _Signals:
    SIGNALS = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "notice": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }


# ---------------------------------------------------------------- the web page you can write in
class WebEditor(Gtk.Box):
    __gtype_name__ = "DfmWebEditor"
    __gsignals__ = _Signals.SIGNALS
    native = False

    def __init__(self, small=False, hint="Write your message…", bar=True):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.rich = self.spell_supported = True
        self.small, self.hint = small, hint
        self.spellcheck, self._loaded, self._after, self._has_page = True, False, [], False
        self.bar = FormatBar(self, small) if bar else None
        if self.bar is not None:
            self.append(self.bar)
        ucm = WebKit.UserContentManager()
        ucm.add_script(WebKit.UserScript.new(SCRIPT, WebKit.UserContentInjectedFrames.TOP_FRAME, WebKit.UserScriptInjectionTime.END, None, None))
        ucm.register_script_message_handler("dfm", None)
        ucm.connect("script-message-received::dfm", self._told)
        self.web = WebKit.WebView(user_content_manager=ucm, vexpand=True, hexpand=True)
        self.web.set_size_request(-1, 110 if small else 150)
        s = self.web.get_settings()
        s.set_enable_javascript(True)                 # for our own script and the editing commands ...
        s.set_enable_javascript_markup(False)         # ... and never for anything in the text
        for name in ("developer_extras", "webaudio", "webgl", "media", "page_cache", "html5_database", "html5_local_storage",
                     "dns_prefetching", "webrtc", "fullscreen"):
            fn = getattr(s, f"set_enable_{name}", None)
            if fn:
                fn(False)
        try:
            s.set_hardware_acceleration_policy(WebKit.HardwareAccelerationPolicy.NEVER)
        except Exception:
            pass
        self.web.connect("decide-policy", self._decide)
        self.web.connect("load-changed", self._load_changed)
        self.web.connect("context-menu", self._menu)
        self.web.connect("web-process-terminated", self._gone)
        self.web.update_property([Gtk.AccessibleProperty.LABEL], ["Your message"])
        self.append(self.web)
        self._kept = ""
        self._paper()
        keys = Gtk.ShortcutController()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        for combo, run in (("<Control>k", self.ask_link), ("<Control><Shift>v", self.paste_plain), ("<Control>y", lambda: self.exec("redo"))):
            keys.add_shortcut(Gtk.Shortcut(trigger=Gtk.ShortcutTrigger.parse_string(combo),
                                           action=Gtk.CallbackAction.new(lambda *_a, f=run: (f(), True)[1])))
        self.add_controller(keys)
        self._dark = Adw.StyleManager.get_default().connect("notify::dark", lambda *_: self.restyle())
        self.connect("destroy", lambda *_: Adw.StyleManager.get_default().disconnect(self._dark))
        self.connect("map", lambda *_: self._has_page or self.set_html(""))          # an empty sheet to write on is a page too
        self.set_spellcheck(True)

    # ------------------------------------------------------------ the page
    @staticmethod
    def _colours():
        from .ui_util import app_config
        p = appearance.palette(app_config("accent") or "", appearance.is_dark())
        return {"text": p["text"], "muted": p["muted"], "accent": p["accent_text"], "line": p["line_strong"], "pick": p["soft"]}

    def _paper(self):
        """The same colour as the sheet it lies on. Never see-through: WebKit then forgets the words it isn't drawing at
        that moment, and after the first blink of the cursor the page looks empty."""
        from .ui_util import app_config
        c = Gdk.RGBA()
        c.parse(appearance.palette(app_config("accent") or "", appearance.is_dark())["card"])
        self.web.set_background_color(c)

    def restyle(self):
        self._paper()
        if self._loaded:
            self.run_js("".join(f"document.documentElement.style.setProperty('--{k}', {json.dumps(v)});" for k, v in self._colours().items()))

    def set_html(self, body):
        from .ui_util import app_config
        body = sanitize(body, "far")
        if appearance.is_dark():
            body = _on_paper(body)
        self._loaded, self._has_page = False, True
        pad = "12px 14px" if self.small else "14px 20px 24px"
        self.web.load_html(PAGE.format(
            csp=CSP, body=body, spell="true" if self.spellcheck else "false", hint=self.hint.replace('"', "'"), pad=pad,
            less=24 if self.small else 38, font=FONTS.get(app_config("write_font") or "", FONTS[""])[1],
            size=int(app_config("write_size") or 15), vars="".join(f"--{k}: {v}; " for k, v in self._colours().items())), "about:blank")

    def set_text(self, words):
        self.set_html(text_to_html(words))

    def _load_changed(self, _web, event):
        if event == WebKit.LoadEvent.FINISHED:
            self._loaded = True
            todo, self._after = self._after, []
            for cb in todo:
                cb()

    def when_loaded(self, cb):
        cb() if self._loaded else self._after.append(cb)

    def _gone(self, *_):
        """The web engine stopped (it's a separate program): put back what was there at the last look."""
        print("editor: the web engine stopped, starting it again")
        self.set_html(self._kept)
        self.emit("notice", "The editor stumbled, so I put your text back as it was a moment ago.")

    def _decide(self, _web, decision, kind):
        if kind in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            if (decision.get_navigation_action().get_request().get_uri() or "about:blank") == "about:blank":
                return False
            decision.ignore()
            return True
        return False

    def _told(self, _ucm, value):
        try:
            kind, v = json.loads(value.to_string())
        except (ValueError, TypeError):
            return
        if kind == "changed":
            self.emit("changed")
        elif kind == "state" and self.bar is not None:
            self.bar.show_state(v)
        elif kind == "paste":
            self.insert_html(sanitize(v, "all"))
        elif kind == "picture":
            m = re.match(r"data:image/[\w.+-]+;base64,(.+)$", v, re.S)
            if m:
                try:
                    data, ctype, w, _h = light_picture(base64.b64decode(m.group(1)))
                    self.insert_html(picture_html(data, ctype, w) + "<br>")
                except ValueError:
                    self.emit("notice", "That picture couldn't be pasted.")
        elif kind == "open":
            from .ui_util import open_uri
            if re.match(r"(https?|mailto):", v, re.I):
                open_uri(v, self.get_root())

    # ------------------------------------------------------------ doing things
    def run_js(self, script, callback=None):
        if not self._loaded:            # what goes in before the page is there would be gone with the empty one
            self._after.append(lambda: self.run_js(script, callback))
            return

        def done(web, res):
            try:
                val = web.evaluate_javascript_finish(res)
                out = val.to_string() if val is not None and not val.is_undefined() and not val.is_null() else ""
            except GLib.Error as e:
                print("editor:", e.message)
                out = None
            if callback:
                callback(out)
        self.web.evaluate_javascript(script, -1, None, None, None, done)

    def exec(self, cmd, value=None):
        js = "document.body.focus();"
        if cmd == "formatBlock" and value == "blockquote":
            js += ("var n = getSelection().anchorNode; while (n && n.nodeName !== 'BLOCKQUOTE' && n !== document.body) n = n.parentNode;"
                   "if (n && n.nodeName === 'BLOCKQUOTE') document.execCommand('outdent'); else document.execCommand('formatBlock', false, 'blockquote');")
        elif cmd == "removeFormat":
            js += "document.execCommand('removeFormat'); document.execCommand('unlink');"
        elif cmd in ("foreColor", "hiliteColor"):
            colour = value or ("transparent" if cmd == "hiliteColor" else self._colours()["text"])
            js += (f"document.execCommand('styleWithCSS', false, true); document.execCommand({json.dumps(cmd)}, false, {json.dumps(colour)});"
                   "document.execCommand('styleWithCSS', false, false);")
            if cmd == "foreColor" and not value:          # no colour of its own, so it fits light and dark
                js += "[].forEach.call(document.querySelectorAll('span[style]'), function (s) { if (s.style.color === " \
                      f"{json.dumps(_css_rgb(colour))}) s.style.color = ''; }});"
        else:
            js += f"document.execCommand({json.dumps(cmd)}, false, {'null' if value is None else json.dumps(value)});"
        self.run_js(js)
        self.emit("changed")

    def insert_html(self, html):
        self.run_js(f"document.body.focus(); document.execCommand('insertHTML', false, {json.dumps(html)});")
        self.emit("changed")

    def paste_plain(self):
        self.web.execute_editing_command(WebKit.EDITING_COMMAND_PASTE_AS_PLAIN_TEXT)

    def ask_link(self):
        def found(out):
            try:
                words, href = json.loads(out or "[]")
            except ValueError:
                words = href = ""
            ask_for_link(self.get_root(), " ".join(words.split()), href, put)

        def put(words, url):
            link = f'<a href="{_html.escape(url)}">{_html.escape(words)}</a>' if url else _html.escape(words)
            self.run_js("document.body.focus(); if (window.dfmRange) { var s = getSelection(); s.removeAllRanges(); s.addRange(window.dfmRange); }"
                        f"document.execCommand('insertHTML', false, {json.dumps(link + ('' if href_was[0] or not url else '&nbsp;'))});")
            self.emit("changed")
            self.web.grab_focus()
        href_was = [""]

        def keep(out):
            try:
                href_was[0] = json.loads(out or '["",""]')[1]
            except ValueError:
                pass
            found(out)
        # a click inside a link means the whole link
        self.run_js("(function () { var s = getSelection(), n = s.anchorNode; while (n && n.nodeName !== 'A' && n !== document.body) n = n.parentNode;"
                    "var a = n && n.nodeName === 'A' ? n : null, r = null; if (a) { r = document.createRange(); r.selectNode(a); }"
                    "else if (s.rangeCount) r = s.getRangeAt(0).cloneRange(); window.dfmRange = r;"
                    "return JSON.stringify([a ? a.textContent : s.toString(), a ? a.getAttribute('href') : '']); })()", keep)

    # ------------------------------------------------------------ pictures
    def pick_picture(self):
        choose_pictures(self.get_root(), self.insert_image)

    def insert_image(self, path):
        html, problem = picture_from(path)
        if problem:
            self.emit("notice", problem)
            return False
        self.insert_html(html + "<br>")
        return True

    def _menu(self, web, menu, hit):
        ok = menu.get_position()
        x, y = (ok[1], ok[2]) if len(ok) == 3 else (10, 10)
        W = WebKit.ContextMenuAction
        guesses = [(i.get_gaction(), i.get_title()) for i in menu.get_items() if i.get_stock_action() == W.SPELLING_GUESS]
        learn = next((i.get_gaction() for i in menu.get_items() if i.get_stock_action() == W.LEARN_SPELLING), None)
        spelling = [Item(words, "spellcheck", lambda a=a: a.activate(None)) for a, words in guesses[:6]]
        if learn is not None:
            spelling.append(Item("Add to my dictionary", "check", lambda: learn.activate(None)))
        picture = []
        if hit.context_is_image():
            def size(w):
                self.run_js(f"if (window.dfmPicture) {{ window.dfmPicture.setAttribute('width', '{w}'); window.dfmPicture.removeAttribute('height'); "
                            "window.dfmPicture.style.width = ''; }")
                self.emit("changed")
            picture = ["Picture", Item("Small", "image", lambda: size(180)), Item("Medium", "image", lambda: size(360)),
                       Item("Big", "image", lambda: size(560)),
                       Item("Take it out", "trash", lambda: (self.run_js("if (window.dfmPicture) window.dfmPicture.remove();"), self.emit("changed")), danger=True)]
        link = [Item("Change the link…", "link", self.ask_link)] if hit.context_is_link() else []
        some = hit.context_is_selection()
        E = web.execute_editing_command
        Menu([spelling, picture, link,
              [Item("Cut", "cut", lambda: E(WebKit.EDITING_COMMAND_CUT), keys="Ctrl+X", enabled=some),
               Item("Copy", "copy", lambda: E(WebKit.EDITING_COMMAND_COPY), keys="Ctrl+C", enabled=some),
               Item("Paste", "paste", lambda: E(WebKit.EDITING_COMMAND_PASTE), keys="Ctrl+V"),
               Item("Paste only the words", "paste-in", self.paste_plain, keys="Ctrl+Shift+V")],
              [Item("Pick everything", "select", lambda: E(WebKit.EDITING_COMMAND_SELECT_ALL), keys="Ctrl+A")]], width=240).open_at(web, x, y)
        return True

    # ------------------------------------------------------------ signature
    def set_signature(self, html, only_if=None):
        """Put it in the place of the one that's there, or after what you wrote. only_if: the signature that may be
        replaced (you may have changed it by hand). html "" takes it out."""
        js = ("(function () { var h = %s, was = %s, old = document.querySelector('.dfm-sig'), t = document.createElement('div'), w = document.createElement('template');"
              "t.innerHTML = h; var sig = t.firstElementChild;"
              "function says(n) { return n.textContent.replace(/\\s+/g, '') + n.querySelectorAll('img').length; }"
              "if (old && was !== null) { w.innerHTML = was; if (says(old) !== says(w.content)) return 'kept'; }"
              "if (old && sig) old.replaceWith(sig); else if (old) old.remove(); else if (sig) {"
              "var at = document.querySelector('.dfm-head, .dfm-forward, blockquote[type=cite]'); while (at && at.parentNode !== document.body) at = at.parentNode;"
              "var gap = function () { var d = document.createElement('div'); d.innerHTML = '<br>'; return d; };"
              "document.body.insertBefore(gap(), at); document.body.insertBefore(sig, at); if (at) document.body.insertBefore(gap(), at); }"
              "document.body.classList.remove('empty'); return ''; })()"
              % (json.dumps(sanitize(html)), json.dumps(None if only_if is None else sanitize(only_if))))
        self.when_loaded(lambda: (self.run_js(js), self.emit("changed")))

    def remove_signature(self):
        self.set_signature("")

    # ------------------------------------------------------------ spelling
    def set_spellcheck(self, on):
        self.spellcheck = bool(on)
        try:
            ctx = self.web.get_context()
            ctx.set_spell_checking_languages(spell_languages())
            ctx.set_spell_checking_enabled(self.spellcheck)
        except Exception as e:                    # no dictionaries on this computer
            print("spelling:", e)
        if self._loaded:
            self.run_js(f"document.body.spellcheck = {'true' if self.spellcheck else 'false'};")

    # ------------------------------------------------------------ reading back
    def focus_start(self):
        self.web.grab_focus()
        self.run_js("document.body.focus(); var r = document.createRange(); r.setStart(document.body, 0); r.collapse(true);"
                    "var s = getSelection(); s.removeAllRanges(); s.addRange(r); scrollTo(0, 0);")

    def focus_text(self):
        self.web.grab_focus()
        self.run_js("document.body.focus();")

    def get_html(self, callback):
        """callback(clean html)"""
        def got(h):
            if h is not None:
                self._kept = sanitize(h, "back")
            callback(self._kept)
        if not self._loaded:
            self.when_loaded(lambda: self.get_html(callback))
            return
        self.run_js("document.body.innerHTML", got)

    def get_picked(self, callback):
        """callback(clean html of the words you picked, or "")"""
        self.run_js("(function () { var s = getSelection(); if (!s.rangeCount || s.isCollapsed) return '';"
                    "var d = document.createElement('div'); d.appendChild(s.getRangeAt(0).cloneContents()); return d.innerHTML; })()",
                    lambda h: callback(sanitize(h or "", "back")))


def _css_rgb(colour):
    m = re.match(r"#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$", colour, re.I)
    return "rgb(%d, %d, %d)" % tuple(int(x, 16) for x in m.groups()) if m else colour


def _on_paper(body):
    """In the dark look, a copy of somebody's designed message sits on white, or its dark words vanish."""
    from .mime import plain_looking

    def swap(m):
        inner = m.group(2)
        return m.group(0) if plain_looking(inner) is not None else m.group(1)[:-1] + ' class="paper">' + inner + m.group(3)
    body = re.sub(r'(<blockquote type="cite">)(.*)(</blockquote>)', swap, body, flags=re.S)
    m = re.search(r'<div class="dfm-forward">', body)
    if m and plain_looking(body[m.end():]) is None:
        body = body[:m.start()] + '<div class="dfm-forward paper">' + body[m.end():]
    return body


def dictionaries():
    """Languages this computer can check the spelling of: ["en_ZA", ...]"""
    found = set()
    for folder in ("/usr/share/hunspell", "/usr/share/myspell", "/usr/share/myspell/dicts", os.path.expanduser("~/.config/enchant/hunspell"),
                   "/app/share/hunspell"):
        try:
            found |= {n[:-4] for n in os.listdir(folder) if n.endswith(".dic") and not n.startswith("hyph")}
        except OSError:
            pass
    return sorted(found)


LANGUAGES = {"en": "English", "af": "Afrikaans", "zu": "isiZulu", "xh": "isiXhosa", "st": "Sesotho", "tn": "Setswana", "nso": "Sepedi",
             "ts": "Xitsonga", "ss": "siSwati", "ve": "Tshivenda", "nr": "isiNdebele", "pt": "Portuguese", "fr": "French", "de": "German",
             "nl": "Dutch", "es": "Spanish", "it": "Italian", "sw": "Swahili", "el": "Greek", "hi": "Hindi", "gu": "Gujarati"}
PLACES = {"ZA": "South Africa", "GB": "Britain", "US": "America", "AU": "Australia", "NZ": "New Zealand", "CA": "Canada", "IE": "Ireland",
          "PT": "Portugal", "BR": "Brazil", "NA": "Namibia", "ZW": "Zimbabwe", "BW": "Botswana", "KE": "Kenya", "NG": "Nigeria", "IN": "India"}


def language_name(code):
    lang, _, place = code.partition("_")
    return LANGUAGES.get(lang, lang) + (f" ({PLACES.get(place, place)})" if place else "")


def spell_languages():
    """The ones you chose in Settings, else this computer's own language."""
    from .ui_util import app_config
    have = dictionaries()
    chosen = [x for x in (app_config("spell_languages") or []) if not have or x in have]
    if chosen:
        return chosen
    out = []
    for n in GLib.get_language_names():
        n = n.split(".")[0].split("@")[0]
        if re.match(r"^[a-z]{2,3}(_[A-Z]{2})?$", n) and (not have or n in have) and n not in out:
            out.append(n)
    for extra in ("en_ZA", "en_GB", "en_US"):
        if not any(x.startswith("en") for x in out) and (not have or extra in have):
            out.append(extra)
    return out[:3] or ["en_GB"]


if HAVE_WEBKIT:
    RichEditor = WebEditor
else:
    from .winsupport.richtext import NativeEditor as RichEditor  # noqa: F401
