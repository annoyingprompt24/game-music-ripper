# Game Music Ripper (Decky plugin for EmuDeck)

[![CI](https://github.com/annoyingprompt24/game-music-ripper/actions/workflows/ci.yml/badge.svg)](https://github.com/annoyingprompt24/game-music-ripper/actions/workflows/ci.yml)

Rips soundtracks from the disc images in your EmuDeck library, straight from the Steam Deck's Quick Access menu.

- **CD audio tracks**: Red Book audio straight off the disc image, losslessly. Covers PS1, Saturn, Sega/Mega-CD, PC Engine/TurboGrafx-CD, Neo Geo CD, 3DO, PC-FX and Dreamcast (GDI).
- **Streamed music**: walks the disc's filesystem, pulls out audio files and decodes them with [vgmstream](https://github.com/vgmstream/vgmstream). This covers ADX/AFS, HCA/AWB, XA, VAG, AT3/AT9, BRSTM/DSP/AST/HPS, XWB and around 40 more formats. Covers PS1, PS2, PSP, Dreamcast, GameCube and Wii.
- Output goes to `<Emulation>/music/<system>/<game>/` as tagged FLAC (or WAV), with an `.m3u` playlist per game.
- Short clips under 30s (configurable) are dropped, which keeps sound effects out.

Only rip discs you own. The plugin reads images that are already in your library and never downloads game content.

## Game profiles (community)

Many games keep their music in proprietary archives, raw audio, or files split into intro and loop, so automatic detection only gets part of the way. **Game profiles** are small JSON files, one per game, that say where the music is, how to decode it and what each track is called. They're matched automatically by disc serial (e.g. `SLUS-21234`).

- Browse or add profiles in [`profiles/`](profiles/)
- Write one: [CONTRIBUTING.md](CONTRIBUTING.md#writing-a-game-profile). The `inspect` and `new-profile` commands do most of the work
- Game not ripping? [Open a profile request](../../issues/new?template=game-not-ripping.yml) with the `inspect` output

Archives in CRI's CVM (`.cvm`) and AFS (`.afs`) formats, common in the PS2 era, open automatically and appear as folders.

## Supported images

| Format | CD audio | Streams | Needs |
|---|---|---|---|
| `.cue` + `.bin` (single or per-track) | ✓ | ✓ | — |
| `.gdi` (Dreamcast) | ✓ | ✓ | — |
| `.chd` | ✓ | ✓ | `chdman` (EmuDeck's CHD tool, or put it in `bin/`) |
| `.iso` (PS2, PSP, PS1 cooked) | — | ✓ | — |
| `.cso` (PSP) | — | ✓ | — |
| `.iso`/`.gcm` GameCube | — | ✓ | — |
| Wii `.iso`/`.wbfs`, any `.rvz`/`.wia`/`.gcz` | — | ✓ | `dolphin-tool` (picked up from EmuDeck's Dolphin flatpak automatically) |

## Install

1. **vgmstream** (needed for streamed music; CD audio works without it). In Desktop Mode, open Konsole:
   ```bash
   bash scripts/install-vgmstream.sh      # installs to ~/.local/bin, no sudo needed
   ```
2. **Plugin**: download `game-music-ripper.zip` from the [latest release](../../releases/latest). Then in Decky go to Settings → Developer → *Install Plugin from ZIP*. To build it yourself instead, run `scripts/package.sh` (needs Node).
3. **FLAC** (optional): the plugin uses `flac` or `ffmpeg` if either is on PATH, or a copy placed in the plugin's `bin/`. If neither is found it writes WAV.

## Use

Open the Quick Access menu, then Game Music Ripper. Pick a system, then **Rip music** on a game or **Rip all shown**. Progress, cancel and a log are in the panel, and you get a toast when the rip finishes.

Settings:
- toggle CD audio and streams
- **Deep scan**: tries every file rather than only known audio extensions
- minimum track length
- loop count for looping BGM
- FLAC or WAV
- skip games already ripped

## Command line (Desktop Mode / SSH)

```bash
python3 cli.py tools                       # which helpers were found
python3 cli.py list                        # disc games in your EmuDeck library
python3 cli.py rip "~/Emulation/roms/psx/Game (USA).cue" --system psx
python3 cli.py rip-all --system ps2 --min-seconds 45
python3 cli.py where                       # which ROM folders were detected
python3 cli.py identify IMAGE              # disc serial + matching profile
python3 cli.py inspect IMAGE --probe       # what's on the disc and what decodes
python3 cli.py new-profile IMAGE           # starter profile for contributors
```

## How it works

```
image ──► .chd? ──chdman──► cue/bin or iso
      ├─► .cue/.gdi ──► AUDIO tracks ──► WAV ──► FLAC  (CD Audio/)
      │             └─► data track ──► ISO9660 (raw 2352 / Mode2 / DC HD area)
      ├─► .iso/.cso ──► ISO9660 or GameCube FST
      └─► Wii / RVZ ──dolphin-tool extract──► directory
                         │
           audio-ish files (+ AFS unpacked) ──vgmstream──► WAV ──► FLAC  (Streams/)
```

PS1 XA/STR files flagged Mode 2 Form 2 are copied as raw 2352-byte sectors, which is the layout vgmstream needs to decode them.

## Limits

- Many PS2/PS3-era games store music in custom archives or banks. Deep scan picks up anything vgmstream recognises. The rest needs a [game profile](CONTRIBUTING.md) or a new container reader.
- PS3 and Xbox images are listed if present, but their filesystems aren't parsed yet.
- Sequenced music (PS1 SEQ/VAB, GC/Wii BRSEQ, N64-style) isn't audio until a synth plays it, so it's out of scope.

## Develop

```bash
pnpm install && pnpm build                 # frontend -> dist/index.js
pip install pycdlib                        # test-only dependency
python3 -m unittest discover -s tests -v   # builds synthetic PS1/PS2/PSP/GC discs and rips them
python3 scripts/validate_profiles.py       # check profiles against profiles/schema.json
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for the full developer guide.
