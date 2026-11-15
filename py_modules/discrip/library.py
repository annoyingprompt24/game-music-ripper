"""Finds the EmuDeck ROM library and lists disc-based games in it."""
from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass, asdict
from typing import Dict, List, Optional

from .cuesheet import referenced_files

DISC_EXTS = {".cue", ".gdi", ".chd", ".iso", ".cso", ".gcm", ".rvz", ".gcz", ".wia", ".wbfs", ".bin"}

# EmuDeck roms/ folder -> friendly name. Any other folder containing disc images is still scanned.
SYSTEMS: Dict[str, str] = {
    "psx": "PlayStation", "ps2": "PlayStation 2", "psp": "PSP", "ps3": "PlayStation 3",
    "saturn": "Saturn", "segacd": "Sega CD", "megacd": "Mega-CD", "dreamcast": "Dreamcast",
    "gc": "GameCube", "wii": "Wii", "pcenginecd": "PC Engine CD", "tg-cd": "TurboGrafx-CD",
    "3do": "3DO", "neogeocd": "Neo Geo CD", "pcfx": "PC-FX", "amigacd32": "Amiga CD32",
    "cdimono1": "CD-i", "xbox": "Xbox",
}
SKIP_DIRS = {"media", "images", "videos", "manuals", "downloaded_media", "screenshots"}
SETTINGS_FILES = (
    (".config", "EmuDeck", "settings.sh"),
    ("emudeck", "settings.sh"),
)


@dataclass
class Game:
    system: str
    system_name: str
    name: str
    path: str  # image file, or a folder for PS3 folder-format games
    size: int

    def to_dict(self):
        return asdict(self)


def _read_setting(home: str, key: str) -> Optional[str]:
    for parts in SETTINGS_FILES:
        cfg = os.path.join(home, *parts)
        try:
            with open(cfg, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(rf'\s*(?:export\s+)?{key}\s*=\s*["\']?([^"\'\n#]+)', line)
                    if m:
                        val = m.group(1).strip().rstrip("/")
                        val = val.replace("$HOME", home).replace("${HOME}", home)
                        return os.path.expanduser(val)
        except OSError:
            continue
    return None


def emulation_path(home: str) -> str:
    """EmuDeck stores its root (internal or SD card) in settings.sh as emulationPath=..."""
    return _read_setting(home, "emulationPath") or os.path.join(home, "Emulation")


def roms_candidates(home: str) -> List[str]:
    """Every plausible EmuDeck roms folder, best guess first, existing ones only."""
    cands: List[str] = []
    roms = _read_setting(home, "romsPath")
    if roms:
        cands.append(roms)
    cands.append(os.path.join(emulation_path(home), "roms"))
    cands.append(os.path.join(home, "Emulation", "roms"))
    # SD cards / external drives (SteamOS mounts under /run/media[/deck]/<label>)
    cands += sorted(glob.glob("/run/media/*/Emulation/roms"))
    cands += sorted(glob.glob("/run/media/*/*/Emulation/roms"))
    out, seen = [], set()
    for c in cands:
        real = os.path.realpath(c)
        if real not in seen and os.path.isdir(c):
            seen.add(real)
            out.append(c)
    return out


def default_roms_dir(home: str) -> str:
    c = roms_candidates(home)
    return c[0] if c else os.path.join(emulation_path(home), "roms")


def scan(roms_dir: str, max_depth: int = 3) -> List[Game]:
    games: List[Game] = []
    if not os.path.isdir(roms_dir):
        return games
    seen_real = set()
    for sysdir in sorted(os.listdir(roms_dir)):
        full = os.path.join(roms_dir, sysdir)
        if not os.path.isdir(full):
            continue
        real = os.path.realpath(full)
        if real in seen_real:  # EmuDeck symlinks some aliases to the same folder
            continue
        seen_real.add(real)
        games.extend(_scan_system(sysdir, full, max_depth))
    games.sort(key=lambda g: (g.system_name.lower(), g.name.lower()))
    return games


def diagnose(home: str, roms_dir: Optional[str] = None) -> dict:
    """What the scanner sees: roots, and per-system file counts. Used by the UI and `cli.py where`."""
    roms_dir = roms_dir or default_roms_dir(home)
    info = {
        "settings_emulationPath": _read_setting(home, "emulationPath"),
        "settings_romsPath": _read_setting(home, "romsPath"),
        "candidates": roms_candidates(home),
        "roms_dir": roms_dir,
        "roms_dir_exists": os.path.isdir(roms_dir),
        "systems": {},
    }
    if info["roms_dir_exists"]:
        for g in scan(roms_dir):
            info["systems"][g.system] = info["systems"].get(g.system, 0) + 1
    return info


def is_ps3_folder_game(path: str) -> bool:
    return os.path.isdir(os.path.join(path, "PS3_GAME")) or (
        os.path.isfile(os.path.join(path, "PARAM.SFO")) and os.path.isdir(os.path.join(path, "USRDIR"))
    )


def ps3_title(path: str) -> Optional[str]:
    """Read TITLE from PARAM.SFO so folder games get a readable name."""
    import struct
    for sfo in (os.path.join(path, "PS3_GAME", "PARAM.SFO"), os.path.join(path, "PARAM.SFO")):
        try:
            with open(sfo, "rb") as fh:
                data = fh.read()
            if data[:4] != b"\x00PSF":
                continue
            key_off, data_off, count = struct.unpack("<III", data[8:20])
            for i in range(count):
                k, _fmt, ln, _mx, d = struct.unpack("<HHIII", data[20 + i * 16 : 36 + i * 16])
                key = data[key_off + k : data.index(b"\x00", key_off + k)].decode("ascii", "replace")
                if key == "TITLE":
                    return data[data_off + d : data_off + d + ln].split(b"\x00")[0].decode("utf-8", "replace").strip()
        except (OSError, ValueError, struct.error):
            continue
    return None


def _scan_system(sysdir: str, root: str, max_depth: int) -> List[Game]:
    found: List[str] = []
    folder_games: List[str] = []
    visited = set()
    for d, dirs, files in os.walk(root, followlinks=True):
        real = os.path.realpath(d)
        if real in visited:  # symlink loop guard
            dirs[:] = []
            continue
        visited.add(real)
        if d != root and is_ps3_folder_game(d):
            folder_games.append(d)
            dirs[:] = []  # don't descend into the game's own files
            continue
        depth = d[len(root):].count(os.sep)
        dirs[:] = [x for x in dirs if x.lower() not in SKIP_DIRS and depth < max_depth]
        for f in files:
            if os.path.splitext(f)[1].lower() in DISC_EXTS:
                found.append(os.path.join(d, f))

    games: List[Game] = []
    sysname = SYSTEMS.get(sysdir, sysdir)
    for d in folder_games:
        title = ps3_title(d) or os.path.basename(d.rstrip("/"))
        if title.lower().endswith(".ps3"):
            title = title[:-4]
        games.append(Game(sysdir, sysname, title, d, 0))

    # Hide track files referenced by .cue/.gdi sheets
    referenced = set()
    for p in found:
        if p.lower().endswith((".cue", ".gdi")):
            referenced.update(os.path.normcase(os.path.abspath(x)) for x in referenced_files(p))
    for p in found:
        if os.path.normcase(os.path.abspath(p)) in referenced:
            continue
        if p.lower().endswith(".bin") and not _looks_like_disc(p):
            continue
        try:
            size = os.path.getsize(p)
        except OSError:
            size = 0
        games.append(Game(sysdir, sysname, os.path.splitext(os.path.basename(p))[0], p, size))
    return games


def _looks_like_disc(path: str) -> bool:
    """A stray .bin without a cue: only list it if it's big enough to be a CD image."""
    try:
        return os.path.getsize(path) > 20 * 1024 * 1024
    except OSError:
        return False
