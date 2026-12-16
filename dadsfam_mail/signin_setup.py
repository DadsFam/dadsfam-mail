"""The codes Google and Microsoft want before their own sign-in page works, made as simple as possible.

Used when you add a mailbox and in Settings:
  * the two Google boxes put common mistakes right by themselves (swapped boxes, spaces, quotes),
  * "Load the file Google gave you" reads the file Google offers to download,
  * the steps sit behind "How do I get these?"
"""
import json
import os

from gi.repository import Adw, Gio, GLib, Gtk

from . import SECRET_STORE, oauth
from .ui_util import open_uri
from .widgets import icon, text

GOOGLE_SUFFIX = ".apps.googleusercontent.com"
GOOGLE_CREDENTIALS = "https://console.cloud.google.com/apis/credentials"
GOOGLE_GMAIL_API = "https://console.cloud.google.com/apis/library/gmail.googleapis.com"
MS_REGISTRATIONS = ("https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade/"
                    "quickStartType~/null/sourceType/Microsoft_AAD_IAM")


class SetupError(Exception):
    pass


def _clean(text):
    return (text or "").strip().strip("\"'").strip()


def looks_like_id(text):
    t = _clean(text)
    return t.endswith(GOOGLE_SUFFIX) and " " not in t and len(t) > len(GOOGLE_SUFFIX) + 5


def looks_like_secret(text):
    t = _clean(text)
    return len(t) >= 15 and " " not in t and not t.endswith(GOOGLE_SUFFIX)


def tidy_pair(id_text, secret_text):
    """Return (client_id, secret) with spaces/quotes removed and swapped boxes put right."""
    cid, sec = _clean(id_text), _clean(secret_text)
    if looks_like_id(sec) and not looks_like_id(cid):
        cid, sec = sec, cid
    return cid, sec


def parse_client_json(text):
    """Read the client file Google offers to download. Returns (client_id, secret)."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        raise SetupError("That isn't the file from Google. Pick the .json file you downloaded from the "
                         "“OAuth client created” box (its name starts with client_secret).")
    if not isinstance(data, dict):
        raise SetupError("That isn't the file from Google.")
    if "web" in data and "installed" not in data:
        raise SetupError("That file is for a Web application client, which can't sign in here. "
                         "Make a Desktop app client in Google Cloud and load its file instead.")
    block = data.get("installed") or data
    cid, sec = _clean(block.get("client_id")), _clean(block.get("client_secret"))
    if not looks_like_id(cid):
        raise SetupError("That file has no Google Client ID in it.")
    if not sec:
        raise SetupError("That file has the Client ID but no Client secret. In Google Cloud, open the "
                         "client, press Add secret, and paste the new secret into the box instead.")
    return cid, sec


def load_client_file(path):
    try:
        if os.path.getsize(path) > 64 * 1024:
            raise SetupError("That file is too big to be the one from Google.")
        with open(path, encoding="utf-8") as f:
            return parse_client_json(f.read())
    except OSError:
        raise SetupError("Couldn't open that file.")


def pick_client_file(parent, on_loaded, on_error):
    """Show a file picker (starting in Downloads) and hand back (client_id, secret)."""
    dlg = Gtk.FileDialog(title="Pick the file Google gave you")
    flt = Gtk.FileFilter()
    flt.set_name("Google client file (.json)")
    flt.add_pattern("*.json")
    flt.add_pattern("*.JSON")
    flt.add_mime_type("application/json")
    store = Gio.ListStore.new(Gtk.FileFilter)
    store.append(flt)
    dlg.set_filters(store)
    dlg.set_default_filter(flt)
    downloads = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
    if downloads and os.path.isdir(downloads):
        dlg.set_initial_folder(Gio.File.new_for_path(downloads))

    def done(d, res):
        try:
            f = d.open_finish(res)
        except GLib.Error:
            return  # cancelled
        try:
            on_loaded(*load_client_file(f.get_path()))
        except SetupError as e:
            on_error(str(e))
    dlg.open(parent, None, done)


def _steps(words):
    lbl = text(words, "dim", wrap=True)
    for side in ("start", "end", "top", "bottom"):
        getattr(lbl, f"set_margin_{side}")(14)
    return lbl


def _how(title, under, steps, pages, widget):
    ex = Adw.ExpanderRow(title=title, subtitle=under)
    ex.add_prefix(icon("help", 20))
    ex.add_row(_steps(steps))
    for name, words, url in pages:
        r = Adw.ActionRow(title=name, subtitle=words, activatable=True)
        r.add_suffix(icon("external", 16, "dim"))
        r.connect("activated", lambda _r, u=url: open_uri(u, widget.get_root()))
        ex.add_row(r)
    return ex


def google_howto(widget):
    """A closed "How do I get these?" row with the steps and the pages to open inside."""
    return _how("How do I get these?", "About three minutes, only once",
                "1. Open Google Cloud below and pick your project.\n"
                "2. Create credentials, OAuth client ID, Desktop app, Create.\n"
                "3. Google shows a box with the Client ID and the Client secret. Copy them into the two boxes above. Or press "
                "Download JSON there, and then Load the file here.\n"
                "If Google says the Gmail API is off, switch it on with the second page below.",
                (("Open Google Cloud", "The page with your credentials", GOOGLE_CREDENTIALS), ("Switch on the Gmail API", "Only when it isn't on yet", GOOGLE_GMAIL_API)), widget)


def microsoft_howto(widget):
    return _how("How do I get this?", "About two minutes, only once, and it's free",
                "1. Open Microsoft's page below and sign in with your Microsoft account.\n"
                "2. New registration, any name, “Personal Microsoft accounts” (or your organisation), platform “Mobile and desktop "
                "applications” with the address http://localhost, Register.\n"
                "3. Under API permissions, add IMAP.AccessAsUser.All and SMTP.Send.\n"
                "4. Copy the Application (client) ID into the box above.",
                (("Open Microsoft's app registrations", "", MS_REGISTRATIONS),), widget)


def load_file_row(on_click):
    r = Adw.ActionRow(title="Load the file Google gave you", subtitle="Instead of pasting: the client_secret….json from Download JSON", activatable=True)
    r.add_prefix(icon("import", 20))
    r.add_suffix(icon("chevron-right", 15, "dim"))
    r.connect("activated", lambda *_: on_click())
    return r


def fill(p):
    """The group in Settings: your own sign-in codes. What you paste is kept as soon as it looks right."""
    cfg = p.cfg
    p.group("Signing in on their own page", "Gmail and Outlook can ask for your password themselves, with your second step. For that they "
            f"want your own free codes, once. The secret one is locked away in the {SECRET_STORE}.")
    timers = {}

    def later(name, fn):
        def run(*_):
            if timers.get(name):
                GLib.source_remove(timers[name])

            def go():
                timers[name] = 0
                fn()
                return False
            timers[name] = GLib.timeout_add(700, go)
        return run

    def now(name, fn):
        if timers.get(name):
            GLib.source_remove(timers.pop(name))
            fn()
    g = p.fold("Google (Gmail)", "", "key", also="google gmail oauth client id secret sign in")
    one, two = Adw.EntryRow(title="Client ID (ends in .apps.googleusercontent.com)"), Adw.PasswordEntryRow(title="Client secret")
    one.set_text(cfg.get("google_client_id") or "")
    two.set_text(oauth.google_secret(cfg) or "")

    def ready():
        ok = looks_like_id(cfg.get("google_client_id")) and bool(oauth.google_secret(cfg))
        g.set_subtitle("Ready. You can add Gmail with “Sign in with Google”." if ok else "Not set up yet")
        ms.set_subtitle("Ready. You can add Outlook mail." if cfg.get("microsoft_client_id") else "Not set up yet")

    def keep_google():
        cid, secret = tidy_pair(one.get_text(), two.get_text())
        if looks_like_id(cid) and secret and (cid != (cfg.get("google_client_id") or "") or secret != oauth.google_secret(cfg)):
            try:
                oauth.set_google_app(cfg, cid, secret)
                p.dialog.toast("Google's codes are saved")
            except Exception as e:
                p.dialog.toast(f"Couldn't save that: {e}")
        ready()
    watch_google_rows(one, two, on_change=later("google", keep_google))

    def loaded(cid, secret):
        one.set_text(cid)
        two.set_text(secret)
    load = load_file_row(lambda: pick_client_file(p.dialog.get_root(), loaded, lambda m: p.dialog.toast(m, timeout=8)))
    for r in (one, two, load, google_howto(p.dialog)):
        g.add_row(r)
    ms = p.fold("Microsoft (Outlook, Hotmail, Microsoft 365)", "", "key", also="microsoft outlook hotmail oauth client id sign in")
    mid = Adw.EntryRow(title="Application (client) ID")
    mid.set_text(cfg.get("microsoft_client_id") or "")

    def keep_ms():
        v = mid.get_text().strip().strip("\"'")
        if v != (cfg.get("microsoft_client_id") or ""):
            cfg.set("microsoft_client_id", v)
            if v:
                p.dialog.toast("Microsoft's code is saved")
        ready()
    mid.connect("changed", later("ms", keep_ms))
    ms.add_row(mid)
    ms.add_row(microsoft_howto(p.dialog))
    ready()
    p.on_close = [lambda: now("google", keep_google), lambda: now("ms", keep_ms)]


def watch_google_rows(id_row, sec_row, on_change=None):
    """Fix swapped or messy pastes as they happen and show a red edge on a Client ID that can't be right."""
    busy = [False]

    def changed(*_):
        if busy[0]:
            return
        busy[0] = True
        try:
            raw_id, raw_sec = id_row.get_text(), sec_row.get_text()
            cid, sec = tidy_pair(raw_id, raw_sec)
            if cid != raw_id:
                id_row.set_text(cid)
            if sec != raw_sec:
                sec_row.set_text(sec)
            if cid and not looks_like_id(cid):
                id_row.add_css_class("error")
            else:
                id_row.remove_css_class("error")
        finally:
            busy[0] = False
        if on_change:
            on_change(cid, sec)
    id_row.connect("changed", changed)
    sec_row.connect("changed", changed)
    return changed
