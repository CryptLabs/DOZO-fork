// Jobs (#jobs): this workspace's simulation runs, training runs, studies and evaluations in one list. Each source keeps its
// own list API and page; this page reads those lists, links to the source record and uses its cancellation API after confirmation. It polls
// /api/studies/runs, /api/runs/library?view=history and /api/scenes/runs (only with the MuJoCo Studio component) at the library
// cadence, and /api/training/jobs?view=registry and /api/training/vla?view=registry at the jobs cadence of the
// site profile. main.tsx loads it lazily for the "jobs" route; tests/start.mjs drives it in the browser fixture.
import { ConfirmButton } from "../ui/ConfirmAction";
import { useToast } from "../ui/toastState";
import { ListState, ReadWarning } from "../ui/ListState";
import { cancelTraining, cancelVla } from "../research/cancel";
import { writeJson } from "../write";
import { sceneRequest, sceneApi } from "../studio/sceneApi";
import { useState } from "react";
import { useAuth } from "../auth";
import { isActive, usePoll } from "../data";
import { duration, statePath, type JobsPart } from "../compute/computeApi";
import { visibleJob, withCompute } from "./jobProgress";
import { Select } from "../ui/Select";
import { jobsPath, recordHref, type Job, type Recipe } from "../research/api";
import { humanize } from "../research/format";
import { runsPath as studyRunsPath, type Run as StudyRun } from "../research/studies/api";
import { vlaPath, type VlaRun } from "../research/vlaApi";
import { site } from "../site";
import { experimentNames, studioHref } from "../studio/sceneApi";
import { EmptyState, PageHeader, Segmented, StatusBadge, Time } from "../ui";
import { LoadingTableRow } from "../ui/LoadingState";
import { studioInstalled, type RunPage, type RunRow, type SceneRuns } from "./reads";
import "./start.css";
import { plural } from "../ui/plural";

/** The Type column and filter: scene recordings count as simulation, VLA benchmark runs as evaluation. */
type Kind = "simulation" | "training" | "evaluation" | "study";
/** The Status filter. Several server states fold into each group. */
type Group = "active" | "completed" | "failed" | "cancelled";
/** List rows carry their owner from the workspace's resource grants; older gateways omit it. */
type Owned = { owner?: string | null };
/**
 * One row of the Jobs table.
 * - `key`: unique across sources (source prefix plus record ID).
 * - `title`: what the job is; `detail`: the muted second line (simulator, instruction, epochs, suite or recipe) and the ID.
 * - `state`: the source's own state string, drawn by StatusBadge and grouped by the Status filter.
 * - `owner`: the account that owns the record, or null when the list does not say.
 * - `started`: UNIX seconds the job started (or was created), null when unknown; drawn with the shared time format.
 * - `order`: the sort key in UNIX seconds, newest first: the start time, else the last update or creation time.
 * - `href`: the record's own deep link on its page.
 */
export type JobRow = { key: string; kind: Kind; title: string; detail: string; state: string; owner: string | null;
  started: number | null; order: number; href: string };

const kinds = [["all", "All"], ["simulation", "Simulation"], ["training", "Training"], ["evaluation", "Evaluation"], ["study", "Study"]] as const;
const groups = [["all", "All"], ["active", "Active"], ["completed", "Completed"], ["failed", "Failed"], ["cancelled", "Cancelled"]] as const;
const kindLabel: Record<Kind, string> = { simulation: "Simulation run", training: "Training run", evaluation: "Evaluation", study: "Study" };
// Server states per Status group. A state outside this map (for example preview or unfinalized) shows only under All.
const groupOf: Record<string, Group> = {
  waiting: "active",
  completed: "completed", finished: "completed",
  failed: "failed", interrupted: "failed", integrity_error: "failed",
  cancelled: "cancelled",
};
/** The newest rows across all sources. Each list page keeps the full history. */
const SHOWN = 100;

/**
 * One list of rows from the workspace registries, newest first. Unread sources contribute nothing.
 * `runs` are Run history rows, `scenes` Scene editor runs, `training` the training registry with its recipes (for
 * the recipe label) and `vla` the VLA registry, whose benchmark runs become evaluations. Pure; exported so the rows
 * can be built without the page.
 */
export function jobRows({ runs, scenes, training, vla, studies }: {
  studies?: StudyRun[];
  runs?: (RunRow & Owned & { started_at?: number | null })[]; scenes?: SceneRuns["runs"];
  training?: { jobs: (Job & Owned)[]; recipes: Recipe[] }; vla?: (VlaRun & Owned & { started_at?: number })[];
}): JobRow[] {
  const rows: JobRow[] = [];
  for (const r of runs ?? []) rows.push({ key: "run " + r.id, kind: "simulation", title: r.task ? humanize(r.task) : r.name || r.id,
    detail: [r.simulator, r.id].filter(Boolean).join(" · "), state: r.state, owner: r.owner ?? null,
    started: r.started_at ?? null, order: r.started_at ?? r.updated_at, href: recordHref("simulation", { run: r.id }) });
  // A damaged record has no valid editor destination.
  for (const r of scenes ?? []) rows.push({ key: "scene " + r.id, kind: "simulation",
    title: r.state === "unreadable" ? "Scene run" : experimentNames[r.mode] ?? humanize(r.mode),
    detail: [r.instruction || r.task_id, r.id].filter(Boolean).join(" · "), state: r.state, owner: (r as Owned).owner ?? null,
    started: r.created_at, order: r.created_at ?? r.updated_at,
    href: r.state === "unreadable" ? "" : studioHref(r.scene_id, r.id) });
  for (const j of training?.jobs ?? []) rows.push({ key: "train " + j.id, kind: "training",
    title: "Train " + (training!.recipes.find(r => r.id === j.recipe)?.label ?? j.recipe), detail: `${plural(j.epochs, "epoch")} · ${j.id}`,
    state: j.state, owner: j.owner ?? null, started: null, order: j.created_at, href: recordHref("training", { view: "runs", job: j.id }) });
  for (const r of vla ?? []) rows.push({ key: "vla " + r.id, kind: r.kind === "benchmark" ? "evaluation" : "training", title: r.label || r.id,
    detail: [r.kind === "benchmark" ? r.suite : r.recipe, r.id].filter(Boolean).join(" · "), state: r.state, owner: r.owner ?? null,
    started: r.started_at ?? null, order: r.started_at ?? r.created_at, href: recordHref("training", { view: "runs", job: r.id }) });
  for (const r of studies ?? []) rows.push({ key: "study " + r.id, kind: "study", title: r.title || r.study_id,
    detail: [r.phase, r.id].filter(Boolean).join(" · "), state: r.state, owner: r.actor || null,
    started: r.started_at ?? null, order: r.started_at ?? r.created_at, href: recordHref("studies", { study: r.study_id, run: r.id }) });
  return rows.sort((a, b) => b.order - a.order);
}

/** The Jobs page. Editors can stop active runs after confirmation. */
export default function JobsPage() {
  const { user, workspace, status } = useAuth();
  // On installations without accounts the single catalog owns unassigned records.
  const scope = status === "open" ? "legacy" : workspace;
  // A workspace or account change remounts the list, so no row or late reply crosses into the next scope.
  return <JobList workspace={scope} key={user + "\n" + scope} />;
}

/** The filters and the table for one account and workspace. */
function JobList({workspace}: {workspace: string | null}) {
  const {status, access} = useAuth();
  const editor = status === "open" || access?.workspace_edit;
  const [revision, refresh] = useState(0);
  const [query, search] = useState("");
  const [machine, selectMachine] = useState("");
  const compute = usePoll<JobsPart>(statePath + "?part=jobs", Math.max(2000, site.ui.monitor_poll_ms), revision, true, {
    active: value => value.jobs.some(job => visibleJob(job, workspace) && isActive(job.state)),
  });
  const [kind, setKind] = useState<(typeof kinds)[number][0]>("all");
  const [group, setGroup] = useState<(typeof groups)[number][0]>("all");
  const studio = studioInstalled();
  const history = site.ui.library_poll_ms, live = site.research_ui?.jobs_poll_ms ?? site.ui.library_poll_ms;
  const runs = usePoll<RunPage>("/api/runs/library?view=history&limit=" + SHOWN, history, revision);
  const studies = usePoll<{ runs: StudyRun[] }>(studyRunsPath, history, revision);
  const scenes = usePoll<SceneRuns & {revision?: string}>(studio ? "/api/scenes/runs" : null, history, revision);
  const training = usePoll<{ jobs: Job[]; recipes: Recipe[]; config_revision?: string; operator?: boolean }>(jobsPath + "?view=registry", live, revision);
  const vla = usePoll<{ runs: VlaRun[]; revision?: string; config_revision?: string; operator?: boolean }>(vlaPath + "?view=registry", live, revision);
  // [name for the failure banner, read, whether this installation has the source].
  const sources = [["Simulation runs", runs, true], ["Scene recordings", scenes, studio], ["Training runs", training, true], ["Evaluations", vla, true], ["Studies", studies, true]] as const;
  const read = sources.filter(([, , used]) => used);
  // Losing access to any source hides every row: they all belong to the same workspace.
  const denied = read.some(([, r]) => r.accessDenied);
  const pending = read.some(([, r]) => r.data == null && !r.error && !r.unavailable && !r.delayed);
  const failed = read.filter(([, r]) => r.data == null && (r.error || r.unavailable || r.delayed)).map(([name]) => name);
  const retry = () => refresh(n => n + 1);
  const rows = denied ? [] : jobRows({ runs: runs.data?.records, scenes: scenes.data?.runs, training: training.data ?? undefined, vla: vla.data?.runs, studies: studies.data?.runs });
  const all = withCompute(rows, compute.data?.jobs ?? [], workspace);
  const machines = [...new Set(all.flatMap(row => row.machine ? [row.machine] : []))].sort();
  const text = query.trim().toLocaleLowerCase();
  const shown = all.filter(row =>
    (kind === "all" || row.kind === kind) &&
    (group === "all" || (isActive(row.state) ? "active" : groupOf[row.state]) === group) &&
    (!machine || row.machine === machine) &&
    (!text || [row.title, row.detail, row.owner, row.machine].join(" ").toLocaleLowerCase().includes(text)));
  function elapsed(row: (typeof all)[number]) {
    if (row.started == null || row.state === "interrupted" || row.state === "unreadable") return "—";
    const end = row.finished ?? (isActive(row.state) ? compute.data?.now : null);
    return end != null && end >= row.started ? duration(end - row.started) : "—";
  }
  function stop(row: JobRow) {
    if (!editor || !isActive(row.state) || row.state === "cancelling") return;
    const [source, id] = row.key.split(" ");
    const train = training.data, registry = vla.data, scene = scenes.data;
    if (source === "train" && train?.operator && train.config_revision) return () => cancelTraining(id, train.config_revision!);
    if (source === "vla" && registry?.operator && registry.config_revision && registry.revision)
      return () => cancelVla(id, registry.config_revision!, registry.revision!);
    if (source === "run" && runs.data?.operator)
      return () => writeJson("/api/runs/" + encodeURIComponent(id) + "/cancel", {action:"cancel", body:{}});
    if (source === "scene" && scene?.revision)
      return () => sceneRequest(sceneApi + "/runs/" + encodeURIComponent(id) + "/cancel", scene.revision!, {});
  }
  // The count beside each type ignores the Status filter: it counts every loaded row of that type.
  const count = (k: Kind) => all.filter(r => r.kind === k).length;

  return <div className="page jobs-page">
    <PageHeader title="Jobs" />
    <div className="jobs-filters" role="search" aria-label="Filter jobs">
      <input type="search" className="input compact" aria-label="Find a run" placeholder="Find a run" value={query}
        onChange={event => search(event.target.value)} />
      <Segmented label="Status" value={group} onChange={setGroup} options={groups} />
      <Select aria-label="Job type" value={kind} onValueChange={value => setKind(value as typeof kind)}>
        {kinds.map(([id, label]) => <option key={id} value={id}>{id === "all" ? "All types" : label + " (" + count(id) + ")"}</option>)}
      </Select>
      <Select aria-label="Machine" value={machine} onValueChange={selectMachine}>
        <option value="">All machines</option>
        {machine && !machines.includes(machine) && <option value={machine}>{machine}</option>}
        {machines.map(id => <option key={id} value={id}>{id}</option>)}
      </Select>
    </div>
    {!denied && (compute.error || compute.delayed) &&
      <ReadWarning source="Machine and progress data" lastRead={compute.lastRead} retry={retry} />}
    {!denied && read.map(([name, r]) => r.data && (r.error || r.delayed) &&
      <ReadWarning key={name} source={name} lastRead={r.lastRead} retry={retry} />)}
    {!denied && !!failed.length && !!all.length && <ReadWarning source={failed.join(", ")} retry={retry} />}
    {denied ? <EmptyState icon="lock" title="Jobs unavailable">This workspace's jobs are no longer available to your account.</EmptyState>
      : !shown.length ? <ListState label="Loading jobs…" total={all.length} shown={0}
        error={!all.length && failed.length ? failed.join(", ") + " could not be read." : undefined}
        pending={pending} retry={retry} filtered={!!text || kind !== "all" || group !== "all" || !!machine}
        empty={{icon:"list", title:"No jobs yet", children:"Simulation runs, training runs, studies and evaluations you start in this workspace appear here."}}
        clear={() => { setKind("all"); setGroup("all"); search(""); selectMachine(""); }} />
      : <div className="table-scroll">
        <table className="data-table jobs-table" aria-label="Jobs">
          <thead><tr>
            <th scope="col">Job</th><th scope="col">Type</th><th scope="col">Status</th><th scope="col">Owner</th>
            <th scope="col">Machine</th><th scope="col">Started</th><th scope="col">Duration</th>
          </tr></thead>
          <tbody>
            {shown.slice(0, SHOWN).map(r => <tr key={r.key}>
              <td>{r.state === "unreadable" ? <span className="jobs-title"><strong>{r.title}</strong><span className="mono label">{r.detail}</span></span>
                : <a className="jobs-title" href={r.href}><strong>{r.title}</strong><span className="mono label">{r.detail}</span></a>}</td>
              <td>{r.key.startsWith("scene ") ? "Scene recording" : kindLabel[r.kind]}</td>
              <td><StatusBadge status={r.state} />{r.progress && <div className="label tabular">{r.progress}</div>}</td>
              <td>{r.owner ?? "—"}</td>
              <td>{r.machine ?? "—"}</td>
              <td><Time at={r.started} /></td>
              <td className="tabular">{elapsed(r)} <StopJob row={r} send={stop(r)} refresh={() => refresh(n => n + 1)} /></td>
            </tr>)}
            {pending && <LoadingTableRow columns={7} label="Loading jobs…" />}
          </tbody>
        </table>
      </div>}
    {shown.length > SHOWN && <p className="label">Showing the newest {SHOWN}. Each list page keeps the full history.</p>}
  </div>;
}

function StopJob({row, send, refresh}: {row: JobRow; send?: () => Promise<unknown>; refresh: () => void}) {
  const [pending, setPending] = useState(false);
  const toast = useToast();
  if (!send) return null;
  return <>
    <ConfirmButton className="btn sm" question={"Stop " + row.title + "?"} detail={row.detail}
      disabled={pending} action="Stop" cancel="Keep running" onConfirm={async () => {
        setPending(true);
        try { await send(); }
        catch (cause) {
          setPending(false);
          toast({tone:"danger", title:"Stop request failed", body:cause instanceof Error ? cause.message : row.title});
        }
        finally { refresh(); }
      }}>{pending ? "Stopping…" : "Stop"}</ConfirmButton>
  </>;
}
