#!/bin/bash
# Makes every file of a release: source, Fedora, Arch, Windows, SHA256SUMS and the notes.
#   packaging/build-all.sh <output folder> <unpacked Windows installer of the last release> [options for windows/restage.py]
# Needs (Fedora names): git rpm-build zstd python3 python3.14 mingw64-gcc mingw64-binutils mingw64-nsis
set -euo pipefail
TOP="$(cd "$(dirname "$0")/.." && pwd)"; OUT="$(realpath -m "$1")"; OLDWIN="$(realpath "$2")"; shift 2
V="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$TOP/dadsfam_mail/__init__.py")"; N="dadsfam-mail-$V"
for f in packaging/dadsfam-mail.spec packaging/aur/PKGBUILD data/za.co.dadsfam.Mail.metainfo.xml windows/launcher/launcher.rc; do
  grep -qF "$V" "$TOP/$f" || { echo "$f isn't at version $V"; exit 1; }
done
[ -f "$TOP/packaging/release-notes/$V.md" ] || { echo "packaging/release-notes/$V.md is missing"; exit 1; }
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
mkdir -p "$OUT" "$WORK/$N" "$WORK/rpm/SOURCES"

# the source: what git knows or would add, so nothing that was left lying around
cd "$TOP"
git -c safe.directory='*' ls-files -coz --exclude-standard | while IFS= read -r -d '' f; do [ ! -f "$f" ] || printf '%s\0' "$f"; done > "$WORK/list"
xargs -0 cp --parents -t "$WORK/$N" < "$WORK/list"
tar -C "$WORK" --owner=0 --group=0 --numeric-owner --sort=name -czf "$OUT/$N.tar.gz" "$N"

cp "$OUT/$N.tar.gz" "$WORK/rpm/SOURCES/"
rpmbuild -bb --quiet --define "_topdir $WORK/rpm" --define "dist .fc" --define "_buildhost localhost" "$WORK/$N/packaging/dadsfam-mail.spec" > "$WORK/rpm.log" 2>&1 \
  || { tail -40 "$WORK/rpm.log"; exit 1; }
cp "$WORK"/rpm/RPMS/noarch/*.rpm "$OUT/"
python3 "$WORK/$N/packaging/arch/build_pkg.py" "$WORK/$N" "$OUT"
bash "$WORK/$N/windows/build.sh" "$OLDWIN" "$OUT" "$@"

cp "$TOP/packaging/release-notes/$V.md" "$OUT/notes.md"
cd "$OUT" && sha256sum "$N-1-any.pkg.tar.zst" "$N-1.fc.noarch.rpm" "$N.tar.gz" "DadsFam-Mail-Setup-$V.exe" > SHA256SUMS && cat SHA256SUMS
echo "For packaging/aur (PKGBUILD and .SRCINFO): $(sha256sum "$N.tar.gz" | cut -d' ' -f1)"
