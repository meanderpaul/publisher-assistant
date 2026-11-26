#!/bin/sh
# Build snap-publisher_<version>_all.deb into ./dist
set -eu
cd "$(dirname "$0")"
VERSION=$(python3 -c "import snap_publisher; print(snap_publisher.__version__)")
PKG=snap-publisher
ROOT=$(mktemp -d)
trap 'rm -rf "$ROOT"' EXIT

install -d "$ROOT/DEBIAN" "$ROOT/usr/bin" "$ROOT/usr/share/$PKG" \
  "$ROOT/usr/share/applications" "$ROOT/usr/share/metainfo" \
  "$ROOT/usr/share/icons/hicolor/scalable/apps" "$ROOT/usr/share/doc/$PKG"

cp -r snap_publisher "$ROOT/usr/share/$PKG/"
find "$ROOT/usr/share/$PKG" -name __pycache__ -prune -exec rm -rf {} +
install -m 755 bin/snap-publisher "$ROOT/usr/bin/snap-publisher"
install -m 755 bin/snap-publisher-mcp "$ROOT/usr/bin/snap-publisher-mcp"
install -m 644 data/io.github.meanderpaul.SnapPublisher.desktop "$ROOT/usr/share/applications/"
install -m 644 data/io.github.meanderpaul.SnapPublisher.metainfo.xml "$ROOT/usr/share/metainfo/"
install -m 644 data/icons/io.github.meanderpaul.SnapPublisher.svg "$ROOT/usr/share/icons/hicolor/scalable/apps/"
install -m 644 README.md "$ROOT/usr/share/doc/$PKG/"
install -m 644 LICENSE "$ROOT/usr/share/doc/$PKG/copyright"

SIZE=$(du -sk "$ROOT/usr" | cut -f1)
cat > "$ROOT/DEBIAN/control" <<EOF
Package: $PKG
Version: $VERSION
Section: devel
Priority: optional
Architecture: all
Installed-Size: $SIZE
Depends: python3 (>= 3.10), python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1 (>= 1.4)
Recommends: gir1.2-secret-1, python3-pymacaroons, squashfs-tools
Suggests: snapcraft
Maintainer: Meanderpaul <meanderpaul@users.noreply.github.com>
Homepage: https://github.com/meanderpaul/publisher-assistant
Description: Publish apps to the Snap Store without the terminal
 Sign in with Ubuntu One, manage releases and channels, start new
 submissions (build, register, upload, release) and build the full
 store listing page with a live preview.
EOF

mkdir -p dist
dpkg-deb --root-owner-group --build "$ROOT" "dist/${PKG}_${VERSION}_all.deb"
echo "Built dist/${PKG}_${VERSION}_all.deb"
