"""Disc identification: platform + product serial + title, used to match game profiles.

Serials are normalised to the form used by Redump / PCSX2 / Dolphin databases:
  PS1/PS2  SLUS-21065   (from SYSTEM.CNF BOOT/BOOT2 line)
  PSP      ULUS-10567   (UMD_DATA.BIN or PSP_GAME/PARAM.SFO DISC_ID)
  PS3      BLUS30001    (PARAM.SFO TITLE_ID)
  GC/Wii   GZLE01       (6-char game ID in the disc header)
  DC       T-36806N     (IP.BIN product number)
  Saturn   MK-81009     (IP.BIN product number)
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, asdict
from typing import Dict, Optional

SERIAL_RE = re.compile(r"([A-Z]{4})[_-]?(\d{3})\.?(\d{2})")


@dataclass
class DiscInfo:
    platform: Optional[str] = None
    serial: Optional[str] = None
    title: Optional[str] = None

    def to_dict(self):
        return asdict(self)


def norm_serial(s: str) -> str:
    s = s.strip().upper()
    m = SERIAL_RE.search(s)
    return f"{m[1]}-{m[2]}{m[3]}" if m else s


def parse_sfo(data: bytes) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if data[:4] != b"\x00PSF" or len(data) < 20:
        return out
    try:
        key_off, data_off, count = struct.unpack("<III", data[8:20])
        for i in range(count):
            k, fmt, ln, _mx, d = struct.unpack("<HHIII", data[20 + i * 16: 36 + i * 16])
            key = data[key_off + k: data.index(b"\x00", key_off + k)].decode("ascii", "replace")
            raw = data[data_off + d: data_off + d + ln]
            if fmt in (0x0204, 0x0004):
                out[key] = raw.split(b"\x00")[0].decode("utf-8", "replace").strip()
    except (ValueError, struct.error):
        pass
    return out


def parse_system_cnf(text: str) -> DiscInfo:
    platform = "ps2" if re.search(r"^\s*BOOT2\s*=", text, re.M | re.I) else "psx"
    m = re.search(r"BOOT2?\s*=\s*cdrom0?:\\*([^;\s]+)", text, re.I)
    if not m:
        return DiscInfo(platform)
    exe = m.group(1).split("\\")[-1]
    return DiscInfo(platform, norm_serial(exe) if SERIAL_RE.search(exe.upper()) else exe.upper())


def parse_ip_bin(sector: bytes) -> Optional[DiscInfo]:
    """Sega boot header (first data sector of Dreamcast HD area / Saturn / Sega CD)."""
    if sector[:15] == b"SEGA SEGAKATANA":
        return DiscInfo("dreamcast", sector[0x40:0x4A].decode("ascii", "replace").strip(),
                        sector[0x80:0x100].decode("ascii", "replace").strip())
    if sector[:15] == b"SEGA SEGASATURN":
        return DiscInfo("saturn", sector[0x20:0x2A].decode("ascii", "replace").strip(),
                        sector[0x60:0xD0].decode("ascii", "replace").strip())
    if sector[:14] == b"SEGADISCSYSTEM":
        return DiscInfo("segacd", sector[0x180:0x18E].decode("ascii", "replace").strip(),
                        sector[0x150:0x180].decode("ascii", "replace").strip())
    return None


def identify_fs(fs) -> DiscInfo:
    """Look for well-known ID files in a disc filesystem (see ripper.FsAdapter)."""
    want = {"system.cnf", "umd_data.bin", "psp_game/param.sfo", "ps3_game/param.sfo", "param.sfo"}
    found = {}
    for path, size, handle in fs.files():
        key = path.lower()
        if key in want and size < 1 << 20:
            found[key] = handle
    try:
        if "system.cnf" in found:
            info = parse_system_cnf(fs.read_bytes(found["system.cnf"], 4096).decode("latin-1"))
            if info.serial:
                return info
        if "umd_data.bin" in found:
            raw = fs.read_bytes(found["umd_data.bin"], 64).decode("ascii", "replace")
            sfo = parse_sfo(fs.read_bytes(found["psp_game/param.sfo"], 1 << 16)) if "psp_game/param.sfo" in found else {}
            return DiscInfo("psp", norm_serial(raw.split("|")[0]), sfo.get("TITLE"))
        if "psp_game/param.sfo" in found:
            sfo = parse_sfo(fs.read_bytes(found["psp_game/param.sfo"], 1 << 16))
            return DiscInfo("psp", norm_serial(sfo.get("DISC_ID", "")) or None, sfo.get("TITLE"))
        for k in ("ps3_game/param.sfo", "param.sfo"):
            if k in found:
                sfo = parse_sfo(fs.read_bytes(found[k], 1 << 16))
                if sfo:
                    return DiscInfo("ps3", sfo.get("TITLE_ID"), sfo.get("TITLE"))
    except Exception:
        pass
    return DiscInfo()
