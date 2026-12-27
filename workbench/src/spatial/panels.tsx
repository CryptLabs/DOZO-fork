import { panels } from "./layout";
import { type WorkcellDevice, useDeviceParticipation } from "../hardware/DeviceParticipation";
import { armPowerState, packetVoltage } from "./monitorPresence";
import { baseCount, calibratedBases, calibrationLabel } from "./sceneObservation";
import { Select } from "../ui/Select";
import { configuredDevices, site, siteLabels } from "../site";
import React, { useEffect, useState } from "react";
import { arms, fmt, joints, loadSetting, saveSetting, usePoll, type Monitor, type Task } from "../data";
import { ChartTip } from "../ui/ChartInspector";
import { DeviceSelect, InstanceMeasurements, instanceForMetric, metricGroups, type MonitoringCatalog } from "../hardware/SpatialMonitoring";
import { Stamp } from "../shell/ConnectedNav";
import { deviceState } from "../hostTelemetry";
import { useCameraConnection, useDeviceHistory, useHostError, useHostLive, useLastObservation, useMonitorReading, useMonitorReadStatus, useResearchArchive, useSamples } from "./workcellReadings";
import { EmptyState, Icon, StatusBadge, Time } from "../ui";
import { Camera, DepthCamera } from "../camera/Camera";
import { Chart, ResearchChart } from "../Charts";
import "../instruments.css";
const armName = (id: string) => id === "arm_A" ? siteLabels.arm_A : id === "arm_B" ? siteLabels.arm_B : id;
// Values joined with " · " and one unit, for example "12.1 · 12.0 V".
const pair = (values: unknown[], unit: string, digits = 1) =>
  values.map((v) => fmt(v, digits)).join(" · ") + " " + unit;
// The Arms tab: polls the monitor at the live rate only while an arm is included in Device participation;
// otherwise it shows the last observation.
export function ArmFeedback() {
  const {included} = useDeviceParticipation();
  const watching = included("arm_A") || included("arm_B");
  return <Arms monitor={useMonitorReading(watching ? site.ui.monitor_poll_ms : null)} last={useLastObservation()} />;
}

type ArmReadings = {monitor: Monitor | null; last: Monitor | null};
// Base registration reads as a warning until every configured arm base is calibrated; no tone without arms or
// before the first reading.
function calibrationTone(count: number | undefined) {
  return !baseCount || count === undefined ? "" : count < baseCount ? "tone-warn" : "tone-success";
}
// Whether an arm's pose on screen is live: the current monitor reading has the arm online, the displayed
// observation holds that same sample, and every joint angle is finite.
function livePose(monitor: Monitor | null, last: Monitor | null, id: (typeof arms)[number]) {
  const arm = monitor?.arms[id];
  return !!arm?.online && arm.sample === last?.arms[id]?.sample && joints.every(j => Number.isFinite(arm.sample?.[j]));
}
// The tool position in the arm's base XY plane, as a dot on a square of plus or minus `span` mm (+X up, +Y to the
// left). The reading is the element's description; with a position it is focusable, and hover or focus shows the
// reading in a tip that Escape or leaving hides.
function ToolPlane({ label, xyz, span, live }: { label: string; xyz: number[] | null; span: number; live: boolean }) {
  const plane = React.useRef<HTMLDivElement>(null);
  const [inspecting, setInspecting] = useState(false);
  const reading = xyz && [
    label + (live ? " · Base XY" : " · Last base XY"),
    `X ${fmt(xyz[0], 2)} mm · Y ${fmt(xyz[1], 2)} mm`,
    `Distance from origin ${fmt(Math.hypot(xyz[0], xyz[1]), 2)} mm`,
  ].join("\n");
  return <div className="tool-plane" role="img" aria-label={label + " tool position in the base XY plane"}
    ref={plane} aria-description={reading ?? "Unavailable"} tabIndex={xyz ? 0 : undefined}
    onPointerEnter={() => setInspecting(true)} onPointerLeave={() => setInspecting(false)}
    onFocus={() => setInspecting(true)} onBlur={() => setInspecting(false)}
    onKeyDown={e => { if (e.key === "Escape") setInspecting(false); }}>
    <span>+X</span>
    {xyz && <i style={{ left: 50 - 50 * xyz[1] / span + "%", top: 50 - 50 * xyz[0] / span + "%" }} />}
    {inspecting && reading && <ChartTip anchor={plane} reading={reading} />}
  </div>;
}
const Arms = React.memo(function Arms({ monitor, last }: ArmReadings) {
  const {included, ready} = useDeviceParticipation();
  // Before the first monitor reading an arm is not silent yet: it is still being reached.
  const {pending} = useMonitorReadStatus();
  const m = last?.metrics;
  const xyz = arms.map((id) => {
    const a = last?.arms[id],
      v = ["x", "y", "z"].map((k) => a?.sample?.[k]);
    return v.every(Number.isFinite) ? (v as number[]) : null;
  });
  // Both planes share one scale: at least 600 mm, growing in 100 mm steps until both tools fit.
  const span = Math.max(
    600,
    ...xyz.flatMap((v) =>
      v ? v.slice(0, 2).map((n) => Math.ceil(Math.abs(n) / 100) * 100) : [],
    ),
  );
  const registered = calibratedBases(last?.scene);
  return (
    <div className="arms">
      <table className="joint-table">
        <thead>
          <tr>
            <th scope="col">
              <span className="visually-hidden">Arm</span>
            </th>
            {["Base", "Shldr", "Elbow", "Pitch", "Roll", "Grip"].map((n, i) => (
              <th scope="col" key={n} title={["Base", "Shoulder", "Elbow", "Wrist pitch", "Wrist roll", "Gripper"][i]}>
                {n}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {arms.map((id) => {
            const arm = monitor?.arms[id], measured = last?.arms[id], live = included(id) && livePose(monitor, last, id);
            return (
              <tr key={id} data-live={live}>
                <th scope="row">
                  {armName(id)}
                  <small className={!included(id) || (pending && !live && !measured?.sample) ? "faint" : live ? armPowerState(packetVoltage(arm)) === "Online" ? "tone-success" : "tone-warn" : "tone-danger"}>
                    {!ready ? "Checking settings…" : !included(id) ? "Not monitored" : live ? armPowerState(packetVoltage(arm)) : measured?.sample ? "Last pose" : pending ? "Connecting…" : "No feedback"}
                  </small>
                  {!live && measured?.received_at != null && <small><Time at={measured.received_at} style="time-seconds" /></small>}
                </th>
                {joints.map((j) => (
                  <td key={j} className="num">
                    {measured?.sample ? fmt((measured.sample[j] * 180) / Math.PI, 1) + "°" : "—"}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="arm-cells">
        {arms.map((id) => {
          const arm = monitor?.arms[id];
          return included(id) && arm && !arm.online && arm.error ? (
            <div className="wide" key={id}>
              <span className="label">{armName(id)} · connection</span>
              <span>{arm.error}</span>
            </div>
          ) : null;
        })}
        {xyz.map((v, i) => (
          <div key={arms[i]} className="arm-tool" data-arm={arms[i]}>
            <div>
              <span className="label">{armName(arms[i])} · tool X · Y · Z</span>
              <span className={"num" + (v ? "" : " faint")}>
                {v ? v.map((n) => fmt(n, 0)).join(" · ") + " mm" : "Unavailable"}
              </span>
            </div>
            <ToolPlane label={armName(arms[i])} xyz={v} span={span} live={livePose(monitor, last, arms[i])} />
          </div>
        ))}
        <div>
          <span className="label">Supply voltage · {arms.map(armName).join(" · ")}</span>
          <span className="num">{pair(arms.map((id) => included(id) ? m?.arms?.[id]?.voltage_v : null), "V")}</span>
        </div>
        <div>
          <span className="label">Joint feedback rate</span>
          <span className="num">{pair(arms.map((id) => included(id) ? m?.arms?.[id]?.feedback_hz : null), "Hz")}</span>
        </div>
        <div className="wide">
          <span className="label">Base registration</span>
          <span className={"num " + calibrationTone(registered)}>
            {calibrationLabel(registered)}
          </span>
        </div>
      </div>
    </div>
  );
}, (before, after) => {
  // Re-render only when something shown changes: liveness, the time of a pose that is no longer live, the
  // connection state and error, joint and tool values, supply voltage, feedback rate or the registered bases.
  const a = before.last, b = after.last;
  if (a === b && before.monitor === after.monitor) return true;
  if (!a || !b || calibratedBases(a.scene) !== calibratedBases(b.scene)) return false;
  return arms.every(id => {
    const x = a.arms[id], y = b.arms[id];
    const live = livePose(after.monitor, after.last, id);
    return livePose(before.monitor, before.last, id) === live && (live || x.received_at === y.received_at) &&
      before.monitor?.arms[id].error === after.monitor?.arms[id].error &&
      before.monitor?.arms[id].online === after.monitor?.arms[id].online &&
      jointFields.every(k => x.sample?.[k] === y.sample?.[k]) &&
      a.metrics?.arms?.[id]?.voltage_v === b.metrics?.arms?.[id]?.voltage_v &&
      a.metrics?.arms?.[id]?.feedback_hz === b.metrics?.arms?.[id]?.feedback_hz;
  });
});
// The sample fields the Arms tab compares: joint angles (radians), tool position x, y, z (mm) and the supply
// voltage `v` (hundredths of a volt).
const jointFields = [...joints, "x", "y", "z", "v"];
// An API state or stage name as words.
const words = (s: string | undefined) => (s ?? "").replaceAll("_", " ");
const noTasks: Task[] = [];
// The Task tab: recent hardware experiments from GET /api/tasks, polled every `site.ui.tasks_poll_ms` while
// the Onboard Computer is included in Device participation. A failed read or paused monitoring keeps the last
// log on screen and says so.
export function TaskPanel() {
  const {ready, included} = useDeviceParticipation();
  const watching = included("workcell");
  const {data, error} = usePoll<{runs: Task[]}>("/api/tasks", site.ui.tasks_poll_ms, 0, true, {enabled:watching});
  if (!watching && !data) return <p className="label" role="status">{ready ? "Workcell monitoring paused" : "Waiting for device settings…"}</p>;
  if (!data) return <p className="label" role="status">{error || "Loading experiments…"}</p>;
  return <>{(error || !watching) && <small className="label">Showing the last experiment log</small>}<Tasks tasks={data.runs ?? noTasks} /></>;
}
// The experiment log: a picker of recent experiments (saved as `dozo.task`; a saved experiment that is no longer
// listed selects nothing rather than another one), its state, the last three stages, elapsed time, the optional
// pair of simulation and hardware observation images (GET /api/tasks/<id>/sim.jpg and real.jpg), and the stage
// history, newest first. Re-renders only when the list's content changes.
const Tasks = React.memo(function Tasks({ tasks }: { tasks: Task[] }) {
  const [id, set] = useState(() => loadSetting("dozo.task", ""));
  const [compare, showCompare] = useState(false);
  const selected =
    tasks.find((t) => t.id === id) ?? (!id ? tasks[0] : undefined);
  if (!tasks.length)
    return (
      <div className="tasklist">
        <EmptyState icon="task" title="No recent experiments">
          Hardware experiments appear here when the workcell runs one.
        </EmptyState>
      </div>
    );
  const done = selected && ["complete", "failed", "cancelled"].includes(selected.state);
  const recent = selected?.history.slice(-3) ?? [];
  return (
    <div className="tasklist">
      <div className="task-card">
        <Select
          className="task-select"
          aria-label="Hardware experiment"
          value={selected?.id ?? ""}
          onValueChange={(value) => {
            set(value);
            showCompare(false);
            saveSetting("dozo.task", value);
          }}
        >
          {!selected && <option value="">Select a recent experiment</option>}
          {tasks.map((r) => (
            <option key={r.id} value={r.id}>
              {r.name} · {r.id.slice(0, 6)}
            </option>
          ))}
        </Select>
        {selected && (
          <>
            <div className="task-title">
              <strong>
                {selected.name}
                <span className="mono label">{selected.id.slice(0, 6)}</span>
              </strong>
              <StatusBadge
                status={done ? selected.state : selected.fresh ? "running" : "warning"}
                label={words(selected.state).replace(/^./, (c) => c.toUpperCase())}
              />
            </div>
            <span className="label">
              {selected.method} · {selected.domain}
              {selected.history[0] && <> · <Time at={selected.history[0].at} style="date" /></>}
            </span>
            <span className="mono task-chain">
              {recent.map((e, i) => (
                <React.Fragment key={i}>
                  {i > 0 && " → "}
                  {i === recent.length - 1 ? <b>{words(e.state)}</b> : words(e.state)}
                </React.Fragment>
              ))}
            </span>
            <span className="mono label">
              {fmt(selected.elapsed_s, 1)} s · {words(selected.stage) || "—"}
              {!selected.fresh && !done ? " · No recent update" : ""}
            </span>
            {selected.paired_images && (
              <button className="btn compare-action" aria-expanded={compare} onClick={() => showCompare(!compare)}>
                <Icon name="split" size={14} />
                {compare ? "Hide comparison" : "Compare observations"}
              </button>
            )}
            {compare && selected.paired_images && (
              <section className="task-pair" aria-label="Simulation and hardware observations">
                {(["sim", "real"] as const).map((d) => (
                  <a
                    key={d}
                    target="_blank"
                    rel="noreferrer"
                    href={"/api/tasks/" + selected.id + "/" + d + ".jpg"}
                  >
                    <img
                      alt={d === "sim" ? "Simulation observation" : "Hardware observation"}
                      src={"/api/tasks/" + selected.id + "/" + d + ".jpg"}
                    />
                    {d === "sim" ? "Simulation" : "Hardware"}
                  </a>
                ))}
                <small className="mono">
                  Target difference · {fmt(selected.result?.pair_delta_mm, 2)} mm
                </small>
              </section>
            )}
          </>
        )}
      </div>
      {selected && (
        <ol className="task-log" aria-label="Stage history" reversed>
          {[...selected.history].reverse().map((h, i) => (
            <li key={h.at + h.state} data-latest={i === 0}>
              <Time className="mono" at={h.at} style="time-seconds" />
              <span className="mono">stage {words(h.state)}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}, (a, b) => a.tasks === b.tasks || JSON.stringify(a.tasks) === JSON.stringify(b.tasks));

// The Status tab: one row per device the site profile binds (camera and arms) with its live state and its
// last-seen and state-change times from the telemetry device history, then base registration, network uplink,
// storage and temperatures. A device excluded in Device participation reads Not monitored.
export function Health() {
  const monitor = useMonitorReading();
  const last = useLastObservation();
  const history = useDeviceHistory();
  const {included, ready} = useDeviceParticipation();
  const deviceIds: Partial<Record<string,WorkcellDevice>> = {[siteLabels.camera]:"camera", [armName("arm_A")]:"arm_A", [armName("arm_B")]:"arm_B"};

  const m = last?.metrics;
  const registered = calibratedBases(last?.scene);
  const rows: [string, string, string][] = ([
    [
      siteLabels.camera,
      monitor?.camera.online ? "Live · " + fmt(m?.camera_age_s, 2) + " s" : "Offline",
      monitor?.camera.online ? "tone-success" : "tone-danger",
    ],
    ...arms.map((id): [string, string, string] => {
      const arm = monitor?.arms[id];
      const live = !!arm?.online;
      return [
        armName(id),
        live
          ? armPowerState(packetVoltage(arm)) + " · " + fmt(arm?.age_s, 2) + " s · " + fmt(packetVoltage(arm), 2) + " V"
          : "Offline",
        live ? "tone-success" : "tone-danger",
      ];
    }),
    [
      "Base registration",
      calibrationLabel(registered),
      calibrationTone(registered),
    ],
    ["Default uplink", String(m?.system?.network_interface ?? "—"), ""],
    [
      "Storage device",
      String(m?.system?.disk_device ?? "—") + " · " + fmt(m?.system?.disk_free_gib) + " GiB free",
      "",
    ],
  ] as [string, string, string][]).filter(([k]) => {
    // Only rows for devices the site profile configures.
    const device = deviceIds[k];
    return device ? configuredDevices[device] : k !== "Base registration" || baseCount > 0;
  });
  // Sensor temperatures in °C. Each bar shows its reading against 0 to 100 °C; a row above 70 °C is marked hot.
  const temperatures = Object.entries(
    (m?.system?.temperatures_c as Record<string, number> | undefined) ?? {},
  ).filter(([, v]) => Number.isFinite(v));
  return (
    <div className="health">
      {!monitor && last && <small className="label">Last observation · <Time at={last.updated_unix_s} style="time-seconds" /></small>}
      <dl className="health-list">
        {rows.map(([k, v, tone]) => {
          const name = deviceIds[k], stamp = name ? history?.devices[name] : undefined;
          const monitoring = name && included(name);
          const state = name && deviceState(history, name);
          return <div key={k}>
            <dt>{k}</dt>
            <dd className={"mono " + (name && !monitoring ? "faint" : name && state !== "Online" ? state === "No signal" ? "tone-danger" : "tone-warn" : tone)}>
              {name && !monitoring ? ready ? "Not monitored" : "Checking settings…" : name && !monitor && state === "Online" ? "Last observed online" : name && state !== "Online" ? state : v}
              {name && <small className="device-last-seen"><Stamp label="Last seen" at={stamp?.last_seen}/></small>}
              {monitoring && name && <small className="device-last-seen"><Stamp label={state === "Stale" ? "Last observed" : name.startsWith("arm_") ? "Link state since" : "State since"} at={state === "Stale" ? stamp?.observed_at : stamp?.state_since}/></small>}
            </dd>
          </div>;
        })}
      </dl>
      <section className="temperatures" aria-label="Temperatures">
        <h3 className="cap">Temperatures</h3>
        {temperatures.length ? (
          temperatures.map(([name, value]) => (
            <div className="temp-row" key={name} data-hot={value > 70}>
              <span>{name}</span>
              <span className="temp-bar" aria-hidden="true">
                <i style={{ clipPath: "inset(0 " + (100 - Math.max(0, Math.min(100, value))) + "% 0 0 round 999px)" }} />
              </span>
              <span className="mono">{fmt(value)} °C</span>
            </div>
          ))
        ) : (
          <p className="label">No temperature sensors reported</p>
        )}
      </section>
    </div>
  );
}
// The Instruments window on Spatial: tabs for Status, Arms, Task and Trends (one chart, picked by source and
// metric). The tab, source and metric are saved in the browser. Dragging a tab onto the scene, or the detach
// button, opens it as its own window (`detach`); while detached, the tab says where it went and offers to dock it
// (`dock`). A window docked from elsewhere arrives as a `dozo-dock` event that selects its tab here.
// - `catalog`: the monitoring sources and metric names.
// - `isDetached`: whether a tab or chart is open as its own window.
export function Instruments({
  catalog,
  detach,
  isDetached,
  dock,
}: {
  catalog: MonitoringCatalog;
  detach: (id: string) => void;
  isDetached: (id: string) => boolean;
  dock: (id: string) => void;
}) {
  const [tab, setTab] = useState(() =>
      loadSetting("dozo.instrument.tab", "arms"),
    ),
    [metric, setMetric] = useState(() =>
      loadSetting("dozo.instrument.metric", "feedback"),
    );
  const [source, setSource] = useState(() => loadSetting("dozo.instrument.source", "all"));
  const chooseSource = (value:string) => {
    setSource(value);
    saveSetting("dozo.instrument.source", value);
  };
  useEffect(() => {
    const select = (e: Event) => {
      const id = (e as CustomEvent<string>).detail;
      const v = id.startsWith("plot-") ? "trends" : id;
      setTab(v);
      saveSetting("dozo.instrument.tab", v);
      if (v === "trends") {
        chooseSource("all");
        setMetric(id.slice(5));
        saveSetting("dozo.instrument.metric", id.slice(5));
      }
    };
    window.addEventListener("dozo-dock", select);
    return () => window.removeEventListener("dozo-dock", select);
  }, []);
  const options = metricGroups(catalog, source).flatMap(group => group.metrics);
  const key = options.includes(metric) ? metric : options[0];
  const active = tab === "trends" ? "plot-" + key : tab;
  const loose = isDetached(active);
  return (
    <div className="instrument">
      <div className="instrument-tabs">
        <div className="line-tabs" role="group" aria-label="Instruments">
          {[
            ["health", "Status"],
            ["arms", "Arms"],
            ["tasks", "Task"],
            ["trends", "Trends"],
          ].map(([v, n]) => (
            <button
              key={v}
              type="button"
              aria-pressed={v === tab}
              title={"Show " + n.toLowerCase() + " · drag onto the scene to detach"}
              draggable
              onDragStart={(e) =>
                e.dataTransfer.setData(
                  "application/x-dozo-panel",
                  v === "trends" ? "plot-" + key : v,
                )
              }
              onClick={() => {
                setTab(v);
                saveSetting("dozo.instrument.tab", v);
              }}
            >
              {n}
            </button>
          ))}
        </div>
        <button
          className="icon-btn sm"
          title={loose ? "Dock selected tab" : "Detach selected tab"}
          aria-label={loose ? "Dock selected tab" : "Detach selected tab"}
          onClick={() => (loose ? dock(active) : detach(active))}
        >
          <Icon name={loose ? "arrow-down" : "external"} size={14} />
        </button>
      </div>
      {tab === "trends" && (
        <div className="monitor-selectors">
          <DeviceSelect catalog={catalog} value={source} label="Instrument monitoring source" onChange={chooseSource} />
          <Select aria-label="Instrument metric" value={key} onValueChange={value => {
            setMetric(value);
            saveSetting("dozo.instrument.metric", value);
          }}>
            {options.map(id => <option key={id} value={id}>{catalog.names[id]}</option>)}
          </Select>
        </div>
      )}
      {loose ? (
        <div className="instrument-detached">
          <p>{tab === "trends" ? catalog.names[key] : panels[active]} is open in its own window.</p>
          <button className="btn sm" onClick={() => dock(active)}>
            <Icon name="arrow-down" size={13} />
            Return to Instruments
          </button>
        </div>
      ) : tab === "health" ? (
        <Health />
      ) : tab === "arms" ? (
        <ArmFeedback />
      ) : tab === "tasks" ? (
        <TaskPanel />
      ) : (
        <HistoryChart id={key} />
      )}
    </div>
  );
}
// A Simulation Computer chart fed by the shared archive reader, which polls only while a chart is mounted.
function ResearchHistoryChart({id}: {id:string}) {
  const {rows, live, error} = useResearchArchive();
  return <ResearchChart key={id} id={id} rows={rows} live={live} unavailable={!!error}/>;
}
// The chart for a metric ID: a device's own measurements, a Simulation Computer metric (`rtx-`), or an Onboard
// Computer metric.
export function HistoryChart({id}: {id: string}) {
  const device = instanceForMetric(id);
  if (device) return <InstanceMeasurements key={device} id={device}/>;
  if (id.startsWith("rtx-")) return <ResearchHistoryChart id={id}/>;
  return <WorkcellHistoryChart id={id}/>;
}
// An Onboard Computer chart. It is live only while the Onboard Computer and the device behind the metric are
// included in Device participation; otherwise it keeps the last samples and reads as paused.
function WorkcellHistoryChart({id}: {id: string}) {
  const {included, ready} = useDeviceParticipation();
  const armsEnabled = included("arm_A") || included("arm_B");
  const arm = arms.find(key => id === key || id.startsWith(key + "-"));
  // The device behind the metric: an arm's own series, the camera's, both arms' feedback and voltage, or the
  // age chart that covers arms and camera alike. Host metrics need no device.
  const sensorEnabled = arm ? included(arm)
    : ["camera","depth","cloud","gaps","camera-age"].includes(id) ? included("camera")
    : ["feedback","voltage"].includes(id) ? armsEnabled : id === "age" ? armsEnabled || included("camera") : true;
  const live = useHostLive();
  const enabled = included("workcell") && sensorEnabled;
  return <Chart id={id} rows={useSamples()} live={live && enabled} paused={ready && !enabled} unavailable={!!useHostError()} />;
}
export function WorkcellCamera() {
  const online = useCameraConnection();
  const {denied, pending} = useMonitorReadStatus();
  const {ready, included} = useDeviceParticipation();
  if (ready && !included("camera")) return <span role="status">{siteLabels.camera + " · Not monitored"}</span>;
  // The feed is on screen while the device settings and the first reading load, and says it is connecting.
  return denied ? <span role="status">Camera access unavailable</span> : <Camera online={online} pending={pending || !ready} />;
}
function CameraMeasurements({monitor, pending, admitted}: {monitor: Monitor | null; pending: boolean; admitted: boolean}) {
  return <DepthCamera monitor={monitor} last={useLastObservation()} rows={useSamples()} historyLive={useHostLive()} pending={pending} admitted={admitted} />;
}
// The Depth camera page. It polls the monitor at the live rate while the camera is included; a denied read shows
// an access message and an excluded camera says how to include it.
export function WorkcellDepth() {
  const {ready, included} = useDeviceParticipation();
  const monitor = useMonitorReading(included("camera") ? site.ui.monitor_poll_ms : null);
  const {denied, pending} = useMonitorReadStatus();
  if (denied) return <EmptyState icon="lock" title="Workcell access required">
    Camera measurements are unavailable for this account.
  </EmptyState>;
  if (ready && !included("camera")) return <EmptyState icon="camera" title={siteLabels.camera + " · Not monitored"}>
    {"Include the camera and " + siteLabels.workcell + " in Device participation to see live images."}
  </EmptyState>;
  // The page does not wait for the device settings: its cards are on screen and say that the camera is connecting.
  return <CameraMeasurements monitor={monitor} pending={pending} admitted={ready} />;
}
