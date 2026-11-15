"""GameCube disc filesystem (FST) reader for plain .iso/.gcm images.

Wii discs are encrypted and RVZ/WIA/GCZ are compressed; those go through
dolphin-tool instead (see tools.py).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Iterator

GC_MAGIC = 0xC2339F3D
WII_MAGIC = 0x5D1C9EA3


@dataclass
class GcEntry:
    path: str
    offset: int
    size: int


def disc_kind(source) -> str | None:
    hdr = source.read_at(0, 0x20)
    if len(hdr) < 0x20:
        return None
    if struct.unpack(">I", hdr[0x1C:0x20])[0] == GC_MAGIC:
        return "gc"
    if struct.unpack(">I", hdr[0x18:0x1C])[0] == WII_MAGIC:
        return "wii"
    return None


class GameCubeFS:
    def __init__(self, source):
        self.src = source
        self.game_id = source.read_at(0, 6).decode("ascii", "replace")
        self.title = source.read_at(0x20, 0x3E0).split(b"\x00")[0].decode("latin-1", "replace").strip()
        fst_off, fst_size = struct.unpack(">II", source.read_at(0x424, 8))
        self.fst = source.read_at(fst_off, fst_size)

    def walk(self) -> Iterator[GcEntry]:
        fst = self.fst
        count = struct.unpack(">I", fst[8:12])[0]
        strtab = count * 12

        def name_at(off: int) -> str:
            end = fst.index(b"\x00", strtab + off)
            return fst[strtab + off : end].decode("shift_jis", "replace")

        # Stack of (end_index, prefix)
        dirs = [(count, "")]
        i = 1
        while i < count:
            while dirs and i >= dirs[-1][0]:
                dirs.pop()
            prefix = dirs[-1][1] if dirs else ""
            word0, a, b = struct.unpack(">III", fst[i * 12 : i * 12 + 12])
            is_dir = word0 >> 24
            name = name_at(word0 & 0xFFFFFF)
            path = f"{prefix}/{name}" if prefix else name
            if is_dir:
                dirs.append((b, path))
            else:
                yield GcEntry(path, a, b)
            i += 1

    def extract(self, entry: GcEntry, out_path: str, chunk: int = 1 << 20) -> None:
        with open(out_path, "wb") as out:
            off, remaining = entry.offset, entry.size
            while remaining > 0:
                data = self.src.read_at(off, min(chunk, remaining))
                if not data:
                    break
                out.write(data)
                off += len(data)
                remaining -= len(data)
