#!/usr/bin/env bash
# Installs the prebuilt vgmstream command-line decoder to ~/.local/bin (no sudo needed).
# Run once from Desktop Mode (Konsole) on the Steam Deck.
set -euo pipefail
DEST="${1:-$HOME/.local/bin}"

# The static Linux CLI is published by the vgmstream-releases repo (this is what
# vgmstream.org links to). The main repo's numbered releases don't always carry it.
URLS=(
  "https://github.com/vgmstream/vgmstream-releases/releases/download/nightly/vgmstream-linux-cli.tar.gz"
  "https://github.com/vgmstream/vgmstream/releases/latest/download/vgmstream-linux-cli.tar.gz"
  "https://github.com/vgmstream/vgmstream/releases/latest/download/vgmstream-linux-cli.zip"
)

mkdir -p "$DEST"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT

ok=""
for url in "${URLS[@]}"; do
  echo "Trying $url"
  if curl -fsSL --retry 2 -o "$TMP/vgm.archive" "$url"; then ok=1; break; fi
done
[ -n "$ok" ] || { echo "Could not download vgmstream. Get vgmstream-cli from https://vgmstream.org and copy it to $DEST"; exit 1; }

# Extract with Python (always present on SteamOS) so .tar.gz and .zip both work.
python3 - "$TMP/vgm.archive" "$TMP/x" <<'PY'
import sys, tarfile, zipfile
src, dst = sys.argv[1], sys.argv[2]
if zipfile.is_zipfile(src):
    zipfile.ZipFile(src).extractall(dst)
else:
    with tarfile.open(src) as t:
        t.extractall(dst, filter="data") if hasattr(tarfile, "data_filter") else t.extractall(dst)
PY

BIN="$(find "$TMP/x" -type f -name 'vgmstream-cli' | head -n1)"
[ -n "$BIN" ] || { echo "Archive did not contain vgmstream-cli"; exit 1; }
install -m 755 "$BIN" "$DEST/vgmstream-cli"

# -h exits non-zero by design, so check the output text instead of the exit code
VER="$("$DEST/vgmstream-cli" -h 2>&1 || true)"
if [[ "$VER" == *"vgmstream CLI decoder"* ]]; then
  echo "Installed: $DEST/vgmstream-cli"
else
  echo "Installed, but the binary did not run; check $DEST/vgmstream-cli"
fi
