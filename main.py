"""Decky Loader backend for Game Music Ripper."""
import asyncio
import json
import os
import threading
import time

import decky  # provided by Decky Loader

from discrip import __version__, library, profiles, tools
from discrip.ripper import Cancelled, RipOptions, Ripper, already_ripped

DEFAULT_SETTINGS = {
    "cdda": True,
    "streams": True,
    "fmt": "flac",
    "min_seconds": 30,
    "loops": 2,
    "deep_scan": False,
    "skip_ripped": True,
    "output_root": "",  # empty = <emulationPath>/music
    "roms_path": "",    # empty = auto-detect
}


class Plugin:
    # ------------------------------------------------------------ lifecycle
    async def _main(self):
        self.loop = asyncio.get_event_loop()
        self.home = decky.DECKY_USER_HOME
        self.settings_path = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")
        self.settings = self._load_settings()
        self.games = []
        self.cancel = threading.Event()
        self.worker = None
        self.state = {"running": False, "queue": 0, "done": 0, "game": "", "step": "",
                      "fraction": 0.0, "log": [], "results": []}
        decky.logger.info(f"Game Music Ripper {__version__} loaded")

    async def _unload(self):
        self.cancel.set()

    # ------------------------------------------------------------ settings
    def _load_settings(self):
        s = dict(DEFAULT_SETTINGS)
        try:
            with open(self.settings_path) as fh:
                s.update(json.load(fh))
        except Exception:
            pass
        return s

    def _paths(self):
        emu = library.emulation_path(self.home)
        roms = self.settings.get("roms_path") or library.default_roms_dir(self.home)
        out = self.settings.get("output_root") or os.path.join(os.path.dirname(roms.rstrip("/")), "music")
        return {"emulation": emu, "roms": roms, "output": out,
                "candidates": library.roms_candidates(self.home)}

    async def get_settings(self):
        return {"settings": self.settings, "paths": self._paths(), "tools": tools.tool_status(),
                "version": __version__}

    async def set_setting(self, key: str, value):
        if key not in DEFAULT_SETTINGS:
            return False
        self.settings[key] = value
        os.makedirs(os.path.dirname(self.settings_path), exist_ok=True)
        with open(self.settings_path, "w") as fh:
            json.dump(self.settings, fh, indent=2)
        return True

    # ------------------------------------------------------------ library
    async def diagnose(self):
        return await asyncio.to_thread(library.diagnose, self.home, self._paths()["roms"])

    async def scan(self):
        paths = self._paths()
        games = await asyncio.to_thread(library.scan, paths["roms"])
        self.games = games
        out = []
        for g in games:
            d = g.to_dict()
            d["ripped"] = already_ripped(os.path.join(paths["output"], g.system, g.name))
            out.append(d)
        return out

    # ------------------------------------------------------------ ripping
    async def get_status(self):
        s = dict(self.state)
        s["log"] = s["log"][-40:]
        return s

    async def cancel_rip(self):
        self.cancel.set()
        return True

    async def rip(self, paths: list):
        if self.state["running"]:
            return False
        by_path = {g.path: g for g in self.games}
        jobs = [by_path[p] for p in paths if p in by_path]
        if not jobs:
            return False
        self.cancel.clear()
        self.state.update(running=True, queue=len(jobs), done=0, game="", step="Starting",
                          fraction=0.0, log=[], results=[])
        self.worker = threading.Thread(target=self._run_jobs, args=(jobs,), daemon=True)
        self.worker.start()
        return True

    def _emit(self, event, *args):
        try:
            asyncio.run_coroutine_threadsafe(decky.emit(event, *args), self.loop)
        except Exception:
            pass

    def _log(self, msg):
        self.state["log"].append(f"{time.strftime('%H:%M:%S')} {msg}")
        decky.logger.info(msg)

    def _run_jobs(self, jobs):
        paths = self._paths()
        s = self.settings
        opts = RipOptions(
            output_root=paths["output"], cdda=bool(s["cdda"]), streams=bool(s["streams"]),
            fmt=s["fmt"], min_seconds=float(s["min_seconds"]), loops=float(s["loops"]),
            deep_scan=bool(s["deep_scan"]),
            profile_dirs=profiles.default_dirs(decky.DECKY_PLUGIN_DIR, self.home),
        )

        def progress(step, frac):
            self.state["step"] = step
            self.state["fraction"] = frac
            self._emit("rip_progress", self.state["game"], step, frac,
                       self.state["done"], self.state["queue"])

        try:
            for g in jobs:
                if self.cancel.is_set():
                    break
                self.state["game"] = g.name
                ripper = Ripper(opts, progress, self.cancel, self._log)
                if s.get("skip_ripped") and already_ripped(ripper.output_dir_for(g.path, g.system)) and len(jobs) > 1:
                    self._log(f"Skipping {g.name} (already ripped)")
                else:
                    self._log(f"Ripping {g.name}")
                    try:
                        res = ripper.rip(g.path, g.system)
                        summary = {"game": g.name, "cdda": len(res.cdda_tracks),
                                   "streams": len(res.stream_tracks), "warnings": res.warnings,
                                   "profile": res.profile, "serial": res.disc.get("serial"),
                                   "output": res.output_dir}
                        self.state["results"].append(summary)
                        self._log(f"{g.name}: {summary['cdda']} CD tracks, {summary['streams']} streams")
                        for w in res.warnings:
                            self._log(f"  ! {w}")
                    except Cancelled:
                        self._log("Cancelled")
                        break
                    except Exception as e:  # keep going with the rest of the queue
                        decky.logger.exception("rip failed")
                        self._log(f"Failed {g.name}: {e}")
                self.state["done"] += 1
        finally:
            self.state.update(running=False, step="Done", fraction=1.0)
            self._emit("rip_finished", self.state["results"])
