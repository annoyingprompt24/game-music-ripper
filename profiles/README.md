# Game profiles

One JSON file per game layout: `profiles/<platform>/<FIRST-SERIAL>.json`, e.g. `profiles/ps2/SLUS-21234.json`.

- Format: [`schema.json`](schema.json). VS Code validates and autocompletes it automatically in this repo.
- How to write one: [CONTRIBUTING.md](../CONTRIBUTING.md#writing-a-game-profile)
- Full example of every feature: [`docs/examples/example-profile.json`](../docs/examples/example-profile.json)
- Local/private profiles (not committed) can go in `~/.config/game-music-ripper/profiles/`, and override bundled ones.
