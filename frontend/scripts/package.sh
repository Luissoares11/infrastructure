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
cat > "dist/${NAME}/README.txt" <<TXT
INFRASTRUCTURE ${VERSION}

Run ./infrastructure. On first start, open Settings and enter the backend URL and token.
The app checks the backend for newer versions once an hour.
TXT
tar -C dist -czf "dist/${NAME}.tar.gz" "${NAME}"
(cd dist && sha256sum "${NAME}.tar.gz" > "${NAME}.tar.gz.sha256")
echo "built dist/${NAME}.tar.gz"
