"""Unpackers for common archive containers that hold music streams but that
vgmstream can't open directly. Currently: CRI AFS (Dreamcast / PS2 / GC era).
"""
from __future__ import annotations

import os
import struct
from typing import List


def sniff_ext(head: bytes) -> str:
    """Guess a vgmstream-friendly extension from a file's first bytes."""
    if len(head) >= 5 and head[0] == 0x80 and head[1] == 0x00:
        enc = head[4]
        if enc in (0x10, 0x11):
            return ".ahx"
        return ".adx"
    if head[:4] == b"RIFF":
        return ".wav"
    if head[:4] == b"OggS":
        return ".ogg"
    if head[:4] == b"HCA\x00" or head[:4] == b"\xc8\xc3\xc1\x00":
        return ".hca"
    if head[:4] == b"AFS2":
        return ".awb"
    if head[:4] == b"RSTM":
        return ".brstm"
    if head[:4] == b"VAGp":
        return ".vag"
    if head[:4] == b"AIXF":
        return ".aix"
    return ".bin"


def is_afs(path: str) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"AFS\x00"
    except OSError:
        return False


def unpack_afs(path: str, out_dir: str) -> List[str]:
    os.makedirs(out_dir, exist_ok=True)
    out: List[str] = []
    stem = os.path.splitext(os.path.basename(path))[0]
    fsize = os.path.getsize(path)
    with open(path, "rb") as fh:
        hdr = fh.read(8)
        count = struct.unpack("<I", hdr[4:8])[0]
        if count == 0 or count > 100000:
            return out
        table = fh.read(8 * count)
        entries = [struct.unpack("<II", table[i * 8 : i * 8 + 8]) for i in range(count)]
        for i, (off, size) in enumerate(entries):
            if size == 0 or off + size > fsize:
                continue
            fh.seek(off)
            head = fh.read(16)
            ext = sniff_ext(head)
            if ext == ".bin":
                continue
            dest = os.path.join(out_dir, f"{stem}_{i:04d}{ext}")
            fh.seek(off)
            remaining = size
            with open(dest, "wb") as o:
                while remaining > 0:
                    chunk = fh.read(min(remaining, 1 << 20))
                    if not chunk:
                        break
                    o.write(chunk)
                    remaining -= len(chunk)
            out.append(dest)
    return out
