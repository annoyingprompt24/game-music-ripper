"""Locating and running external helper binaries.

Decky runs plugin backends from a PyInstaller bundle that sets LD_LIBRARY_PATH to
its own libraries, which breaks system binaries. Every subprocess goes through
run() which strips that.
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
from typing import List, Optional

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOME = os.environ.get("DECKY_USER_HOME") or os.path.expanduser("~")


def clean_env() -> dict:
    env = dict(os.environ)
    orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
    env.pop("LD_LIBRARY_PATH", None)
    if orig:
        env["LD_LIBRARY_PATH"] = orig
    env.setdefault("HOME", HOME)
    return env


def run(cmd: List[str], timeout: Optional[int] = None, cwd: Optional[str] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, env=clean_env(), cwd=cwd, timeout=timeout,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace",
    )


def _first_executable(candidates: List[str]) -> Optional[str]:
    for c in candidates:
        for p in glob.glob(c):
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    return None


def find_vgmstream() -> Optional[str]:
    return _first_executable([
        os.path.join(PLUGIN_DIR, "bin", "vgmstream-cli"),
        os.path.join(HOME, ".local", "bin", "vgmstream-cli"),
    ]) or shutil.which("vgmstream-cli")


def find_chdman() -> Optional[str]:
    return _first_executable([
        os.path.join(PLUGIN_DIR, "bin", "chdman"),
        os.path.join(HOME, ".config", "EmuDeck", "backend", "tools", "chdconv", "chdman*"),
        os.path.join(HOME, ".config", "EmuDeck", "backend", "tools", "*", "chdman*"),
        os.path.join(HOME, "Applications", "chdman*"),
    ]) or shutil.which("chdman")


def find_encoder() -> Optional[tuple]:
    """('flac', path) or ('ffmpeg', path) or None."""
    p = _first_executable([os.path.join(PLUGIN_DIR, "bin", "flac")]) or shutil.which("flac")
    if p:
        return ("flac", p)
    p = _first_executable([os.path.join(PLUGIN_DIR, "bin", "ffmpeg")]) or shutil.which("ffmpeg")
    if p:
        return ("ffmpeg", p)
    return None


def dolphin_tool_cmd() -> Optional[List[str]]:
    """Command prefix for dolphin-tool: native binary or EmuDeck's Dolphin flatpak."""
    p = _first_executable([os.path.join(PLUGIN_DIR, "bin", "dolphin-tool")]) or shutil.which("dolphin-tool")
    if p:
        return [p]
    flatpak = shutil.which("flatpak")
    if flatpak:
        try:
            r = run([flatpak, "info", "org.DolphinEmu.dolphin-emu"], timeout=20)
            if r.returncode == 0:
                return [flatpak, "run", "--filesystem=host", "--command=dolphin-tool", "org.DolphinEmu.dolphin-emu"]
        except Exception:
            pass
    return None


def tool_status() -> dict:
    enc = find_encoder()
    return {
        "vgmstream": find_vgmstream(),
        "chdman": find_chdman(),
        "encoder": enc[0] if enc else None,
        "dolphin_tool": " ".join(dolphin_tool_cmd() or []) or None,
    }
