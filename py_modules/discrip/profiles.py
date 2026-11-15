"""Community game profiles: per-game JSON files that tell the ripper where a game's
music lives, how to decode it, and what each track is called.

Profiles are matched by disc serial (preferred) or by image file name. Bundled
profiles live in <plugin>/profiles/; user profiles in
~/.config/game-music-ripper/profiles/ override bundled ones with the same serial.
See CONTRIBUTING.md and profiles/schema.json for the format.
"""
from __future__ import annotations

import fnmatch
import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .discid import DiscInfo, norm_serial

PROFILE_VERSION = 1


def gmatch(pattern: str, path: str) -> bool:
    """Case-insensitive glob over '/'-separated disc paths. '*' crosses folders."""
    return fnmatch.fnmatchcase(path.lower(), pattern.lower().lstrip("/"))


@dataclass
class Profile:
    source: str
    data: Dict[str, Any]

    # convenience accessors -------------------------------------------------
    @property
    def title(self) -> str:
        return self.data.get("title", "")

    @property
    def serials(self) -> List[str]:
        return [norm_serial(s) for s in self.data.get("serials", [])]

    def get(self, key, default=None):
        return self.data.get(key, default)

    def includes(self) -> List[str]:
        pats = list(self.data.get("include", []))
        pats += [t["match"] for t in self.data.get("tracks", []) if "match" in t]
        pats += [t["match"] for t in self.data.get("txth", []) if "match" in t]
        return pats

    def is_included(self, path: str) -> Optional[bool]:
        """True/False if the profile decides, None if it has no include list."""
        if any(gmatch(p, path) for p in self.data.get("exclude", [])):
            return False
        inc = self.includes()
        if not inc:
            return None
        return any(gmatch(p, path) for p in inc)

    def txth_for(self, path: str) -> Optional[str]:
        for t in self.data.get("txth", []):
            if gmatch(t["match"], path):
                body = t["body"]
                return "\n".join(body) if isinstance(body, list) else body
        return None

    def container_rule(self, path: str) -> Optional[dict]:
        for c in self.data.get("containers", []):
            if gmatch(c["match"], path):
                return c
        return None

    def track_for(self, path: str, subsong: int) -> Optional[dict]:
        for t in self.data.get("tracks", []):
            if "match" in t and gmatch(t["match"], path):
                if "subsong" not in t or int(t["subsong"]) == subsong:
                    return t
        return None

    def cdda_title(self, number: int) -> Optional[dict]:
        for t in self.data.get("cdda", []):
            if int(t.get("track", -1)) == number:
                return t
        return None


@dataclass
class ProfileDB:
    dirs: List[str]
    by_serial: Dict[str, Profile] = field(default_factory=dict)
    by_name: List[Profile] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @classmethod
    def load(cls, dirs: List[str]) -> "ProfileDB":
        db = cls(dirs=[d for d in dirs if d])
        for d in db.dirs:  # later dirs override earlier ones
            if not os.path.isdir(d):
                continue
            for root, _, files in os.walk(d):
                for f in sorted(files):
                    if f.endswith(".json") and f != "schema.json":
                        db._add(os.path.join(root, f))
        return db

    def _add(self, path: str):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as e:
            self.errors.append(f"{path}: {e}")
            return
        p = Profile(path, data)
        for s in p.serials:
            self.by_serial[s] = p
        if data.get("match_names"):
            self.by_name.append(p)

    def find(self, info: DiscInfo, image_path: str = "") -> Optional[Profile]:
        if info.serial and norm_serial(info.serial) in self.by_serial:
            return self.by_serial[norm_serial(info.serial)]
        base = os.path.basename(image_path.rstrip("/"))
        for p in reversed(self.by_name):
            if any(fnmatch.fnmatch(base.lower(), pat.lower()) for pat in p.get("match_names", [])):
                return p
        return None


def load_file(path: str) -> Profile:
    with open(path, encoding="utf-8") as fh:
        return Profile(path, json.load(fh))


def default_dirs(plugin_dir: str, home: str) -> List[str]:
    return [os.path.join(plugin_dir, "profiles"),
            os.path.join(home, ".config", "game-music-ripper", "profiles")]
