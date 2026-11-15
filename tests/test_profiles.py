"""Disc identification, nested containers and community game profiles."""
import json
import os
import struct
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "py_modules"))

from test_rip import HAVE_VGM, afs_bytes, make_iso, pcm_sine, wav_bytes  # noqa: E402
from discrip.discid import norm_serial, parse_system_cnf  # noqa: E402
from discrip.profiles import ProfileDB  # noqa: E402
from discrip.ripper import RipOptions, Ripper, inspect, profile_template  # noqa: E402


def cvm_bytes(iso: bytes) -> bytes:
    """CRI CVM: 0x1800-byte header (CVMH/ZONE/ROFS) then a plain ISO9660 image."""
    hdr = bytearray(0x1800)
    hdr[0:4] = b"CVMH"
    hdr[0x800:0x804] = b"ZONE"
    hdr[0x1000:0x1004] = b"ROFS"
    return bytes(hdr) + iso


def afs_with_names(blobs_named):
    blobs = [b for _, b in blobs_named]
    data = bytearray(afs_bytes(blobs))
    count = len(blobs)
    name_off = len(data)
    table = b""
    for name, _ in blobs_named:
        table += name.encode().ljust(32, b"\x00") + b"\x00" * 16
    struct.pack_into("<II", data, 8 + 8 * count, name_off, len(table))
    return bytes(data) + table


def ps2_iso(extra):
    files = {"SYSTEM.CNF": b"BOOT2 = cdrom0:\\SLUS_212.34;1\r\nVER = 1.00\r\nVMODE = NTSC\r\n"}
    files.update(extra)
    return make_iso(files)


class DiscIdTests(unittest.TestCase):
    def test_system_cnf(self):
        info = parse_system_cnf("BOOT2 = cdrom0:\\SLUS_212.34;1\r\nVER = 1.00\r\n")
        self.assertEqual((info.platform, info.serial), ("ps2", "SLUS-21234"))
        info = parse_system_cnf("BOOT = cdrom:\\SCUS_944.26;1\r\n")
        self.assertEqual((info.platform, info.serial), ("psx", "SCUS-94426"))

    def test_norm_serial(self):
        for raw in ("SLUS_212.34", "slus-21234", "SLUS21234"):
            self.assertEqual(norm_serial(raw), "SLUS-21234")


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.pdir = os.path.join(self.d, "profiles")
        os.makedirs(os.path.join(self.pdir, "ps2"))
        self.out = os.path.join(self.d, "music")

    def tearDown(self):
        self.tmp.cleanup()

    def write_iso(self, files, name="Game.iso"):
        path = os.path.join(self.d, name)
        with open(path, "wb") as fh:
            fh.write(ps2_iso(files))
        return path

    def write_profile(self, data, name="SLUS-21234.json"):
        data = {"title": "Test Game", "platform": "ps2", "serials": ["SLUS-21234"], **data}
        with open(os.path.join(self.pdir, "ps2", name), "w") as fh:
            json.dump(data, fh)

    def opts(self, **kw):
        base = dict(output_root=self.out, fmt="wav", min_seconds=5.0, loops=1.0, fade=0.0,
                    profile_dirs=[self.pdir])
        base.update(kw)
        return RipOptions(**base)

    def names(self, res):
        return sorted(os.path.basename(p) for p in res.stream_tracks)

    def test_profile_db_matching(self):
        self.write_profile({})
        self.write_profile({"serials": [], "match_names": ["Other Game*"]}, "other.json")
        db = ProfileDB.load([self.pdir])
        from discrip.discid import DiscInfo
        self.assertEqual(db.find(DiscInfo("ps2", "SLUS-21234")).title, "Test Game")
        self.assertIsNotNone(db.find(DiscInfo(), "/roms/ps2/Other Game (USA).iso"))
        self.assertIsNone(db.find(DiscInfo("ps2", "SLES-00000"), "/x/Nope.iso"))

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_include_exclude_and_track_names(self):
        path = self.write_iso({
            "SND/BGM/RACE01.WAV": wav_bytes(6, 300),
            "SND/BGM/RACE02.WAV": wav_bytes(6, 350),
            "SND/AMB/WIND.WAV": wav_bytes(9, 100),
            "SND/ODD/SONG.DAT": wav_bytes(6, 500),  # unknown extension, music anyway
        })
        self.write_profile({
            "artist": "Composer",
            "include": ["snd/bgm/*", "SND/ODD/SONG.DAT"],
            "exclude": ["*/RACE02.WAV"],
            "tracks": [{"match": "SND/BGM/RACE01.WAV", "title": "Night Drive", "number": 3}],
        })
        res = Ripper(self.opts()).rip(path, "ps2")
        self.assertEqual(res.disc["serial"], "SLUS-21234")
        self.assertEqual(res.profile, "SLUS-21234.json")
        self.assertEqual(self.names(res), ["03 - Night Drive.wav", "SND - ODD - SONG.wav"])

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_only_mapped(self):
        path = self.write_iso({"BGM/A.WAV": wav_bytes(6), "BGM/B.WAV": wav_bytes(6, 200)})
        self.write_profile({"only_mapped": True, "include": ["BGM/*"],
                            "tracks": [{"match": "BGM/B.WAV", "title": "Bee"}]})
        res = Ripper(self.opts()).rip(path, "ps2")
        self.assertEqual(self.names(res), ["01 - Bee.wav"])

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_txth_raw_pcm(self):
        # Headerless PCM that nothing could decode without a profile
        raw = pcm_sine(6, 440, rate=22050)
        path = self.write_iso({"SOUND/BGM00.RAW": raw})
        self.write_profile({
            "txth": [{"match": "SOUND/*.RAW", "body": [
                "codec = PCM16LE", "channels = 2", "sample_rate = 22050",
                "interleave = 0x2", "num_samples = data_size"]}],
            "tracks": [{"match": "SOUND/BGM00.RAW", "title": "Raw Theme"}],
        })
        res = Ripper(self.opts()).rip(path, "ps2")
        self.assertEqual(self.names(res), ["01 - Raw Theme.wav"], res.warnings)

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_cvm_and_afs_nesting_auto(self):
        inner = make_iso({"BGM/FIELD.WAV": wav_bytes(6, 260)})
        afs = afs_with_names([("battle.wav", wav_bytes(6, 410)), ("click.wav", wav_bytes(0.3))])
        path = self.write_iso({"DATA.CVM": cvm_bytes(inner), "SOUND.AFS": afs})
        res = Ripper(self.opts(profile_dirs=[])).rip(path, "ps2")
        self.assertEqual(self.names(res), ["DATA.CVM - BGM - FIELD.wav", "SOUND.AFS - battle.wav"], res.warnings)

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_container_rule_and_nested_track_mapping(self):
        afs = afs_bytes([wav_bytes(6, 410), wav_bytes(6, 220)])
        path = self.write_iso({"MUSIC.PAK": afs})  # AFS hidden behind an unknown extension
        self.write_profile({
            "containers": [{"match": "MUSIC.PAK", "type": "afs"}],
            "tracks": [{"match": "MUSIC.PAK/0001.wav", "title": "Second Song", "number": 2},
                       {"match": "MUSIC.PAK/0000.wav", "title": "First Song", "number": 1}],
        })
        res = Ripper(self.opts()).rip(path, "ps2")
        self.assertEqual(self.names(res), ["01 - First Song.wav", "02 - Second Song.wav"], res.warnings)

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_txtp_playlist_joins_segments(self):
        path = self.write_iso({"BGM/INTRO.WAV": wav_bytes(3, 300), "BGM/LOOP.WAV": wav_bytes(4, 300)})
        self.write_profile({
            "exclude": ["BGM/*"],
            "playlists": [{"title": "Full Theme", "number": 1, "files": ["BGM/*"],
                           "body": ["INTRO.WAV", "LOOP.WAV"]}],
        })
        res = Ripper(self.opts()).rip(path, "ps2")
        self.assertEqual(self.names(res), ["01 - Full Theme.wav"], res.warnings)
        import wave
        with wave.open(res.stream_tracks[0]) as w:
            self.assertAlmostEqual(w.getnframes() / w.getframerate(), 7.0, delta=0.1)

    @unittest.skipUnless(HAVE_VGM, "vgmstream-cli not available")
    def test_inspect_and_template(self):
        path = self.write_iso({"BGM/ONE.WAV": wav_bytes(6), "SE/BEEP.WAV": wav_bytes(1)})
        rep = inspect(path, self.opts(profile_dirs=[]), probe=True)
        self.assertEqual(rep["disc"]["serial"], "SLUS-21234")
        by_path = {f["path"]: f for f in rep["files"]}
        self.assertAlmostEqual(by_path["BGM/ONE.WAV"]["seconds"], 6.0, delta=0.1)
        tmpl = profile_template(rep, 5.0)
        self.assertEqual(tmpl["serials"], ["SLUS-21234"])
        self.assertEqual([t["match"] for t in tmpl["tracks"]], ["BGM/ONE.WAV"])


class RepoProfilesTests(unittest.TestCase):
    def test_bundled_profiles_valid(self):
        import subprocess
        root = os.path.dirname(HERE)
        r = subprocess.run([sys.executable, os.path.join(root, "scripts", "validate_profiles.py")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
