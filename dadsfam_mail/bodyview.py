"""Where a message's own text shows. On Linux that's a locked-down web view, on Windows our own drawing
(winsupport/htmlview.py). The rest of the app doesn't need to know which.

A message can't do anything by itself here: no scripts, no forms, no going to another page. Pictures from the
internet only load when you allow it, and nothing they leave behind (cookies and so on) is kept.

Mail that's wider than the window gets smaller until it fits (Fit), so nobody has to scroll sideways."""
import html as _html
import json
import os
import re
import threading
from pathlib import Path

from gi.repository import Gdk, GLib, GObject, Gtk

from . import appearance, mime
from .ui_util import long_date
from .widgets import Item, Menu, slide, text

try:
    import gi
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit
    HAVE_WEBKIT = True
except (ValueError, ImportError):
    WebKit = None
    HAVE_WEBKIT = False

_session = None


def _private_session():
    """One for all messages; it forgets everything when the app closes."""
    global _session
    if _session is None:
        _session = WebKit.NetworkSession.new_ephemeral()
        try:
            _session.get_cookie_manager().set_accept_policy(WebKit.CookieAcceptPolicy.NEVER)
            _session.set_itp_enabled(True)
        except Exception as e:
            print("web view:", e)
    return _session


class _HomeGuard:
    """Pictures come from the internet, never from something in the house: a message mustn't be able to press a
    button on your router. These are the web engine's own blocking rules, kept ready-made in the cache folder."""
    NAME = "home-2"
    # (a name may end in a dot, "localhost." is localhost too; the engine's rules have no "or", so one rule a name)
    WHERE = [r"localhost[0-9]*\.?[:/]", r"[^/.]+\.?[:/]", r"127\.", r"0\.", r"10\.", r"192\.168\.", r"169\.254\.", r"172\.1[6-9]\.",
             r"172\.2[0-9]\.", r"172\.3[01]\.", r"100\.6[4-9]\.", r"100\.[7-9][0-9]\.", r"100\.1[01][0-9]\.", r"100\.12[0-7]\.", r"\[",
             r"[^/]*\.local\.?[:/]", r"[^/]*\.localhost\.?[:/]", r"[^/]*\.localdomain[0-9]*\.?[:/]", r"[^/]*\.lan\.?[:/]",
             r"[^/]*\.home\.?[:/]", r"[^/]*\.internal\.?[:/]", r"[^/]*\.home\.arpa\.?[:/]", r"[^/]*\.box\.?[:/]", r"[^/]*\.ip\.?[:/]",
             r"([^/]*\.)?routerlogin\.net\.?[:/]", r"([^/]*\.)?routerlogin\.com\.?[:/]", r"([^/]*\.)?tplinkwifi\.net\.?[:/]",
             r"([^/]*\.)?tplinklogin\.net\.?[:/]", r"([^/]*\.)?mywifiext\.net\.?[:/]"]

    def __init__(self):
        self.manager = WebKit.UserContentManager()
        self.ready = False
        self._waiting = []
        rules = [{"trigger": {"url-filter": "^https?://" + w}, "action": {"type": "block"}} for w in self.WHERE]
        rules.append({"trigger": {"url-filter": "^https?://[^/]*@"}, "action": {"type": "block"}})
        try:
            from .paths import CACHE_DIR
            folder = os.path.join(str(CACHE_DIR), "web-rules")
            os.makedirs(folder, exist_ok=True)
            self.store = WebKit.UserContentFilterStore.new(folder)
            self.store.save(self.NAME, GLib.Bytes.new(json.dumps(rules).encode()), None, self._made)
        except Exception as e:
            print("home guard:", e)
            self._done()

    def _made(self, store, res):
        try:
            self.manager.add_filter(store.save_finish(res))
        except GLib.Error as e:
            print("home guard:", e.message)
        self._done()

    def _done(self):
        self.ready = True
        waiting, self._waiting = self._waiting, []
        for fn in waiting:
            fn()

    def when_ready(self, fn):
        self._waiting.append(fn)


_guard = None


def home_guard():
    global _guard
    if _guard is None:
        _guard = _HomeGuard()
    return _guard


def quiet_web_view(**kw):
    """A web view that only shows a page."""
    web = WebKit.WebView(network_session=_private_session(), user_content_manager=home_guard().manager, **kw)
    s = web.get_settings()
    s.set_enable_javascript(False)
    s.set_enable_javascript_markup(False)
    s.set_auto_load_images(True)
    for name in ("developer_extras", "webaudio", "webgl", "media", "media_stream", "mediasource", "page_cache",
                 "html5_database", "html5_local_storage", "back_forward_navigation_gestures", "dns_prefetching",
                 "hyperlink_auditing", "webrtc", "fullscreen"):
        fn = getattr(s, f"set_enable_{name}", None)
        if fn:
            fn(False)
    try:          # letters and pictures don't need the graphics card, and its drivers are what goes wrong
        s.set_hardware_acceleration_policy(WebKit.HardwareAccelerationPolicy.NEVER)
    except Exception:
        pass
    return web


# How wide did the page come out? With true: let whatever is wider than the window fill it instead.
MEASURE = """(function (flow) {
  var d = document, room = window.innerWidth, s = d.getElementById("dfm-flow");
  if (flow && !s) {
    [].filter.call(d.querySelectorAll("body *"), function (e) { return e.offsetWidth > room - 8; }).forEach(function (e) {
      e.setAttribute("data-dfm-flow", "");
    });
    s = d.createElement("style");
    s.id = "dfm-flow";
    d.head.appendChild(s);
  }
  if (s) s.textContent = flow ? "[data-dfm-flow]{min-width:0!important;max-width:100%!important;width:auto!important;box-sizing:border-box!important}" +
    "table[data-dfm-flow]{width:100%!important}img[data-dfm-flow]{height:auto!important}pre{white-space:pre-wrap!important;overflow-wrap:anywhere}" : "";
  return d.documentElement.scrollWidth + "/" + room;
})(FLOW)"""
SMALLEST = 0.5
HARD_TO_READ = 0.75         # rather let mail flow into the window, like on a phone, than make its letters smaller than this


class Fit:
    """Makes wide mail fit the window: a little smaller, or (in a small window, or when you picked bigger letters) by
    letting it flow.

    Only the web engine knows how wide a page came out, and it only answers to a script. So scripts are on for this
    one question, and off again right behind it. The page has been read by then, with scripts off: the engine threw its
    scripts away (enable-javascript-markup), and the app's own cleaner did so before that."""

    def __init__(self, web):
        self.web = web
        self.on = False
        self.width, self._timer, self._show = 0, 0, 0
        self.zoom = 1.0
        self._fresh()
        web.connect("load-changed", self._loaded)

    def _fresh(self):
        self.needs = 0              # pixels the page needs at full size, as it is now
        self.own = 0                # ... and the way its sender made it
        self.flow = False
        self.stiff = False          # flowing doesn't help this one (a table with very many columns)
        self.rounds = 0

    def start(self, on, likely_wide):
        """A new message. likely_wide: keep it out of sight until it fits, instead of showing it jump."""
        self.on = on
        self._fresh()
        self._set(1.0)
        self._stop()
        if on and likely_wide and self.web.get_mapped():
            self.web.set_opacity(0)
            self._show = GLib.timeout_add(350, self._now_show)

    def _stop(self):
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        if self._show:
            GLib.source_remove(self._show)
            self._show = 0
        self.web.set_opacity(1)

    def _now_show(self):
        self._show = 0
        self.web.set_opacity(1)
        return False

    def _set(self, zoom):
        zoom = round(max(SMALLEST, min(1.0, zoom)), 3)
        if abs(zoom - self.zoom) > 0.004 or zoom == 1.0 != self.zoom:
            self.zoom = zoom
            self.web.set_zoom_level(zoom)
            return True
        return False

    def _loaded(self, _web, event):
        if not self.on:
            return
        if event == WebKit.LoadEvent.COMMITTED:
            self.later(45)
        elif event == WebKit.LoadEvent.FINISHED:       # pictures can make a page wider
            self.rounds = 0
            self.later(1)

    def resized(self, width):
        if width == self.width or width < 2:
            return
        self.width = width
        if self.on:
            self.rounds = 0
            if self.flow and width >= self.own * self._limit():        # the sender's own widths fit again
                self.flow, self.needs = False, self.own
            elif not self.flow and not self.stiff and width < self.needs * self._limit():
                self.flow, self.own, self.needs = True, self.needs, 0
                self._set(1.0)
            if self.needs:
                self._set(self._room() / self.needs)
            self.later(90)

    def _room(self):
        """Bigger letters (Text size) are a choice: they aren't made smaller again to fit."""
        return self.width * max(1.0, _text_size())

    @staticmethod
    def _limit():
        return HARD_TO_READ if _text_size() < 1.05 else 0.98

    def later(self, ms):
        if self._timer:
            GLib.source_remove(self._timer)
        self._timer = GLib.timeout_add(ms, self._ask)

    def _ask(self):
        self._timer = 0
        st = self.web.get_settings()
        st.set_enable_javascript(True)
        self.web.evaluate_javascript(MEASURE.replace("FLOW", "true" if self.flow else "false"), -1, "dadsfam", None, None, self._told)
        st.set_enable_javascript(False)
        return False

    def _told(self, web, res):
        try:
            wide, room = (float(x) for x in web.evaluate_javascript_finish(res).to_string().split("/"))
        except (GLib.Error, ValueError):
            return self._now_show() if self._show else None
        again = False
        if self.on and self.width > 1 and room > 0 and wide > room + 1 and self.rounds < 5:
            needs = wide * self.width / (room * self.zoom)
            if self.flow and needs > self.own * 0.9:
                self.flow, self.stiff, self.needs, again = False, True, self.own, True
                self._set(self._room() / self.own)
            elif not self.flow and not self.stiff and self.width < needs * self._limit():
                self.flow, self.own, self.needs, again = True, needs, 0, True
                self._set(1.0)
            elif wide > room * self._room() / self.width + 1:
                self.needs = needs
                again = self._set(self._room() / needs)
            self.rounds += 1
        if again:
            self.later(25)
        elif self._show:
            GLib.source_remove(self._show)
            self._show = GLib.timeout_add(20, self._now_show)          # one frame, so the fitted page is the one you see


def _text_size():
    from .ui_util import app_config
    try:
        return int(app_config("text_size") or 100) / 100
    except (TypeError, ValueError):
        return 1.0


def header_html(pm):
    """Who, when and what: above the text on paper and in a PDF."""
    def row(k, v):
        return f"<tr><td style='color:#5d6070;padding:1px 14px 1px 0;vertical-align:top'>{k}</td><td>{_html.escape(v)}</td></tr>" if v else ""
    files = ", ".join(f"{a.filename} ({mime.human_size(a.size)})" for a in pm.visible_attachments)
    return (f"<div style='font:13px/1.5 {mime.FONTS};color:#1b1b24;background:#fff;border-bottom:1px solid #c9cad6;"
            "padding-bottom:12px;margin-bottom:16px;white-space:normal'>"
            f"<div style='font-size:21px;font-weight:700;margin-bottom:8px'>{_html.escape(pm.subject)}</div><table "
            f"style='border-collapse:collapse;font-size:13px'>{row('From', mime.fmt_addresses(pm.from_))}"
            f"{row('To', mime.fmt_addresses(pm.to))}{row('Cc', mime.fmt_addresses(pm.cc))}{row('Date', long_date(pm.date))}"
            f"{row('Files', files)}</table></div>")


def page_for_paper(pm, allow_remote=False):
    page = mime.build_view_html(pm, False, allow_remote, margin=0)
    return page.replace("<body>", "<body>" + header_html(pm), 1)


class BodyView(Gtk.Overlay):
    __gsignals__ = {
        "link": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        "found": (GObject.SignalFlags.RUN_FIRST, None, (int, int)),        # which one (0: not known), how many
    }

    def __init__(self):
        super().__init__(vexpand=True, hexpand=True)
        self.pm = None
        self.allow_remote = False
        self.fold = True
        self._found = 0
        self.link_words = ""                    # what the link says that was clicked last
        self._over = ("", "")
        if HAVE_WEBKIT:
            self.web = quiet_web_view(vexpand=True, hexpand=True)
            self.web.connect("decide-policy", self._decide)
            self.web.connect("context-menu", self._web_menu)
            self.web.connect("mouse-target-changed", self._web_hover)
            self.web.connect("web-process-terminated", self._web_gone)
            finder = self.web.get_find_controller()
            finder.connect("found-text", lambda _f, n: self.emit("found", 0, n))
            finder.connect("failed-to-find-text", lambda _f: self.emit("found", 0, 0))
            self.set_child(self.web)
            self.fit = Fit(self.web)
            probe = Gtk.DrawingArea(can_target=False, valign=Gtk.Align.START, height_request=1)     # tells the width
            probe.connect("resize", lambda _p, w, _h: self.fit.resized(w))
            self.add_overlay(probe)
            self._died = 0
        else:
            from .winsupport.htmlview import HtmlView
            self.web = None
            self.view = HtmlView()
            self.view.connect("link", lambda _v, uri: self._clicked(uri, self.view.link_words))
            self.view.connect("hover-link", lambda _v, uri: self._hover(uri))
            self.view.connect("menu", lambda v, x, y, uri, selected: (self._menu(v, x, y, uri, selected, v.link_words), True)[1])
            self.set_child(self.view)
        # where a link goes, before you click it
        self.where = text(css="link-where", cut=True)
        self.where_slide = slide(self.where)
        self.where_slide.set_halign(Gtk.Align.START)
        self.where_slide.set_valign(Gtk.Align.END)
        self.where_slide.set_can_target(False)
        self.add_overlay(self.where_slide)
        self.update_property([Gtk.AccessibleProperty.LABEL], ["Message"])

    def warm_up(self):
        """Start the web engine early, so the first message opens without a pause."""
        if self.web is not None and self.pm is None:
            self.web.load_html("<html><body></body></html>", "about:blank")
        return False

    # ------------------------------------------------------------ showing
    @staticmethod
    def colours():
        dark = appearance.is_dark()
        from .ui_util import app_config
        p = appearance.palette((app_config("accent") or ""), dark)
        return dark, {"text": p["text"], "muted": p["muted"], "card": p["card"], "accent_text": p["accent_text"],
                      "line": p["line_strong"], "soft": p["soft"]}

    def show_message(self, pm, allow_remote=False, fold=True):
        self.pm, self.allow_remote, self.fold = pm, allow_remote, fold
        self._hover("")
        dark, c = self.colours()
        if self.web is None:
            self.view.set_letters(_text_size())
            if pm.html:
                self._paper(True)
                self.view.show_html(mime.safe_html(pm.html), {k: a.data for k, a in pm.pictures().items()}, allow_remote)
            else:
                self._paper(False)
                self.view.show_text(pm.text or pm.plain_text(), dark)
            return
        if allow_remote and not home_guard().ready:            # only in the first moment after starting
            home_guard().when_ready(lambda: self.pm is pm and self.again())
            allow_remote = False
        page = mime.build_view_html(pm, dark, allow_remote, colours=c, fold=fold)
        paper = bool(pm.html) and (not dark or mime.plain_looking(mime.safe_html(pm.html)) is None)
        self._paper(paper)
        rgba = Gdk.RGBA()
        rgba.parse("#ffffff" if paper else c["card"])
        self.web.set_background_color(rgba)
        self.fit.start(bool(pm.html), bool(pm.html) and mime.widest(pm.html) > max(self.get_width() - 24, 1))
        self.web.load_html(page, "about:blank")

    def _paper(self, on):
        """A designed message always sits on white paper, also when the app is dark."""
        (self.add_css_class if on and appearance.is_dark() else self.remove_css_class)("paper")

    def again(self):
        """The look changed."""
        if self.pm is not None:
            self.show_message(self.pm, self.allow_remote, self.fold)

    def clear(self):
        self.pm = None
        self._hover("")
        if self.web is not None:
            rgba = Gdk.RGBA()
            rgba.parse(self.colours()[1]["card"])
            self.web.set_background_color(rgba)
            self.fit.start(False, False)
            self._paper(False)
            self.web.load_html("<html><body></body></html>", "about:blank")
        else:
            self.view.clear()

    def _web_gone(self, *_):
        """The web engine stopped (it's a separate program, so the app itself is fine): show the message again."""
        self._died += 1
        if self._died < 4 and self.pm is not None:
            GLib.timeout_add(150, lambda: (self.again(), False)[1])

    # ------------------------------------------------------------ links
    def _decide(self, _web, decision, kind):
        if kind not in (WebKit.PolicyDecisionType.NAVIGATION_ACTION, WebKit.PolicyDecisionType.NEW_WINDOW_ACTION):
            return False
        nav = decision.get_navigation_action()
        uri = nav.get_request().get_uri() or ""
        if uri == "about:blank" or uri.startswith("about:blank#"):
            return False                                   # the message itself, or a place in it
        decision.ignore()
        clicked = nav.get_navigation_type() == WebKit.NavigationType.LINK_CLICKED or \
            kind == WebKit.PolicyDecisionType.NEW_WINDOW_ACTION
        if clicked and nav.is_user_gesture():              # a person clicked it; a page can't go anywhere by itself
            self._clicked(uri, self._over[1] if self._over[0] == uri else "")
        return True

    def _clicked(self, uri, words=""):
        self.link_words = words or ""
        self.emit("link", uri)

    def _web_hover(self, _web, hit, _mods):
        uri = hit.get_link_uri() if hit.context_is_link() else ""
        self._over = (uri or "", hit.get_link_label() or "" if uri else "")
        self._hover(uri)

    def _hover(self, uri):
        uri = uri or ""
        if uri:
            shown = uri[7:].split("?")[0] if uri.lower().startswith("mailto:") else re.sub(r"^https?://", "", uri)
            self.where.set_label(shown[:160])
        self.where_slide.set_reveal_child(bool(uri))

    def _web_menu(self, web, menu, hit):
        ok = menu.get_position()
        x, y = (ok[1], ok[2]) if len(ok) == 3 else (10, 10)
        uri = hit.get_link_uri() if hit.context_is_link() else ""
        self._menu(web, x, y, uri, hit.context_is_selection(), hit.get_link_label() or "" if uri else "")
        return True

    def _menu(self, widget, x, y, uri="", selected=False, words=""):
        def copy(words):
            Gdk.Display.get_default().get_clipboard().set(words)
        link = []
        if uri.lower().startswith("mailto:"):
            who = mime.unquote(uri[7:].split("?")[0])
            link = [Item("Write to them", "pencil", lambda: self._clicked(uri), under=who),
                    Item("Copy the address", "copy", lambda: copy(who))]
        elif uri:
            link = [Item("Open the link", "external", lambda: self._clicked(uri, words)),
                    Item("Copy the link", "link", lambda: copy(uri))]
        Menu([link, [Item("Copy", "copy", self.copy, keys="Ctrl+C", enabled=selected),
                     Item("Select everything", "select", self.select_all)]], width=220).open_at(widget, x, y)

    # ------------------------------------------------------------ words in the message
    def copy(self):
        if self.web is not None:
            self.web.execute_editing_command(WebKit.EDITING_COMMAND_COPY)
        else:
            self.view.copy()

    def select_all(self):
        if self.web is not None:
            self.web.execute_editing_command(WebKit.EDITING_COMMAND_SELECT_ALL)
        else:
            self.view.select_all()

    def find(self, words, forward=True, again=False):
        if not words:
            self.find_clear()
            return
        if self.web is None:
            at, n = self.view.find(words, forward)
            self.emit("found", at, n)
            return
        f = self.web.get_find_controller()
        if again and f.get_search_text() == words:
            (f.search_next if forward else f.search_previous)()
            return
        opts = WebKit.FindOptions.CASE_INSENSITIVE | WebKit.FindOptions.WRAP_AROUND
        f.search(words, opts, 1000)

    def find_clear(self):
        if self.web is not None:
            self.web.get_find_controller().search_finish()
        else:
            self.view.find_clear()

    # ------------------------------------------------------------ on paper
    def print_message(self, parent):
        pm = self.pm
        if pm is None:
            return False
        if self.web is None:
            from .winsupport import printing
            printing.print_message(parent, pm.html, pm.text or pm.plain_text(), {k: a.data for k, a in pm.pictures().items()},
                                   self.allow_remote, header_rows(pm))
            return True

        def ready(web):
            WebKit.PrintOperation.new(web).run_dialog(parent)
        self._paper_view = _load_quietly(page_for_paper(pm, self.allow_remote), ready)
        return True


def header_rows(pm):
    """[(what, words)] for the printed page; the first one is the subject."""
    rows = [("", pm.subject), ("From", mime.fmt_addresses(pm.from_)), ("To", mime.fmt_addresses(pm.to)),
            ("Cc", mime.fmt_addresses(pm.cc)), ("Date", long_date(pm.date)),
            ("Files", ", ".join(f"{a.filename} ({mime.human_size(a.size)})" for a in pm.visible_attachments))]
    return [(k, v) for k, v in rows if v]


def _load_quietly(page, ready, failed=None):
    """Load a page in a web view that isn't on screen. Keep what this returns until you're done with it."""
    web = quiet_web_view()
    web.connect("decide-policy", lambda _w, d, _k: _only_itself(d))
    done = []

    def changed(w, event):
        if event == WebKit.LoadEvent.FINISHED and not done:
            done.append(1)
            GLib.timeout_add(120, lambda: (ready(w), False)[1])     # let the pictures settle
    web.connect("load-changed", changed)
    if failed:
        web.connect("web-process-terminated", lambda *_: failed("The page couldn't be made"))
    web.load_html(page, "about:blank")
    return web


def _only_itself(decision):
    try:
        uri = decision.get_navigation_action().get_request().get_uri() or ""
    except AttributeError:
        return False
    if uri.startswith("about:blank"):
        return False
    decision.ignore()
    return True


def save_pdf(path, pm, done, allow_remote=False):
    """Write a message as a PDF that looks like the message does on screen. done(error words or None)"""
    if not HAVE_WEBKIT:
        from .winsupport import printing

        def work():                                     # pictures from the internet can take a while
            problem = None
            try:
                printing.save_pdf(path, pm.html, pm.text or pm.plain_text(), {k: a.data for k, a in pm.pictures().items()},
                                  allow_remote, header_rows(pm))
            except Exception as e:
                print("pdf:", e)
                problem = "The PDF couldn't be written"
            GLib.idle_add(lambda: (done(problem), False)[1])
        threading.Thread(target=work, daemon=True, name="pdf").start()
        return None
    keep, told = {}, []

    def finish(problem=None):
        if not told:
            told.append(1)
            ok = problem is None and os.path.exists(path) and os.path.getsize(path) > 0
            done(None if ok else problem or "The PDF couldn't be written")
            GLib.idle_add(lambda: (keep.clear(), False)[1])

    def ready(web):
        op = WebKit.PrintOperation.new(web)
        st = Gtk.PrintSettings()
        st.set_printer("Print to File")
        st.set(Gtk.PRINT_SETTINGS_OUTPUT_FILE_FORMAT, "pdf")
        st.set(Gtk.PRINT_SETTINGS_OUTPUT_URI, Path(path).as_uri())
        page = Gtk.PageSetup()
        page.set_paper_size(Gtk.PaperSize.new(Gtk.PAPER_NAME_A4))
        for side in ("top", "bottom", "left", "right"):
            getattr(page, f"set_{side}_margin")(42, Gtk.Unit.POINTS)
        op.set_print_settings(st)
        op.set_page_setup(page)
        op.connect("finished", lambda *_: finish())
        op.connect("failed", lambda _o, e: finish(str(getattr(e, "message", e))))
        keep["op"] = op
        op.print_()
    keep["web"] = _load_quietly(page_for_paper(pm, allow_remote), ready, finish)
    GLib.timeout_add_seconds(60, lambda: (finish("Making the PDF took too long"), False)[1])
    return keep
