"""CUE and GDI sheet parsing.

Produces a list of Track objects with byte ranges inside their backing files, so
audio tracks can be copied straight out to WAV and data tracks can be opened as
filesystems.
"""
from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from typing import List, Optional

MODE_SECTOR_SIZES = {
    "AUDIO": 2352,
    "CDG": 2448,
    "MODE1/2048": 2048,
    "MODE1/2352": 2352,
    "MODE2/2048": 2048,
    "MODE2/2324": 2324,
    "MODE2/2336": 2336,
    "MODE2/2352": 2352,
    "CDI/2336": 2336,
    "CDI/2352": 2352,
}


@dataclass
class Track:
    number: int
    mode: str  # "AUDIO" or a data mode
    file: str  # absolute path of the backing file
    sector_size: int
    index0: Optional[int] = None  # sectors from start of file
    index1: int = 0
    start_byte: int = 0
    end_byte: int = 0
    disc_lba: int = 0  # absolute LBA on disc (needed for GDI high-density area)

    @property
    def is_audio(self) -> bool:
        return self.mode == "AUDIO"

    @property
    def num_sectors(self) -> int:
        return max(0, (self.end_byte - self.start_byte) // self.sector_size)


def _msf(value: str) -> int:
    m, s, f = (int(x) for x in value.split(":"))
    return (m * 60 + s) * 75 + f


def resolve_case_insensitive(directory: str, name: str) -> str:
    """Cue files are often authored on Windows; match file names case-insensitively."""
    name = name.replace("\\", "/")
    direct = os.path.join(directory, name)
    if os.path.exists(direct):
        return direct
    base = os.path.basename(name)
    try:
        for entry in os.listdir(directory):
            if entry.lower() == base.lower():
                return os.path.join(directory, entry)
    except OSError:
        pass
    return direct


def _split(line: str) -> List[str]:
    try:
        return shlex.split(line, posix=True)
    except ValueError:
        return line.split()


def parse_cue(path: str) -> List[Track]:
    directory = os.path.dirname(os.path.abspath(path))
    tracks: List[Track] = []
    current_file: Optional[str] = None

    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip().lstrip("﻿")
            if not line:
                continue
            parts = _split(line)
            if not parts:
                continue
            kw = parts[0].upper()
            if kw == "FILE" and len(parts) >= 2:
                # FILE "name with spaces.bin" BINARY  -> name is everything except kw + type
                name = " ".join(parts[1:-1]) if len(parts) > 2 else parts[1]
                current_file = resolve_case_insensitive(directory, name)
            elif kw == "TRACK" and len(parts) >= 3 and current_file:
                mode = parts[2].upper()
                tracks.append(
                    Track(
                        number=int(parts[1]),
                        mode=mode,
                        file=current_file,
                        sector_size=MODE_SECTOR_SIZES.get(mode, 2352),
                    )
                )
            elif kw == "INDEX" and len(parts) >= 3 and tracks:
                idx = int(parts[1])
                sectors = _msf(parts[2])
                if idx == 0:
                    tracks[-1].index0 = sectors
                elif idx == 1:
                    tracks[-1].index1 = sectors

    # Compute byte ranges. A track ends where the next track in the same file
    # starts (its pregap/INDEX 00 if present), otherwise at end of file.
    for i, t in enumerate(tracks):
        t.start_byte = t.index1 * t.sector_size
        nxt = tracks[i + 1] if i + 1 < len(tracks) else None
        if nxt is not None and nxt.file == t.file:
            end_sector = nxt.index0 if nxt.index0 is not None else nxt.index1
            t.end_byte = end_sector * t.sector_size
        else:
            try:
                t.end_byte = os.path.getsize(t.file)
            except OSError:
                t.end_byte = t.start_byte
    return tracks


def parse_gdi(path: str) -> List[Track]:
    """Dreamcast GDI: '<num> <lba> <type 0=audio 4=data> <sector size> <file> <offset>'."""
    directory = os.path.dirname(os.path.abspath(path))
    tracks: List[Track] = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        lines = [l.strip() for l in fh if l.strip()]
    for line in lines[1:]:
        parts = _split(line)
        if len(parts) < 6:
            continue
        num, lba, ttype, ssize = int(parts[0]), int(parts[1]), int(parts[2]), int(parts[3])
        name = " ".join(parts[4:-1])
        fpath = resolve_case_insensitive(directory, name)
        try:
            size = os.path.getsize(fpath)
        except OSError:
            size = 0
        tracks.append(
            Track(
                number=num,
                mode="AUDIO" if ttype == 0 else ("MODE1/2352" if ssize == 2352 else "MODE1/2048"),
                file=fpath,
                sector_size=ssize,
                index1=0,
                start_byte=0,
                end_byte=size,
                disc_lba=lba,
            )
        )
    return tracks


def referenced_files(sheet_path: str) -> List[str]:
    """Files a cue/gdi points at (used to hide .bin/.raw files from the game list)."""
    try:
        if sheet_path.lower().endswith(".gdi"):
            return [t.file for t in parse_gdi(sheet_path)]
        return list({t.file for t in parse_cue(sheet_path)})
    except Exception:
        return []
