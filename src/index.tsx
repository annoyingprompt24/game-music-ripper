import {
  ButtonItem,
  Dropdown,
  Field,
  PanelSection,
  PanelSectionRow,
  ProgressBarWithInfo,
  SliderField,
  TextField,
  ToggleField,
  staticClasses,
} from "@decky/ui";
import { addEventListener, callable, definePlugin, removeEventListener, toaster } from "@decky/api";
import { useEffect, useMemo, useState } from "react";
import { FaCompactDisc } from "react-icons/fa";

type Game = { system: string; system_name: string; name: string; path: string; size: number; ripped: boolean };
type Settings = {
  cdda: boolean; streams: boolean; fmt: "flac" | "wav"; min_seconds: number; loops: number;
  deep_scan: boolean; skip_ripped: boolean; output_root: string; roms_path: string;
};
type Diag = {
  settings_emulationPath: string | null; settings_romsPath: string | null; candidates: string[];
  roms_dir: string; roms_dir_exists: boolean; systems: Record<string, number>;
};
type Info = {
  settings: Settings;
  paths: { emulation: string; roms: string; output: string; candidates: string[] };
  tools: { vgmstream: string | null; chdman: string | null; encoder: string | null; dolphin_tool: string | null };
  version: string;
};
type Status = {
  running: boolean; queue: number; done: number; game: string; step: string; fraction: number;
  log: string[]; results: { game: string; cdda: number; streams: number; warnings: string[] }[];
};

const getSettings = callable<[], Info>("get_settings");
const setSetting = callable<[key: string, value: unknown], boolean>("set_setting");
const scan = callable<[], Game[]>("scan");
const rip = callable<[paths: string[]], boolean>("rip");
const getStatus = callable<[], Status>("get_status");
const cancelRip = callable<[], boolean>("cancel_rip");
const diagnose = callable<[], Diag>("diagnose");

const ALL = "__all__";

function Content() {
  const [info, setInfo] = useState<Info | null>(null);
  const [games, setGames] = useState<Game[]>([]);
  const [scanning, setScanning] = useState(false);
  const [system, setSystem] = useState<string>(ALL);
  const [status, setStatus] = useState<Status | null>(null);
  const [showSettings, setShowSettings] = useState(false);
  const [diag, setDiag] = useState<Diag | null>(null);
  const [romsDraft, setRomsDraft] = useState("");

  const refresh = async () => {
    setScanning(true);
    try {
      setGames(await scan());
      setDiag(await diagnose());
      setInfo(await getSettings());
    } finally {
      setScanning(false);
    }
  };

  useEffect(() => {
    getSettings().then(setInfo);
    getStatus().then(setStatus);
    refresh();
    const onProgress = addEventListener<[string, string, number, number, number]>(
      "rip_progress",
      () => { getStatus().then(setStatus); },
    );
    const onDone = addEventListener<[Status["results"]]>("rip_finished", (results) => {
      getStatus().then(setStatus);
      const tracks = results.reduce((n, r) => n + r.cdda + r.streams, 0);
      toaster.toast({ title: "Game Music Ripper", body: `Finished: ${tracks} tracks from ${results.length} game(s)` });
      refresh();
    });
    const poll = setInterval(() => getStatus().then(setStatus), 2000);
    return () => {
      removeEventListener("rip_progress", onProgress);
      removeEventListener("rip_finished", onDone);
      clearInterval(poll);
    };
  }, []);

  const systems = useMemo(() => {
    const m = new Map<string, string>();
    games.forEach((g) => m.set(g.system, g.system_name));
    return [...m.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  }, [games]);

  const visible = games.filter((g) => system === ALL || g.system === system);

  const update = async <K extends keyof Settings>(key: K, value: Settings[K]) => {
    await setSetting(key, value);
    setInfo((i) => (i ? { ...i, settings: { ...i.settings, [key]: value } } : i));
    if (key === "roms_path") refresh();
  };

  const start = async (paths: string[]) => {
    const ok = await rip(paths);
    if (!ok) toaster.toast({ title: "Game Music Ripper", body: "A rip is already running" });
    getStatus().then(setStatus);
  };

  const s = info?.settings;
  const missingVgm = info && !info.tools.vgmstream;

  return (
    <>
      {status?.running && (
        <PanelSection title="Ripping">
          <PanelSectionRow>
            <ProgressBarWithInfo
              nProgress={((status.done + status.fraction) / Math.max(1, status.queue)) * 100}
              sOperationText={`${status.game} (${Math.min(status.done + 1, status.queue)}/${status.queue})`}
              description={status.step}
            />
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={() => cancelRip()}>Cancel</ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      )}

      <PanelSection title="Library">
        {missingVgm && (
          <PanelSectionRow>
            <Field label="vgmstream not installed" description="Only CD audio tracks will be ripped. See the plugin README to add vgmstream-cli." />
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <Dropdown
            rgOptions={[{ data: ALL, label: `All systems (${games.length})` },
              ...systems.map(([id, name]) => ({
                data: id, label: `${name} (${games.filter((g) => g.system === id).length})`,
              }))]}
            selectedOption={system}
            onChange={(o) => setSystem(o.data)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            disabled={status?.running || visible.length === 0}
            onClick={() => start(visible.filter((g) => !(s?.skip_ripped && g.ripped)).map((g) => g.path))}
          >
            Rip all shown ({visible.filter((g) => !(s?.skip_ripped && g.ripped)).length})
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={scanning} onClick={refresh}>
            {scanning ? "Scanning…" : "Rescan ROMs"}
          </ButtonItem>
        </PanelSectionRow>
        {visible.map((g) => (
          <PanelSectionRow key={g.path}>
            <ButtonItem
              layout="below"
              disabled={status?.running}
              label={g.name}
              description={`${g.system_name}${g.ripped ? " · ✓ ripped" : ""}`}
              onClick={() => start([g.path])}
            >
              {g.ripped ? "Rip again" : "Rip music"}
            </ButtonItem>
          </PanelSectionRow>
        ))}
      </PanelSection>

      <PanelSection title="ROM folder">
        <PanelSectionRow>
          <Field
            label={diag?.roms_dir_exists === false ? "⚠ Folder not found" : "Scanning"}
            description={info?.paths.roms ?? "…"}
          />
        </PanelSectionRow>
        {diag && diag.roms_dir_exists && (
          <PanelSectionRow>
            <Field
              label="Found"
              description={Object.keys(diag.systems).length
                ? Object.entries(diag.systems).map(([k, n]) => `${k}: ${n}`).join(" · ")
                : "No disc images in any system folder"}
            />
          </PanelSectionRow>
        )}
        {info && info.paths.candidates.length > 1 && (
          <PanelSectionRow>
            <Dropdown
              rgOptions={[{ data: "", label: "Auto-detect" },
                ...info.paths.candidates.map((c) => ({ data: c, label: c }))]}
              selectedOption={info.settings.roms_path}
              onChange={(o) => update("roms_path", o.data)}
            />
          </PanelSectionRow>
        )}
        <PanelSectionRow>
          <TextField
            label="Custom ROM folder"
            description="e.g. /run/media/deck/SD/Emulation/roms. Leave empty to auto-detect."
            value={romsDraft || info?.settings.roms_path || ""}
            onChange={(e) => setRomsDraft(e.target.value)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => { update("roms_path", romsDraft.trim()); setRomsDraft(""); }}>
            Use this folder
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Settings">
        <PanelSectionRow>
          <ToggleField label="Show settings" checked={showSettings} onChange={setShowSettings} />
        </PanelSectionRow>
        {showSettings && s && (
          <>
            <PanelSectionRow>
              <ToggleField label="CD audio tracks" description="Red Book audio tracks (PS1, Saturn, Sega CD, PC Engine CD, Dreamcast…)" checked={s.cdda} onChange={(v) => update("cdda", v)} />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField label="Streamed music" description="Decode in-game audio files with vgmstream (ADX, HCA, XA, VAG, AT3, BRSTM…)" checked={s.streams} onChange={(v) => update("streams", v)} />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField label="Deep scan" description="Try every file, not just known audio extensions. Slower, finds more." checked={s.deep_scan} onChange={(v) => update("deep_scan", v)} />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField label="Skip already ripped" checked={s.skip_ripped} onChange={(v) => update("skip_ripped", v)} />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField label="FLAC output" description={info?.tools.encoder ? "Off = WAV" : "No FLAC encoder found, WAV will be written"} checked={s.fmt === "flac"} onChange={(v) => update("fmt", v ? "flac" : "wav")} />
            </PanelSectionRow>
            <PanelSectionRow>
              <SliderField label="Minimum track length" description="Shorter clips (sound effects, jingles) are dropped" value={s.min_seconds} min={0} max={120} step={5} showValue valueSuffix="s" onChange={(v) => update("min_seconds", v)} />
            </PanelSectionRow>
            <PanelSectionRow>
              <SliderField label="Loops for looping tracks" value={s.loops} min={1} max={4} step={1} showValue onChange={(v) => update("loops", v)} />
            </PanelSectionRow>
            <PanelSectionRow>
              <Field label="Output folder" description={info?.paths.output} />
            </PanelSectionRow>
            <PanelSectionRow>
              <Field
                label="Helpers"
                description={`vgmstream: ${info?.tools.vgmstream ? "✓" : "✗"} · chdman: ${info?.tools.chdman ? "✓" : "✗"} · FLAC: ${info?.tools.encoder ?? "✗"} · dolphin-tool: ${info?.tools.dolphin_tool ? "✓" : "✗"}`}
              />
            </PanelSectionRow>
          </>
        )}
      </PanelSection>

      {status && status.log.length > 0 && (
        <PanelSection title="Log">
          {status.log.slice(-8).map((l, i) => (
            <PanelSectionRow key={i}>
              <div style={{ fontSize: "11px", wordBreak: "break-word", opacity: 0.8 }}>{l}</div>
            </PanelSectionRow>
          ))}
        </PanelSection>
      )}
    </>
  );
}

export default definePlugin(() => ({
  name: "Game Music Ripper",
  titleView: <div className={staticClasses.Title}>Game Music Ripper</div>,
  content: <Content />,
  icon: <FaCompactDisc />,
  onDismount() {},
}));
