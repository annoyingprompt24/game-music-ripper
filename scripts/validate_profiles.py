#!/usr/bin/env python3
"""Validate every profile in profiles/ (and docs/examples/) against profiles/schema.json.

Checks beyond the schema: serials are normalised, no serial is claimed by two
profiles, file name matches the first serial. Exit code 1 on any problem.
Uses `jsonschema` when installed (CI installs it); otherwise does structural checks only.
"""
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "py_modules"))
from discrip.discid import norm_serial  # noqa: E402


def main() -> int:
    schema = json.load(open(os.path.join(ROOT, "profiles", "schema.json"), encoding="utf-8"))
    try:
        import jsonschema
        validator = jsonschema.Draft7Validator(schema)
    except ImportError:
        validator = None
        print("note: jsonschema not installed, running basic checks only")
    files = sorted(glob.glob(os.path.join(ROOT, "profiles", "**", "*.json"), recursive=True))
    files = [f for f in files if os.path.basename(f) != "schema.json"]
    files += sorted(glob.glob(os.path.join(ROOT, "docs", "examples", "*.json")))
    problems, owners = [], {}
    for f in files:
        rel = os.path.relpath(f, ROOT)
        try:
            data = json.load(open(f, encoding="utf-8"))
        except ValueError as e:
            problems.append(f"{rel}: invalid JSON: {e}")
            continue
        if validator:
            for err in validator.iter_errors(data):
                loc = "/".join(str(p) for p in err.absolute_path) or "(root)"
                problems.append(f"{rel}: {loc}: {err.message}")
        for key in ("title", "platform"):
            if key not in data:
                problems.append(f"{rel}: missing '{key}'")
        if not data.get("serials") and not data.get("match_names"):
            problems.append(f"{rel}: needs 'serials' (preferred) or 'match_names'")
        for s in data.get("serials", []):
            if norm_serial(s) != s:
                problems.append(f"{rel}: serial '{s}' should be written '{norm_serial(s)}'")
            if s in owners and "examples" not in rel:
                problems.append(f"{rel}: serial {s} already claimed by {owners[s]}")
            owners.setdefault(s, rel)
        if "examples" not in rel and data.get("serials"):
            want = f"{data['serials'][0]}.json"
            if os.path.basename(f) != want:
                problems.append(f"{rel}: name the file {want}")
            if os.path.basename(os.path.dirname(f)) != data.get("platform"):
                problems.append(f"{rel}: put it in profiles/{data.get('platform')}/")
    for p in problems:
        print(p)
    print(f"{len(files)} profile(s) checked, {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
