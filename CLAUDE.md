# CLAUDE.md: Game Music Ripper

Decky Loader plugin for Steam Deck / EmuDeck that extracts game music from disc images.

## Layout
- `main.py`: Decky backend (`class Plugin`, async methods are frontend callables). Runs rips in a worker thread, emits `rip_progress` / `rip_finished`.
- `py_modules/discrip/`: pure-Python ripping engine with no third-party deps. It must stay importable without `decky`.
  - `cuesheet.py`: CUE/GDI parsing to `Track` byte ranges
  - `sources.py`: random-access readers (plain file, CSO)
  - `iso9660.py`: ISO9660 walker, handles raw 2352 sectors + CD-XA Form 2 raw copy
  - `nintendo.py`: GameCube FST reader, GC/Wii detection
  - `containers.py`: magic sniffing (`sniff_ext`) + index parsers (EA BIG, NFSU2 ZDIR, EA SCHl stream packs via `schl_stream_ranges`)
  - `fsys.py`: `FsBase` adapters (DirFs, IsoFs, GcFs, AfsFs, BigFs, ZdirFs) + `NestedFs`, which expands .cvm/.afs/.big/.viv, NFSU2-style `ZDIR.BIN`+`ZZDATA<n>.BIN` packs and profile `containers` into virtual folders (`DATA.CVM/SOUND/X.ADX`, `NFSUNDER/ZDIR.BIN/0586.asf`). Containers are read in place through `SubSource`; never extract a whole archive. Add new archive formats here.
  - `discid.py`: disc serial/title detection (SYSTEM.CNF, UMD_DATA.BIN, PARAM.SFO, IP.BIN, GC header)
  - `profiles.py`: game profile loading/matching (`ProfileDB`), include/exclude/tracks/txth/containers lookups
  - `ripper.py`: `open_disc()` → `Ripper.rip()` pipeline, candidate selection, companions, TXTH/TXTP, EA SCHl pack splitting (each stream = a subsong), naming, FLAC finalize, manifest; `inspect()` + `profile_template()` for contributors
  - `library.py`: EmuDeck path discovery (`settings.sh` emulationPath) + ROM scan
  - `tools.py`: helper discovery; **always use `tools.run()`** (strips Decky's LD_LIBRARY_PATH)
- `src/index.tsx`: Quick Access panel (@decky/ui, @decky/api `callable`)
- `cli.py`: same engine from the shell
- `profiles/`: community game profiles `profiles/<platform>/<SERIAL>.json`, spec in `profiles/schema.json` (VS Code validates via .vscode/settings.json). Example: `docs/examples/example-profile.json`.
- `scripts/validate_profiles.py`: schema + naming + duplicate-serial checks (CI runs it)
- `tests/test_rip.py`, `tests/test_profiles.py`: synthetic disc fixtures (PS1 cue/bin, PS2 ISO with SYSTEM.CNF, PSP CSO, GameCube, CVM, AFS w/ names, TXTH raw PCM, TXTP playlist). Needs `pycdlib` + `vgmstream-cli` (put in bin/ or PATH).

## Rules
- Never write temp data to /tmp on the Deck (tmpfs = RAM). Use `<output_root>/.tmp` (see `Ripper.rip`).
- vgmstream: probe with `-I` (JSON) first. Use `-s 1 -S N` only when `streamInfo.total > 1`, because `-S 0` on a single-stream file outputs nothing.
- Backend runs as the `deck` user (no `root` flag in plugin.json), so outputs stay user-owned.
- After any engine change run: `python3 -m unittest discover -s tests -v`
- After any profile/schema change run: `python3 scripts/validate_profiles.py`
- Never invent track titles or file layouts for real games in profiles; they must come from a contributor's own disc via `cli.py inspect`.
- Profile fields are a public contract: add fields to schema.json + profiles.py + CONTRIBUTING.md together; don't rename existing ones.
- After any frontend change run: `npx tsc --noEmit -p . && pnpm build`
- Package with `scripts/package.sh` → `out/game-music-ripper.zip`

## Ideas / backlog
- Show detected serial + matched profile in the Decky panel; "open profile request" helper that writes the inspect report to a file
- Scrambled CVM support (Atlus-style), PS2 `.PAK`/`.BD+.HD` readers
- PS3 (UDF 2.50 ISO) and Xbox (XDVDFS) filesystem readers
- Per-game extractors for common proprietary packs (e.g. PS2 `.PAK`/`.BD+.HD`)
- Pull the game title from the cue/m3u parent for multi-disc sets; merge discs into one album
- Cover art from EmuDeck's downloaded_media into the FLAC tags
