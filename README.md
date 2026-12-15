<p align="center"><img src="assets/logo-animated.svg" alt="DadsFam Mail logo" width="128"></p>
<p align="center"><img src="assets/banner.png" alt="DadsFam Mail" width="800"></p>

# DadsFam Mail

A fast, private email app for Linux and Windows that puts all your mailboxes in one place.
Free and open source, with no ads, no tracking and no account of ours to sign up for.

## What it does

- **One inbox for every mailbox**: Gmail, Outlook and Microsoft 365, or any IMAP mailbox (cPanel, Zoho, your own domain).
- **Rules and blocked senders** that sort your mail for you, and follow you to your other computers through your own mailbox.
- **Spam and scam checks** on new mail, with Undo.
- **Big, clearly labelled buttons and a simple menu**: made to be easy for everyone, not just computer people. Settings has a search, so any setting is a word away.
- **Save any email** as a PDF or an .eml file (Ctrl+S).
- **Light and dark looks**, colours, text size and a layout that remembers itself.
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
Nothing about you or your mail is sent. You can switch the daily check off in Settings > General.

## Your privacy and safety

- Passwords live in your system's keyring (GNOME Keyring, KDE Wallet or Windows Credential Manager), never in a file.
- Gmail and Outlook use their official sign-in (OAuth with PKCE). You use your own Google or Microsoft sign-in app, so no shared key is built in.
- Emails are shown with scripts off and pictures from the internet blocked until you allow them, so senders can't track when you read their mail.
- Links that pretend to go somewhere else are flagged, and risky attachments get a warning before they open.
- Settings and the local mail copy are readable only by you.

Found a security problem? See [SECURITY.md](SECURITY.md).

## Build it yourself

Needs Python 3.10+, GTK 4, libadwaita, WebKitGTK 6 and libsecret.

- **Run from source (Fedora):** `./install.sh` installs for your user only; `./uninstall.sh` removes it.
- **Fedora RPM:** `packaging/dadsfam-mail.spec`
- **Arch package:** `python3 packaging/arch/build_pkg.py <source folder> <output folder>`
- **Windows:** the scripts in `windows/` build a self-contained installer with NSIS.

## Licence

DadsFam Mail is free software under the [GNU General Public License v3.0 or later](LICENSE).
