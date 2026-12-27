// The Spatial page's 3D workcell scene (three.js): the table grid, the color camera's optical frame and frustum, the
// depth point cloud, the two RoArm models posed from joint feedback, registered device instances and HTML markers.
// main.tsx lazy-loads it inside WorkcellScene, which supplies the shared monitor packet (/api/monitor on the Onboard
// Computer, through the gateway) and the last authorized observation. The scene itself reads GET /api/calibration
// (camera intrinsics), GET or HEAD /api/cloud.ply (the depth cloud), the stock arm URDF and STL files under
// /workbench/model/, and sends POST /api/table/refit.
//
// Frames: the world frame is the fitted table frame, Z up, in meters. T_world_color_optical places the color
// camera's optical frame (+Z forward, +X right, +Y down) in it; T_color_optical_urdf_root places an arm's URDF root
// in the optical frame. Transforms arrive as row-major 4x4 arrays.
import { writeJson } from "../write";
import { matchingReading, useDeviceParticipation, useInstanceReadings, type InstanceReading } from "../hardware/DeviceParticipation";
import { currentMonitor } from "./monitorPresence";
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject } from "react";
import { mountScene } from "./sceneRenderer";
import { useAuth } from "../auth";
import { statusHref } from "../hardware/libraryApi";
import { SceneReadouts, SceneTools, type SceneLayout, type View } from "./SceneTools";
import { type InstanceFeed } from "./spatialInstances";
import { baseCount, calibratedBases, calibrationLabel, type SpatialCloudMemory } from "./sceneObservation";
import { site } from "../site";
import { Icon, Time } from "../ui";
import { type Monitor } from "../data";

// One empty list for every render, so memoized selections keep their identity while no readings exist.
const noReadings:InstanceReading[] = [];
/**
 * The workcell scene, with its tools and readouts placed according to the layout props (see SceneLayout).
 *
 * @param props.monitor The current monitor packet, or null when no fresh packet is available.
 * @param props.lastObservation The last authorized observation, which keeps geometry (table fit, camera pose, base
 *   extrinsics) and last arm samples that a heartbeat omits. Defaults to monitor.
 * @param props.cloudMemory The monitor provider's bounded CPU copy of the last depth cloud, so a remounted scene
 *   redraws it at once. A scene-local ref when absent.
 * @param props.monitorPending Whether the first monitor read is still pending; markers then read "Connecting…".
 */
export function Scene({monitor, lastObservation = monitor, cloudMemory, monitorPending, ...layout}: SceneLayout & {
  monitor: Monitor | null; lastObservation?: Monitor | null; cloudMemory?: SpatialCloudMemory; monitorPending: boolean;
}) {
  // WebGL consumes the latest committed packet directly. React controls subscribe only
  // to their displayed values, so new CPU measurements or a heartbeat leave them alone.
  const feed = useRef(monitor);
  const evidence = useRef(lastObservation);
  const localCloud = useRef<SpatialCloudMemory["current"]>(null);
  const observed = useRef(() => {});
  useLayoutEffect(() => {
    feed.current = monitor;
    evidence.current = lastObservation;
    observed.current();
  }, [monitor, lastObservation]);
  const admission = useDeviceParticipation();
  const frame = lastObservation?.scene;
  // A refit needs current participation with the camera included and a live cloud on an online camera.
  return <SceneSurface {...layout} feed={feed} evidence={evidence} cloudMemory={cloudMemory ?? localCloud} observed={observed} monitorPending={monitorPending}
    available={!!monitor} hasWorld={!!frame?.T_world_color_optical} registered={calibratedBases(frame)}
    canFit={admission.current && admission.included("camera") && !!monitor?.camera.online && monitor?.scene?.cloud_status === "Live"} fittedAt={frame?.fitted_at}
    refitFailedAt={frame?.refit_error?.at} refitFailure={frame?.refit_error?.message}
    fitError={frame?.table_plane?.rmse_m} cameraHeight={frame?.table_plane?.camera_height_m} />;
}

// The renderer and its React chrome. Memoized on displayed values only: packets reach the renderer through the
// feed and evidence refs and the `observed` callback, never through a re-render.
const SceneSurface = memo(function SceneSurface({
  feed, evidence, cloudMemory, observed, monitorPending, available, hasWorld, registered, canFit, fittedAt, refitFailedAt, refitFailure, fitError, cameraHeight,
  sideRail = false, bottomRail = false, toolbar = null, statusbar = null,
}: SceneLayout & {
  feed: RefObject<Monitor | null>; evidence: RefObject<Monitor | null>; cloudMemory: SpatialCloudMemory; observed: RefObject<() => void>; monitorPending: boolean; available: boolean; hasWorld: boolean;
  registered?: number; canFit: boolean; fittedAt?: number; refitFailedAt?: number; refitFailure?: string; fitError?: number; cameraHeight?: number;
}) {
  const {included, ready, revision, instances} = useDeviceParticipation();
  const reads = useInstanceReadings(instances.length > 0);
  const readings = reads.data?.instances ?? noReadings;
  // Readings from an older participation revision are delayed; readings from a newer one can already exclude a device.
  const delayed = reads.delayed || (!!reads.data && revision !== null && reads.data.revision < revision);
  const newerReadings = reads.data != null && revision != null && reads.data.revision > revision;
  const denied = reads.accessDenied;
  // A newer instance feed can revoke a binding before the admission request finishes.
  // Apply the same effective selection to native overlays, model packages and viewpoint controls.
  const mapIncludes = useMemo(() => {
    if (!denied && !newerReadings) return included;
    const observedById = new Map(readings.map(row => [row.id, row]));
    const excluded = new Set<string>();
    for (const instance of instances) {
      const reading = matchingReading(instance, observedById.get(instance.id));
      if (denied || !reading?.enabled) excluded.add(instance.key);
    }
    return (key:string) => included(key) && !excluded.has(key);
  }, [denied, newerReadings, included, readings, instances]);
  const instanceFeed = useRef<InstanceFeed>({instances, enabled:mapIncludes, readings, delayed});
  useLayoutEffect(() => {
    instanceFeed.current = {instances, enabled:mapIncludes, readings, delayed};
    observed.current();
  }, [instances, mapIncludes, readings, delayed, observed]);
  const selection = useRef({camera:false, arm_A:false, arm_B:false, ready:false, revision:null as number | null});
  const cameraIncluded = mapIncludes("camera"), aIncluded = mapIncludes("arm_A"), bIncluded = mapIncludes("arm_B");
  useLayoutEffect(() => {
    selection.current = {camera:cameraIncluded, arm_A:aIncluded, arm_B:bIncluded, ready, revision};
    observed.current();
  }, [cameraIncluded, aIncluded, bIncluded, ready, revision, observed]);
  // The rails change the viewport offset, so the renderer reframes whenever they change.
  const frameView = useRef<() => void>(() => {}),
    rail = useRef(sideRail),
    footer = useRef(bottomRail);
  rail.current = sideRail;
  footer.current = bottomRail;
  useEffect(() => {
    frameView.current();
  }, [sideRail, bottomRail]);
  const el = useRef<HTMLDivElement>(null),
    pending = useRef(monitorPending),
    reset = useRef<(preset?: View) => void>(() => {}),
    step = useRef<(d: number) => void>(() => {});
  pending.current = monitorPending;
  const [points, setPoints] = useState(true),
    enabled = useRef(true);
  enabled.current = points;
  // `options` is the layers menu; outside pointer or focus closes it, and Escape returns focus to its button.
  const [options, setOptions] = useState(false),
    [showRig, setRig] = useState(true),
    [showArms, setArms] = useState(true),
    [estimateBases, setEstimateBases] = useState(true);
  const layerMenu = useRef<HTMLDivElement>(null);
  const layerToggle = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!options) return;
    const outside = (event: Event) => {
      if (event.target instanceof Node && !layerMenu.current?.contains(event.target)) setOptions(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      setOptions(false);
      layerToggle.current?.focus({preventScroll:true});
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
      document.removeEventListener("keydown", escape);
    };
  }, [options]);
  const layers = useRef({ showRig, showArms, estimateBases });
  layers.current = { showRig, showArms, estimateBases };
  useLayoutEffect(() => observed.current(), [points, showRig, showArms, estimateBases, monitorPending, observed]);
  const { status: authStatus, user, workspace, expires, admin, workspaces } = useAuth();
  // The identity scope of the saved viewpoint and the stock model copies. A change rebuilds the renderer.
  const viewScope = authStatus === "signed-in" ? JSON.stringify([user,workspace,expires]) : null;
  // Mirrors the gateway rule for POST /api/table/refit: a platform administrator or an editor of the workcell workspace
  // (or an installation without sign-in).
  const canRefit = authStatus === "open" || (authStatus === "signed-in" && (admin ||
    (workspace === "workcell" && workspaces.some(w => w.id === workspace && w.role === "editor"))));
  const [refitNote, setRefitNote] = useState("");
  const [view, setView] = useState<View>("first");
  const [cloudState, setCloudState] = useState<"live" | "last" | "hidden">("hidden");
  const [locked, setLocked] = useState(false);
  const [lookError, setLookError] = useState(false);
  const captureMouse = async () => {
    const canvas = el.current?.querySelector("canvas");
    if (!canvas) return;
    try {
      canvas.focus({ preventScroll: true });
      await canvas.requestPointerLock();
    } catch {
      setLookError(true);
    }
  };
  // fitted_at (seconds since the epoch) at the moment of the request. A different value afterwards means the
  // Onboard Computer refitted the table.
  // A changed failure time means that it found no table and keeps the previous fit.
  const previousFit = useRef<number | undefined>(undefined),
    previousFailure = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (
      refitNote === "Requested" &&
      fittedAt !== undefined &&
      previousFit.current !== fittedAt
    )
      setRefitNote("Table refitted");
    else if (refitNote === "Requested" && refitFailedAt !== undefined && previousFailure.current !== refitFailedAt)
      setRefitNote("");
  }, [fittedAt, refitFailedAt, refitNote]);
  // The monitor keeps a failure until the next fit, so its reason also shows after a reload.
  const tableNote = refitNote || (refitFailure ? "Refit failed: " + refitFailure + ". Previous fit kept" : "");
  // POST /api/table/refit with X-Workcell-Action: refit and no body. The Onboard Computer queues the request (202) and
  // fits the table plane from the next live cloud; the new fitted_at then arrives with the monitor packet.
  async function refit() {
    const current = currentMonitor(feed.current);
    if (!canFit || !canRefit || !current?.camera.online || current.scene?.cloud_status !== "Live") return;
    previousFit.current = fittedAt;
    previousFailure.current = refitFailedAt;
    try {
      // The Onboard Computer acknowledges the request with an empty 202.
      await writeJson("/api/table/refit", {action:"refit", acknowledge:202});
      setRefitNote("Requested");
    } catch {
      setRefitNote("Refit unavailable");
    }
  }
  const [error, setError] = useState(""),
    [count, setCount] = useState(0),
    [modelNotice, setModelNotice] = useState(""),
    [armReadout, setArmReadout] = useState("Waiting for joint feedback");
  // A renderer owns one identity scope. Monitor and layer updates travel through live refs.
  useEffect(() => mountScene({
    el, viewScope, feed, evidence, cloudMemory, observed, pending, rail, footer, frameView,
    instanceFeed, selection, layers, enabled, reset, step, cloudState,
    setArmReadout, setCloudState, setCount, setError, setLocked, setLookError, setModelNotice, setView,
  }), [viewScope, cloudMemory]);
  // A detached panel window (?panel=...) does not offer to open another spatial window.
  const solo = new URLSearchParams(location.search).has("panel");
  const missingBases = (registered ?? 0) < baseCount;
  // Estimated bases are offered only while a configured base lacks calibration or the table frame is unknown.
  const canEstimate = baseCount > 0 && (missingBases || !hasWorld);
  const live = cloudState === "live" && points && available;
  return (
    <div className={"stage scene-stage" + (bottomRail ? " scene-with-footer" : "")}>
      <div className="canvas" ref={el} />
      <SceneTools toolbar={toolbar} controls={{
        view, cameraIncluded, hasWorld, reset: id => reset.current(id),
        layerMenu, layerToggle, options, toggleLayers: () => setOptions(!options),
      }}>
        {options && (
          <div className="scene-options" id="scene-layers" role="group" aria-label="Scene layers">
            <div className="scene-options-head">
              <strong>Scene layers</strong>
              {!solo && (
                <a className="world-popout" href="?panel=scene" target="_blank" rel="noreferrer">
                  <Icon name="external" size={13} />
                  Open spatial window
                </a>
              )}
            </div>
            {(
              [
                [points, setPoints, "Measured surfaces"],
                [showRig, setRig, "Optical frames"],
                [showArms, setArms, "Arm models"],
              ] as const
            ).map(([v, set, label]) => (
              <label key={label} className="layer-row">
                <input type="checkbox" checked={v} onChange={(e) => set(e.target.checked)} />
                {label}
              </label>
            ))}
            {canEstimate && (
              <label className="layer-row">
                <input type="checkbox" checked={estimateBases} disabled={!showArms}
                  onChange={(event) => setEstimateBases(event.target.checked)} />
                Show estimated bases
              </label>
            )}
            <a className="btn sm" href={statusHref()} onClick={() => setOptions(false)}>
              <Icon name="chip" size={13} />Device participation
            </a>
            <dl className="scene-facts">
              <div>
                <dt>Base calibration</dt>
                <dd className="mono">{calibrationLabel(registered)}</dd>
              </div>
              {estimateBases && canEstimate && (
                <div>
                  <dt>Estimated spacing</dt>
                  <dd className="mono">{Math.round(site.spatial_reference.base_spacing_m * 1000)} mm</dd>
                </div>
              )}
              <div>
                <dt>Table fit</dt>
                <dd className="mono">{fitError !== undefined ? (fitError * 1000).toFixed(1) + " mm RMSE" : "—"}</dd>
              </div>
              <div>
                <dt>Camera height</dt>
                <dd className="mono">{cameraHeight !== undefined ? cameraHeight.toFixed(3) + " m" : "—"}</dd>
              </div>
            </dl>
            <div className="scene-refit">
              <button
                className="btn sm"
                disabled={!canRefit || !canFit}
                title={!canRefit ? "A workcell editor or platform administrator can refit the table." : undefined}
                onClick={refit}
              >
                <Icon name="retry" size={13} />
                Refit table
              </button>
              <small role="status">
                {tableNote}
                {fittedAt
                  ? <>{tableNote ? " · " : ""}Fit <Time at={fittedAt} style="time-seconds" /></>
                  : ""}
              </small>
            </div>
          </div>
        )}
      </SceneTools>
      <SceneReadouts statusbar={statusbar} controls={{
        fitError, locked, lookError, captureMouse, step: distance => step.current(distance),
      }}>
        <span className={"scene-pill" + (live ? " cloud-live" : "")}>
          <Icon name="points" size={13} />
          {error ||
            (!points
              ? "Cloud hidden"
              : live
                ? count.toLocaleString("en-US") + " points"
                : cloudState !== "hidden" && count ? "Last point cloud · " + count.toLocaleString("en-US") + " points" : "Cloud unavailable")}
        </span>
        <span className={"scene-pill arm-pill" + (available && missingBases ? " tone-warn" : "")} title={String(modelNotice || armReadout)}>
          <Icon name="crosshair" size={13} />
          <span>{modelNotice || armReadout}</span>
        </span>
      </SceneReadouts>
    </div>
  );
});
