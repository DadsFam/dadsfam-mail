#!/bin/bash
# DadsFam Mail – installs for your user only (no system files touched except the packages dnf adds).
set -e
cd "$(dirname "$0")"
NEED=""
for p in python3-gobject gtk4 libadwaita webkitgtk6.0 libsecret; do
  rpm -q "$p" >/dev/null 2>&1 || NEED="$NEED $p"
done
if [ -n "$NEED" ]; then
  echo "Installing what DadsFam Mail needs:$NEED"
  sudo dnf install -y $NEED
fi
APPDIR="$HOME/.local/share/dadsfam-mail/app"
rm -rf "$APPDIR"; mkdir -p "$APPDIR" "$HOME/.local/bin" "$HOME/.local/share/applications" \
  "$HOME/.local/share/icons/hicolor/scalable/apps" "$HOME/.local/share/metainfo"
cp -r dadsfam_mail "$APPDIR/"
sed "s|@APPDIR@|$APPDIR|" data/dadsfam-mail > "$HOME/.local/bin/dadsfam-mail"
chmod 755 "$HOME/.local/bin/dadsfam-mail"
sed "s|^Exec=dadsfam-mail|Exec=$HOME/.local/bin/dadsfam-mail|" data/za.co.dadsfam.Mail.desktop \
  > "$HOME/.local/share/applications/za.co.dadsfam.Mail.desktop"
cp dadsfam_mail/resources/za.co.dadsfam.Mail.svg "$HOME/.local/share/icons/hicolor/scalable/apps/"
cp data/za.co.dadsfam.Mail.metainfo.xml "$HOME/.local/share/metainfo/"
update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
echo
echo "Done. Open DadsFam Mail from your Activities (press the Super key and type DadsFam)."
