Name:           dadsfam-mail
Version:        2.1.0
Release:        1%{?dist}
Summary:        All your mailboxes in one place
License:        GPL-3.0-or-later
URL:            https://github.com/DadsFam/dadsfam-mail
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

Requires:       python3 >= 3.13
Requires:       python3-gobject
Requires:       gtk4 >= 4.16
Requires:       libadwaita >= 1.6
Requires:       libsecret
Requires:       webkitgtk6.0
Recommends:     gnome-keyring

%description
DadsFam Mail is a private desktop email app for several mailboxes at once,
with one inbox for all of them. It has big, clearly labelled buttons, search
that looks in all your mail, rules, spam and scam checks, Undo, sending later
and reminders. Passwords live in the desktop's keyring.

%prep
%autosetup

%build

%install
mkdir -p %{buildroot}%{_datadir}/%{name} %{buildroot}%{_bindir} \
  %{buildroot}%{_datadir}/applications %{buildroot}%{_datadir}/icons/hicolor/scalable/apps \
  %{buildroot}%{_metainfodir}
cp -r dadsfam_mail %{buildroot}%{_datadir}/%{name}/
find %{buildroot}%{_datadir}/%{name} -name __pycache__ -prune -exec rm -rf {} +
# Nobody may write in that folder later, so Python would prepare every file again at each start. This does it once, for
# Fedora's own Python and, when they are here, the ones of older versions.
for py in python3 python3.14 python3.13; do
  command -v $py >/dev/null && $py -m compileall -q --invalidation-mode checked-hash -s %{buildroot} -p / %{buildroot}%{_datadir}/%{name}
done
sed "s|@APPDIR@|%{_datadir}/%{name}|" data/dadsfam-mail > %{buildroot}%{_bindir}/dadsfam-mail
chmod 755 %{buildroot}%{_bindir}/dadsfam-mail
install -m 644 data/za.co.dadsfam.Mail.desktop %{buildroot}%{_datadir}/applications/
install -m 644 dadsfam_mail/resources/za.co.dadsfam.Mail.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/
install -m 644 data/za.co.dadsfam.Mail.metainfo.xml %{buildroot}%{_metainfodir}/

%files
%license LICENSE
%{_bindir}/dadsfam-mail
%{_datadir}/%{name}
%{_datadir}/applications/za.co.dadsfam.Mail.desktop
%{_datadir}/icons/hicolor/scalable/apps/za.co.dadsfam.Mail.svg
%{_metainfodir}/za.co.dadsfam.Mail.metainfo.xml

%changelog
* Sun Dec 20 2026 DadsFam - 2.1.0-1
- Windows: the graphics card is tried in a small hidden test first and only used when the test went well; otherwise the
  next way (OpenGL or Vulkan) or the safe way, remembered for each graphics card, driver and version; OpenGL first on AMD
- Windows: a crash while the window is made is noticed too, and the next start draws another way
- Windows: where fast drawing already worked (also in 2.0.0), that way is kept without the test, also after updates
- A small crash log (crash.log in the settings folder) without mail text or addresses
- Attachments: names ending in dots and spaces, long names and more kinds of programs can't hide a program
- Links that hide part of their address are pointed out; faked trusted senders don't get their pictures shown
- A picture's type can't add to the page any more; one picture asked for again and again can't fill the memory
- Mail full of unfinished tags or odd style sheets no longer freezes the app
- Sending: an unknown certificate on another port gets no password; shared rules only from the app itself
- Looking up servers and DadsFam Shield: secure addresses only
- Pictures on Linux are never fetched from the house network, also by names like fritz.box or localhost.

* Wed Dec 16 2026 DadsFam - 2.0.0-1
- New look: one main colour for the whole app (light, dark and high contrast), own icons, every button with its word
- New mail engine: moving, deleting and marking happen at once and are kept until the server has them; new mail shows up
  as it arrives (IMAP IDLE); each mailbox has its own connections, so a slow check never holds up reading
- Outbox: every message is kept on the computer until the server took it and is never sent twice by itself; stop it, send it now or send it later
- Undo for moving, deleting, archiving and junk; reminders; conversations; answers to invitations; Unsubscribe
- Search in all mail, also inside messages, on this computer and on the server
- Writing: names appear while typing, wrong addresses and forgotten files are pointed out, photos made lighter, saved replies,
  signatures with a logo, extra addresses; replies and forwards keep the look of the original
- Reading: newsletters are drawn the way they were made on Windows too; pages in mail can't open the web browser by themselves;
  forged "verified" marks no longer count
- Settings with one search box, quiet time, and a setting for email addresses on web pages
- A damaged settings file is replaced by the last good copy
- Needs Python 3.13 or newer; starts faster, because its files come prepared

* Tue Dec 15 2026 DadsFam - 1.7.0-1
- Bring mailboxes, rules (filters) and signatures over from Evolution
- One-click updates on Windows
- New rule options: header lines, isn't / doesn't start or end with, all these words,
  sender or recipient, no attachment, every message, and copy to folder

* Tue Dec 15 2026 DadsFam - 1.6.0-1
- Bigger, clearer main menu with Check for updates
- Preferences is now Settings: opens big, with search and page names along the top
- Search box always above the mail list; Check mail button; chips on their own row
- Reader buttons show the word under the picture; less-used ones move into More
- Moving logo on the welcome page, the sidebar and when no message is open

* Mon Dec 14 2026 DadsFam - 1.5.1-1
- One-click updates from DadsFam Mail's GitHub page, checked against the release checksums before installing
- New DadsFam Mail logo
- Free and open source under GPL-3.0-or-later

* Mon Dec 14 2026 DadsFam - 1.5.0-1
- Same rules on every computer: rules and blocked senders are kept in a hidden "DadsFam Mail Settings" folder in the mailbox and merged on every computer that has the mailbox (newest change wins, deletions travel, strict checks on what is read)
- Only rules and blocked senders are shared; passwords, sign-ins and the Shield link never leave the computer
- Folders under "More folders" are made only when shown: the main window opens about three times faster with many folders
- Preferences builds each page when it is first shown: it opens in under a tenth of a second
* Sun Dec 13 2026 DadsFam - 1.4.9-1
- Windows: right-click menus on folders and mailboxes work again (newer PyGObject returns translate_coordinates as (x, y))
- Windows: the tray tooltip is updated from a helper thread, so marking mail read no longer freezes the window
- Windows safe drawing: square window edges with no outer shadow, about a fifth faster per frame
- Windows fast drawing: no black frame around windows (no see-through window edges)

* Sun Dec 13 2026 DadsFam - 1.4.8-1
- Windows: once fast drawing has crashed on a computer the app stays on safe drawing there, also after updates (1.4.7's retry crashed again); picking Fast still tries again
- Safe drawing skips rounded row corners, soft shadows and fades: the whole window draws about 3x faster with the processor
- Message rows: light letter avatars and chips/icons made only when a row shows them; 200 rows are made about 3.7x faster
- Move menu reads the folder list when it opens, not on every click in the list

* Sun Dec 13 2026 DadsFam - 1.4.7-1
- Windows: one unexpected close no longer keeps the app on slow processor drawing; the graphics card is tried again with each new version and a day after a single close
- Message list rows are really reused now (GTK clears a row before it reports it gone, so none came back before); folder switches no longer build 90-134 new rows and old rows no longer pile up
- List positions worked out from the rows, not item by item; the window opens before the list fills
- Emails whose headers hold raw non-English letters (like an attachment name) are no longer left out of the list

* Sun Dec 13 2026 DadsFam - 1.4.6-1
- Links and files that the default program won't open: every way is tried quietly (default browser directly, other browsers), then the address is shown with a Copy button; no raw "Application not found" box on Windows
- Smoother: message list rows reused, pictures decoded off the main thread, garbage collector frozen after start
- Moments the window is held up for over 0.35 s are written to the log with where they happened

* Sun Dec 13 2026 DadsFam - 1.4.5-1
- Windows message view: words always drawn in dark ink on the white page (they were white in dark mode); font-size:0 column layouts keep their words
- Windows: links, saved messages and attachments open through Windows itself, so any default browser works
- Windows: a crash or freeze while drawing fast switches to safe drawing with a notice; crash details go to the log

* Sun Dec 13 2026 DadsFam - 1.4.4-1
- Text size: Ctrl +/-/0 and Ctrl+mouse wheel in every window, 80-200%, remembered
- Windows starts at 11 pt and follows the display scale

* Sun Dec 13 2026 DadsFam - 1.4.3-1
- Windows: draws with the graphics card (Vulkan with Direct Composition), with automatic fallback to safe drawing after a crash
- Preferences Drawing row shows what is drawing the window; lighter look for software drawing on Windows

* Sun Dec 13 2026 DadsFam - 1.4.2-1
- Save button and Ctrl+S in the separate message window (double-click a message)
- On/off buttons (Important, Read receipt, Spell check, Cc and Bcc, Bold...) turn blue with a tick when on

* Sat Dec 12 2026 DadsFam - 1.4.1-1
- Save an email as PDF or .eml: Save button, right-click, Ctrl+S; several at once; never overwrites
- Rules choose the mailbox for you (message's own, current view, last rule) and follow the folder picked
- Fix: message list width reset after restart when the window opens full screen
- Fix: HTML-only mail no longer shows as empty in saved PDFs and quoted replies

* Sat Dec 12 2026 DadsFam - 1.4.0-1
- Appearance page: theme, colour, text size, compact list, reading pane, button style
- Remembers pane widths, window size and position after a restart
- New mailbox list: account cards with unread counts, favourites, More folders, Find a folder
- Toolbar stays on one line; extra buttons move into More; nothing cut off on small screens
- Faster big newsletters on Windows; web engine warmed up on Linux
- Verified-sender tag, risky attachment guard, warning for trick links

* Sat Dec 12 2026 DadsFam - 1.3.4-1
- Much faster with big mailboxes: lists and folders update only what changed
- Rules: searchable folder picker with recent folders and the mailbox shown
- Simpler Gmail and Outlook setup, with Load the file Google gave me
- Preferences, sidebar and rules update straight away when a mailbox is added or removed

* Sat Dec 12 2026 DadsFam - 1.3.3-1
- Gmail uses Sign in with Google (2-Step Verification) by default, with setup in the app
- Passwords are never sent over an unencrypted connection
- Your own server's accepted certificate is remembered; a change is refused
- Google sign-in secret kept in the encrypted keyring; Preferences shows a Security page

* Sat Dec 12 2026 DadsFam - 1.3.2-1
- Read and unread show on the list straight away

* Sat Dec 12 2026 DadsFam - 1.3.1-1
- Sending signs in properly on cPanel servers, finds working outgoing settings by itself
- Clear explanation with the server's own words when sending fails
- Stray commas in To no longer cause trouble

* Sat Dec 12 2026 DadsFam - 1.3.0-1
- One-click DadsFam Shield link: approve in the browser on your website
- Writing window with big labelled buttons: Send, Attach files, Add a picture,
  Save draft, Discard, Cc and Bcc, Important, Read receipt, Spell check,
  Signature, Mailbox settings; labelled formatting buttons
- Pictures inside the message (sent inline), Important and read receipts,
  automatic draft saving without duplicate drafts, attachment size warning
- Unread mail stands out (NEW label, tint, blue edge, bold)
- Every remaining icon-only button now has a word on it
- Restarts itself into a new version after an update

* Sat Dec 12 2026 DadsFam - 1.2.0-1
- Spam and scam checks linked to DadsFam Shield (your website's Brain), own filter,
  sender checks; sure spam moves to Junk with Undo
- Big labelled buttons that wrap on narrow windows
- Rules wizard: several conditions and actions, preview before saving
- Double-click opens a message in its own window
- Folder column can be dragged wider; cleaner previews; order tables fit

* Sat Dec 12 2026 DadsFam - 1.1.0-1
- Conversations, formatting toolbar, rules, block sender, report spam,
  pick several, quick buttons, filters, drag to folder, print, show original

* Fri Dec 11 2026 DadsFam - 1.0.0-1
- First release
