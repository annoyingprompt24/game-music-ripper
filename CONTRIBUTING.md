# Contributing

The most useful contribution is a **game profile**: a small JSON file that tells the ripper where one game keeps its music and what each track is called. Profiles need no Python, and you can test them on any Linux PC or on the Deck in Desktop Mode.

Engine improvements (new container formats, new platforms) are welcome too. See [Engine changes](#engine-changes).

**Ground rules:** only work from discs you own. Never commit or attach game files, ripped audio, encryption keys or BIOS files to issues or PRs. Profiles contain paths and names only.

---

## Writing a game profile

### 0. Setup

```bash
git clone https://github.com/annoyingprompt24/game-music-ripper
cd game-music-ripper
bash scripts/install-vgmstream.sh          # vgmstream-cli -> ~/.local/bin
code .                                     # VS Code validates profiles against profiles/schema.json
```

### 1. Identify the disc

```bash
python3 cli.py identify "/path/to/Game (USA).iso"
```
```json
{ "disc": { "platform": "ps2", "serial": "SLUS-21234", "title": null }, "profile": null }
```

The serial becomes the profile's file name: `profiles/ps2/SLUS-21234.json`. If no serial is detected (some homebrew or odd dumps), use `match_names` instead.

### 2. See what's on the disc

```bash
python3 cli.py inspect "/path/to/Game.iso" --probe     # candidates + what vgmstream decodes
python3 cli.py inspect "/path/to/Game.iso" --all       # every file, including ones it skipped
```

```
  1,234,560  SOUND/BGM/TITLE.ADX     95.2s  x1   CRI ADX header / CRI ADX 4-bit ADPCM
 48,123,904  SOUND/MUSIC.MPF          3.1s  x34  EA SCHl header / ...
    204,800  SOUND/SE/ENGINE.VAG     12.0s  x1   Sony VAG header / Playstation 4-bit ADPCM
 88,000,000  DATA/BGM.BIN                       (not a candidate)
```

The most common situations, and the fix for each:

| What you see | What to do |
|---|---|
| Music decodes but there are SFX as well | `exclude` the SFX folders, name the songs in `tracks`, then set `only_mapped: true` |
| One file holds many songs (`x34`) | One `tracks` entry per song with `subsong: N` |
| Big file with an unknown extension (`DATA/BGM.BIN`) | Try `include` on it. If vgmstream can't decode it, it may be an archive (see `containers`) or raw audio (see `txth`) |
| An archive (`.PAK`, `.DAT`) that's really AFS or holds an ISO | `containers: [{ "match": "DATA/BGM.PAK", "type": "afs" }]` |
| Headerless raw audio | `txth` describes codec, channels and rate, and vgmstream decodes it |
| A song split into intro + loop files, or stems | `playlists` with a TXTP body that joins them |
| CD audio tracks | `cdda` names them |
| Nothing decodes at all | Open a [profile request](../../issues/new?template=game-not-ripping.yml) with the `--all` output. The format may need engine support |

`.cvm` (CRI CVM) and `.afs` archives open automatically. Their contents appear as folders, e.g. `DATA.CVM/SOUND/BGM01.ADX` or `BGM.AFS/0003.adx`. Use these paths in `tracks`, `include` and so on. If a CVM is scrambled you'll get a warning naming it, and that needs engine work.

### 3. Generate a starter profile

```bash
python3 cli.py new-profile "/path/to/Game.iso"
# -> profiles/ps2/SLUS-21234.json with one track entry per decodable file
```

Open it in VS Code: the schema gives autocomplete and hover docs for every field. Rename the tracks, delete the SFX entries, add `exclude`s, and fill in `album` and `artist`.

### 4. Test it

```bash
python3 cli.py rip "/path/to/Game.iso" --system ps2 --profile profiles/ps2/SLUS-21234.json --out /tmp/rip
python3 scripts/validate_profiles.py
```

Listen to the output and check track names and lengths. When the list is complete, set `"only_mapped": true` so nothing unnamed gets through.

### 5. Open a PR

One profile per PR is easiest to review. List every serial with the same file layout (other regions, Greatest Hits re-releases) in `serials`, but only ones you have checked or that are known to share the layout.

Track titles should come from the game itself (sound test or credits) or an official soundtrack listing. Don't guess. If you don't know a title, leave a descriptive name like `"Stage 3 (BGM_03)"`.

---

## Profile reference

The full spec with descriptions is in [`profiles/schema.json`](profiles/schema.json), and [`docs/examples/example-profile.json`](docs/examples/example-profile.json) uses every feature.

| Field | Purpose |
|---|---|
| `title`, `platform`, `serials` | Identity. `platform` is the EmuDeck roms folder name (`ps2`, `gc`, …) |
| `match_names` | File-name globs, for discs with no readable serial |
| `album`, `artist`, `contributors`, `notes` | Tags and documentation |
| `include` / `exclude` | Globs on disc paths. With `include`, **only** those files (plus ones named in `tracks`/`txth`) are decoded |
| `containers` | Open extra archives as folders: `afs`, `big` (EA BIG), or `iso`/`cvm` with an optional `offset` |
| `txth` | [vgmstream TXTH](https://github.com/vgmstream/vgmstream/blob/master/doc/TXTH.md) text for raw audio, written as `<file>.txth` next to each match |
| `tracks` | `match` + optional `subsong` → `title`, `artist`, `number` |
| `playlists` | [vgmstream TXTP](https://github.com/vgmstream/vgmstream/blob/master/doc/TXTP.md) songs built from several files or subsongs |
| `cdda` | `track` number → `title` for Red Book audio |
| `min_seconds`, `only_mapped` | Filtering |

Glob rules: matching ignores case, paths are separated by `/` from the disc root, and `*` also matches across folders. So `SOUND/*` matches `SOUND/BGM/A.ADX`.

User-local profiles in `~/.config/game-music-ripper/profiles/` override bundled ones with the same serial. Use that folder for testing on the Deck without rebuilding the plugin.

---

## Engine changes

```bash
pnpm install                                   # frontend deps (or npm install --legacy-peer-deps)
pip install pycdlib jsonschema                 # test-only
python3 -m unittest discover -s tests -v       # builds synthetic discs, needs vgmstream-cli
npx tsc --noEmit -p . && pnpm build            # frontend
bash scripts/package.sh                        # -> out/game-music-ripper.zip
```

- `py_modules/discrip/` must stay pure-Python with no third-party dependencies, because it runs inside Decky's bundled interpreter.
- New archive or container format: add an `FsBase` subclass in `fsys.py` and hook it into `NestedFs._open_inner`.
- New platform: add disc identification in `discid.py`, opening in `ripper.open_disc`, and a folder name in `library.SYSTEMS`.
- Every new format needs a synthetic-disc test in `tests/`. Build the fixture in code; never commit real game data.
- Always use `tools.run()` for subprocesses (it strips Decky's `LD_LIBRARY_PATH`).
