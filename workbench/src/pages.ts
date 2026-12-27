import { lazy, useEffect, type ComponentType } from "react";
import type { RouteId } from "./routes";

type Props = {viewQuery: string};
function page(load: () => Promise<{default: ComponentType<Props>}>) {
  return {load, Component: lazy(load)};
}

// Shared hashes intentionally keep the same mounted reader when the view changes.
export const pages: Partial<Record<RouteId, ReturnType<typeof page>>> = {
  access: page(() => import("./access/AccessPage")),
  integrations: page(() => import("./integrations/IntegrationsPage")),
  simulation: page(() => import("./simulation/SimulationPage")),
  runs: page(() => import("./research/recordings/RunHistoryPage")),
  studies: page(() => import("./research/studies/StudiesPage")),
  rsi: page(() => import("./research/rsi/RsiPage")),
  compute: page(() => import("./compute/ComputePage")),
  notifications: page(() => import("./notifications/NotificationsPage")),
  data: page(() => import("./research/DataWorkspace")),
  training: page(() => import("./research/TrainingWorkspace")),
  benchmarks: page(() => import("./research/eval/BenchmarksPage")),
  compare: page(() => import("./research/eval/ComparePage")),
  arena: page(() => import("./research/arena/ArenaPage")),
  hardware: page(() => import("./hardware/HardwarePage")),
  checkpoints: page(() => import("./research/eval/CheckpointsPage")),
  assistant: page(() => import("./assistant/AssistantPage")),
  handbook: page(() => import("./HandbookPage")),
  start: page(() => import("./start/GettingStartedPage")),
  jobs: page(() => import("./start/JobsPage")),
  home: page(() => import("./start/HomePage")),
  spatial: page(() => import("./spatial/SpatialPage")),
  depth: page(() => import("./spatial/DepthPage")),
  monitoring: page(() => import("./spatial/MonitoringView")),
};

const assistant = () => import("./assistant/AssistantWindow");
export const AssistantWindow = lazy(assistant);
export const extras = [
  assistant,
  () => import("./research/AnnotationWorkspace"),
  () => import("./research/AugmentationWorkspace"),
  () => import("./settings/SettingsPage"),
];
let prefetching = false;
/**
 * Rendered beside the first page that finished loading: the other pages download only after it is up.
 * Runs once per document: one second later, at the next idle moment (at most 3 s more), it fetches every page's
 * code and then sets `<html data-pages="ready">`, which the browser fixtures wait for.
 */
export function PrefetchPages() {
  useEffect(() => {
    if (prefetching) return;
    prefetching = true;
    const all = () => void Promise.allSettled([...Object.values(pages).map(entry => entry.load()), ...extras.map(load => load())])
      .then(() => { document.documentElement.dataset.pages = "ready"; });
    setTimeout(() => "requestIdleCallback" in window ? requestIdleCallback(all, { timeout: 3000 }) : all(), 1000);
  }, []);
  return null;
}
