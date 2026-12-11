"""Ripping pipeline: disc image -> CD audio tracks + decoded streamed music.

Flow:  open_disc() -> identify -> match profile -> NestedFs (containers expanded)
       -> pick candidates (profile include/exclude or extension heuristics)
       -> extract with companions/TXTH -> vgmstream -> filter -> name -> FLAC
"""
from __future__ import annotations

import json
import os
import re
import shutil
import struct
import tempfile
import threading
import wave
from dataclasses import dataclass, field, asdict
from typing import Callable, List, Optional, Tuple

from . import tools
from .containers import schl_stream_ranges
from .cuesheet import Track, parse_cue, parse_gdi
from .discid import DiscInfo, identify_fs, parse_ip_bin
from .fsys import DirFs, FsBase, GcFs, IsoFs, NestedFs
from .iso9660 import Iso9660, SectorReader, detect_layout
from .nintendo import GameCubeFS, disc_kind
from .profiles import Profile, ProfileDB, gmatch, load_file
from .sources import open_source

MANIFEST = ".musicrip.json"
MANIFEST_VERSION = 2

# Extensions vgmstream decodes that are typically music (not SFX banks).
STREAM_EXTS = {
    ".adx", ".ahx", ".aix", ".hca", ".awb", ".acb", ".xa", ".str", ".vag", ".vpk", ".ads", ".ss2",
    ".svag", ".mib", ".mic", ".int", ".vgs", ".npsf", ".msf", ".at3", ".at9", ".sgd",
    ".xwb", ".brstm", ".bcstm", ".bfstm", ".bwav", ".hps", ".dsp", ".adp",
    ".sad", ".ogg", ".mp3", ".wav", ".kvs", ".ktss", ".genh", ".bgm", ".mus",
    ".acm", ".rws", ".xvag", ".lopus", ".wem", ".sfd", ".pss",
    # EA (SCHl/EAAC): NFS, SSX, FIFA, Burnout. .mus/.ast are played through their headers
    ".asf", ".abk", ".ast", ".mpf", ".map", ".lin", ".sng", ".snr", ".sns", ".sph", ".lasf",
    # PS3-era
    ".scd", ".sxd", ".nub", ".bnsf", ".mtaf", ".aa3", ".oma", ".xma", ".fsb",
}

# Header file -> data files vgmstream opens beside it (same stem, same folder).
COMPANIONS = {
    ".mpf": (".mus",), ".map": (".mus", ".lin"), ".lin": (".mus",),
    ".abk": (".ast",), ".acb": (".awb",), ".snr": (".sns",),
    ".sth": (".std",), ".xsb": (".xwb",), ".sgh": (".sgb",),
}

ProgressFn = Callable[[str, float], None]


@dataclass
class RipOptions:
    output_root: str
    cdda: bool = True
    streams: bool = True
    fmt: str = "flac"  # "flac" | "wav"
    min_seconds: float = 30.0
    loops: float = 2.0
    fade: float = 10.0
    deep_scan: bool = False  # try vgmstream on every file, not only known extensions
    max_deep_bytes: int = 64 * 1024 * 1024
    temp_root: Optional[str] = None
    profile_dirs: List[str] = field(default_factory=list)
    profile_path: Optional[str] = None  # force a specific profile file (testing)


@dataclass
class RipResult:
    game: str
    output_dir: str
    disc: dict = field(default_factory=dict)
    profile: Optional[str] = None
    cdda_tracks: List[str] = field(default_factory=list)
    stream_tracks: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


class Cancelled(Exception):
    pass


def safe_name(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", s).strip(" .")
    return s or "untitled"


def game_name_from_path(path: str) -> str:
    return safe_name(os.path.splitext(os.path.basename(path.rstrip("/")))[0])


# ---------------------------------------------------------------- WAV / encode

def write_wav_from_raw(src_path: str, start: int, end: int, dest: str) -> None:
    """Red Book CD-DA: 44.1kHz, 16-bit little-endian, stereo."""
    with open(src_path, "rb") as fh, wave.open(dest, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        fh.seek(start)
        remaining = end - start
        remaining -= remaining % 4
        while remaining > 0:
            chunk = fh.read(min(remaining, 1 << 20))
            if not chunk:
                break
            chunk = chunk[: len(chunk) - (len(chunk) % 4)]
            w.writeframesraw(chunk)
            remaining -= len(chunk)


def wav_seconds(path: str) -> float:
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except Exception:
        try:
            return max(0.0, (os.path.getsize(path) - 44) / (44100 * 4))
        except OSError:
            return 0.0


def is_silent(path: str, threshold: int = 16) -> bool:
    """True when a WAV is effectively digital silence (common for empty CD tracks)."""
    try:
        with wave.open(path, "rb") as w:
            if w.getsampwidth() != 2:
                return False
            n = w.getnframes()
            step = max(1, n // 200)
            for i in range(0, n, step):
                w.setpos(i)
                frames = w.readframes(1024)
                count = len(frames) // 2
                if count and max(abs(v) for v in struct.unpack(f"<{count}h", frames)) > threshold:
                    return False
            return True
    except Exception:
        return False


def finalize(wav_path: str, dest_no_ext: str, fmt: str, tags: dict) -> str:
    os.makedirs(os.path.dirname(dest_no_ext), exist_ok=True)
    tags = {k: str(v) for k, v in tags.items() if v not in (None, "")}
    enc = tools.find_encoder() if fmt == "flac" else None
    if enc:
        dest = dest_no_ext + ".flac"
        kind, exe = enc
        if kind == "flac":
            cmd = [exe, "-s", "-f", "-8", "-o", dest]
            for k, v in tags.items():
                cmd += ["-T", f"{k.upper()}={v}"]
            cmd.append(wav_path)
        else:
            cmd = [exe, "-y", "-loglevel", "error", "-i", wav_path]
            for k, v in tags.items():
                cmd += ["-metadata", f"{k}={v}"]
            cmd += ["-c:a", "flac", dest]
        r = tools.run(cmd, timeout=1800)
        if r.returncode == 0 and os.path.exists(dest):
            os.remove(wav_path)
            return dest
    dest = dest_no_ext + ".wav"
    shutil.move(wav_path, dest)
    return dest


# ---------------------------------------------------------------- vgmstream

def vgmstream_probe(src: str) -> Optional[dict]:
    exe = tools.find_vgmstream()
    if not exe:
        return None
    try:
        r = tools.run([exe, "-I", src], timeout=60)
        if r.returncode != 0:
            return None
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return None


def probe_seconds(info: dict) -> float:
    rate = info.get("sampleRate") or 0
    return (info.get("numberOfSamples", 0) / rate) if rate else 0.0


def vgmstream_decode(src: str, out_dir: str, opts: RipOptions, min_seconds: float) -> List[Tuple[str, int]]:
    """Decode all subsongs of src; returns [(wav_path, subsong_number_1_based)]."""
    exe = tools.find_vgmstream()
    if not exe:
        return []
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(src))[0]
    info = vgmstream_probe(src)
    if not info:
        return []
    total = int((info.get("streamInfo") or {}).get("total") or 0)
    if total <= 1 and probe_seconds(info) < min_seconds:
        return []
    pattern = os.path.join(out_dir, f"{stem}__?s.wav")
    cmd = [exe, "-o", pattern, "-l", str(opts.loops), "-f", str(opts.fade)]
    if total > 1:
        # -s first subsong, -S last subsong. Note -S 0 on a single-stream file outputs nothing.
        cmd += ["-s", "1", "-S", str(total)]
    cmd.append(src)
    try:
        tools.run(cmd, timeout=1800)
    except Exception:
        return []
    out = []
    for f in sorted(os.listdir(out_dir)):
        if f.startswith(stem + "__") and f.endswith(".wav"):
            tail = f[len(stem) + 2: -4]
            out.append((os.path.join(out_dir, f), max(1, int(tail)) if tail.isdigit() else 1))
    return out


def split_schl_pack(local: str) -> Optional[List[str]]:
    """EA files holding several back-to-back SCHl streams (NFSU2's soundtrack,
    speech banks) are cut into one .asf per stream beside the original.
    Returns the part paths in order, or None for anything that isn't a pack."""
    try:
        with open(local, "rb") as fh:
            if fh.read(4) != b"SCHl":
                return None

            def read_at(off, n):
                fh.seek(off)
                return fh.read(n)
            ranges = schl_stream_ranges(read_at, os.path.getsize(local))
            if len(ranges) < 2:
                return None
            stem = os.path.splitext(local)[0]
            parts = []
            for k, (off, n) in enumerate(ranges, 1):
                part = f"{stem}~{k:03d}.asf"
                with open(part, "wb") as out:
                    fh.seek(off)
                    while n > 0:
                        chunk = fh.read(min(n, 1 << 20))
                        if not chunk:
                            break
                        out.write(chunk)
                        n -= len(chunk)
                parts.append(part)
            return parts
    except OSError:
        return None


# ---------------------------------------------------------------- disc opening

class Disc:
    """An opened disc image: optional CD tracks + optional filesystem + identity."""

    def __init__(self):
        self.tracks: Optional[List[Track]] = None
        self.fs: Optional[FsBase] = None
        self.info = DiscInfo()
        self._closers: List[Callable] = []

    def close(self):
        for c in self._closers:
            try:
                c()
            except Exception:
                pass


def open_disc(image: str, work: str, warnings: list, progress: ProgressFn = lambda m, f: None) -> Disc:
    disc = Disc()
    ext = os.path.splitext(image)[1].lower()

    if os.path.isdir(image):  # PS3 folder-format game
        disc.fs = DirFs(image)
        disc.info = identify_fs(disc.fs)
        disc.info.platform = disc.info.platform or "ps3"
        return disc

    if ext == ".chd":
        image = _chd_extract(image, work, warnings, progress)
        if not image:
            return disc
        ext = os.path.splitext(image)[1].lower()

    if ext in (".cue", ".gdi"):
        disc.tracks = parse_gdi(image) if ext == ".gdi" else parse_cue(image)
        data = [t for t in disc.tracks if not t.is_audio]
        if data:
            t = data[-1] if ext == ".gdi" else data[0]  # DC: high-density area holds the FS
            src = open_source(t.file)
            disc._closers.append(src.close)
            base = t.disc_lba if ext == ".gdi" else 0
            reader = SectorReader(src, t.sector_size, t.start_byte, base_lba=base)
            ip = parse_ip_bin(reader.user(base))
            try:
                disc.fs = IsoFs(Iso9660(reader))
            except ValueError as e:
                warnings.append(f"Data track not readable as ISO9660: {e}")
            disc.info = (identify_fs(disc.fs) if disc.fs else DiscInfo())
            if ip and not disc.info.serial:
                disc.info = ip
        return disc

    if ext in (".rvz", ".wia", ".gcz", ".wbfs", ".nkit"):
        d = _dolphin_extract(image, work, warnings, progress)
        if d:
            disc.fs = DirFs(d)
            disc.info = _dolphin_info(d)
        return disc

    src = open_source(image)
    disc._closers.append(src.close)
    kind = disc_kind(src)
    if kind == "gc":
        gc = GameCubeFS(src)
        disc.fs = GcFs(gc)
        disc.info = DiscInfo("gc", gc.game_id, gc.title)
        return disc
    if kind == "wii":
        d = _dolphin_extract(image, work, warnings, progress)
        if d:
            disc.fs = DirFs(d)
            disc.info = _dolphin_info(d) or DiscInfo("wii")
        return disc
    layout = detect_layout(src)
    if layout is None:
        warnings.append("Unrecognised disc image format (PS3 ISOs are usually encrypted; "
                        "use the decrypted folder format)")
        return disc
    reader = SectorReader(src, layout)
    disc.fs = IsoFs(Iso9660(reader))
    disc.info = identify_fs(disc.fs)
    if not disc.info.serial:
        ip = parse_ip_bin(reader.user(0))
        if ip:
            disc.info = ip
    return disc


def _chd_extract(chd, work, warnings, progress) -> Optional[str]:
    exe = tools.find_chdman()
    if not exe:
        warnings.append("chdman not found; can't open .chd (install EmuDeck's CHD tool or put chdman in the plugin bin/ folder)")
        return None
    progress("Unpacking CHD (this can take a while)", 0.02)
    cue, binf = os.path.join(work, "disc.cue"), os.path.join(work, "disc.bin")
    r = tools.run([exe, "extractcd", "-f", "-i", chd, "-o", cue, "-ob", binf], timeout=3600)
    if r.returncode == 0 and os.path.exists(cue):
        return cue
    iso = os.path.join(work, "disc.iso")
    for sub in ("extractdvd", "extractraw"):
        r = tools.run([exe, sub, "-f", "-i", chd, "-o", iso], timeout=3600)
        if r.returncode == 0 and os.path.exists(iso):
            return iso
    warnings.append(f"chdman failed: {r.stderr.strip()[-300:]}")
    return None


def _dolphin_extract(image, work, warnings, progress) -> Optional[str]:
    cmd = tools.dolphin_tool_cmd()
    if not cmd:
        warnings.append("dolphin-tool not found; Wii and compressed GameCube images need EmuDeck's Dolphin")
        return None
    progress("Extracting disc with dolphin-tool", 0.05)
    dest = os.path.join(work, "dolphin")
    os.makedirs(dest, exist_ok=True)
    r = tools.run(cmd + ["extract", "-i", image, "-o", dest, "-q"], timeout=3600)
    if r.returncode != 0 and not any(os.scandir(dest)):
        warnings.append(f"dolphin-tool extract failed: {r.stderr.strip()[-300:]}")
        return None
    return dest


def _dolphin_info(d: str) -> DiscInfo:
    for p in glob_first(d, "sys/boot.bin"):
        with open(p, "rb") as fh:
            hdr = fh.read(0x60)
        return DiscInfo("wii" if hdr[0:1] in (b"R", b"S") else "gc", hdr[:6].decode("ascii", "replace"),
                        hdr[0x20:0x60].split(b"\x00")[0].decode("latin-1", "replace"))
    return DiscInfo()


def glob_first(root: str, rel: str) -> List[str]:
    for dirpath, _, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            if os.path.relpath(p, root).replace(os.sep, "/").lower().endswith(rel):
                return [p]
    return []


# ---------------------------------------------------------------- main entry

class Ripper:
    def __init__(self, opts: RipOptions, progress: Optional[ProgressFn] = None,
                 cancel: Optional[threading.Event] = None, log: Optional[Callable[[str], None]] = None):
        self.o = opts
        self.progress = progress or (lambda msg, frac: None)
        self.cancel = cancel or threading.Event()
        self.log = log or (lambda m: None)
        self.db = ProfileDB.load(opts.profile_dirs)

    def _check(self):
        if self.cancel.is_set():
            raise Cancelled()

    def output_dir_for(self, image: str, system: str) -> str:
        return os.path.join(self.o.output_root, safe_name(system), game_name_from_path(image))

    def _work_dir(self) -> str:
        parent = self.o.temp_root or os.path.join(self.o.output_root, ".tmp")
        os.makedirs(parent, exist_ok=True)
        return tempfile.mkdtemp(prefix="rip_", dir=parent)

    def pick_profile(self, info: DiscInfo, image: str) -> Optional[Profile]:
        if self.o.profile_path:
            return load_file(self.o.profile_path)
        return self.db.find(info, image)

    def rip(self, image: str, system: str = "misc") -> RipResult:
        game = game_name_from_path(image)
        res = RipResult(game=game, output_dir=self.output_dir_for(image, system))
        work = self._work_dir()
        disc = None
        try:
            self.progress(f"Opening {os.path.basename(image.rstrip('/'))}", 0.0)
            disc = open_disc(image, work, res.warnings, self.progress)
            res.disc = disc.info.to_dict()
            profile = self.pick_profile(disc.info, image)
            if disc.info.serial:
                self.log(f"Disc: {disc.info.platform or '?'} {disc.info.serial} {disc.info.title or ''}".strip())
            if profile:
                res.profile = os.path.basename(profile.source)
                self.log(f"Using profile: {profile.title or res.profile}")
            if self.o.cdda and disc.tracks:
                self._rip_cdda(disc.tracks, game, res, work, profile)
            if self.o.streams and disc.fs:
                fs = NestedFs(disc.fs, work, profile, res.warnings)
                disc._closers.append(fs.close)
                self._rip_streams(fs, game, res, work, profile)
            self._write_outputs(res)
        finally:
            if disc:
                disc.close()
            shutil.rmtree(work, ignore_errors=True)
        return res

    # ---- CD audio
    def _rip_cdda(self, tracks: List[Track], game, res, work, profile):
        audio = [t for t in tracks if t.is_audio and t.num_sectors > 75]  # > 1 second
        album = (profile.get("album") if profile else None) or game
        for i, t in enumerate(audio):
            self._check()
            self.progress(f"CD audio track {t.number:02d}", (i / max(1, len(audio))) * 0.5)
            tmp = os.path.join(work, f"cdda_{t.number:02d}.wav")
            write_wav_from_raw(t.file, t.start_byte, t.end_byte, tmp)
            if is_silent(tmp):
                os.remove(tmp)
                continue
            mapped = profile.cdda_title(t.number) if profile else None
            title = mapped["title"] if mapped else f"Track {t.number:02d}"
            fname = f"{t.number:02d} - {title}" if mapped else title
            dest = finalize(tmp, os.path.join(res.output_dir, "CD Audio", safe_name(fname)), self.o.fmt, {
                "title": title, "album": album, "tracknumber": t.number,
                "artist": (mapped or {}).get("artist") or (profile.get("artist") if profile else None),
            })
            res.cdda_tracks.append(dest)
            self.log(f"CD audio: {os.path.basename(dest)}")

    # ---- streamed music
    def select_candidates(self, all_files, profile: Optional[Profile]):
        """Returns (candidates, companions_fn). Shared with `cli.py inspect`."""
        by_dir: dict = {}
        by_stem: dict = {}
        for f in all_files:
            d, base = os.path.split(f[0])
            by_dir.setdefault(d.lower(), []).append(f)
            by_stem.setdefault(os.path.splitext(base)[0].lower(), []).append(f)

        def companions(path):
            d, base = os.path.split(path)
            stem, ext = os.path.splitext(base)
            want = COMPANIONS.get(ext.lower(), ())
            out = [f for f in by_stem.get(stem.lower(), [])
                   if f[0] != path and os.path.splitext(f[0])[1].lower() in want]
            if ext.lower() in (".mpf", ".map", ".lin"):  # EA: .mus names vary, take the folder's
                out += [f for f in by_dir.get(d.lower(), [])
                        if os.path.splitext(f[0])[1].lower() == ".mus" and f not in out]
            return out

        claimed = set()
        for path, _, _ in all_files:
            if os.path.splitext(path)[1].lower() in COMPANIONS:
                claimed.update(f[0] for f in companions(path))

        candidates = []
        for path, size, handle in all_files:
            ext = os.path.splitext(path)[1].lower()
            decided = profile.is_included(path) if profile else None
            if decided is False or path in claimed:
                continue
            if decided is None:
                if size < 4096 and ext not in COMPANIONS:
                    continue
                if not (ext in STREAM_EXTS or (self.o.deep_scan and size <= self.o.max_deep_bytes)):
                    continue
            if size == 0:
                continue
            candidates.append((path, size, handle))
        return candidates, companions

    def _rip_streams(self, fs: FsBase, game, res, work, profile: Optional[Profile]):
        if not tools.find_vgmstream():
            res.warnings.append("vgmstream-cli not found; streamed music skipped (CD audio still ripped)")
            return
        all_files = list(fs.files())
        candidates, companions = self.select_candidates(all_files, profile)
        min_s = float(profile.get("min_seconds", self.o.min_seconds)) if profile else self.o.min_seconds
        only_mapped = bool(profile.get("only_mapped")) if profile else False
        album = (profile.get("album") if profile else None) or game
        self.log(f"{len(candidates)} candidate audio files")
        dec_dir = os.path.join(work, "dec")
        state = {"n": 0}

        def emit(wav, title, mapped: Optional[dict], fallback_label):
            if mapped is None and only_mapped:
                os.remove(wav)
                return
            state["n"] += 1
            if mapped:
                num = int(mapped.get("number", state["n"]))
                fname = f"{num:02d} - {mapped['title']}"
            else:
                num, fname = state["n"], fallback_label
            dest = finalize(wav, os.path.join(res.output_dir, "Streams", safe_name(fname)), self.o.fmt, {
                "title": title, "album": album, "tracknumber": num,
                "artist": (mapped or {}).get("artist") or (profile.get("artist") if profile else None),
            })
            res.stream_tracks.append(dest)
            self.log(f"Stream: {os.path.basename(dest)}")

        total_jobs = len(candidates) + len(profile.get("playlists", []) if profile else [])
        for i, (path, size, handle) in enumerate(candidates):
            self._check()
            self.progress(f"Decoding {path}", 0.5 + 0.5 * i / max(1, total_jobs))
            # Each candidate gets its own folder with original names so vgmstream can
            # find companions (.mpf+.mus, .abk+.ast, .acb+.awb) and .txth headers.
            ex_dir = os.path.join(work, "ex", str(i))
            os.makedirs(ex_dir, exist_ok=True)
            local = os.path.join(ex_dir, os.path.basename(path))
            try:
                fs.extract(handle, local)
                for cpath, _, chandle in companions(path):
                    cdest = os.path.join(ex_dir, os.path.basename(cpath))
                    if not os.path.exists(cdest):
                        fs.extract(chandle, cdest)
                txth = profile.txth_for(path) if profile else None
                if txth:
                    with open(local + ".txth", "w", encoding="utf-8") as fh:
                        fh.write(txth.rstrip() + "\n")
            except Exception as e:
                res.warnings.append(f"extract failed {path}: {e}")
                shutil.rmtree(ex_dir, ignore_errors=True)
                continue
            # An EA SCHl pack decodes stream by stream; stream k counts as subsong k.
            parts = split_schl_pack(local)
            inputs = [(p, k) for k, p in enumerate(parts, 1)] if parts else [(local, None)]
            for inp, part_no in inputs:
                for wav, sub in vgmstream_decode(inp, dec_dir, self.o, min_s):
                    self._check()
                    sub = part_no or sub
                    mapped = profile.track_for(path, sub) if profile else None
                    if mapped is None and wav_seconds(wav) < min_s:
                        os.remove(wav)
                        continue
                    label = os.path.splitext(path)[0].replace("/", " - ") + (f" ({sub})" if sub > 1 else "")
                    emit(wav, mapped["title"] if mapped else label, mapped, label)
                if inp != local:
                    os.remove(inp)
            shutil.rmtree(ex_dir, ignore_errors=True)

        # Profile playlists: TXTP files that stitch segments/layers into songs
        for j, pl in enumerate(profile.get("playlists", []) if profile else []):
            self._check()
            self.progress(f"Playlist {pl.get('title', j)}", 0.5 + 0.5 * (len(candidates) + j) / max(1, total_jobs))
            ex_dir = os.path.join(work, "pl", str(j))
            os.makedirs(ex_dir, exist_ok=True)
            for path, _, handle in all_files:
                if any(gmatch(g, path) for g in pl.get("files", [])):
                    dest = os.path.join(ex_dir, os.path.basename(path))
                    if not os.path.exists(dest):
                        fs.extract(handle, dest)
                    txth = profile.txth_for(path)
                    if txth:
                        with open(dest + ".txth", "w", encoding="utf-8") as fh:
                            fh.write(txth.rstrip() + "\n")
            txtp = os.path.join(ex_dir, f"playlist_{j}.txtp")
            body = pl["body"]
            with open(txtp, "w", encoding="utf-8") as fh:
                fh.write(("\n".join(body) if isinstance(body, list) else body).rstrip() + "\n")
            outs = vgmstream_decode(txtp, dec_dir, self.o, 0)
            if not outs:
                res.warnings.append(f"playlist '{pl.get('title')}' did not decode")
            for wav, _ in outs[:1]:
                emit(wav, pl["title"], pl, pl["title"])
            shutil.rmtree(ex_dir, ignore_errors=True)

    def _write_outputs(self, res: RipResult):
        files = res.cdda_tracks + res.stream_tracks
        if not files:
            return
        os.makedirs(res.output_dir, exist_ok=True)
        with open(os.path.join(res.output_dir, f"{res.game}.m3u"), "w", encoding="utf-8") as fh:
            fh.write("#EXTM3U\n")
            for f in sorted(files):
                fh.write(os.path.relpath(f, res.output_dir) + "\n")
        with open(os.path.join(res.output_dir, MANIFEST), "w", encoding="utf-8") as fh:
            json.dump({"version": MANIFEST_VERSION, **res.to_dict()}, fh, indent=2)


# ---------------------------------------------------------------- contributor tooling

def inspect(image: str, opts: RipOptions, probe: bool = False, all_files: bool = False,
            progress: ProgressFn = lambda m, f: None) -> dict:
    """Everything a profile author needs: disc ID, matched profile, file list and
    (optionally) what vgmstream makes of each file."""
    r = Ripper(opts, progress)
    work = r._work_dir()
    warnings: list = []
    disc = None
    try:
        disc = open_disc(image, work, warnings, progress)
        profile = r.pick_profile(disc.info, image)
        out = {"image": image, "disc": disc.info.to_dict(),
               "profile": profile.source if profile else None,
               "cd_tracks": [{"number": t.number, "mode": t.mode, "seconds": round(t.num_sectors / 75, 1)}
                             for t in (disc.tracks or [])],
               "files": [], "warnings": warnings}
        if not disc.fs:
            return out
        fs = NestedFs(disc.fs, work, profile, warnings)
        disc._closers.append(fs.close)
        files = list(fs.files())
        cands, companions = r.select_candidates(files, profile)
        cand_paths = {c[0] for c in cands}
        for i, (path, size, handle) in enumerate(files):
            if not all_files and path not in cand_paths:
                continue
            entry = {"path": path, "size": size, "candidate": path in cand_paths}
            if probe and path in cand_paths:
                progress(f"Probing {path}", i / max(1, len(files)))
                ex = os.path.join(work, "probe", str(i))
                os.makedirs(ex, exist_ok=True)
                local = os.path.join(ex, os.path.basename(path))
                try:
                    fs.extract(handle, local)
                    for cpath, _, ch in companions(path):
                        fs.extract(ch, os.path.join(ex, os.path.basename(cpath)))
                    txth = profile.txth_for(path) if profile else None
                    if txth:
                        with open(local + ".txth", "w") as fh:
                            fh.write(txth)
                    parts = split_schl_pack(local)
                    info = vgmstream_probe(parts[0] if parts else local)
                    if info:
                        entry.update(codec=info.get("encoding"), format=info.get("metadataSource"),
                                     seconds=round(probe_seconds(info), 1),
                                     subsongs=len(parts) if parts else
                                     int((info.get("streamInfo") or {}).get("total") or 1) or 1,
                                     channels=info.get("channels"), rate=info.get("sampleRate"))
                    else:
                        entry["decodable"] = False
                finally:
                    shutil.rmtree(ex, ignore_errors=True)
            out["files"].append(entry)
        return out
    finally:
        if disc:
            disc.close()
        shutil.rmtree(work, ignore_errors=True)


def profile_template(report: dict, min_seconds: float = 30.0) -> dict:
    """Starter profile from an inspect(probe=True) report."""
    disc = report.get("disc") or {}
    tracks, n = [], 0
    for f in report["files"]:
        if f.get("seconds") is None:
            continue
        subs = f.get("subsongs", 1)
        if subs <= 1 and f["seconds"] < min_seconds:
            continue
        for s in range(1, subs + 1):
            n += 1
            t = {"match": f["path"], "title": os.path.splitext(os.path.basename(f["path"]))[0]
                 + (f" ({s})" if subs > 1 else ""), "number": n}
            if subs > 1:
                t["subsong"] = s
            tracks.append(t)
    return {
        "$schema": "../schema.json",
        "title": disc.get("title") or game_name_from_path(report["image"]),
        "platform": disc.get("platform") or "",
        "serials": [disc["serial"]] if disc.get("serial") else [],
        "match_names": [] if disc.get("serial") else [os.path.basename(report["image"])],
        "album": disc.get("title") or "",
        "artist": "",
        "notes": "Generated by `cli.py new-profile`. Rename tracks, drop SFX, set only_mapped when done.",
        "only_mapped": False,
        "exclude": [],
        "tracks": tracks,
    }


def already_ripped(out_dir: str) -> bool:
    return os.path.exists(os.path.join(out_dir, MANIFEST))
