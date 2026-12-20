"""What's new: shown once after an update, and from the menu."""
from gi.repository import Adw, Gtk

from . import APP_NAME, VERSION, WINDOWS
from .logo import AnimatedLogo
from .widgets import box, icon, text, tool

# (picture, title, words, "" | "windows" | "linux"); no picture: a heading
NEWS = (
    ("screen", "Steady on every graphics card",
     "DadsFam Mail now tries the graphics card in a small hidden test first, and only uses it when the test went well. If it "
     "doesn't work on your computer, the app draws another way by itself and keeps working. Where fast drawing already worked, "
     "nothing changes. Settings, Look shows what draws the window.", "windows"),
    ("paperclip", "Safer attachments",
     "A file that is really a program never opens with one click, however its name is dressed up.", ""),
    ("shield-check", "Safer links, pictures and sign-ins",
     "Links that hide part of their address are pointed out, and a trusted sender's pictures don't show when the mail only pretends "
     "to come from them. Your password never goes to a mail server DadsFam Mail hasn't seen before.", ""),
    ("gauge", "No more freezing",
     "Some badly made or tricky emails could make the app freeze for minutes. Now they open at once.", ""),
    (None, "New in 2.0.0", "", ""),
    ("palette", "A whole new look",
     "Calm, roomy and clear, with its own pictures, and with words on the buttons. Pick your main colour under Settings, Look, "
     "and the whole app follows it, in light and in dark.", ""),
    ("bolt", "Made new inside",
     "You don't wait for your mail server any more: moving and deleting happen at once, and the rest goes on behind the scenes. New mail shows up "
     "the moment it arrives, when your mail provider can do that.", ""),
    ("outbox", "Sending you can count on",
     "A message waits a few seconds in the new Outbox, so you can still stop it. No internet? It goes by itself when you're back. "
     "And you can send it later: tonight, tomorrow morning, or any time you pick (with the computer on).", ""),
    ("undo", "Undo for everything",
     "Deleted, archived, moved or called something junk by mistake? Press Undo. The next message opens by itself.", ""),
    ("pencil", "A better place to write",
     "Names appear while you type, wrong addresses are pointed out before you send, and I ask when you forgot the file you wrote about. "
     "Big photos get lighter with one click. Everything is kept every few seconds, also if the power goes.", ""),
    ("search", "Search that finds it",
     "It looks in all your mail, also in what's written inside, on this computer and at your mail provider. Try from:thandi, has:file or newer:7d.", ""),
    ("alarm", "Remind me later",
     "Put a message away and let it come back tonight, on Monday, or whenever it suits you.", ""),
    ("bubble", "Conversations in one place",
     "A message and all its replies are one line in the list. Open it and the older ones are folded above the newest.", ""),
    ("calendar", "Answer invitations",
     "Yes, maybe or no, right above the message, with the day and time in plain words.", ""),
    ("shield-check", "Safer again",
     "Tricks with forged “verified” mail, hidden links and pages that open by themselves don't work any more. Newsletters have "
     "an Unsubscribe button, and you see why something was called junk.", ""),
    ("page", "Newsletters look right on Windows",
     "Mail with pictures, colours and columns now shows much the way it was made, without opening your web browser.", "windows"),
    ("settings", "Settings you can search",
     "Type a word like “colour”, “pictures” or “signature” and go straight to it. New: quiet time at night, saved replies, signatures with "
     "a logo, and more than one address for a mailbox.", ""),
)


def show_whats_new(window):
    dlg = Adw.Dialog(title="What's new", content_width=600, content_height=720, width_request=340, height_request=360)
    top = box(AnimatedLogo(size=74, float_px=3, glow=False),
              box(text(f"{APP_NAME} {VERSION}", "huge-title", wrap=True), text("Steadier and safer.", wrap=True), vertical=True, gap=3, valign=Gtk.Align.CENTER, hexpand=True),
              gap=18, css="whats-new-art")
    col = box(top, vertical=True, gap=18, margin_start=20, margin_end=20, margin_top=2, margin_bottom=20)
    here = "windows" if WINDOWS else "linux"
    for picture, title, words, where in NEWS:
        if picture is None:
            heading = text(title, "heading")
            heading.set_margin_top(8)
            col.append(heading)
        elif where in ("", here):
            tile = box(icon(picture, 20), css="nav-tile", valign=Gtk.Align.START, halign=Gtk.Align.CENTER, hexpand=False)
            tile.set_size_request(40, 40)
            tile.get_first_child().set_hexpand(True)
            col.append(box(tile, box(text(title, "strong", wrap=True), text(words, "dim", wrap=True), vertical=True, gap=3, hexpand=True), gap=14))
    sc = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True, child=col)
    tv = Adw.ToolbarView(content=sc)
    tv.add_top_bar(Adw.HeaderBar())
    ok = tool("check", "Good, thanks", None, dlg.close, css=("primary", "pill"), size=19)

    def look():
        dlg.close()
        window.settings("look")
    buttons = box(tool("palette", "Pick your colour", None, look, css=("soft-button", "pill")), ok, gap=10, halign=Gtk.Align.CENTER, margin_top=10, margin_bottom=14)
    tv.add_bottom_bar(buttons)
    dlg.set_child(tv)
    dlg.present(window)
    ok.grab_focus()
    return dlg


def maybe_show(window):
    """Once, the first time a new version starts. Not on a brand-new install, which has the welcome page."""
    cfg = window.app.config
    if (cfg.get("last_version") or "") != VERSION:
        cfg.set("last_version", VERSION)
        if cfg.accounts:
            show_whats_new(window)
    return False
