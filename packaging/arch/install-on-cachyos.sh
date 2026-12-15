#!/bin/bash
# DadsFam Mail for CachyOS (and other Arch Linux), on KDE Plasma or XFCE.
# Run it as yourself (not with sudo):   bash install-on-cachyos.sh
# It asks for your computer password once, when it installs.
set -e
cd "$(dirname "$0")"

if [ "$(id -u)" = 0 ]; then
  echo "Please run this as yourself, without sudo:  bash install-on-cachyos.sh"
  exit 1
fi

# Some browsers save downloads with ".bin" or " (1)" added: give the package its proper name back.
for f in dadsfam-mail-*-any.pkg.tar.zst?* dadsfam-mail-*-any.pkg.tar*.bin; do
  [ -e "$f" ] || continue
  good=$(printf '%s' "$f" | sed -E 's/\.bin$//; s/ \([0-9]+\)//; s/(\.pkg\.tar)(\.zst)?.*$/\1.zst/')
  [ "$f" != "$good" ] && [ ! -e "$good" ] && mv "$f" "$good"
done
PKG=$(ls dadsfam-mail-*-any.pkg.tar.zst 2>/dev/null | sort -V | tail -1)
if [ -z "$PKG" ]; then
  echo "I can't find the dadsfam-mail-...pkg.tar.zst file. Keep it in the same folder as this script."
  exit 1
fi

DESK="${XDG_CURRENT_DESKTOP:-}${DESKTOP_SESSION:-}"
case "${DESK^^}" in
  *KDE*|*PLASMA*) KIND=kde ;;
  *XFCE*)         KIND=xfce ;;
  *)              KIND=other ;;
esac

EXTRA="hunspell-en_gb"
case $KIND in
  kde)   EXTRA="$EXTRA kwallet" ;;
  *)     EXTRA="$EXTRA gnome-keyring" ;;
esac

echo
echo "=== Installing DadsFam Mail ($PKG) ==="
echo "Your computer brings itself up to date first, the normal CachyOS way. This can take a few minutes."
echo
sudo pacman -Syu --needed --noconfirm python python-gobject gtk4 libadwaita webkitgtk-6.0 libsecret \
  hicolor-icon-theme $EXTRA
sudo pacman -U --noconfirm "./$PKG"

# The keyring keeps mailbox passwords encrypted. Make sure one is there.
has_secrets() {
  dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
    org.freedesktop.DBus.ListNames 2>/dev/null | grep -q '"org.freedesktop.secrets"' && return 0
  dbus-send --session --print-reply --dest=org.freedesktop.DBus /org/freedesktop/DBus \
    org.freedesktop.DBus.ListActivatableNames 2>/dev/null | grep -q '"org.freedesktop.secrets"'
}

RESTART=no
if [ $KIND = kde ]; then
  if ! has_secrets; then
    # KDE Wallet can do the job; this switch lets other apps (like DadsFam Mail) use it.
    if command -v kwriteconfig6 >/dev/null; then
      kwriteconfig6 --file kwalletrc --group org.freedesktop.secrets --key apiEnabled true
    fi
    RESTART=yes
  fi
elif [ $KIND = xfce ]; then
  # Start the keyring with XFCE so it unlocks with your login password.
  xfconf-query -c xfce4-session -p /compat/LaunchGNOME -n -t bool -s true 2>/dev/null || true
  RESTART=yes
fi

update-desktop-database -q ~/.local/share/applications 2>/dev/null || true

echo
echo "=== Done: DadsFam Mail $(pacman -Q dadsfam-mail | cut -d' ' -f2) is installed ==="
if [ $RESTART = yes ]; then
  echo "Restart the computer once, so the password keyring starts with your login."
fi
echo "Then open DadsFam Mail from the applications menu (Internet > DadsFam Mail)."
echo "If a window asks to set up a wallet or keyring the first time, use the same password"
echo "as for logging in to the computer."
