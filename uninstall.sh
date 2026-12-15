#!/bin/bash
# Removes the app. Your mail stays on your mail servers. Add --all to also remove settings and the local mail copy.
pkill -f "dadsfam_mail.app" 2>/dev/null || true
rm -rf "$HOME/.local/share/dadsfam-mail/app" "$HOME/.local/bin/dadsfam-mail" \
  "$HOME/.local/share/applications/za.co.dadsfam.Mail.desktop" \
  "$HOME/.local/share/icons/hicolor/scalable/apps/za.co.dadsfam.Mail.svg" \
  "$HOME/.local/share/metainfo/za.co.dadsfam.Mail.metainfo.xml" \
  "$HOME/.config/autostart/za.co.dadsfam.Mail.desktop"
if [ "$1" = "--all" ]; then
  rm -rf "$HOME/.config/dadsfam-mail" "$HOME/.local/share/dadsfam-mail" "$HOME/.cache/dadsfam-mail"
  secret-tool clear xdg:schema za.co.dadsfam.Mail 2>/dev/null || true
  echo "Removed the app, its settings and its saved passwords."
else
  echo "Removed the app. Your settings are kept in case you install it again."
fi
