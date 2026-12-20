<p align="center"><img src="assets/logo-animated.svg" alt="DadsFam Mail logo" width="128"></p>
<p align="center"><img src="assets/banner.png" alt="DadsFam Mail" width="800"></p>

# DadsFam Mail

A fast, private email app for Linux and Windows that puts all your mailboxes in one place.
Free and open source, with no ads, no tracking and no account of ours to sign up for.

## What it does

- **One inbox for every mailbox**: Gmail, Outlook and Microsoft 365, or any IMAP mailbox (cPanel, Zoho, your own domain).
- **Big, clearly labelled buttons**: made to be easy for everyone, not just computer people. Settings has a search, so any setting is a word away.
- **No waiting for the mail server**: moving, deleting and marking happen at once, and new mail shows up as it arrives.
- **An Outbox you can count on**: stop a message just after you sent it, send it later, or write without internet.
- **Undo** for deleting, moving, archiving and junk.
- **Search in all your mail**, also inside messages: `from:thandi`, `has:file`, `newer:7d`.
- **Conversations, reminders, answers to invitations**, saved replies, and signatures with a logo.
- **Rules and blocked senders** that sort your mail for you, and follow you to your other computers through your own mailbox.
- **Spam and scam checks** on new mail, and an Unsubscribe button for newsletters.
- **Save any email** as a PDF or an .eml file (Ctrl+S), or print it.
- **Light and dark looks**, your own main colour, text size and a layout that remembers itself.
- **Moving from Evolution?** One button brings your mailboxes, rules and signatures over.
- **One-click updates** on Fedora, Arch-based Linux and Windows.

## Install

Download the file for your computer from the [newest release](https://github.com/DadsFam/dadsfam-mail/releases/latest).

**Fedora**

```
sudo dnf install ./dadsfam-mail-*.fc.noarch.rpm
```

**CachyOS, Arch, Manjaro, EndeavourOS**

```
sudo pacman -U dadsfam-mail-*-any.pkg.tar.zst
```

On KDE Plasma your passwords go in KDE Wallet. On XFCE and other desktops, also install `gnome-keyring`.

**Windows 10 and 11**

Run `DadsFam-Mail-Setup-<version>.exe`. It installs for your Windows account only, with no administrator password. It isn't code-signed yet, so SmartScreen may ask: choose **More info**, then **Run anyway**.

Check a download against the release's `SHA256SUMS` file with `sha256sum -c SHA256SUMS --ignore-missing`.

## Updates

Once a day DadsFam Mail asks this GitHub page which version is newest. When there's a new one, a bar above your mail says so. Press **Update**, type your password, and it's installed.

Before anything is installed, the app makes sure that:

1. the file comes from this exact project, over HTTPS, and only from GitHub's own download servers;
2. it's newer than what you have (never an older version);
3. its SHA-256 matches the release's `SHA256SUMS`;
4. the package (or Windows installer) itself says it is DadsFam Mail at exactly that version.

Your system's own installer (`dnf` or `pacman`) then installs it, behind your system's own password window.
On Windows the file is DadsFam Mail's own installer: after the same checks (the installer must say inside itself that it is DadsFam Mail at exactly that version), you press **Install and restart** and it updates the app for your Windows account only.
Nothing about you or your mail is sent. You can switch the daily check off in Settings > Updates.

## Your privacy and safety

- Passwords live in your system's keyring (GNOME Keyring, KDE Wallet or Windows Credential Manager), never in a file.
- Gmail and Outlook use their official sign-in (OAuth with PKCE). You use your own Google or Microsoft sign-in app, so no shared key is built in.
- Your mail goes straight between your computer and your mail provider. When you add a mailbox, DadsFam Mail finds its servers by itself: it asks your computer's own name lookup (DNS) who looks after mail for the part after the @, asks your mail provider's own setup page (which gets your address, the way Thunderbird does it), and looks the part after the @ up in Mozilla's public list of mail servers. All over secure connections.
- Emails are shown with scripts off and pictures from the internet blocked until you allow them, so senders can't track when you read their mail.
- Links that pretend to go somewhere else are flagged, and risky attachments get a warning before they open.
- Settings and the local mail copy are readable only by you.
- On Windows the graphics card is tried in a small hidden test before the window uses it, so a graphics driver that crashes can't take the app down. Where the app has already drawn fast without trouble, it keeps that way without the test. **Settings, Look** says what draws the window.
- If the app ever closes unexpectedly, `crash.log` in the settings folder keeps the technical details. It never holds your mail or addresses, and it isn't sent anywhere.

Found a security problem? See [SECURITY.md](SECURITY.md).

## Build it yourself

Needs Python 3.13+, GTK 4.16+, libadwaita 1.6+, WebKitGTK 6 and libsecret. (On Windows there's no WebKitGTK: the app draws mail itself.)

- **Run from source (Fedora):** `./install.sh` installs for your user only; `./uninstall.sh` removes it.
- **All packages at once:** `packaging/build-all.sh <output folder> <unpacked Windows installer of the last release>`. It says at the top what it needs.
- **Fedora RPM:** `packaging/dadsfam-mail.spec`
- **Arch package:** `python3 packaging/arch/build_pkg.py <source folder> <output folder>`, or `packaging/aur/PKGBUILD`
- **Windows:** `windows/build.sh` makes the installer with NSIS. `windows/solve.py`, `fetch.py` and `assemble.py` gather Python and GTK from conda-forge from scratch.
- **Icons:** drawn in `art/glyphs.py`; `python3 tools/make_icons.py` writes them out.

### Tests

They need nothing from your own mail: the mail server is a pretend one, and the app runs off screen in a throwaway home folder.
`tests/gui_*.py` each try a part of the app; `gui_hands.py` does it with a real pointer and a real keyboard, typing and dragging like a person,
`gui_shown.py` looks whether every mail is really on the screen, also on a desktop that tells programs little (`bare`, `zero`),
and `gui_every.py` presses the buttons and menu lines by the words on them, and checks that each does what it says (parts `window`, `rows`, `reading`).

```
python3 -m unittest tests.test_engine tests.test_mime tests.test_spam tests.test_config tests.test_writing tests.test_htmlview tests.test_single tests.test_drawing tests.test_safety
tests/run-gui.sh tests/gui_main.py
tests/run-gui.sh tests/gui_hands.py
tests/run-gui.sh tests/gui_shown.py bare
tests/run-gui.sh tests/gui_every.py reading
tests/wine/run.sh <installed Windows app> 240 tests/gui_windows.py
tests/wine/twice.sh <installed Windows app>
tests/wine/drawing.sh <installed Windows app>
```

`tests/wine/drawing.sh` makes the graphics card test crash, hang or say it worked, and ends the app hard the way a graphics driver would: whatever happens, the main window has to open. It also checks that where 2.0.0 drew fast without a crash, 2.1.0 keeps 2.0.0's way without a test.

## Licence

DadsFam Mail is free software under the [GNU General Public License v3.0 or later](LICENSE).
