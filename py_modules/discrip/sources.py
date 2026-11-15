"""Random-access byte sources: plain files and compressed CSO (PSP) images."""
from __future__ import annotations

import os
import struct
import zlib


class FileSource:
    def __init__(self, path: str, base_offset: int = 0, length: int | None = None):
        self.path = path
        self._fh = open(path, "rb")
        self.base = base_offset
        self.size = (os.path.getsize(path) - base_offset) if length is None else length

    def read_at(self, offset: int, n: int) -> bytes:
        if offset >= self.size:
            return b""
        n = min(n, self.size - offset)
        self._fh.seek(self.base + offset)
        return self._fh.read(n)

    def close(self):
        self._fh.close()


class CsoSource:
    """CISO v1 (PSP .cso). Blocks are raw-deflate compressed; high index bit = stored."""

    def __init__(self, path: str):
        self.path = path
        self._fh = open(path, "rb")
        hdr = self._fh.read(24)
        if hdr[:4] != b"CISO":
            raise ValueError("not a CSO file")
        _hsize, total, block_size, _ver, align = struct.unpack("<IQIBB", hdr[4:22])
        self.size = total
        self.block_size = block_size
        self.align = align
        nblocks = (total + block_size - 1) // block_size
        self._fh.seek(24)
        self.index = struct.unpack(f"<{nblocks + 1}I", self._fh.read(4 * (nblocks + 1)))
        self._cache_block = -1
        self._cache = b""

    def _block(self, b: int) -> bytes:
        if b == self._cache_block:
            return self._cache
        raw0, raw1 = self.index[b], self.index[b + 1]
        stored = bool(raw0 & 0x80000000)
        start = (raw0 & 0x7FFFFFFF) << self.align
        end = (raw1 & 0x7FFFFFFF) << self.align
        self._fh.seek(start)
        data = self._fh.read(end - start)
        if not stored:
            data = zlib.decompressobj(-15).decompress(data)
        data = data[: self.block_size]
        self._cache_block, self._cache = b, data
        return data

    def read_at(self, offset: int, n: int) -> bytes:
        out = bytearray()
        n = min(n, self.size - offset)
        while n > 0:
            b, inner = divmod(offset, self.block_size)
            chunk = self._block(b)[inner : inner + n]
            if not chunk:
                break
            out += chunk
            offset += len(chunk)
            n -= len(chunk)
        return bytes(out)

    def close(self):
        self._fh.close()


def open_source(path: str):
    with open(path, "rb") as fh:
        magic = fh.read(4)
    if magic == b"CISO":
        return CsoSource(path)
    return FileSource(path)
