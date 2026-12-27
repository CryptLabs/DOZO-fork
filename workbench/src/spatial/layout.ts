import { type  Layout } from "react-grid-layout";
import { loadSetting } from "../data";
import { isDevicePanel, spatialMetricNames } from "../hardware/SpatialMonitoring";
import { type IconName } from "../ui";

// Spatial panels by ID, with their names: the workspace panels and one `plot-<metric>` window per monitoring
// metric. Device panels (`isDevicePanel`) are named from the monitoring catalog instead.
export const panels: Record<string, string> = {
  scene: "Spatial view",
  video: "Camera feed",
  arms: "Joint feedback",
  tasks: "Experiment log",
  instruments: "Instruments",
  health: "Device status",
  ...Object.fromEntries(
    Object.entries(spatialMetricNames).map(([id, name]) => ["plot-" + id, name]),
  ),
};
export const workspacePanels = Object.keys(panels).filter(id => !id.startsWith("plot-"));
// Instruments tabs that can be dragged out into their own window.
export const instrumentTabs = ["health", "arms", "tasks"];
// Icons by panel ID, or by metric ID for a `plot-` window.
export const panelIcons: Record<string, IconName> = {
  scene: "spatial",
  video: "video",
  instruments: "gauge",
  health: "chip",
  arms: "joint",
  tasks: "terminal",
  utilization: "activity",
  cpu: "chip",
  gpu: "chip",
  memory: "memory",
  network: "signal",
  disk: "disk",
  storage: "disk",
  camera: "camera",
  depth: "depth",
  cloud: "points",
  thermal: "thermo",
  age: "timer",
  voltage: "bolt",
  clock: "clock",
  capacity: "memory",
  busy: "disk",
  gaps: "activity",
  feedback: "joint",
  arm_A: "arm",
  arm_B: "arm",
};
// The default tile of a panel on the instrument grid: [x, y, w, h] in cells of a 12-column grid whose 18 rows
// fill the instrument overlay. A Simulation Computer chart (`plot-rtx-…`) takes the place of its Onboard
// Computer counterpart, and any other panel gets a 4 by 5 tile on the bottom rows. The scene's entry only
// records that the world view is open; the world always fills the viewport behind the windows.
export const config = (id: string): Layout => {
  const places: Record<string, number[]> = {
    scene: [0, 0, 12, 13],
    video: [8, 0, 4, 6],
    instruments: [8, 6, 4, 7],
    health: [1, 1, 4, 7],
    arms: [1, 2, 5, 8],
    tasks: [2, 3, 5, 7],
    "plot-utilization": [0, 13, 6, 5],
    "plot-cpu": [0, 13, 2, 5],
    "plot-gpu": [2, 13, 2, 5],
    "plot-memory": [4, 13, 2, 5],
    "plot-network": [6, 13, 3, 5],
    "plot-disk": [9, 13, 3, 5],
  };
  const [x, y, w, h] = places[id.replace(/^plot-rtx-/, "plot-")] ?? [0, 13, 4, 5];
  return {
    i: id,
    x,
    y,
    w,
    h,
    minW: id === "scene" ? 4 : 2,
    minH: id === "scene" ? 5 : 4,
  };
};
// Where a newly opened window goes: its last saved position (`dozo.window.positions`) if it has one, otherwise
// the nearest free slot at or above its default row, scanning the columns from its default x, and below every
// other window when no slot is free.
export function placeNewPanel(id:string, layout:Layout[]) {
  const saved = loadSetting<Record<string,Layout>>("dozo.window.positions", {})?.[id];
  const tile = config(id);
  if (saved || id === "scene") return saved ?? tile;
  const windows = layout.filter(item => item.i !== "scene");
  const vacant = (x:number, y:number) => windows.every(item =>
    x + tile.w <= item.x || item.x + item.w <= x || y + tile.h <= item.y || item.y + item.h <= y);
  // Respect saved arrangements. Give a newly opened chart the closest free row above its default.
  for (let y = tile.y; y >= 0; y--) {
    for (let x = 0; x <= 12 - tile.w; x++) {
      const preferred = (tile.x + x) % (13 - tile.w);
      if (vacant(preferred,y)) return {...tile, x:preferred, y};
    }
  }
  return {...tile, y:Math.max(tile.y, ...windows.map(item => item.y + item.h))};
}
const tile = (id: string, [x, y, w, h]: number[]): Layout => ({...config(id), x, y, w, h});
/** Spatial opens on the world, the camera and Instruments. Charts live on Monitoring and can be added as windows. */
export function defaultLayout(): Layout[] {
  return ["scene", "video", "instruments"].map(config);
}
// The saved Spatial arrangement (Spatial exists only with a workcell). The stock version 5 arrangement has no
// chart row; `stockV4` is the stock version 4 arrangement, recognized so an untouched one moves to the new default.
export const layoutKey = "dozo.layout.5";
const stockV4 = [config("scene"), config("video"), config("instruments"), tile("plot-utilization", [0, 13, 3, 5]),
  tile("plot-rtx-utilization", [3, 13, 3, 5]), tile("plot-network", [6, 13, 3, 5]), tile("plot-disk", [9, 13, 3, 5])];
// Drop saved tiles that are unknown, repeated or malformed (non-finite, empty, or wider than the 12-column grid).
const keepTiles = (saved: Layout[]) => saved.filter(
  (p, i) =>
    p &&
    (Object.hasOwn(panels, p.i) || isDevicePanel(p.i)) &&
    saved.findIndex((q) => q?.i === p.i) === i &&
    [p.x, p.y, p.w, p.h].every(Number.isFinite) &&
    p.w >= 1 &&
    p.h >= 1 &&
    p.w <= 12,
);
// The saved arrangement, or an older version's arrangement upgraded when version 5 has not been saved yet.
export function readLayout(): Layout[] {
  const upgraded = loadSetting<Layout[] | null>(layoutKey, null);
  if (Array.isArray(upgraded)) return keepTiles(upgraded);
  const older = readLegacyLayout();
  // Only the untouched stock arrangement loses its chart row. A customized one stays as it was.
  const stock = older.length === stockV4.length && stockV4.every(initial => older.some(p =>
    p.i === initial.i && p.x === initial.x && p.y === initial.y && p.w === initial.w && p.h === initial.h));
  return stock ? defaultLayout() : older;
}
// The newest arrangement saved under versions 4 to 1, with the upgrades an older version needs; the default
// when none was saved.
function readLegacyLayout(): Layout[] {
  const current = loadSetting<Layout[] | null>("dozo.layout.4", null);
  const previous = loadSetting<Layout[] | null>("dozo.layout.3", null);
  let saved = current ?? previous ?? loadSetting<Layout[] | null>("dozo.layout.2", null);
  if (saved === null) {
    const old = loadSetting<Layout[] | null>("dozo.layout.1", null);
    // Custom and intentionally empty version 1 layouts survive the upgrade; only the untouched version 1 stock
    // arrangement is replaced.
    const original: Record<string, number[]> = {
      scene: [0, 0, 8, 9],
      video: [8, 0, 4, 9],
      arms: [0, 9, 6, 5],
      tasks: [6, 9, 6, 5],
      "plot-cpu": [0, 14, 2, 5],
      "plot-gpu": [2, 14, 2, 5],
      "plot-memory": [4, 14, 2, 5],
      "plot-network": [6, 14, 3, 5],
      "plot-disk": [9, 14, 3, 5],
    };
    if (
      Array.isArray(old) &&
      !(
        old.length === Object.keys(original).length &&
        old.every(
          (p) => p && original[p.i]?.join() === [p.x, p.y, p.w, p.h].join(),
        )
      )
    )
      saved = old;
  }
  const entries = Array.isArray(saved) ? keepTiles(saved) : defaultLayout();
  // An older dashboard could have its scene tile closed. Open the new world once.
  if (current === null && previous === null && !entries.some((p) => p.i === "scene"))
    entries.push(config("scene"));
  // Untouched CPU, GPU and memory charts from before version 4 merge into the single utilization chart.
  if (!current && !entries.some(p => p.i === "plot-utilization")) {
    const legacy = ["plot-cpu", "plot-gpu", "plot-memory"];
    const stock = legacy.every(id => {
      const p = entries.find(p => p.i === id), initial = config(id);
      return p && p.x === initial.x && p.y === initial.y && p.w === initial.w && p.h === initial.h;
    });
    if (stock) return [...entries.filter(p => !legacy.includes(p.i)), config("plot-utilization")];
  }
  return entries;
}
