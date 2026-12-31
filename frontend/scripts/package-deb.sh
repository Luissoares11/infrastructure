#!/usr/bin/env bash
# Builds a Debian/Ubuntu package (.deb) of the desktop app.
# Installing it (sudo apt install ./file.deb) puts the app in the menu with its icon.
# Output: dist/infrastructure_<version>_<arch>.deb (+ .sha256)
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION=$(grep -m1 '^version' Cargo.toml | cut -d'"' -f2)
ARCH=$(dpkg --print-architecture)
PKG="infrastructure_${VERSION}_${ARCH}"
STAGE="dist/deb-root"
ROOT="$(pwd)"

cargo build --release
rm -rf "$STAGE" && mkdir -p "$STAGE/DEBIAN"

install -Dm755 target/release/infrastructure "$STAGE/usr/bin/infrastructure"
install -Dm644 assets/icon/app-icon.png "$STAGE/usr/share/icons/hicolor/512x512/apps/infrastructure.png"
install -Dm644 assets/icon/app-icon-256.png "$STAGE/usr/share/icons/hicolor/256x256/apps/infrastructure.png"
DESKTOP_FILE=$(mktemp)
cat > "$DESKTOP_FILE" <<'DESK'
[Desktop Entry]
Type=Application
Name=INFRASTRUCTURE
Comment=Homelab control panel
Exec=infrastructure
Icon=infrastructure
Terminal=false
Categories=Utility;
DESK
install -Dm644 "$DESKTOP_FILE" "$STAGE/usr/share/applications/infrastructure.desktop"
rm -f "$DESKTOP_FILE"

# Work out the runtime library packages the binary needs (dpkg-shlibdeps reads debian/control).
TMP=$(mktemp -d)
mkdir "$TMP/debian"
printf 'Source: infrastructure\n\nPackage: infrastructure\nArchitecture: any\nDescription: INFRASTRUCTURE desktop app\n' > "$TMP/debian/control"
DEPS=$(cd "$TMP" && dpkg-shlibdeps -O -e"$ROOT/$STAGE/usr/bin/infrastructure" | sed -n 's/^shlibs:Depends=//p')
rm -rf "$TMP"

cat > "$STAGE/DEBIAN/control" <<CTRL
Package: infrastructure
Version: ${VERSION}
Section: utils
Priority: optional
Architecture: ${ARCH}
Maintainer: Homelab <homelab@localhost>
Depends: ${DEPS}
Description: INFRASTRUCTURE desktop app
 Control panel for the homelab: machine status, power actions and Docker containers,
 with the backend running on the Raspberry Pi.
CTRL

dpkg-deb --root-owner-group --build "$STAGE" "dist/${PKG}.deb"
(cd dist && sha256sum "${PKG}.deb" > "${PKG}.deb.sha256")
echo "built dist/${PKG}.deb"
