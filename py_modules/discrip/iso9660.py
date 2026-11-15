"""Minimal read-only ISO9660 walker that understands raw (2352) CD sectors and
CD-XA Mode 2 Form 2 files (PS1 .XA/.STR streams), which must be copied as raw
sectors for vgmstream to decode them.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterator, Optional

SYNC = b"\x00\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\x00"

XA_FORM2 = 0x1000
XA_INTERLEAVED = 0x2000


@dataclass
class IsoEntry:
    path: str
    lba: int
    size: int
    is_dir: bool
    xa_attr: int = 0

    @property
    def needs_raw(self) -> bool:
        return bool(self.xa_attr & (XA_FORM2 | XA_INTERLEAVED))


class SectorReader:
    """Reads 2048-byte user-data sectors from a source, whatever the physical layout.

    sector_size: 2048 (cooked) or 2352 (raw). For raw images the user-data offset
    is detected per-sector from the mode byte (16 for Mode 1, 24 for Mode 2).
    base_lba: disc LBA of the first sector in the source (Dreamcast HD area = 45000).
    """

    def __init__(self, source, sector_size: int = 2048, start_byte: int = 0, base_lba: int = 0):
        self.src = source
        self.sector_size = sector_size
        self.start = start_byte
        self.base_lba = base_lba

    def raw(self, lba: int) -> bytes:
        return self.src.read_at(self.start + (lba - self.base_lba) * self.sector_size, self.sector_size)

    def user(self, lba: int) -> bytes:
        data = self.raw(lba)
        if self.sector_size == 2048:
            return data
        if self.sector_size == 2352 and data[:12] == SYNC:
            off = 16 if data[15] == 1 else 24
            return data[off : off + 2048]
        if self.sector_size == 2336:  # mode2 without sync/header
            return data[8 : 8 + 2048]
        return data[16 : 16 + 2048]


def detect_layout(source) -> Optional[int]:
    """Return 2048 or 2352 if the source looks like an ISO9660 image, else None."""
    if source.read_at(16 * 2048 + 1, 5) == b"CD001":
        return 2048
    raw = source.read_at(16 * 2352, 2352)
    if raw[:12] == SYNC:
        off = 16 if raw[15] == 1 else 24
        if raw[off + 1 : off + 6] == b"CD001":
            return 2352
    return None


def _xa_attr(system_use: bytes) -> int:
    # CD-XA record: owner gid(2) uid(2) attributes(2, BE) "XA"(2) filenum(1) reserved(5)
    if system_use[6:8] == b"XA":
        return struct.unpack(">H", system_use[4:6])[0]
    return 0


class Iso9660:
    def __init__(self, reader: SectorReader):
        self.r = reader
        pvd_lba = reader.base_lba + 16
        for lba in range(pvd_lba, pvd_lba + 16):
            vd = reader.user(lba)
            if vd[1:6] != b"CD001":
                raise ValueError("no ISO9660 volume descriptor")
            if vd[0] == 1:
                self.pvd = vd
                break
            if vd[0] == 255:
                raise ValueError("no primary volume descriptor")
        else:
            raise ValueError("no primary volume descriptor")
        self.volume_id = self.pvd[40:72].decode("ascii", "replace").strip()
        root = self.pvd[156:190]
        self.root_lba = struct.unpack("<I", root[2:6])[0]
        self.root_size = struct.unpack("<I", root[10:14])[0]

    def walk(self) -> Iterator[IsoEntry]:
        seen = set()
        stack = [("", self.root_lba, self.root_size)]
        while stack:
            prefix, lba, size = stack.pop()
            if lba in seen:
                continue
            seen.add(lba)
            nsec = (size + 2047) // 2048
            for s in range(nsec):
                sec = self.r.user(lba + s)
                pos = 0
                while pos < 2048:
                    rlen = sec[pos]
                    if rlen == 0:
                        break
                    rec = sec[pos : pos + rlen]
                    pos += rlen
                    if len(rec) < 34:
                        break
                    ext_lba = struct.unpack("<I", rec[2:6])[0]
                    dlen = struct.unpack("<I", rec[10:14])[0]
                    flags = rec[25]
                    nlen = rec[32]
                    name_b = rec[33 : 33 + nlen]
                    if name_b in (b"\x00", b"\x01"):
                        continue
                    su_start = 33 + nlen + (0 if nlen % 2 else 1)
                    xa = _xa_attr(rec[su_start:])
                    name = name_b.decode("ascii", "replace").split(";")[0].rstrip(".")
                    path = f"{prefix}/{name}" if prefix else name
                    is_dir = bool(flags & 2)
                    yield IsoEntry(path, ext_lba, dlen, is_dir, xa)
                    if is_dir:
                        stack.append((path, ext_lba, dlen))

    def extract(self, entry: IsoEntry, out_path: str, chunk_sectors: int = 256) -> None:
        """Copy a file out. XA form2/interleaved files are written as raw 2352 sectors."""
        nsec = (entry.size + 2047) // 2048
        with open(out_path, "wb") as out:
            if entry.needs_raw and self.r.sector_size == 2352:
                for s in range(nsec):
                    out.write(self.r.raw(entry.lba + s))
                return
            remaining = entry.size
            lba = entry.lba
            if self.r.sector_size == 2048:
                # Fast path: contiguous read
                off = self.r.start + (lba - self.r.base_lba) * 2048
                while remaining > 0:
                    n = min(remaining, chunk_sectors * 2048)
                    data = self.r.src.read_at(off, n)
                    if not data:
                        break
                    out.write(data)
                    off += len(data)
                    remaining -= len(data)
                return
            while remaining > 0:
                data = self.r.user(lba)
                out.write(data[: min(2048, remaining)])
                remaining -= 2048
                lba += 1
