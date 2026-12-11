"""Uniform filesystem view over disc images, with nested containers expanded.

Every adapter yields (path, size, handle) from files() and supports
extract(handle, dest), read_bytes(handle, n) and open_source(handle).
Nested containers appear as folders: "DATA.CVM/SOUND/BGM01.ADX", "BGM.AFS/0003.adx",
"DATA/AUDIO/JUKEBOX.BIG/data/audio/song.asf", "NFSUNDER/ZDIR.BIN/0586.asf".
"""
from __future__ import annotations

import os
import re
import shutil
import struct
import tempfile
from typing import Iterator, List, Optional, Tuple

from .containers import big_entries, sniff_ext, zdir_entries
from .iso9660 import Iso9660, SectorReader
from .sources import FileSource

AUTO_NEST_EXTS = {".cvm", ".afs", ".big", ".viv"}  # opened automatically when found on a disc
MAX_NEST_DEPTH = 3


class SubSource:
    """A byte window into another source (no copying)."""

    def __init__(self, parent, offset: int, length: int):
        self.parent, self.offset, self.size = parent, offset, length

    def read_at(self, offset: int, n: int) -> bytes:
        if offset >= self.size:
            return b""
        return self.parent.read_at(self.offset + offset, min(n, self.size - offset))

    def close(self):
        pass


def _copy(src, dest: str, length: int, chunk: int = 1 << 20):
    with open(dest, "wb") as out:
        off = 0
        while off < length:
            data = src.read_at(off, min(chunk, length - off))
            if not data:
                break
            out.write(data)
            off += len(data)


class FsBase:
    def close(self):
        pass

    def files(self) -> Iterator[Tuple[str, int, object]]:
        raise NotImplementedError

    def open_source(self, handle):
        raise NotImplementedError

    def extract(self, handle, dest: str):
        src = self.open_source(handle)
        _copy(src, dest, src.size)

    def read_bytes(self, handle, n: int) -> bytes:
        return self.open_source(handle).read_at(0, n)


class DirFs(FsBase):
    def __init__(self, root: str):
        self.root = root
        self._open: List[FileSource] = []

    def files(self):
        for d, dirs, fs in os.walk(self.root, followlinks=True):
            dirs.sort()
            for f in sorted(fs):
                p = os.path.join(d, f)
                try:
                    yield os.path.relpath(p, self.root).replace(os.sep, "/"), os.path.getsize(p), p
                except OSError:
                    continue

    def open_source(self, handle):
        s = FileSource(handle)
        self._open.append(s)
        return s

    def extract(self, handle, dest):
        shutil.copyfile(handle, dest)

    def read_bytes(self, handle, n):
        with open(handle, "rb") as fh:
            return fh.read(n)

    def close(self):
        for s in self._open:
            s.close()


class IsoFs(FsBase):
    def __init__(self, iso: Iso9660):
        self.iso = iso

    def files(self):
        for e in self.iso.walk():
            if not e.is_dir:
                yield e.path, e.size, e

    def open_source(self, handle):
        r = self.iso.r
        if r.sector_size == 2048 and not handle.needs_raw:
            return SubSource(r.src, r.start + (handle.lba - r.base_lba) * 2048, handle.size)
        return None  # raw sectors: caller must extract

    def extract(self, handle, dest):
        self.iso.extract(handle, dest)

    def read_bytes(self, handle, n):
        out = bytearray()
        lba = handle.lba
        while len(out) < min(n, handle.size):
            out += self.iso.r.user(lba)
            lba += 1
        return bytes(out[: min(n, handle.size)])


class GcFs(FsBase):
    def __init__(self, gc):
        self.gc = gc

    def files(self):
        for e in self.gc.walk():
            yield e.path, e.size, e

    def open_source(self, handle):
        return SubSource(self.gc.src, handle.offset, handle.size)


class AfsFs(FsBase):
    """CRI AFS archive. Uses the optional name table when present."""

    def __init__(self, src):
        self.src = src
        hdr = src.read_at(0, 8)
        if hdr[:4] != b"AFS\x00":
            raise ValueError("not AFS")
        count = struct.unpack("<I", hdr[4:8])[0]
        if not 0 < count < 100000:
            raise ValueError("bad AFS count")
        table = src.read_at(8, 8 * count + 8)
        self.entries = [struct.unpack("<II", table[i * 8: i * 8 + 8]) for i in range(count)]
        names: List[Optional[str]] = [None] * count
        try:
            name_off, name_len = struct.unpack("<II", table[8 * count: 8 * count + 8])
            if name_off and name_len >= 0x30 * count and name_off + name_len <= src.size:
                nt = src.read_at(name_off, 0x30 * count)
                for i in range(count):
                    raw = nt[i * 0x30: i * 0x30 + 32].split(b"\x00")[0]
                    if raw and all(32 <= c < 127 for c in raw):
                        names[i] = raw.decode("ascii")
        except struct.error:
            pass
        self.names = names

    def files(self):
        seen = set()
        for i, (off, size) in enumerate(self.entries):
            if size == 0 or off + size > self.src.size:
                continue
            name = self.names[i]
            if not name or name.lower() in seen:
                name = f"{i:04d}{sniff_ext(self.src.read_at(off, 16))}"
            seen.add(name.lower())
            yield name, size, (off, size)

    def open_source(self, handle):
        return SubSource(self.src, handle[0], handle[1])


class BigFs(FsBase):
    """EA BIG archive (BIGF/BIG4): SSX, NFS, FIFA, Burnout... Keeps the stored names;
    entries without an extension get one from their magic (SCHl -> .asf)."""

    def __init__(self, src):
        self.src = src
        ents = big_entries(src.read_at, src.size)
        if ents is None:
            raise ValueError("not an EA BIG archive")
        self.entries = ents

    def files(self):
        seen = set()
        for name, off, size in self.entries:
            name = name.lstrip("/")
            if not os.path.splitext(os.path.basename(name))[1]:
                name += sniff_ext(self.src.read_at(off, 16))
            if name.lower() in seen:
                continue
            seen.add(name.lower())
            yield name, size, (off, size)

    def open_source(self, handle):
        return SubSource(self.src, handle[0], handle[1])


class ZdirFs(FsBase):
    """NFS Underground 2 pack: ZDIR.BIN indexes files spread over ZZDATA<n>.BIN.
    Names are stored only as hashes, so entries are listed by index + sniffed type."""

    def __init__(self, zdir: bytes, parts: dict):
        self.parts = parts  # part number -> source
        self.entries = zdir_entries(zdir, {k: v.size for k, v in parts.items()})
        if not self.entries:
            raise ValueError("unrecognised ZDIR index")

    def files(self):
        for idx, part, off, size in self.entries:
            ext = sniff_ext(self.parts[part].read_at(off, 16))
            yield f"{idx:04d}{ext}", size, (part, off, size)

    def open_source(self, handle):
        part, off, size = handle
        return SubSource(self.parts[part], off, size)


ZZ_PART = re.compile(r"ZZDATA(\d+)\.BIN", re.I)


def find_embedded_iso(src, max_scan: int = 0x20000) -> Optional[int]:
    """Offset of an ISO9660 image inside a file (CRI CVM wraps one after its header)."""
    for off in range(0, max_scan, 0x800):
        if src.read_at(off + 16 * 2048 + 1, 5) == b"CD001":
            return off
    return None


class NestedFs(FsBase):
    """Expands containers found in a base filesystem into virtual folders."""

    def __init__(self, base: FsBase, work: str, profile=None, warnings: Optional[list] = None,
                 depth: int = 0, prefix: str = ""):
        self.base, self.work, self.profile = base, work, profile
        self.warnings = warnings if warnings is not None else []
        self.depth, self.prefix = depth, prefix
        self._cache = None
        self._owned: list = []

    def _open_inner(self, path: str, handle) -> Optional[FsBase]:
        src = self.base.open_source(handle)
        if src is None:  # raw-sector parent: copy out first
            tmp = tempfile.mktemp(prefix="nest_", dir=self.work)
            self.base.extract(handle, tmp)
            src = FileSource(tmp)
            self._owned.append(src)
        rule = self.profile.container_rule(path) if self.profile else None
        kind = (rule or {}).get("type", "auto")
        head = src.read_at(0, 4)
        try:
            if kind == "afs" or (kind == "auto" and head == b"AFS\x00"):
                return AfsFs(src)
            if kind == "big" or (kind == "auto" and head in (b"BIGF", b"BIG4")):
                return BigFs(src)
            if kind in ("iso", "cvm", "auto"):
                off = rule.get("offset") if rule and "offset" in rule else find_embedded_iso(src)
                if off is not None:
                    return IsoFs(Iso9660(SectorReader(SubSource(src, off, src.size - off), 2048)))
                if head == b"CVMH":
                    self.warnings.append(f"{path}: CVM has no readable ISO inside (probably scrambled/encrypted)")
        except ValueError as e:
            self.warnings.append(f"{path}: could not open container ({e})")
        return None

    def _is_container(self, path: str) -> bool:
        if self.depth >= MAX_NEST_DEPTH:
            return False
        if self.profile and self.profile.container_rule(path):
            return True
        return os.path.splitext(path)[1].lower() in AUTO_NEST_EXTS

    def _open_zdir(self, path: str, handle, siblings: dict) -> Optional[FsBase]:
        """ZDIR.BIN + ZZDATA<n>.BIN in the same folder (NFS Underground 2)."""
        parts = {}
        for name, (_, h) in siblings.items():
            m = ZZ_PART.fullmatch(name)
            if m:
                src = self.base.open_source(h)
                if src is None:
                    self.warnings.append(f"{path}: pack parts can't be read in place on raw-sector images")
                    return None
                parts[int(m.group(1))] = src
        if not parts:
            return None
        try:
            return ZdirFs(self.base.read_bytes(handle, 16 << 20), parts)
        except ValueError as e:
            self.warnings.append(f"{path}: {e}")
            return None

    def _add_nested(self, out: list, full: str, inner: FsBase):
        nested = NestedFs(inner, self.work, self.profile, self.warnings,
                          self.depth + 1, prefix=f"{full}/")
        self._owned.append(nested)
        for ip, isz, ih in nested.files():
            out.append((ip, isz, ("n", nested, ih)))

    def files(self):
        if self._cache is None:
            base = list(self.base.files())
            by_dir: dict = {}
            for path, size, handle in base:
                d, name = os.path.split(path)
                by_dir.setdefault(d.lower(), {})[name.upper()] = (path, handle)
            out = []
            for path, size, handle in base:
                full = f"{self.prefix}{path}"
                out.append((full, size, ("b", handle)))
                d, name = os.path.split(path)
                if name.upper() == "ZDIR.BIN" and self.depth < MAX_NEST_DEPTH:
                    inner = self._open_zdir(full, handle, by_dir[d.lower()])
                    if inner is not None:
                        self._add_nested(out, full, inner)
                elif self._is_container(full):
                    inner = self._open_inner(full, handle)
                    if inner is not None:
                        self._add_nested(out, full, inner)
            self._cache = out
        return iter(self._cache)

    def close(self):
        for o in self._owned:
            try:
                o.close()
            except Exception:
                pass
        if hasattr(self.base, "close"):
            try:
                self.base.close()
            except Exception:
                pass

    def _route(self, handle):
        return (self.base, handle[1]) if handle[0] == "b" else (handle[1], handle[2])

    def open_source(self, handle):
        fs, h = self._route(handle)
        return fs.open_source(h)

    def extract(self, handle, dest):
        fs, h = self._route(handle)
        fs.extract(h, dest)

    def read_bytes(self, handle, n):
        fs, h = self._route(handle)
        return fs.read_bytes(h, n)
