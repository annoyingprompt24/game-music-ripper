## What

<!-- New profile? Engine change? -->

## Profile checklist (skip if not a profile PR)

- [ ] File is `profiles/<platform>/<FIRST-SERIAL>.json`
- [ ] `python3 scripts/validate_profiles.py` passes
- [ ] Tested with `python3 cli.py rip "<image>" --profile <file>` on my own disc
- [ ] Track titles come from the game / official soundtrack listing, not guesses
- [ ] No audio, game files or keys included

## Engine checklist

- [ ] `python3 -m unittest discover -s tests` passes
- [ ] Added a synthetic-disc test for the new format/behaviour
