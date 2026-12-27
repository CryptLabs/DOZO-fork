import type { Job } from "../compute/computeApi";

// IDs are local to a registry. An administrator can see jobs in several workspaces.
// A redacted or archived job must never enrich another record with the same name.
export function visibleJob(job: Job, workspace: string | null) {
  return !!job.id && (job.workspace == null ? workspace === "legacy" : job.workspace === workspace);
}

export function withCompute<T extends {key: string; state: string; started: number | null}>(
  rows: T[], jobs: Job[], workspace: string | null,
) {
  const prefixes = {simulation: "run", vla: "vla", training: "train", study: "study"};
  const visible = jobs.filter(job => visibleJob(job, workspace));
  const byKey = new Map(visible.map(job => [prefixes[job.source] + " " + job.id, job]));
  return rows.map(row => {
    const job = row.state === "unreadable" ? undefined : byKey.get(row.key);
    return {
      ...row,
      machine: job?.machine || null,
      progress: job ? progressText(job) : "",
      started: job ? (job.start_unknown ? null : job.started_at) : row.started,
      finished: job?.finished_at ?? null,
    };
  });
}

export const progressText = (job: Job) => job.position ? (job.position === 1 ? "next" : `#${job.position} in line`)
  : job.progress?.total ? `${job.progress.done ?? 0} / ${job.progress.total}` : job.progress?.stage ?? "";
