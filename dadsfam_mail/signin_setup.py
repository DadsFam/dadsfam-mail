"""One-time "sign-in app" setup for Google and Microsoft, made as simple as possible.

Shared by the Add mailbox screen and Preferences → Sign-in apps:
  * the two Google boxes fix common paste mistakes by themselves (swapped boxes, spaces, quotes),
  * "Load the file Google gave me" reads the client JSON Google offers to download,
  * the how-to sits behind a "How do I get these?" row instead of a wall of steps.
"""
import json
import os

from gi.repository import Adw, Gio, GLib, Gtk

from .ui_util import open_uri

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


def _open_button(url, widget, label="Open"):
    b = Gtk.Button(valign=Gtk.Align.CENTER)
    b.set_child(Adw.ButtonContent(icon_name="web-browser-symbolic", label=label))
    b.add_css_class("pill")
    b.add_css_class("small-pill")
    b.connect("clicked", lambda *_: open_uri(url, widget.get_root()))
    return b


def _steps_label(text):
    lbl = Gtk.Label(label=text, wrap=True, xalign=0, selectable=False,
                    margin_top=10, margin_bottom=10, margin_start=12, margin_end=12)
    lbl.add_css_class("dim-label")
    return lbl


def google_howto(widget):
    """A closed "How do I get these?" row with the steps and the two Open buttons inside."""
    ex = Adw.ExpanderRow(title="How do I get these?", subtitle="About three minutes, only once")
    ex.add_prefix(Gtk.Image(icon_name="help-about-symbolic"))
    ex.add_row(_steps_label(
        "1. Press Open below and pick your Google Cloud project.\n"
        "2. Create credentials → OAuth client ID → Desktop app → Create.\n"
        "3. Google shows a box with the Client ID and Client secret. Copy them into the two boxes "
        "above, or press Download JSON there and then Load file here.\n"
        "If Google says the Gmail API is off, press Turn on Gmail API below."))
    for title, sub, url in (("Open Google Cloud", "Credentials page", GOOGLE_CREDENTIALS),
                            ("Turn on Gmail API", "Only if it isn't on yet", GOOGLE_GMAIL_API)):
        r = Adw.ActionRow(title=title, subtitle=sub)
        b = _open_button(url, widget)
        r.add_suffix(b)
        r.set_activatable_widget(b)
        ex.add_row(r)
    return ex


def microsoft_howto(widget):
    ex = Adw.ExpanderRow(title="How do I get this?", subtitle="About two minutes, only once")
    ex.add_prefix(Gtk.Image(icon_name="help-about-symbolic"))
    ex.add_row(_steps_label(
        "1. Press Open below and sign in with your Microsoft account.\n"
        "2. New registration → any name → “Personal Microsoft accounts” (or your organisation) → "
        "Platform “Mobile and desktop applications” with redirect http://localhost → Register.\n"
        "3. Under API permissions add IMAP.AccessAsUser.All and SMTP.Send.\n"
        "4. Copy the Application (client) ID into the box above."))
    r = Adw.ActionRow(title="Open Microsoft app registrations", subtitle="Free")
    b = _open_button(MS_REGISTRATIONS, widget)
    r.add_suffix(b)
    r.set_activatable_widget(b)
    ex.add_row(r)
    return ex


def load_file_row(on_click):
    r = Adw.ActionRow(title="Or load the file Google gave you",
                      subtitle="The client_secret….json from Download JSON")
    r.add_prefix(Gtk.Image(icon_name="document-open-symbolic"))
    b = Gtk.Button(valign=Gtk.Align.CENTER)
    b.set_child(Adw.ButtonContent(icon_name="document-open-symbolic", label="Load file"))
    b.add_css_class("pill")
    b.add_css_class("small-pill")
    b.connect("clicked", lambda *_: on_click())
    r.add_suffix(b)
    r.set_activatable_widget(b)
    r.load_button = b
    return r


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
