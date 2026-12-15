"""The “What's new” window, shown once after an upgrade and from the menu."""
from gi.repository import Adw, Gtk

from . import VERSION, WINDOWS

WINDOWS_ONLY = {"Much smoother on Windows", "Readable text on Windows", "Emails show all their words on Windows",
                "Open in your web browser works with any browser", "Steadier on Windows",
                "Smoother while mail comes in", "Back on the graphics card",
                "No more crashes from the graphics card", "The safe way of drawing is much quicker",
                "Right-click menus on folders work again", "No more freeze when you mark mail read",
                "Even quicker safe drawing", "No black frame in Fast drawing", "Updates with one click on Windows"}
LINUX_ONLY = {"Bring your mail over from Evolution"}

NEWS = [
    ("document-send-symbolic", "Bring your mail over from Evolution",
     "Moving from Evolution? Open the menu and choose Bring over from Evolution. DadsFam Mail finds "
     "your Evolution mailboxes, rules (filters) and signatures and copies them over. You only type "
     "each mailbox's password once, because Evolution's saved passwords are never read. Evolution "
     "itself stays exactly as it was. Rules that run a program or forward mail aren't copied, and "
     "the last page tells you anything that was left out."),
    ("software-update-available-symbolic", "Updates with one click on Windows",
     "When a new version is out, press Update in the bar above your mail. DadsFam Mail downloads it "
     "from its own page on GitHub, checks it, closes for a moment, installs it and opens again by "
     "itself. No administrator password is needed."),
    ("dfm-filter-symbolic", "More ways to make rules",
     "Rules can now look at a header line (like List-Id for mailing lists), check that words are "
     "missing (isn't, doesn't start with, doesn't end with), look for all of a set of words, match "
     "the sender or who it was sent to, catch mail with no attachment, or catch every message. A new "
     "action copies mail to a folder and leaves it where it is too."),
    ("open-menu-symbolic", "A bigger, clearer menu",
     "The menu at the top left is now big and easy to read. Every choice has a coloured picture, a "
     "name and a line saying what it does, in two groups: Your mail, and DadsFam Mail. Check for "
     "updates is in it too."),
    ("preferences-system-symbolic", "Settings without the scrolling",
     "Preferences is now called Settings and opens nearly as big as the window, with every page name "
     "along the top in words. The new search button finds any setting by typing a word, like "
     "\u201cupdates\u201d or \u201cpictures\u201d."),
    ("system-search-symbolic", "Search box always there",
     "The search box now sits above your mail all the time: click it and type. Check mail is a big "
     "button at the top right, and Select and All read sit next to the search box, so the chips "
     "All, Unread, Starred and Files have their own row."),
    ("mail-reply-sender-symbolic", "Bigger buttons on an open message",
     "Reply, Forward, Archive, Delete and the rest now show the word under the picture, so the words "
     "stay even when the reading pane is narrow. Buttons you use less move into More when space "
     "runs out."),
    ("za.co.dadsfam.Mail", "The logo moves",
     "The DadsFam Mail logo gently floats and its heart beats on the welcome page, next to the name "
     "at the top left and when no message is open. If you switched animations off in your "
     "computer's settings it stays still."),
    ("software-update-available-symbolic", "Updates with one click",
     "When a new version is out, a bar above your mail says so. Press Update, type your password, and "
     "it's installed. The new version only comes from DadsFam Mail's own page on GitHub, and it is "
     "checked before anything is installed. Nothing about you or your mail is sent. You can switch "
     "the daily look off in Settings > General."),
    ("za.co.dadsfam.Mail", "A new look",
     "DadsFam Mail has its own logo now: an envelope with a heart seal. It shows in your app list, "
     "the window and the About box."),
    ("emblem-ok-symbolic", "Free and open source",
     "DadsFam Mail is now free and open source under the GPL licence, so anyone can read every line "
     "of it and check that it keeps your mail private."),
    ("emblem-synchronizing-symbolic", "Same rules on every computer",
     "Your rules and blocked senders now follow your mailboxes. Add the same mailbox on another "
     "computer, Linux or Windows, and it gets the same rules by itself, and a change on one computer "
     "reaches the others within a few minutes. They're kept in a small hidden folder inside your own "
     "mailbox, so no other server is used. Only rules and blocked senders are shared, never passwords. "
     "You can switch it off in Settings > Rules."),
    ("power-profile-performance-symbolic", "The window opens about three times faster",
     "The folders behind More folders are now made the first time you open them, not every time the "
     "window starts or your folders change. With many folders or Gmail labels the window comes up "
     "much sooner."),
    ("preferences-system-symbolic", "Preferences opens straight away",
     "Preferences used to make all of its pages before it showed, which took up to a second. It now "
     "shows the first page at once and makes the others as you open them."),
    ("view-more-symbolic", "Right-click menus on folders work again",
     "Right-clicking a folder or mailbox on Windows did nothing. The menu with Mark all as read, "
     "Check this folder now and Add to Favourites opens again."),
    ("mail-read-symbolic", "No more freeze when you mark mail read",
     "Changing the unread count on the tray icon made the window wait for Windows, up to almost a "
     "second each time you read or marked a message. It now changes in the background."),
    ("power-profile-performance-symbolic", "Even quicker safe drawing",
     "The window's own rounded corners and soft outer shadow were redrawn with every frame. In the "
     "safe way of drawing, windows now have square edges, which draws about a fifth faster again."),
    ("emblem-ok-symbolic", "No black frame in Fast drawing",
     "With Fast drawing, Windows drew a square black frame around windows. Windows now have square "
     "edges there, so the frame is gone. On some graphics cards Fast drawing still crashes; DadsFam "
     "Mail then goes back to the safe way by itself."),
    ("emblem-ok-symbolic", "No more crashes from the graphics card",
     "Version 1.4.7 tried the graphics card again, and on some computers it crashed again. Now, once "
     "drawing with the graphics card has crashed on a computer, DadsFam Mail stays on the safe way of "
     "drawing there, also after updates. You can still pick Fast in Settings > Appearance > Drawing."),
    ("power-profile-performance-symbolic", "The safe way of drawing is much quicker",
     "The safe way of drawing now skips the soft shadows, fades and rounded row corners that took it "
     "longest, so the whole window draws about three times faster on Windows."),
    ("view-list-symbolic", "Lighter message list",
     "Each row in the message list now takes about a quarter of the time to make: the letter circles are "
     "simpler and the small chips and icons are only made for rows that show them. The Move menu now reads "
     "your folders only when you open it."),
    ("view-list-symbolic", "Faster folder switching",
     "Switching folders used to build the whole message list again each time, and the old rows were "
     "never let go, so the app got slower the longer it ran. The rows are now reused, so switching is "
     "quicker and the app stays light. The window also opens straight away and fills its list a moment later."),
    ("mail-unread-symbolic", "No more missing emails",
     "Some emails, like ones with an attachment named in other languages, were left out of the list "
     "without a word. They now show like any other email."),
    ("web-browser-symbolic", "Links always open, or you can copy them",
     "When your computer's default browser doesn't answer, DadsFam Mail no longer shows a bare "
     "\u201cApplication not found\u201d box. It quietly tries your default browser directly, then the other "
     "browsers on the computer (DadsFam Browser first), and tells you which one opened it. If none can, "
     "it shows the address with a Copy button to paste into your browser."),
    ("power-profile-performance-symbolic", "Smoother while mail comes in",
     "The message list now reuses its rows instead of building new ones each time mail arrives, pictures "
     "in emails are prepared in the background, and Python's tidy-up runs no longer hold the window up. "
     "If the window is ever held up for longer than a third of a second, where it happened is written "
     "to the log file, so it can be fixed."),
    ("mail-read-symbolic", "Emails show all their words on Windows",
     "In dark mode, many emails showed only their blue links: the words were drawn white on the white "
     "page. They now always show in dark letters. Emails built with side-by-side columns also keep "
     "all their words now."),
    ("web-browser-symbolic", "Open in your web browser works with any browser",
     "The button now opens the email the same way Windows opens a file you double-click, so it works with "
     "whatever browser you set as the default, DadsFam Browser included. Links in emails go the same way."),
    ("emblem-ok-symbolic", "Steadier on Windows",
     "If DadsFam Mail ever closes unexpectedly or freezes while drawing with the graphics card, it now "
     "switches to the safe way of drawing by itself and tells you, so it doesn't happen again. You can "
     "switch back in Settings > Appearance > Drawing. What happened is written to a log file a helper can read."),
    ("zoom-in-symbolic", "Make the text bigger or smaller anywhere",
     "Press Ctrl and + for bigger text and Ctrl and − for smaller, or hold Ctrl and turn the mouse wheel. "
     "It works in the main window, the message window and while writing, the message itself included. "
     "Ctrl and 0 puts it back to normal. It is remembered, and you can also pick it in Preferences > "
     "Appearance > Text size (now from 80% up to 200%)."),
    ("zoom-in-symbolic", "Readable text on Windows",
     "Text on Windows used to come out much smaller than on Linux. It now starts at the same comfortable "
     "size, and follows your Windows display scale (Settings > Display > Scale, like 125% or 150%)."),
    ("power-profile-performance-symbolic", "Much smoother on Windows",
     "On Windows the window used to be drawn by the processor alone, which made scrolling, opening "
     "messages and typing feel slow. It now uses your graphics card. If your computer's graphics driver "
     "can't cope, DadsFam Mail notices at the next start and goes back to the safe way by itself. You can "
     "also pick Fast or Safe in Preferences > Appearance > Drawing."),
    ("document-save-symbolic", "Save from the message window too",
     "Double-click a message to open it in its own window: it now has the Save button and Ctrl+S as well, "
     "for a PDF or an email file."),
    ("emblem-ok-symbolic", "On or off, you can see it",
     "Buttons that switch something on, like Important, Read receipt, Spell check and Cc and Bcc, turn "
     "blue and show a tick while they are on. Bold, Italic and the other writing buttons light up the "
     "same way."),
    ("document-save-symbolic", "Save an email in one click",
     "Press Save above a message, right-click it, or press Ctrl+S. Pick PDF to read, print or upload it to "
     "Claude, or Email file (.eml) to keep everything, attachments included. It goes to Downloads with a "
     "clear name (date, subject and sender) and never writes over a file. Pick several messages to save "
     "them all at once."),
    ("dfm-filter-symbolic", "Rules pick the mailbox for you",
     "A new rule already uses the right mailbox: the one the message is in, the one you are looking at, or "
     "the same as your last rule, and it says why. Pick a folder that only one mailbox has and the rule "
     "follows it. Making a rule from a message opens the folder list straight away."),
    ("view-dual-symbolic", "Your column widths really stay now",
     "A full-screen window used to squeeze the message list back to its old width while it opened, and "
     "then save that. It now keeps the width you dragged it to, every time."),
    ("dfm-palette-symbolic", "Make it look your way",
     "Preferences now has an Appearance page: light or dark, nine colours, bigger or smaller text, a roomy or "
     "compact message list, the reading pane on the right or below the list, and whether the buttons show "
     "words. “Put the look back to normal” undoes it all."),
    ("view-dual-symbolic", "It remembers how you set it up",
     "Drag the folder column or the message list wider and close the app: next time everything is exactly "
     "where you left it, including the window size (and its place on the screen on Windows)."),
    ("dfm-inbox-symbolic", "A clearer mailbox list",
     "Each mailbox is a card with its colour, picture and unread count. Click it to open its Inbox, or the "
     "arrow to fold its folders away. Right-click any folder to add it to Favourites at the top. Long folder "
     "lists hide behind “More folders”, and “Find a folder” finds one as you type."),
    ("emblem-system-symbolic", "Smoother and quicker",
     "The buttons above a message stay on one line: in a narrow window the ones you use least move into More. "
     "Nothing gets cut off on smaller screens any more. Big newsletters open far faster on Windows, and the "
     "first message opens without a pause on Linux."),
    ("security-high-symbolic", "Safer with scams",
     "A green “Verified” tag shows when a sender's own mail server proved the mail is really theirs, and a "
     "warning when it failed. Programs hidden in attachments (like invoice.pdf.exe) can't be opened, macro "
     "documents and zip files ask first, and a link that says one website but goes to another warns you "
     "before it opens."),
    ("emblem-system-symbolic", "Fast, even with a big Gmail",
     "The message list and folders now update only what changed, so a big Gmail with hundreds of folders "
     "next to your other mailboxes no longer makes the window stick. Opening a folder is about 40 times "
     "quicker, and the window stays smooth while new mail comes in."),
    ("folder-symbolic", "Pick a rule's folder by typing",
     "In a rule, press Choose a folder and type part of the name. Matching folders show at once, with the "
     "mailbox each one is in. Folders you used lately are at the top, and a folder that doesn't exist yet "
     "can be made right there. Press Enter to take the first one."),
    ("dialog-password-symbolic", "Simpler Gmail and Outlook setup",
     "Once Google sign-in is set up, adding a Gmail shows just one button: Sign in with Google. The first "
     "time, you paste two codes, or press Load the file Google gave me. The steps hide behind How do I get "
     "these? until you want them. If you paste the codes in the wrong boxes, the app swaps them back."),
    ("preferences-system-symbolic", "Preferences keep up",
     "Add or remove a mailbox and Preferences, the folder list and the rules change straight away. A "
     "mailbox's own rules go with it when you remove it."),
    ("security-high-symbolic", "Gmail with 2-Step Verification, and tighter security",
     "Gmail now uses “Sign in with Google” by default: you sign in on Google's own page with your 2-Step "
     "Verification, and DadsFam Mail never sees your Google password. The app shows the short one-time setup "
     "right there. DadsFam Mail now refuses to send a password over an unencrypted connection, remembers your "
     "own server's certificate and stops if it changes, and keeps the Google sign-in secret in your encrypted "
     "keyring. See Preferences → Security for what is protected, in plain words."),
    ("mail-read-symbolic", "Read and unread change straight away",
     "When you open a message, or mark mail read or unread, the list changes at once. "
     "No need to click the folder again."),
    ("mail-send-symbolic", "Sending works with your own hosting server",
     "DadsFam Mail now signs in to your outgoing server properly before sending, the way cPanel servers want. "
     "If your saved settings can't send, it tries the usual ones for your server by itself, keeps the one that "
     "works and tells you. If something is still wrong, a clear box says why, in plain words, with a button "
     "to open Mailbox settings. Your message stays in the window, so nothing is lost."),
    ("dfm-spam-symbolic", "Link DadsFam Shield with one click",
     "Press “Link DadsFam Shield” below and then Connect. Your browser opens your website: press “Yes, I "
     "approve this connection” and you're done. No passwords to copy. Your website's Brain and Shield then "
     "check your new mail, just like the DadsFam Mailbox plugin. Sure spam goes to Junk, with Undo."),
    ("document-edit-symbolic", "A writing window that spells it all out",
     "Send, Attach files, Add a picture, Save draft, Discard, Cc and Bcc, Signature and Mailbox settings are "
     "big buttons with words. So are Bold, Bullets, Link and the rest."),
    ("insert-image-symbolic", "Pictures inside your message",
     "Press Add a picture to put a photo in the message itself. It shows for the people you send it to."),
    ("starred-symbolic", "Important and read receipts",
     "Mark a message Important, or ask to be told when it's opened."),
    ("document-save-symbolic", "Never lose what you wrote",
     "What you write is saved in Drafts by itself every minute and a half, and the window shows when. "
     "Spell check underlines mistakes; right-click a word for suggestions."),
    ("mail-unread-symbolic", "Unread mail stands out",
     "Mail you haven't read has a NEW label, a blue edge and bold text. Read mail is quieter. "
     "The Unread button above the list shows only unread mail."),
    ("system-software-update-symbolic", "Updates start straight away",
     "After you install a new version, the app restarts itself into it. No need to close it by hand."),
]


def show_whats_new(window):
    dlg = Adw.Dialog(title=f"What's new in {VERSION}", content_width=520, content_height=640)
    tv = Adw.ToolbarView()
    tv.add_top_bar(Adw.HeaderBar())
    page = Adw.PreferencesPage()
    g = Adw.PreferencesGroup(title=f"DadsFam Mail {VERSION}")
    for icon, title, text in [n for n in NEWS if (WINDOWS or n[1] not in WINDOWS_ONLY) and not (WINDOWS and n[1] in LINUX_ONLY)]:
        r = Adw.ActionRow(title=title, subtitle=text)
        r.set_subtitle_lines(5)
        img = Gtk.Image.new_from_icon_name(icon)
        img.set_pixel_size(24)
        img.add_css_class("accent")
        r.add_prefix(img)
        g.add(r)
    page.add(g)
    btns = Adw.PreferencesGroup()
    box = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=6)
    setup = Gtk.Button(label="Link DadsFam Shield")
    setup.add_css_class("pill")
    setup.add_css_class("suggested-action")
    ok = Gtk.Button(label="Got it")
    ok.add_css_class("pill")
    box.append(setup)
    box.append(ok)
    btns.add(box)
    page.add(btns)
    tv.set_content(page)
    dlg.set_child(tv)
    ok.connect("clicked", lambda *_: dlg.close())

    def go(*_):
        dlg.close()
        window.spam_settings()
    setup.connect("clicked", go)
    dlg.present(window)
    return dlg


def maybe_show(window):
    """Show the window once, the first time a new version starts (not on a brand-new install)."""
    cfg = window.app.config
    last = cfg.get("last_version") or ""
    if last == VERSION:
        return False
    cfg.set("last_version", VERSION)
    if not cfg.accounts:      # a first install gets the welcome screen instead
        return False
    show_whats_new(window)
    return False
