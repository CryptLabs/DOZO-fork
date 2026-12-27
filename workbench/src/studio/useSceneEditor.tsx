// Scene editor page: place assets on a 3D stage, edit transforms, save revisioned scene files, and run the
// scene in simulation (SceneRuns). World transfer opens in place of the editor over the same draft.
// Reads GET /api/scenes/catalog, GET /api/scenes/{id} and GET /api/scenes/files/{id}/status; saves with
// POST /api/scenes and installs assets with POST /api/scenes/assets/{id}/install. SimulationPage renders it.
import { needsReload } from "../write";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { transferUrl, type TransferTab } from "./worldTransfer";
import { navigateInApp } from "../appNavigation";
import { PanelPending, useToast } from "../ui";
import { usePoll } from "../data";
import { site } from "../site";
import { useWorkbenchPrompt } from "../useWorkbenchPrompt";
import { useSceneNavigationGuard } from "./sceneNavigation";
import { type SceneRunControls } from "./SceneRuns";
import {
  rememberStudio,
  sceneApi,
  sceneRequest,
  type Asset,
  type Catalog,
  type SceneObject,
  type SceneRecord,
  type SceneFile,
  type Vec3,
} from "./sceneApi";


export const kindLabel: Record<Asset["kind"], string> = {
  robot: "Robot",
  box: "Rigid body",
  table: "Static support",
  usd: "USD package",
};
export const modes = [
  ["translate", "Move"],
  ["rotate", "Rotate"],
  ["scale", "Scale"],
] as const;
const initialName = "Untitled scene";
export const openingScene = "Opening saved scene";
export const displayedName = (record: SceneRecord) => record.id === record.file.head ? record.file.name : record.name;
const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));
export const needsUsd = (asset: Asset) => !!asset.source && !asset.installed && site.research_components?.usd === false;
const historyLimit = 100;
const mergeMs = 1000;
const typing = "input, textarea, select, [contenteditable], [role=combobox], [role=listbox], dialog, [role=dialog]";

/**
 * The nearest free floor position for a new asset, searched on a 5 cm grid within `limit` meters of the
 * origin (at most 60 steps each way), keeping a 2 cm gap from placed objects. Returns [x, y, 0] in meters,
 * or the origin when nothing fits. XY bounding boxes ignore rotation; enough to keep a new asset out of
 * what is already placed.
 */
export function freeSpot(asset: Asset, placed: SceneObject[], assets: Asset[], limit: number): Vec3 {
  const half = (a: Asset | undefined, scale: Vec3) => a ? [a.size_m[0] * scale[0] / 2, a.size_m[1] * scale[1] / 2] : [0, 0];
  const [w, d] = half(asset, asset.default_scale ?? [1, 1, 1]);
  const boxes = placed.map(o => [o.position_m[0], o.position_m[1], ...half(assets.find(a => a.id === o.asset_id), o.scale)]);
  const step = 0.05, gap = 0.02, n = Math.min(60, Math.floor(limit / step));
  const spots: [number, number][] = [];
  for (let i = -n; i <= n; i++) for (let j = -n; j <= n; j++) spots.push([i * step, j * step]);
  // Nearest first; in front of the arm (+X) before the sides and behind it.
  spots.sort((a, b) => Math.hypot(...a) - Math.hypot(...b) || b[0] - a[0] || b[1] - a[1]);
  const spot = spots.find(([x, y]) => boxes.every(([bx, by, bw, bd]) =>
    Math.abs(x - bx) >= w + bw + gap || Math.abs(y - by) >= d + bd + gap));
  return spot ? [Math.round(spot[0] * 1000) / 1000, Math.round(spot[1] * 1000) / 1000, 0] : [0, 0, 0];
}

export function useSceneEditor() {
  const entry = useRef(new URLSearchParams(location.search));
  const [catalogRevision, refreshCatalog] = useState(0);
  const [narrow, setNarrow] = useState(() => window.matchMedia("(width < 720px)").matches);
  useEffect(() => {
    const screen = window.matchMedia("(width < 720px)");
    const update = () => setNarrow(screen.matches);
    screen.addEventListener("change", update);
    update();
    return () => screen.removeEventListener("change", update);
  }, []);
  const {data:library, error:catalogError} = usePoll<Catalog>(sceneApi + "/catalog", site.ui.catalog_poll_ms, catalogRevision);
  // Keep the current draft and selected run on resize. All child panels share the same view-only catalog.
  const catalog = useMemo(() => narrow && library ? {...library, operator:false, can_manage_assets:false} : library,
    [library, narrow]);
  const [name, setName] = useState(initialName),
    [objects, setObjects] = useState<SceneObject[]>([]),
    [saved, setSaved] = useState<SceneRecord | null>(null);
  const [selected, select] = useState(""),
    [sceneRun, setSceneRun] = useState(""),
    [mode, setMode] = useState<(typeof modes)[number][0]>("translate");
  const [busy, setBusy] = useState<string>(() => entry.current.get("scene") ? openingScene : ""),
    [error, fail] = useState(""),
    [notice, tell] = useState("");
  const [sourceOpen, setSourceOpen] = useState(() => entry.current.get("assets") === "online"),
    [openLibrary, setOpenLibrary] = useState(false);
  const [transferOpen, setTransferOpen] = useState(() => entry.current.get("transfer") === "open");
  // Each switch between the editor and World transfer starts at the top of the page it shows,
  // except opening a world, which continues at its run settings.
  const arrival = useRef<"top" | "runs">("top");
  const switched = useRef(transferOpen);
  useEffect(() => {
    if (switched.current === transferOpen) return;
    switched.current = transferOpen;
    if (arrival.current === "runs" && !transferOpen) document.querySelector(".studio-runs")?.scrollIntoView({ block: "start" });
    else window.scrollTo(0, 0);
    arrival.current = "top";
  }, [transferOpen]);
  const [runFormVersion, remountRunForm] = useState(0);
  const runControls = useRef<SceneRunControls>(null);
  const [query, search] = useState(""),
    [sourceFilter, filterSource] = useState("all"),
    [retry, refresh] = useState(0);
  const toast = useToast();
  const action = useRef<AbortController | null>(null);
  useLayoutEffect(() => () => action.current?.abort(), []);
  const {ask, prompt} = useWorkbenchPrompt();
  // Start the renderer and catalog together. An unavailable renderer leaves the coordinate editor usable.
  const [viewport, setViewport] = useState<typeof import("./SceneViewport")>();
  const [viewportError, setViewportError] = useState("");
  const [viewportAttempt, retryViewport] = useState(0);
  useEffect(() => {
    let active = true;
    setViewportError("");
    import("./SceneViewport").then(module => {
      if (active) setViewport(module);
    }, () => {
      if (active) setViewportError("The 3D viewer could not be loaded.");
    });
    return () => { active = false; };
  }, [viewportAttempt]);
  const dirty =
    JSON.stringify([name, objects]) !==
    JSON.stringify([saved ? displayedName(saved) : initialName, saved?.objects ?? []]);
  const {data: serverFile, unavailable: fileUnavailable} = usePoll<SceneFile>(
    saved ? sceneApi + "/files/" + saved.file.id + "/status" : null, site.ui.library_poll_ms, catalogRevision, true, {enabled:!transferOpen},
  );
  const changedFile = saved && serverFile?.id === saved.file.id && serverFile.version > saved.file.version ? serverFile : null;
  const archived = !!(changedFile ?? saved?.file)?.trashed;
  useEffect(() => {
    // Refresh clean metadata on other tabs. Preserve the draft's optimistic
    // version while editing so a later Save cannot overwrite a concurrent change.
    if (!saved || !changedFile || dirty) return;
    const changed = {...saved, file: changedFile};
    setSaved(changed); setName(displayedName(changed));
  }, [changedFile, dirty, saved]);
  // Undo and redo cover the object list. The name field keeps the browser's own undo.
  const history = useRef({ past: [] as SceneObject[][], future: [] as SceneObject[][], key: "", at: 0 });
  const applyScene = useCallback((s: SceneRecord | null, run = "") => {
    history.current = { past: [], future: [], key: "", at: 0 };
    setName(s ? displayedName(s) : initialName);
    setObjects(s?.objects ?? []);
    setSaved(s);
    // Opening a file starts a fresh run form. Saving a revision keeps the current choices.
    remountRunForm(i => i + 1);
    select("");
    setMode("translate");
    setSceneRun(run);
    tell("");
    fail("");
  }, []);
  useEffect(() => {
    if (fileUnavailable) {
      applyScene(null);
      rememberStudio();
      fail("This scene file is no longer available.");
    }
  }, [fileUnavailable, applyScene]);
  useEffect(() => {
    const ctrl = new AbortController();
    const id = entry.current.get("scene");
    if (!id) return;
    const current = () => !ctrl.signal.aborted && entry.current.get("scene") === id;
    setBusy(openingScene);
    fail("");
    sceneRequest<SceneRecord>(sceneApi + "/" + encodeURIComponent(id), undefined, undefined, ctrl.signal)
      .then(rec => { if (current()) applyScene(rec, entry.current.get("sceneRun") || ""); })
      .catch(e => { if (current()) fail(errorText(e)); })
      .finally(() => {
        if (current()) setBusy("");
      });
    return () => ctrl.abort();
  }, [retry, applyScene]);
  useSceneNavigationGuard(dirty);
  useEffect(() => {
    // Local saves and dialog changes already applied the record. Only fetch a
    // different scene when following a link or traversing browser history.
    const remember = () => { entry.current = new URLSearchParams(location.search); };
    const onNavigate = () => {
      const params = new URLSearchParams(location.search);
      if (params.get("studio") !== "scene" || !["#simulation", "#experiments"].includes(location.hash)) return;
      const prior = entry.current;
      entry.current = params;
      if (params.get("scene") !== prior.get("scene")) {
        action.current?.abort();
        action.current = null;
        applyScene(null);
        setOpenLibrary(false);
        setBusy(params.get("scene") ? openingScene : "");
        refresh(n => n + 1);
      } else if (params.get("sceneRun") !== prior.get("sceneRun")) {
        setSceneRun(params.get("sceneRun") || "");
      }
      setTransferOpen(params.get("transfer") === "open");
      setSourceOpen(params.get("assets") === "online");
    };
    window.addEventListener("popstate", onNavigate);
    window.addEventListener("dozo:studio-location", remember);
    return () => {
      window.removeEventListener("popstate", onNavigate);
      window.removeEventListener("dozo:studio-location", remember);
    };
  }, [applyScene]);
  // Pinned records carry the simulator's sizes and origins. Library paths add previews to older snapshots.
  const assets = useMemo(() => {
    const byId = new Map((catalog?.assets || []).map((a) => [a.id, a]));
    for (const [id, pin] of Object.entries(saved?.assets || {})) {
      const current = byId.get(id);
      // Pinned media URLs follow the archived asset digest even after the library changes.
      byId.set(id, {
        ...current,
        ...pin,
        installed: true,
        material_url: pin.material_url,
        preview_url: pin.preview_url || current?.preview_url,
        thumbnail_url: pin.thumbnail_url || current?.thumbnail_url,
      });
    }
    return [...byId.values()];
  }, [catalog, saved]);
  const object = objects.find((item) => item.id === selected),
    asset = assets.find((a) => a.id === object?.asset_id);
  const matches = assets.filter(
    (a) =>
      (sourceFilter === "all" ||
        (sourceFilter === "builtins"
          ? !a.source
          : a.source?.repository === sourceFilter)) &&
      (a.label + " " + a.id + " " + kindLabel[a.kind])
        .toLowerCase()
        .includes(query.toLowerCase()),
  );
  const readonly = !catalog?.operator,
    blocked = !!busy || readonly;
  const libraryPending = !catalog && (
    <PanelPending label="Loading the scene library…" error={catalogError} retry={() => refreshCatalog(n => n + 1)} />
  );
  const scenePending = libraryPending || (busy === openingScene && <PanelPending label="Opening saved scene…" />);
  const hasRobot = objects.some(o => assets.some(a => a.id === o.asset_id && a.kind === "robot"));
  const context = new URLSearchParams(location.search);
  const recordingSetup = context.get("sceneMode") === "demonstrate";
  const recordingStep = !hasRobot ? 1 : !saved || dirty ? 2 : 3;
  const saveLabel = saved && (saved.file.head !== saved.id || changedFile) ? "Save a copy" : "Save scene";
  const nameField = useRef<HTMLInputElement>(null);
  const [nameSubmitted, setNameSubmitted] = useState(false);
  const saveIssue = nameSubmitted && !scenePending && !readonly && !name.trim() ? "Name the scene to save it." : "";
  const saveDisabled = blocked || (!dirty && !!saved) || archived || !!(saved && saved.file.head !== saved.id);
  async function discard() {
    return !dirty || !!await ask({title:"Discard unsaved scene changes?",
      description:"The layout returns to its last saved version. Unsaved objects and transforms are lost.", action:"Discard changes"});
  }
  // A run of edits to the same field within a second is one undo step, so typing 0.25 is not three.
  function commit(next: SceneObject[], key = "") {
    const h = history.current, now = Date.now();
    if (!key || key !== h.key || now - h.at > mergeMs) h.past = [...h.past, objects].slice(-historyLimit);
    h.future = [];
    h.key = key;
    h.at = now;
    setObjects(next);
  }
  function travel(back: boolean) {
    const h = history.current;
    const from = back ? h.past : h.future;
    const target = from.at(-1);
    if (blocked || !target) return;
    from.pop();
    (back ? h.future : h.past).push(objects);
    h.key = "";
    setObjects(target);
    if (!target.some(o => o.id === selected)) select("");
    tell("");
    fail("");
  }
  const travelRef = useRef(travel);
  useLayoutEffect(() => { travelRef.current = travel; });
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey || !(e.metaKey || e.ctrlKey)) return;
      const key = e.key.toLowerCase();
      const redo = (key === "z" && e.shiftKey) || (key === "y" && e.ctrlKey && !e.shiftKey);
      if ((key !== "z" && !redo) || new URLSearchParams(location.search).get("transfer") === "open") return;
      if (e.target instanceof Element && e.target.closest(typing)) return;
      if (document.querySelector("dialog[open]")) return;
      e.preventDefault();
      travelRef.current(!redo);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  async function perform(label: string, f: (signal: AbortSignal) => Promise<void>) {
    if (action.current) return;
    const ctrl = new AbortController();
    action.current = ctrl;
    setBusy(label);
    fail("");
    tell("");
    try {
      await f(ctrl.signal);
    } catch (e) {
      if (!ctrl.signal.aborted) {
        if (needsReload(e)) refreshCatalog(n => n + 1);
        toast({tone: "danger", title: errorText(e)});
      }
    } finally {
      if (action.current === ctrl) {
        action.current = null;
        setBusy("");
      }
    }
  }
  async function save(copyName?: string) {
    if (!catalog || blocked) return;
    if (!(copyName ?? name).trim()) {
      setNameSubmitted(true);
      nameField.current?.focus();
      return;
    }
    setNameSubmitted(false);
    await perform("Saving scene", async signal => {
      const rec = await sceneRequest<SceneRecord>(sceneApi, catalog.revision, {
        name: (copyName ?? name).trim(),
        objects,
        ...(saved && (copyName ? {copy_from: saved.id} : {base_scene: saved.id, file_version: saved.file.version})),
      }, signal);
      if (signal.aborted) return;
      setName(rec.name);
      if (copyName) remountRunForm(i => i + 1);
      setSaved(rec);
      setObjects(rec.objects);
      setSceneRun("");
      rememberStudio(rec.id, undefined, runControls.current?.demonstrating);
      tell("Scene version saved.");
    });
  }
  function add(id: string, dropped?: Vec3) {
    if (blocked || !catalog) return;
    const a = assets.find((x) => x.id === id);
    if (!a?.installed) return;
    const point = dropped ?? freeSpot(a, objects, assets, catalog.limits.max_position_m);
    if (objects.length >= catalog.limits.max_objects) {
      fail("The scene has reached its object limit.");
      return;
    }
    const base = a.id.replace(/[^A-Za-z0-9_-]/g, "-").slice(0, 54);
    let i = 1;
    while (objects.some((o) => o.id === base + "-" + i)) i++;
    const instance: SceneObject = {
      id: base + "-" + i,
      asset_id: id,
      position_m: point,
      rotation_deg: [0, 0, 0],
      scale: [...(a.default_scale || [1, 1, 1])] as Vec3,
    };
    if (!allowed(instance)) return;
    commit([...objects, instance]);
    select(instance.id);
    setMode("translate");
    tell("");
    fail("");
  }
  function allowed(o: SceneObject) {
    if (!catalog) return false;
    const l = catalog.limits;
    if (
      o.position_m.some(
        (n, i) =>
          !Number.isFinite(n) ||
          Math.abs(n) > l.max_position_m ||
          (i === 2 && n < 0),
      ) ||
      o.scale.some(
        (n) => !Number.isFinite(n) || n < l.min_scale || n > l.max_scale,
      ) ||
      o.rotation_deg.some(
        (n) => !Number.isFinite(n) || Math.abs(n) > l.max_rotation_deg,
      )
    ) {
      fail(
        "Transform outside scene limits. Check the coordinates in Transform.",
      );
      return false;
    }
    return true;
  }
  function transform(id: string, patch: Partial<SceneObject>) {
    if (blocked) return;
    const prev = objects.find((o) => o.id === id);
    if (!prev) return;
    const next = { ...prev, ...patch };
    if (assets.find((a) => a.id === prev.asset_id)?.kind === "robot")
      next.scale = [1, 1, 1];
    if (!allowed(next)) {
      setObjects([...objects]);
      return;
    }
    const changed = Object.keys(patch);
    commit(objects.map((o) => (o.id === id ? next : o)), changed.length === 1 ? id + ":" + changed[0] : "");
    tell("");
    fail("");
  }
  function remove() {
    if (blocked || !selected) return;
    commit(objects.filter((o) => o.id !== selected));
    select("");
    tell("");
  }
  function pick(id: string) {
    select(id);
    if (
      mode === "scale" &&
      assets.find((a) => a.id === objects.find((o) => o.id === id)?.asset_id)
        ?.kind === "robot"
    )
      setMode("translate");
  }
  async function install(a: Asset) {
    if (!catalog?.can_manage_assets || blocked || needsUsd(a)) return;
    await perform("Downloading " + a.label, async signal => {
      await sceneRequest(
        sceneApi + "/assets/" + encodeURIComponent(a.id) + "/install",
        catalog.revision,
        {}, signal,
      );
      if (signal.aborted) return;
      refreshCatalog(n => n + 1);
      tell(a.label + " is ready to place.");
    });
  }
  // World transfer is its own page over the same editor, so the scene draft stays in memory while it is open.
  const showTransfer = (experiment: string, world: string, tab?: TransferTab) =>
    void navigateInApp(transferUrl(experiment, world, true, tab));
  return {
    entry, narrow, catalog, catalogError, name, setName, objects, saved, setSaved, selected, sceneRun, setSceneRun,
    mode, setMode, busy, error, notice, tell, sourceOpen, setSourceOpen, openLibrary, setOpenLibrary,
    transferOpen, setTransferOpen, arrival, runFormVersion, runControls, query, search, sourceFilter,
    filterSource, refresh, refreshCatalog, ask, prompt, viewport, viewportError, retryViewport, dirty,
    changedFile, archived, applyScene, assets, object, asset, matches, readonly, blocked, libraryPending,
    scenePending, context, recordingSetup, recordingStep, saveLabel, saveIssue, saveDisabled, nameField, setNameSubmitted, discard,
    commit, travel, history, perform, save, add, allowed, transform, remove, pick, install, showTransfer,
    remountRunForm,
  };
}

export type SceneEditor = ReturnType<typeof useSceneEditor>;
