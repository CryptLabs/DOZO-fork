// Share the history providers with Spatial. Reading the sources independently of chart
// visibility lets a quiet source start reporting while its group is folded.
import { useState, type ReactNode } from "react";
import { charts, hasReadings, rtxMetrics, type Spec } from "../chartSpecs";
import { loadSetting, saveSetting } from "../data";
import { matchingReading, monitoredState, useDeviceParticipation, useInstanceReadings } from "../hardware/DeviceParticipation";
import { DeviceBadge } from "../hardware/labStatus";
import { DeviceSelect, instanceForMetric, metricGroups, useMonitoringSources } from "../hardware/SpatialMonitoring";
import { statusHref } from "../hardware/libraryApi";
import { deviceState } from "../hostTelemetry";
import { workcellConfigured } from "../site";
import { PageHeader, Time } from "../ui";
import { LoadingState } from "../ui/LoadingState";
import { usePhone } from "../ui/usePhone";
import { useDeviceHistory, useHostError, useHostLive, useResearchArchive, useSamples } from "./workcellReadings";
import "./monitoring.css";

// Utilization already plots CPU, GPU and memory.
const duplicate = new Set(["cpu", "gpu", "memory", "rtx-cpu", "rtx-gpu", "rtx-memory"]);
const foldedKey = "dozo.monitoring.folded";

function readings<T>(spec: Spec<T>, row?: T) {
  if (!row) return [];
  return spec.channels.flatMap(([name, read]) => {
    const value = read(row);
    return typeof value === "number" && Number.isFinite(value)
      ? [name + " " + value.toLocaleString(undefined, {maximumFractionDigits: 2}) + " " + spec.unit] : [];
  });
}

export function MonitoringPage({chart}: {chart: (id: string) => ReactNode}) {
  const catalog = useMonitoringSources();
  const [saved, setSource] = useState(() => loadSetting("dozo.monitoring.source", "all"));
  const source = catalog.sources.some(row => row.id === saved) ? saved : "all";
  const phone = usePhone();
  const [folded, setFolded] = useState(() => loadSetting<Record<string, boolean>>(foldedKey, {}));
  const policy = useDeviceParticipation();
  const research = useResearchArchive(source === "all" || source === "research");
  const workcell = workcellConfigured && source !== "research";
  const history = useDeviceHistory(workcell);
  const samples = useSamples(workcell);
  const hostError = useHostError();
  const live = useHostLive();
  const instances = useInstanceReadings(workcell && policy.instances.length > 0);
  const groups = metricGroups(catalog, source).flatMap(group => {
    // Each registered unit reports independently, even if the other units are quiet.
    if (group.id !== "registered") return [group];
    return group.metrics.map(metric => ({
      id: "instance-" + instanceForMetric(metric), name: catalog.names[metric], metrics: [metric],
    }));
  });
  const reports = groups.map(group => {
    const simulation = group.id === "research";
    const archive = simulation ? research.history : history;
    const sensor = group.id === "combined" ? "workcell" : group.id;
    const enabled = simulation || policy.included(sensor);
    const error = simulation ? research.error : hostError || policy.error || policy.accessDenied;
    const stamp = archive?.devices[sensor];
    const unit = policy.instances.find(row => "instance-" + row.id === group.id);
    const binding = unit && matchingReading(unit, instances.data?.instances.find(row => row.id === unit.id));
    const pending = unit ? !instances.data && !instances.error && !instances.unavailable
      : !archive && !error && (enabled || !policy.ready);
    const metrics = group.metrics.filter(id => {
      if (duplicate.has(id)) return false;
      const device = instanceForMetric(id);
      if (device) {
        const matched = policy.instances.find(row => row.id === device);
        const reading = matched && matchingReading(matched, instances.data?.instances.find(row => row.id === device));
        return !!reading?.sample && Object.keys(reading.sample.measurements).length > 0;
      }
      return simulation ? hasReadings(rtxMetrics[id.slice(4)], research.rows) : hasReadings(charts[id], samples);
    });
    const current = simulation ? research.live : live;
    const state = unit ? monitoredState(binding, policy.included(unit.key),
      instances.delayed || !!instances.error || instances.data?.revision !== policy.revision)
      : error && !archive ? "Unavailable" : !enabled ? "Not monitored"
      : metrics.length && !current ? "Stale" : deviceState(archive, sensor);
    const latest = simulation ? research.rows.at(-1) : samples.at(-1);
    const summary = !current || !!unit || state !== "Online" ? [] : metrics.flatMap(id =>
      instanceForMetric(id) ? [] : simulation ? readings(rtxMetrics[id.slice(4)], research.rows.at(-1))
        : readings(charts[id], samples.at(-1))).slice(0, 3);
    return {...group, metrics, pending, state, summary, seen:unit ? binding?.last_seen : stamp?.last_seen ?? (metrics.length ? latest?.time : null)};
  });
  const active = reports.filter(row => row.metrics.length);
  const missing = reports.filter(row => !row.metrics.length && !row.pending);

  return <div className="page monitoring-page">
    <PageHeader title="Monitoring">
      <DeviceSelect catalog={catalog} value={source} label="Monitoring source" onChange={value => {
        setSource(value);
        saveSetting("dozo.monitoring.source", value);
      }} />
      <a className="btn" href={statusHref()}>Hardware status</a>
    </PageHeader>
    {reports.filter(row => row.pending).map(row => <LoadingState key={row.id} label={"Loading " + row.name + "…"} />)}
    {active.map((group, index) => {
      const collapsed = typeof folded[group.id] === "boolean" ? folded[group.id] : phone && index > 0;
      return <details key={group.id} className="monitoring-group" open={!collapsed}>
        <summary onClick={event => {
          event.preventDefault();
          const next = {...folded, [group.id]: !collapsed};
          setFolded(next);
          saveSetting(foldedKey, next);
        }}>
          <strong>{group.name}</strong>
          <DeviceBadge state={group.state} />
          <span className="label tabular monitoring-summary">{group.summary.join(" · ")}</span>
        </summary>
        {!collapsed && <div className="monitoring-grid">
          {group.metrics.map(id => <section key={id} className="card monitoring-card" data-panel={"plot-" + id}
            aria-label={catalog.names[id] ?? id.replace(/[-_]/g, " ")}>{chart(id)}</section>)}
        </div>}
      </details>;
    })}
    {!!missing.length && <section className="monitoring-quiet" aria-labelledby="quiet-sources">
      <h2 id="quiet-sources">Not reporting</h2>
      {missing.map(group => <div key={group.id}>
        <strong>{group.name}</strong><DeviceBadge state={group.state} />
        <span className="label monitoring-summary">{group.seen != null ? <>Last seen <Time at={group.seen} style="seconds" /></> : "No readings"}</span>
      </div>)}
    </section>}
  </div>;
}
