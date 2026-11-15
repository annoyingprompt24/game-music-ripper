#!/usr/bin/env python3
"""Command line for the same ripping engine the plugin uses (Desktop Mode / SSH / any Linux PC).

Ripping
  python3 cli.py where                       # which ROM folders are detected
  python3 cli.py list                        # disc games in your EmuDeck library
  python3 cli.py rip IMAGE --system ps2      # rip one game
  python3 cli.py rip-all --system psx        # rip a whole system

Writing a game profile (see CONTRIBUTING.md)
  python3 cli.py identify IMAGE              # disc serial + which profile matches
  python3 cli.py inspect IMAGE --probe       # every candidate file + what vgmstream decodes
  python3 cli.py inspect IMAGE --all         # every file on the disc (find hidden music)
  python3 cli.py new-profile IMAGE           # write a starter profile to profiles/<platform>/
  python3 cli.py rip IMAGE --profile my.json # test a profile without installing it
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "py_modules"))

from discrip import library, profiles, tools  # noqa: E402
from discrip.ripper import RipOptions, Ripper, already_ripped, inspect, profile_template  # noqa: E402


def main():
    home = os.path.expanduser("~")
    emu = library.emulation_path(home)
    ap = argparse.ArgumentParser(description="Rip game music from disc images",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--roms", default=library.default_roms_dir(home))
    ap.add_argument("--out", default=os.path.join(emu, "music"))
    ap.add_argument("--format", choices=["flac", "wav"], default="flac")
    ap.add_argument("--min-seconds", type=float, default=30.0)
    ap.add_argument("--loops", type=float, default=2.0)
    ap.add_argument("--no-cdda", action="store_true")
    ap.add_argument("--no-streams", action="store_true")
    ap.add_argument("--deep", action="store_true", help="try every file with vgmstream, not just known extensions")
    ap.add_argument("--profile", help="use this profile JSON instead of auto-matching")
    ap.add_argument("--profiles-dir", action="append", default=[], help="extra profile folder (repeatable)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tools")
    sub.add_parser("where")
    sub.add_parser("list")
    r = sub.add_parser("rip")
    r.add_argument("image")
    r.add_argument("--system", default="misc")
    ra = sub.add_parser("rip-all")
    ra.add_argument("--system")
    ra.add_argument("--force", action="store_true")
    for name in ("identify", "inspect", "new-profile"):
        p = sub.add_parser(name)
        p.add_argument("image")
        if name == "inspect":
            p.add_argument("--probe", action="store_true", help="run vgmstream on each candidate")
            p.add_argument("--all", action="store_true", help="list every file, not just candidates")
            p.add_argument("--json", action="store_true")
        if name == "new-profile":
            p.add_argument("-o", "--output", help="where to write (default profiles/<platform>/<serial>.json)")
    a = ap.parse_args()

    opts = RipOptions(
        output_root=a.out, cdda=not a.no_cdda, streams=not a.no_streams, fmt=a.format,
        min_seconds=a.min_seconds, loops=a.loops, deep_scan=a.deep,
        profile_dirs=profiles.default_dirs(HERE, home) + a.profiles_dir, profile_path=a.profile,
    )
    progress = lambda msg, frac: print(f"[{frac * 100:5.1f}%] {msg}", file=sys.stderr, flush=True)  # noqa: E731

    if a.cmd == "tools":
        for k, v in tools.tool_status().items():
            print(f"{k:13} {v or '-- not found --'}")
    elif a.cmd == "where":
        print(json.dumps(library.diagnose(home, a.roms), indent=2))
    elif a.cmd == "list":
        for g in library.scan(a.roms):
            print(f"{g.system:12} {g.name}  [{g.path}]")
    elif a.cmd == "rip":
        _report(Ripper(opts, progress, log=print).rip(a.image, a.system))
    elif a.cmd == "rip-all":
        for g in library.scan(a.roms):
            if a.system and g.system != a.system:
                continue
            rp = Ripper(opts, progress, log=print)
            if not a.force and already_ripped(rp.output_dir_for(g.path, g.system)):
                print(f"skip (already ripped): {g.name}")
                continue
            print(f"=== {g.system}: {g.name}")
            _report(rp.rip(g.path, g.system))
    elif a.cmd == "identify":
        rep = inspect(a.image, opts)
        print(json.dumps({"disc": rep["disc"], "profile": rep["profile"], "warnings": rep["warnings"]}, indent=2))
    elif a.cmd == "inspect":
        rep = inspect(a.image, opts, probe=a.probe, all_files=a.all, progress=progress)
        if a.json:
            print(json.dumps(rep, indent=2))
        else:
            _print_inspect(rep)
    elif a.cmd == "new-profile":
        rep = inspect(a.image, opts, probe=True, progress=progress)
        prof = profile_template(rep, a.min_seconds)
        out = a.output or os.path.join(HERE, "profiles", prof["platform"] or "misc",
                                       f"{(prof['serials'] or [prof['title']])[0]}.json")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            json.dump(prof, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        print(f"Wrote {out} with {len(prof['tracks'])} tracks. Edit titles, then test with:\n"
              f"  python3 cli.py rip \"{a.image}\" --profile \"{out}\"")


def _print_inspect(rep):
    d = rep["disc"]
    print(f"Disc:    {d.get('platform') or '?'}  {d.get('serial') or '(no serial)'}  {d.get('title') or ''}")
    print(f"Profile: {rep['profile'] or '(none)'}")
    for t in rep["cd_tracks"]:
        print(f"  CD track {t['number']:02d}  {t['mode']:11} {t['seconds']:7.1f}s")
    for f in rep["files"]:
        if "seconds" in f:
            extra = f"{f['seconds']:7.1f}s  x{f['subsongs']:<3} {f.get('format') or ''} / {f.get('codec') or ''}"
        elif f.get("decodable") is False:
            extra = "  not decodable by vgmstream"
        else:
            extra = "" if f["candidate"] else "  (not a candidate)"
        print(f"  {f['size']:>11,}  {f['path']}  {extra}")
    for w in rep["warnings"]:
        print(f"warning: {w}")


def _report(res):
    print(f"\n{res.game}: {len(res.cdda_tracks)} CD tracks, {len(res.stream_tracks)} streams -> {res.output_dir}")
    if res.profile:
        print(f"  profile: {res.profile}")
    for w in res.warnings:
        print(f"  warning: {w}")


if __name__ == "__main__":
    main()
