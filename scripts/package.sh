#!/usr/bin/env bash
# Produces out/game-music-ripper.zip, installable via Decky's "Install Plugin from ZIP".
# Works on SteamOS without Node: if no JS toolchain is found, the prebuilt dist/index.js is reused.
set -euo pipefail
cd "$(dirname "$0")/.."

if command -v pnpm >/dev/null 2>&1; then
  pnpm install
  pnpm build
elif command -v npm >/dev/null 2>&1; then
  # @decky/rollup pins older rollup plugins; npm's strict peer check rejects that.
  npm install --legacy-peer-deps
  npm run build
elif [ -f dist/index.js ]; then
  echo "No pnpm/npm found; using the prebuilt dist/index.js (fine unless you edited src/)."
else
  echo "dist/index.js is missing and no Node toolchain is installed."
  echo "Either use the prebuilt game-music-ripper.zip, or install Node (e.g. via distrobox/nix) and re-run."
  exit 1
fi

# Zip with Python so this works without the 'zip' package (not on SteamOS by default).
python3 - <<'PY'
import os, zipfile
name = "Game Music Ripper"
items = ["dist/index.js", "main.py", "plugin.json", "package.json", "README.md", "LICENSE"]
os.makedirs("out", exist_ok=True)
with zipfile.ZipFile("out/game-music-ripper.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for f in items:
        z.write(f, f"{name}/{f}")
    for root, _, files in os.walk("py_modules/discrip"):
        if "__pycache__" in root:
            continue
        for f in files:
            p = os.path.join(root, f)
            z.write(p, f"{name}/{p}")
    for root, _, files in os.walk("profiles"):
        for f in files:
            if f.endswith(".json"):
                p = os.path.join(root, f)
                z.write(p, f"{name}/{p}")
    z.writestr(f"{name}/bin/", "")
    for f in os.listdir("bin"):
        if f != ".gitkeep":
            z.write(os.path.join("bin", f), f"{name}/bin/{f}")
print("Built out/game-music-ripper.zip")
PY
