// Run the actual modules against a disposable profile, with no live gateway.
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

globalThis.location = new URL("http://127.0.0.1:8765/workbench/");
globalThis.window = new EventTarget();
window.dozoSite = {ui: {catalog_poll_ms: 60000, library_poll_ms: 30000, telemetry_poll_ms: 2000}};
const server = await createServer({
  root: fileURLToPath(new URL("../", import.meta.url)), configFile: false, appType: "custom",
  server: {middlewareMode: true, hmr: false}, optimizeDeps: {noDiscovery: true},
});
try {
  const {routes, phoneTabs, routeHref, routeFromLocation} = await server.ssrLoadModule("/src/routes.ts");
  const ids = new Set(routes.map(route => route.id));
  assert.equal(ids.size, routes.length);
  for (const tab of phoneTabs) assert.ok(ids.has(tab));
  for (const id of [...ids, "metrics"]) {
    const url = new URL(routeHref(id), location);
    assert.equal(routeFromLocation(url.hash, url.search), id === "metrics" ? "training" : id);
  }
  const {seriesColor, compareColors} = await server.ssrLoadModule("/src/research/eval/evalData.ts");
  const palette = Array.from({length:7}, (_, i) => ({id:String(i), created_at:i}));
  assert.equal(seriesColor("5", palette), "var(--series-6)");
  assert.equal(seriesColor("6", palette), "var(--series-1)");
  assert.deepEqual(compareColors(["4","1"], palette), ["var(--series-5)", "var(--series-2)"]);
  assert.deepEqual(compareColors(["1","4"], palette), ["var(--series-2)", "var(--series-5)"]);
  assert.deepEqual(compareColors(["0","6"], palette), ["var(--series-1)", "var(--series-2)"]);
  const {formatBytes} = await server.ssrLoadModule("/src/ui/format.ts");
  assert.deepEqual([null, 0, 1023, 1024, 1.5 * 1024 ** 2].map(size => formatBytes(size)),
    ["—", "0 B", "1023 B", "1.0 KiB", "1.5 MiB"]);
  const {staleLabel} = await server.ssrLoadModule("/src/ui/copy.ts");
  assert.deepEqual([-2, 42, 60, 23 * 3600, 86400].map(age => staleLabel(100000, 100000 + age)),
    ["Stale · 0 s", "Stale · 42 s", "Stale · 1 min", "Stale · 23 h", "Stale · 1 d"]);
  const {formatAgo} = await server.ssrLoadModule("/src/ui/time.tsx");
  assert.deepEqual([59, 60, 23 * 3600, 86400].map(age => formatAgo(100000, 100000 + age)),
    ["59 s ago", "1 min ago", "23 h ago", "1 d ago"]);
  const {plural} = await server.ssrLoadModule("/src/ui/plural.ts");
  assert.deepEqual([0, 1, 2].map(n => plural(n, "run")), ["0 runs", "1 run", "2 runs"]);
  const {isActive} = await server.ssrLoadModule("/src/catalogReads.ts");
  for (const state of ["queued", "starting", "running", "preparing", "downloading", "verifying", "cancelling"])
    assert.ok(isActive(state));
  for (const state of [undefined, "finished", "failed", "completed", "cancelled"]) assert.ok(!isActive(state));

  const {sharedCadence, summaryInterval} = await server.ssrLoadModule("/src/polling.ts");
  assert.equal(summaryInterval, 15000);
  let delay;
  const subscribe = sharedCadence(ms => { delay = ms; });
  const slow = subscribe(summaryInterval);
  const first = subscribe(2000), second = subscribe(2000);
  first();
  assert.equal(delay, 2000);
  second();
  assert.equal(delay, 15000);
  slow();
  assert.equal(delay, 0);

  const {visibleJob, withCompute} = await server.ssrLoadModule("/src/start/jobProgress.ts");
  const rows = ["train a", "vla a", "run other"].map(key => ({key, state:"running", started:null}));
  const job = {source:"vla", id:"a", machine:"visible", workspace:"lab", progress:{done:1, total:2}};
  const legacy = {...job, workspace:null};
  assert.equal(visibleJob(legacy, "legacy"), true);
  assert.equal(visibleJob(legacy, "lab"), false);
  assert.equal(visibleJob(legacy, null), false);
  assert.equal(visibleJob({...job, id:null}, "lab"), false);
  const joined = withCompute(rows, [job, {...job, id:null}, {...job, workspace:"elsewhere", machine:"private"}], "lab");
  assert.deepEqual(joined.map(row => row.machine), [null, "visible", null]);
  assert.equal(joined[1].progress, "1 / 2");
  const {hasReadings, charts} = await server.ssrLoadModule("/src/chartSpecs.tsx");
  assert.equal(hasReadings(charts.camera, []), false);
  assert.equal(hasReadings(charts.camera, [{rates:{publish:null}}, {rates:{capture:NaN}}]), false);
  assert.equal(hasReadings(charts.camera, [{rates:{capture:0}}]), true);
  const {deviceState} = await server.ssrLoadModule("/src/deviceState.ts");
  const state = (age, slack = 0, props = {}) => deviceState({
    now: 100, receivedMs: performance.now(), stale_s: 6,
    devices: { camera: {observed_at: 100 - age, state: "online", ...props} },
  }, "camera", slack);
  assert.equal(deviceState(null, "camera"), "Unknown");
  assert.equal(state(2), "Online");
  assert.equal(state(10), "Stale");
  assert.equal(state(10, 13), "Online");
  assert.equal(state(20, 13), "Stale");
  assert.equal(state(2, 13, {state:"stale"}), "Stale");
  assert.equal(state(2, 0, {state:"disabled"}), "Not monitored");
  assert.equal(state(2, 0, {capture_hz:0}), "Connected · no data");
  console.log("Routes, counts, active states, shared polling and device freshness passed.");
} finally { await server.close(); }
