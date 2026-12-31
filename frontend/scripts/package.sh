#!/usr/bin/env bash
# Builds a release of the desktop app and packages it for Linux.
# Output: dist/infrastructure-<version>-linux-x86_64.tar.gz (+ .sha256)
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION=$(grep -m1 '^version' Cargo.toml | cut -d'"' -f2)
NAME="infrastructure-${VERSION}-linux-x86_64"

cargo build --release
rm -rf "dist/${NAME}" && mkdir -p "dist/${NAME}"
cp target/release/infrastructure "dist/${NAME}/"
cp assets/icon/app-icon-256.png "dist/${NAME}/infrastructure.png"
cat > "dist/${NAME}/infrastructure.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=INFRASTRUCTURE
Comment=Homelab control panel
Exec=infrastructure
Icon=infrastructure
Terminal=false
Categories=Utility;
DESK
cat > "dist/${NAME}/README.txt" <<TXT
INFRASTRUCTURE ${VERSION}

Run ./infrastructure. On first start, open Settings and enter the backend URL and token.
To add it to your app menu: copy infrastructure.png to ~/.local/share/icons/hicolor/256x256/apps/,
then copy infrastructure.desktop to ~/.local/share/applications/ and set Exec= to the full path of the binary.
The app checks the backend for newer versions once an hour.
TXT
tar -C dist -czf "dist/${NAME}.tar.gz" "${NAME}"
(cd dist && sha256sum "${NAME}.tar.gz" > "${NAME}.tar.gz.sha256")
echo "built dist/${NAME}.tar.gz"
