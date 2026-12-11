"""Unpackers for common archive containers that hold music streams but that
vgmstream can't open directly: CRI AFS (Dreamcast / PS2 / GC era), plus the
index parsers for EA BIG archives, EA SCHl stream packs and the NFS Underground 2
ZDIR/ZZDATA pack (their virtual-folder views live in fsys.py).
"""
from __future__ import annotations

import os
import struct
from typing import Callable, Dict, List, Optional, Tuple

ReadAt = Callable[[int, int], bytes]  # (offset, length) -> bytes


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
    if head[:4] == b"SCHl":  # EA stream (vgmstream ea_schl)
        return ".asf"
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


# ---------------------------------------------------------------- EA BIG

def big_entries(read_at: ReadAt, total: int) -> Optional[List[Tuple[str, int, int]]]:
    """EA BIG archive table (BIGF / BIG4): [(name, offset, size)], or None if not a BIG.

    Header: magic, archive size (LE), then big-endian entry count and header size,
    followed by (offset BE, size BE, NUL-terminated name) records.
    """
    head = read_at(0, 16)
    if len(head) < 16 or head[:4] not in (b"BIGF", b"BIG4"):
        return None
    count, hsize = struct.unpack(">II", head[8:16])
    if count == 0 or count > 200000 or hsize > min(total, 64 << 20):
        return None
    hdr = read_at(0, hsize)
    out, p = [], 16
    for _ in range(count):
        if p + 8 > len(hdr):
            break
        off, size = struct.unpack(">II", hdr[p:p + 8])
        p += 8
        end = hdr.find(b"\0", p)
        if end < 0:
            break
        name = hdr[p:end].decode("latin-1").replace("\\", "/")
        p = end + 1
        if size and off + size <= total:
            out.append((name, off, size))
    return out


# ---------------------------------------------------------------- EA SCHl packs

def schl_stream_ranges(read_at: ReadAt, total: int) -> List[Tuple[int, int]]:
    """Split a file of back-to-back EA SCHl streams into (offset, size) ranges.

    EA games often store a whole soundtrack (or a speech bank) as SCHl..SCEl
    streams laid end to end with alignment padding between them. vgmstream only
    opens a lone stream, so each one has to be cut out first.
    """
    out: List[Tuple[int, int]] = []
    p, start = 0, None
    while p + 8 <= total:
        h = read_at(p, 8)
        tag, n = h[:4], struct.unpack("<I", h[4:8])[0]
        if tag == b"SCHl" and 8 <= n <= 0x10000:
            start = p
        elif start is None or n < 8 or tag[:2] != b"SC" or p + n > total:
            nxt = _find4(read_at, b"SCHl", p + 4, total)  # padding between streams
            if nxt < 0:
                break
            p, start = nxt, None
            continue
        p += n
        if tag == b"SCEl" and start is not None:
            out.append((start, p - start))
            start = None
    return out


def _find4(read_at: ReadAt, needle: bytes, pos: int, total: int, window: int = 1 << 16) -> int:
    """Next 4-byte-aligned occurrence of needle at or after pos, or -1."""
    pos += (-pos) % 4
    while pos < total:
        buf = read_at(pos, min(window + len(needle), total - pos))
        i = buf.find(needle)
        while i >= 0 and i % 4:
            i = buf.find(needle, i + 1)
        if i >= 0:
            return pos + i
        pos += window
    return -1


# ---------------------------------------------------------------- NFS Underground 2

def zdir_entries(zdir: bytes, part_sizes: Dict[int, int]) -> List[Tuple[int, int, int, int]]:
    """NFSU2 ZDIR.BIN: 24-byte LE records (name hash, part, sector in part,
    absolute sector, size, checksum). Names are only stored as hashes.

    Returns [(index, part, byte offset in ZZDATA<part>.BIN, size)] for records
    that fit inside their part file.
    """
    out = []
    if not zdir or len(zdir) % 24:
        return out
    for i in range(len(zdir) // 24):
        _h, part, sec, _abs, size, _crc = struct.unpack("<6I", zdir[i * 24:i * 24 + 24])
        psize = part_sizes.get(part)
        if psize is None or size == 0 or sec * 2048 + size > psize:
            continue
        out.append((i, part, sec * 2048, size))
    return out
