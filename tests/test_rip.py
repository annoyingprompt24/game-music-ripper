"""End-to-end tests against synthetic disc images (no real game data needed).

Run:  python3 -m unittest discover -s tests -v
Needs: pycdlib (test-only) and vgmstream-cli on PATH or in bin/ for stream tests.
"""
import io
import json
import math
import os
import struct
import sys
import tempfile
import unittest
import wave
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py_modules"))

from discrip import library, tools  # noqa: E402
from discrip.containers import big_entries, schl_stream_ranges, zdir_entries  # noqa: E402
from discrip.cuesheet import parse_cue  # noqa: E402
from discrip.iso9660 import Iso9660, SectorReader, detect_layout  # noqa: E402
from discrip.ripper import RipOptions, Ripper, already_ripped, inspect  # noqa: E402
from discrip.sources import open_source  # noqa: E402

HAVE_VGM = tools.find_vgmstream() is not None


def pcm_sine(seconds, freq=440.0, rate=44100, amp=8000):
    n = int(seconds * rate)
    buf = bytearray()
    for i in range(n):
        v = int(amp * math.sin(2 * math.pi * freq * i / rate))
        buf += struct.pack("<hh", v, v)
    return bytes(buf)


def wav_bytes(seconds, freq=440.0, rate=22050):
    bio = io.BytesIO()
    with wave.open(bio, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm_sine(seconds, freq, rate))
    return bio.getvalue()


def afs_bytes(blobs):
    count = len(blobs)
    hdr_len = 8 + 8 * count
    off = (hdr_len + 0x7FF) & ~0x7FF
    table, body, cur = b"", b"", off
    for b in blobs:
        table += struct.pack("<II", cur, len(b))
        pad = (-len(b)) % 0x800
        body += b + b"\x00" * pad
        cur += len(b) + pad
    head = b"AFS\x00" + struct.pack("<I", count) + table
    return head + b"\x00" * (off - len(head)) + body


def schl_bytes(seconds, freq=440.0, rate=22050):
    """Minimal EA SCHl stream (PC, 16-bit PCM stereo) that vgmstream's ea_schl reader opens."""
    n = int(seconds * rate)
    hdr = (b"PT\x00\x00" + bytes([0x06, 1, 0x65, 0xFD, 0x82, 1, 2, 0x84, 4]) + struct.pack(">I", rate)
           + bytes([0x85, 4]) + struct.pack(">I", n) + bytes([0xA0, 1, 0x08, 0xFF]))
    hdr += b"\x00" * ((-len(hdr)) % 4)
    pcm = pcm_sine(seconds, freq, rate)
    blk = 16384
    nblocks = (len(pcm) + blk - 1) // blk
    out = b"SCHl" + struct.pack("<I", 8 + len(hdr)) + hdr + b"SCCl" + struct.pack("<II", 12, nblocks)
    for b in range(nblocks):
        chunk = pcm[b * blk:(b + 1) * blk]
        out += b"SCDl" + struct.pack("<II", 12 + len(chunk), len(chunk) // 4) + chunk
    return out + b"SCEl" + struct.pack("<I", 8)


def schl_pack(*streams, align=0x80):
    """Back-to-back SCHl streams padded to `align`, like NFSU2's soundtrack file."""
    out = b""
    for st in streams:
        out += st + b"\x00" * ((-len(st)) % align)
    return out


def big_bytes(entries):
    """EA BIGF archive: big-endian (offset, size, name) table, data 16-byte aligned."""
    names = list(entries)
    hsize = 16 + sum(8 + len(n) + 1 for n in names)
    off = (hsize + 15) & ~15
    table, body, cur = b"", b"", off
    for n in names:
        data = entries[n]
        table += struct.pack(">II", cur, len(data)) + n.encode() + b"\x00"
        pad = (-len(data)) % 16
        body += data + b"\x00" * pad
        cur += len(data) + pad
    head = b"BIGF" + struct.pack("<I", cur) + struct.pack(">II", len(names), hsize) + table
    return head + b"\x00" * (off - len(head)) + body


def zz_pack(blobs):
    """NFSU2-style ZDIR.BIN index + one ZZDATA0.BIN holding blobs at 2048-byte sectors."""
    zdir, data = b"", b""
    for i, b in enumerate(blobs):
        sec = len(data) // 2048
        zdir += struct.pack("<6I", 0x1000 + i, 0, sec, sec, len(b), 0)
        data += b + b"\x00" * ((-len(b)) % 2048)
    return zdir, data


def make_iso(files):
    import pycdlib
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=1)
    dirs = set()
    for path, data in files.items():
        parts = path.split("/")
        for i in range(1, len(parts)):
            d = "/" + "/".join(parts[:i])
            if d not in dirs:
                iso.add_directory(d)
                dirs.add(d)
        iso.add_fp(io.BytesIO(data), len(data), "/" + path + ";1")
    out = io.BytesIO()
    iso.write_fp(out)
    iso.close()
    return out.getvalue()


def cooked_to_mode2_raw(iso: bytes) -> bytes:
    out = bytearray()
    sync = b"\x00" + b"\xff" * 10 + b"\x00"
    for i in range(len(iso) // 2048):
        lba = i + 150
        m, s, f = lba // 4500, (lba // 75) % 60, lba % 75
        bcd = lambda x: ((x // 10) << 4) | (x % 10)  # noqa: E731
        out += sync + bytes([bcd(m), bcd(s), bcd(f), 2]) + b"\x00\x00\x08\x00" * 2
        out += iso[i * 2048 : (i + 1) * 2048] + b"\x00" * 280
    return bytes(out)


def make_cso(data: bytes, block=2048) -> bytes:
    nblocks = (len(data) + block - 1) // block
    header = b"CISO" + struct.pack("<IQIBBxx", 24, len(data), block, 1, 0)
    index_len = 4 * (nblocks + 1)
    pos = 24 + index_len
    index, body = [], b""
    for i in range(nblocks):
        chunk = data[i * block : (i + 1) * block]
        c = zlib.compressobj(9, zlib.DEFLATED, -15)
        comp = c.compress(chunk) + c.flush()
        if len(comp) >= len(chunk):
            index.append(pos | 0x80000000)
            comp = chunk
        else:
            index.append(pos)
        body += comp
        pos += len(comp)
    index.append(pos)
    return header + struct.pack(f"<{nblocks + 1}I", *index) + body


def make_gamecube(files) -> bytes:
    """Tiny but valid GameCube disc: header + FST + file data."""
    names = list(files)
    strtab = b"".join(n.encode() + b"\x00" for n in names)
    fst_off = 0x2440
    count = len(names) + 1
    fst_size = count * 12 + len(strtab)
    data_off = (fst_off + fst_size + 0x7FFF) & ~0x7FFF
    entries = [struct.pack(">III", 0x01000000, 0, count)]
    name_pos, body, cur = 0, b"", data_off
    for n in names:
        d = files[n]
        entries.append(struct.pack(">III", name_pos, cur, len(d)))
        name_pos += len(n) + 1
        pad = (-len(d)) % 0x8000
        body += d + b"\x00" * pad
        cur += len(d) + pad
    hdr = bytearray(fst_off)
    hdr[0:6] = b"GTEST1"
    struct.pack_into(">I", hdr, 0x1C, 0xC2339F3D)
    hdr[0x20:0x29] = b"Test Game"
    struct.pack_into(">II", hdr, 0x424, fst_off, fst_size)
    fst = b"".join(entries) + strtab
    disc = bytes(hdr) + fst
    return disc + b"\x00" * (data_off - len(disc)) + body


class RipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.roms = os.path.join(self.d, "Emulation", "roms")
        self.out = os.path.join(self.d, "Emulation", "music")

    def tearDown(self):
        self.tmp.cleanup()

    def opts(self, **kw):
        base = dict(output_root=self.out, fmt="flac", min_seconds=5.0, loops=1.0, fade=0.0)
        base.update(kw)
        return RipOptions(**base)

    def _ps1_disc(self):
        """Single-bin PS1 style disc: MODE2/2352 data + 2 music tracks + 1 silent track."""
        psx = os.path.join(self.roms, "psx")
        os.makedirs(psx)
        iso = make_iso({
            "SYSTEM.CNF": b"BOOT=cdrom:\\SLUS_000.00;1\r\n" * 200,
            "BGM/TITLE.WAV": wav_bytes(8, 330),
            "SE/CLICK.WAV": wav_bytes(1, 880),
            "SOUND.AFS": afs_bytes([wav_bytes(7, 220), wav_bytes(0.5, 1000)]),
        })
        data = cooked_to_mode2_raw(iso)
        a1 = pcm_sine(6, 440)
        a2 = pcm_sine(0, 0) + b"\x00" * (2352 * 75 * 3)  # 3s silence
        a3 = pcm_sine(4, 523)
        pad = lambda b: b + b"\x00" * ((-len(b)) % 2352)  # noqa: E731
        pregap = b"\x00" * (2352 * 150)
        parts = [pad(data), pregap, pad(a1), pregap, pad(a2), pregap, pad(a3)]
        binf = os.path.join(psx, "Test Game (USA).bin")
        with open(binf, "wb") as fh:
            for p in parts:
                fh.write(p)

        def msf(sec):
            return f"{sec // 4500:02d}:{(sec // 75) % 60:02d}:{sec % 75:02d}"

        lines = ['FILE "test game (usa).bin" BINARY', "  TRACK 01 MODE2/2352", "    INDEX 01 00:00:00"]
        pos = len(parts[0]) // 2352
        for n, (gap, audio) in enumerate([(parts[1], parts[2]), (parts[3], parts[4]), (parts[5], parts[6])], start=2):
            lines += [f"  TRACK {n:02d} AUDIO", f"    INDEX 00 {msf(pos)}"]
            pos += len(gap) // 2352
            lines += [f"    INDEX 01 {msf(pos)}"]
            pos += len(audio) // 2352
        cue = os.path.join(psx, "Test Game (USA).cue")
        with open(cue, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        return cue

    def test_cue_parse_ranges(self):
        cue = self._ps1_disc()
        tracks = parse_cue(cue)
        self.assertEqual([t.mode for t in tracks], ["MODE2/2352", "AUDIO", "AUDIO", "AUDIO"])
        self.assertEqual(tracks[1].num_sectors, 6 * 75)
        self.assertEqual(tracks[3].num_sectors, 4 * 75)

    def test_raw_iso_walk(self):
        cue = self._ps1_disc()
        t = parse_cue(cue)[0]
        src = open_source(t.file)
        fs = Iso9660(SectorReader(src, 2352))
        paths = {e.path for e in fs.walk() if not e.is_dir}
        self.assertIn("BGM/TITLE.WAV", paths)
        src.close()

    def test_scan_hides_bins(self):
        self._ps1_disc()
        games = library.scan(self.roms)
        self.assertEqual(len(games), 1)
        self.assertTrue(games[0].path.endswith(".cue"))

    def test_rip_ps1_cdda(self):
        cue = self._ps1_disc()
        res = Ripper(self.opts(streams=False)).rip(cue, "psx")
        names = sorted(os.path.basename(p) for p in res.cdda_tracks)
        self.assertEqual(len(names), 2, names)  # silent track 03 dropped
        self.assertTrue(names[0].startswith("Track 02"))
        self.assertTrue(already_ripped(res.output_dir))
        self.assertTrue(os.path.exists(os.path.join(res.output_dir, "Test Game (USA).m3u")))

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_rip_ps1_streams(self):
        cue = self._ps1_disc()
        res = Ripper(self.opts(cdda=False)).rip(cue, "psx")
        labels = sorted(os.path.basename(p) for p in res.stream_tracks)
        # TITLE.WAV (8s) and the 7s AFS entry pass; CLICK (1s) and 0.5s AFS entry are filtered
        self.assertEqual(len(labels), 2, labels)
        self.assertTrue(any("TITLE" in l for l in labels))
        self.assertTrue(any("SOUND" in l for l in labels))

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_rip_psp_cso(self):
        iso = make_iso({"PSP_GAME/USRDIR/BGM/STAGE1.WAV": wav_bytes(6, 300)})
        psp = os.path.join(self.roms, "psp")
        os.makedirs(psp)
        path = os.path.join(psp, "Pocket Game.cso")
        with open(path, "wb") as fh:
            fh.write(make_cso(iso))
        src = open_source(path)
        self.assertEqual(detect_layout(src), 2048)
        src.close()
        res = Ripper(self.opts()).rip(path, "psp")
        self.assertEqual(len(res.stream_tracks), 1, res.warnings)

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_rip_gamecube(self):
        gc = os.path.join(self.roms, "gc")
        os.makedirs(gc)
        path = os.path.join(gc, "Cube Game.iso")
        with open(path, "wb") as fh:
            fh.write(make_gamecube({"bgm_field.wav": wav_bytes(6, 250), "opening.bnr": b"\x00" * 8192}))
        res = Ripper(self.opts()).rip(path, "gc")
        self.assertEqual(len(res.stream_tracks), 1, res.warnings)

    # ---- EA formats
    def test_big_entries(self):
        blob = big_bytes({"data\\audio\\song": b"A" * 100, "data\\x.ssh": b"B" * 50})
        ents = big_entries(lambda o, n: blob[o:o + n], len(blob))
        self.assertEqual([(n, s) for n, _, s in ents], [("data/audio/song", 100), ("data/x.ssh", 50)])
        self.assertEqual(blob[ents[0][1]:ents[0][1] + 100], b"A" * 100)
        self.assertIsNone(big_entries(lambda o, n: b"\x00" * n, 4096))

    def test_schl_stream_ranges(self):
        a, b = schl_bytes(0.5), schl_bytes(0.3, 660)
        blob = schl_pack(a, b) + b"\x00" * 300
        ranges = schl_stream_ranges(lambda o, n: blob[o:o + n], len(blob))
        self.assertEqual(ranges, [(0, len(a)), (len(a) + (-len(a)) % 0x80, len(b))])
        single = schl_bytes(0.2)
        self.assertEqual(len(schl_stream_ranges(lambda o, n: single[o:o + n], len(single))), 1)

    def test_zdir_entries(self):
        rec = lambda part, sec, size: struct.pack("<6I", 0x1234, part, sec, 0, size, 0)
        zdir = rec(0, 1, 100) + rec(1, 0, 5000) + rec(1, 10, 99999) + rec(7, 0, 10)
        self.assertEqual(zdir_entries(zdir, {0: 4096, 1: 8192}), [(0, 0, 2048, 100), (1, 1, 0, 5000)])
        self.assertEqual(zdir_entries(b"\x00" * 25, {0: 4096}), [])

    def _ea_disc(self):
        """PS2 disc with an EA BIG (one song, one short clip, one model) and an NFSU2-style
        pack whose second file is three SCHl streams back to back (two songs + a clip)."""
        big = big_bytes({"data\\audio\\jukesong": schl_bytes(6, 330),
                         "data\\audio\\blip": schl_bytes(1, 500),
                         "data\\models\\car.geo": b"\x01\x02" * 4000})
        zdir, zz0 = zz_pack([b"\x07" * 5000, schl_pack(schl_bytes(6, 220), schl_bytes(7, 260), schl_bytes(1, 300))])
        iso = make_iso({"SYSTEM.CNF": b"BOOT2 = cdrom0:\\SLES_999.99;1\r\n",
                        "DATA/AUDIO/JUKEBOX.BIG": big, "GAME/ZDIR.BIN": zdir, "GAME/ZZDATA0.BIN": zz0})
        ps2 = os.path.join(self.roms, "ps2")
        os.makedirs(ps2)
        path = os.path.join(ps2, "EA Game.iso")
        with open(path, "wb") as fh:
            fh.write(iso)
        return path

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_rip_ea_big_zdir_and_schl_pack(self):
        path = self._ea_disc()
        res = Ripper(self.opts()).rip(path, "ps2")
        labels = sorted(os.path.splitext(os.path.basename(p))[0] for p in res.stream_tracks)
        self.assertEqual(labels, [
            "DATA - AUDIO - JUKEBOX.BIG - data - audio - jukesong",
            "GAME - ZDIR.BIN - 0001",
            "GAME - ZDIR.BIN - 0001 (2)",
        ], res.warnings)

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_schl_pack_streams_map_as_subsongs(self):
        path = self._ea_disc()
        prof = os.path.join(self.d, "ea.json")
        with open(prof, "w") as fh:
            json.dump({"title": "EA Game", "platform": "ps2", "only_mapped": True, "tracks": [
                {"match": "GAME/ZDIR.BIN/0001.asf", "subsong": 2, "title": "Second Song", "number": 1}]}, fh)
        res = Ripper(self.opts(profile_path=prof)).rip(path, "ps2")
        # .flac or .wav depending on whether an encoder is installed (CI has none)
        names = [os.path.splitext(os.path.basename(p))[0] for p in res.stream_tracks]
        self.assertEqual(names, ["01 - Second Song"], res.warnings)
        report = inspect(path, self.opts(), probe=True)
        pack = next(f for f in report["files"] if f["path"] == "GAME/ZDIR.BIN/0001.asf")
        self.assertEqual(pack["subsongs"], 3)

    def test_emulation_path_from_settings(self):
        cfg = os.path.join(self.d, ".config", "EmuDeck")
        os.makedirs(cfg)
        with open(os.path.join(cfg, "settings.sh"), "w") as fh:
            fh.write('emulationPath="/run/media/mmcblk0p1/Emulation"\n')
        self.assertEqual(library.emulation_path(self.d), "/run/media/mmcblk0p1/Emulation")

    def test_roms_path_setting_and_symlinks(self):
        # EmuDeck on SD card: romsPath points elsewhere, system folder is a symlink
        sd = os.path.join(self.d, "sd", "Emulation", "roms")
        real_ps2 = os.path.join(self.d, "sd", "ps2real")
        os.makedirs(sd)
        os.makedirs(os.path.join(real_ps2, "sub"))
        os.symlink(real_ps2, os.path.join(sd, "ps2"))
        os.symlink(os.path.join(real_ps2, "sub"), os.path.join(real_ps2, "linked"))  # nested symlink
        with open(os.path.join(real_ps2, "sub", "Game.iso"), "wb") as fh:
            fh.write(make_iso({"BGM.WAV": wav_bytes(1)}))
        cfg = os.path.join(self.d, ".config", "EmuDeck")
        os.makedirs(cfg)
        with open(os.path.join(cfg, "settings.sh"), "w") as fh:
            fh.write(f'emulationPath=/nowhere\nromsPath="{sd}"\n')
        self.assertEqual(library.default_roms_dir(self.d), sd)
        games = library.scan(sd)
        self.assertEqual([g.name for g in games], ["Game"])  # found once despite two routes
        diag = library.diagnose(self.d)
        self.assertEqual(diag["systems"], {"ps2": 1})

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_ps3_folder_game(self):
        game = os.path.join(self.roms, "ps3", "BLUS00000.ps3")
        usr = os.path.join(game, "PS3_GAME", "USRDIR", "sound")
        os.makedirs(usr)
        # Minimal PARAM.SFO with TITLE
        key, val = b"TITLE\x00", "Folder Game".encode() + b"\x00"
        key_off, data_off = 20 + 16, 20 + 16 + 8
        sfo = b"\x00PSF" + struct.pack("<IIII", 0x0101, key_off, data_off, 1)
        sfo += struct.pack("<HHIII", 0, 0x0204, len(val), 128, 0)
        sfo += key.ljust(8, b"\x00") + val.ljust(128, b"\x00")
        with open(os.path.join(game, "PS3_GAME", "PARAM.SFO"), "wb") as fh:
            fh.write(sfo)
        with open(os.path.join(usr, "theme.wav"), "wb") as fh:
            fh.write(wav_bytes(6))
        games = library.scan(self.roms)
        self.assertEqual([(g.system, g.name) for g in games], [("ps3", "Folder Game")])
        res = Ripper(self.opts()).rip(games[0].path, "ps3")
        self.assertEqual(len(res.stream_tracks), 1, res.warnings)

    def test_companion_files_kept_together(self):
        """EA-style .mpf header + .mus data (and .abk + .ast in another folder) must be
        extracted side by side with original names; data files aren't decoded alone."""
        from discrip import ripper as R
        iso = make_iso({
            "SOUND/PFDATA/MUSIC.MPF": b"PFDx" + b"\x00" * 5000,
            "SOUND/PFDATA/TRACK.MUS": b"SCHl" + b"\x00" * 9000,
            "SOUND/STRMBANK/AMB.ABK": b"ABKC" + b"\x00" * 5000,
            "SOUND/STREAMS/AMB.AST": b"SCHl" + b"\x00" * 9000,
        })
        path = os.path.join(self.d, "ea.iso")
        with open(path, "wb") as fh:
            fh.write(iso)
        seen = []
        orig = R.vgmstream_decode
        R.vgmstream_decode = lambda src, out, o, m: (seen.append((os.path.basename(src), sorted(os.listdir(os.path.dirname(src))))), [])[1]
        orig_find = R.tools.find_vgmstream
        R.tools.find_vgmstream = lambda: "/bin/true"
        try:
            Ripper(self.opts(cdda=False)).rip(path, "ps2")
        finally:
            R.vgmstream_decode = orig
            R.tools.find_vgmstream = orig_find
        self.assertEqual(sorted(seen), [("AMB.ABK", ["AMB.ABK", "AMB.AST"]),
                                        ("MUSIC.MPF", ["MUSIC.MPF", "TRACK.MUS"])])


if __name__ == "__main__":
    unittest.main()
