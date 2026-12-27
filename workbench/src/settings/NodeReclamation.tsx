// The research node idle policy in Settings → Gateway & nodes (platform administrators only). It reads
// /api/research/node-reclamation and saves both timers with a PUT that carries two revisions: the site defaults'
// in X-Dozo-Config and the policy's own in the body. SettingsPage owns the draft through useNodePolicy, so its
// footer, tab changes and discard question cover it; this module draws the section.
import { needsReload, writeJson } from "../write";
import { useEffect, useState } from "react";
import { readJson } from "../access/api";
import { usePoll } from "../data";
import { site } from "../site";
import { Banner, PanelPending } from "../ui";

const path = "/api/research/node-reclamation";
const labels = {cpu_keep_warm_s:"CPU keep-warm (s)", studio_idle_s:"Studio idle timeout (s)"};
type Key = keyof typeof labels;
const keys = Object.keys(labels) as Key[];
type Policy = {revision:string; values:Record<Key,number>};

/**
 * The node policy read and its draft. Reads while `active` (the section is open) or a draft exists.
 * - `configRevision`: the site revision the page read, sent with a save. `onStaleDefaults`: called when the server
 *   refuses a save because the site defaults changed, so the page can offer its reload. The draft stays.
 * - `conflict`: the policy itself changed since the draft began. `cannotSave`: a save would be refused or incomplete.
 * - `save()` rejects with the server's message and keeps the draft.
 */
export function useNodePolicy(active: boolean, configRevision: string | undefined, onStaleDefaults: () => void) {
  const [attempt, refresh] = useState(0);
  const [draft, setDraft] = useState<{expected:string; values:Record<Key,string | number>} | null>(null);
  const [saved, setSaved] = useState(false);
  // Use the PUT reply until a fresh read arrives, including for an immediate second edit.
  const [receipt, setReceipt] = useState<Policy | null>(null);
  const read = usePoll<Policy>(path, site.ui.catalog_poll_ms, attempt, true, {enabled: active || !!draft});
  useEffect(() => { setReceipt(null); }, [read.lastRead]);
  useEffect(() => { if (read.unavailable) { setDraft(null); setReceipt(null); setSaved(false); } }, [read.unavailable]);
  const data = read.unavailable ? null : receipt ?? read.data;
  const values = draft?.values ?? data?.values;
  const dirty = !!draft && !read.unavailable;
  const disabled = !data || !!read.error || read.delayed;
  const conflict = dirty && !!data && data.revision !== draft.expected;
  const cannotSave = disabled || conflict || !configRevision || (dirty && Object.values(draft.values).includes(""));
  function edit(key: Key, value: string) {
    if (!data || disabled) return;
    setSaved(false);
    const next = {...data.values, ...draft?.values, [key]:value};
    // Values typed back to the stored ones leave no draft.
    setDraft(keys.every(k => String(next[k]) === String(data.values[k])) ? null : {expected:draft?.expected ?? data.revision, values:next});
  }
  function reload() { setDraft(null); setSaved(false); refresh(n => n + 1); }
  async function save() {
    if (!draft || cannotSave) throw Error("Review the node policy before saving.");
    const body = await writeJson<Policy>(path, {
      method:"PUT", action:"settings", headers:{"X-Dozo-Config":configRevision!},
      body:{expected:draft.expected, values:Object.fromEntries(keys.map(k => [k, Number(draft.values[k])]))},
    }).catch(async error => {
      if (needsReload(error)) {
        // One of the two revisions is old. A policy that has not moved leaves the site defaults.
        const latest = await readJson<Policy>(path).catch(() => null);
        if (latest?.revision === draft.expected) onStaleDefaults(); else refresh(n => n + 1);
      }
      throw error;
    });
    setReceipt(body); setDraft(null); setSaved(true); refresh(n => n + 1);
  }
  return {loaded:!!data, values, edit, reload, save, dirty, disabled, conflict, cannotSave, saved, error:read.error};
}

/** The policy fields, on screen at once. `blocked`: the page cannot save now, for example until the site defaults answer. */
export function NodeReclamation({state, busy, blocked, onSave, clearError}: {
  state:ReturnType<typeof useNodePolicy>; busy:boolean; blocked:boolean; onSave:() => void; clearError:() => void;
}) {
  const {loaded, values, disabled, dirty, conflict, error, saved} = state;
  const reload = () => { clearError(); state.reload(); };
  return <section aria-label="Node reclamation"><h3>Research node idle policy</h3>
    {!loaded && <PanelPending label="Loading the node policy…" error={error} retry={reload} />}
    {keys.map(k => <label className="settings-row" key={k}>{labels[k]}
      <input className="input compact" type="number" step="1" min={k === "studio_idle_s" ? 1 : 0} max={86400} disabled={disabled || busy}
        value={values?.[k] ?? ""} onChange={e => { clearError(); state.edit(k, e.target.value); }} /></label>)}
    {dirty && <><button className="btn" disabled={busy || blocked || state.cannotSave} onClick={onSave}>Save node policy</button>
      <button className="btn" disabled={busy} onClick={reload}>Discard node edits</button></>}
    {conflict && <Banner tone="warn">The node policy changed while you were editing. Discard node edits to load the latest values.</Banner>}
    {error && loaded && <Banner tone="warn">{error}</Banner>}{saved && <p role="status">Node policy saved.</p>}
  </section>;
}
