import { WorkspaceWheels } from "./WorkspaceWheels";
import { useState } from "react";
import { ActionDialog, Field } from "../access/ActionDialog";
import { errorText } from "../access/api";
import { Select } from "../ui/Select";
import { useAuth } from "../auth";
import { usePoll } from "../data";
import { site } from "../site";
import { ListState, ReadWarning } from "../ui/ListState";
import { editorCan } from "../ui/copy";
import { Banner, Dialog, Segmented } from "../ui";
import {
  adaptersPath,
  change,
  entryPath,
  pretty,
  type AdapterDetail,
  type Adapters,
  type Entry,
  type Tensor,
} from "./api";

function TensorList({
  title,
  tensors,
}: {
  title: string;
  tensors: Record<string, Tensor>;
}) {
  return (
    <section>
      <h3>{title}</h3>
      {Object.entries(tensors).map(([name, t]) => (
        <div className="int-tensor" key={name}>
          <strong>{name}</strong>
          <code>
            {t.dtype} [{t.shape.join(", ")}]
          </code>
          <span>
            {t.features.map((f, i) => f + " (" + t.units[i] + ")").join(", ")} ·{" "}
            {t.frame}
          </span>
        </div>
      ))}
    </section>
  );
}

function AdapterInspector({
  entry,
  editable,
  registryDelayed,
  close,
  refresh,
}: {
  entry: Entry;
  editable: boolean;
  registryDelayed: boolean;
  close: () => void;
  refresh: () => void;
}) {
  const path = entryPath(entry);
  const { admin } = useAuth();
  const [revision, retry] = useState(0);
  const { data, error, delayed, lastRead } = usePoll<AdapterDetail>(
    path,
    site.ui.library_poll_ms,
    revision,
    false,
  );
  const [inputs, setInputs] = useState(() =>
    pretty({
      inputs: Object.fromEntries(
        Object.entries(entry.inputs).map(([key, spec]) => [
          key,
          Array(spec.shape[0]).fill(0),
        ]),
      ),
    }),
  );
  const [result, setResult] = useState(""),
    [problem, setProblem] = useState(""),
    [busy, setBusy] = useState(false);
  const writable = editable && !registryDelayed && !!data && !error && !delayed;
  async function predict() {
    if (!writable) return;
    setBusy(true);
    setProblem("");
    setResult("");
    try {
      setResult(pretty(await change(path + "/predict", JSON.parse(inputs))));
    } catch (e) {
      setProblem(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  const [review, setReview] = useState<"archive" | "delete" | null>(null);
  async function toggleArchive() {
    if (!writable) return;
    setBusy(true);
    setProblem("");
    try {
      await change(
        path +
          (review === "delete"
            ? "/delete"
            : entry.archived
              ? "/restore"
              : "/archive"),
        review === "delete" ? { digest: entry.digest } : {},
      );
      refresh();
      close();
    } catch (e) {
      setProblem(errorText(e));
    } finally {
      setBusy(false);
    }
  }
  if ((error || delayed) && !data) return <Dialog open title="Adapter unavailable" onClose={close}>
    <ReadWarning source="Adapter details" retry={() => retry(n => n + 1)} />
  </Dialog>;
  return (
    <Dialog
      open
      wide
      title={entry.name}
      subtitle={entry.id + " · " + entry.version + " · " + entry.adapter}
      onClose={close}
    >
      <div className="int-stack">
        {(error || delayed) && <ReadWarning source="Adapter details" lastRead={lastRead} retry={() => retry(n => n + 1)} />}
        <div className="int-spec">
          <TensorList title="Inputs" tensors={entry.inputs} />
          <TensorList title="Outputs" tensors={entry.outputs} />
        </div>
        <details>
          <summary>Manifest and provenance</summary>
          {data && <pre>{pretty(data)}</pre>}
        </details>
        {editable && !entry.archived && (
          <>
            <Field label="Inference input (JSON)">
              <textarea
                value={inputs}
                onChange={(e) => {
                  setInputs(e.target.value);
                  setResult("");
                }}
                rows={6}
              />
            </Field>
            <div>
              <button className="btn primary" disabled={busy || !writable} onClick={predict}>
                Run inference
              </button>
            </div>
            {result && (
              <section aria-label="Inference result">
                <h3>Inference result</h3>
                <pre>{result}</pre>
              </section>
            )}
          </>
        )}
        {problem && <Banner tone="danger">{problem}</Banner>}
        {editable && (
          <div>
            {review ? (
              <>
                <span>
                  {review === "delete"
                    ? "Permanently delete this archived version?"
                    : entry.archived
                      ? "Enable inference for this version?"
                      : "Remove this version from active inference?"}{" "}
                </span>
                <button className="btn" disabled={busy || !writable} onClick={toggleArchive}>
                  Confirm change
                </button>
              </>
            ) : (
              <>
                <button
                  className="btn"
                  disabled={busy || !writable}
                  onClick={() => setReview("archive")}
                >
                  {entry.archived ? "Restore version" : "Archive version"}
                </button>
                {admin && entry.archived && (
                  <button
                    className="btn danger"
                    disabled={busy || !writable}
                    onClick={() => setReview("delete")}
                  >
                    Delete archived version
                  </button>
                )}
              </>
            )}
          </div>
        )}
      </div>
    </Dialog>
  );
}

function ManifestFields({template}: {template: Adapters["example"]}) {
  const [text, edit] = useState(() => pretty(template));
  let manifest: Record<string, unknown> | null = null;
  try {
    const value = JSON.parse(text);
    if (value && typeof value === "object" && !Array.isArray(value)) manifest = value;
  } catch { /* Keep an incomplete JSON draft while the operator types. */ }
  return <>
    {(["id", "name", "version"] as const).map(field => (
      <Field key={field} label={{id:"Adapter ID", name:"Display name", version:"Version"}[field]}>
        <input className="input" name={field} required disabled={!manifest} value={String(manifest?.[field] ?? "")}
          onChange={event => edit(pretty({...manifest, [field]: event.target.value}))} />
      </Field>
    ))}
    <details>
      <summary>Edit as JSON</summary>
      <Field label="Adapter manifest (JSON)">
        <textarea name="manifest" rows={16} value={text} onChange={event => edit(event.target.value)} />
      </Field>
    </details>
    {!manifest && <p role="alert">Enter a JSON object in Edit as JSON.</p>}
  </>;
}

export function AdapterList({
  requested, dismiss,
  revision,
  refresh,
}: {
  requested: string | null;
  dismiss: () => void;
  revision: number;
  refresh: () => void;
}) {
  const { data, error, delayed, lastRead } = usePoll<Adapters>(
    adaptersPath,
    site.ui.library_poll_ms,
    revision,
  );
  const [kind, setKind] = useState("all");
  const [register, setRegister] = useState(false),
    [archived, showArchived] = useState(false);
  const [templateId, chooseTemplate] = useState("");
  const template =
    data?.templates?.find((item) => item.id === templateId) ?? data?.example;
  const [query, search] = useState("");
  // A row click is transient. Only a deep link should reopen the inspector on reload.
  const [picked, pick] = useState<string | null>(null);
  const selected = data?.entries.find(entry => entry.id + "/" + entry.version === (requested ?? picked));
  const mayEdit = !!data?.can_edit && !error && !delayed;
  const hasFilters = !!query.trim() || kind !== "all";
  const registerButton = data?.can_edit && <button className="btn primary" disabled={!mayEdit}
    onClick={() => { chooseTemplate(""); setRegister(true); }}>Register adapter</button>;
  const filtered = (data?.entries ?? []).filter(
    (e) =>
      (kind === "all" || kind === e.kind) &&
      (archived || !e.archived) &&
      (e.id + " " + e.name + " " + e.version)
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  return (
    <div className="int-stack">
      <div className="int-toolbar">
        <Segmented
          value={kind}
          label="Adapter type"
          options={[
            ["all", "All"],
            ["model", "Models"],
            ["algorithm", "Algorithms"],
          ]}
          onChange={setKind}
        />
        <input
          className="input compact"
          aria-label="Find an adapter"
          placeholder="Find a name, ID or version"
          value={query}
          onChange={(e) => search(e.target.value)}
        />
        <label>
          <input
            type="checkbox"
            checked={archived}
            onChange={(e) => showArchived(e.target.checked)}
          />{" "}
          Include archived
        </label>
        {(hasFilters || !!data?.entries.length) && registerButton}
      </div>
      {data && data.max_wheel_bytes !== undefined && <WorkspaceWheels items={data.wheel_sets ?? []}
        editable={mayEdit} limit={data.max_wheel_bytes} refresh={refresh} />}
      {(error || delayed) && data && <ReadWarning source="Adapters" lastRead={lastRead} retry={refresh} />}
      {!data || !filtered.length ? (
        <ListState label="Loading adapters…" error={!data && (error || delayed) ? "Adapters could not be read." : undefined} pending={!data} retry={refresh}
          total={data?.entries.length ?? 0} filtered={hasFilters} shown={filtered.length}
          clear={() => {search(""); setKind("all"); showArchived(!!data?.entries.length && data.entries.every(e => e.archived));}}
          empty={{icon:"branch", title:"No adapters registered", action:registerButton, children:data?.can_edit ?
            "Register a versioned inference manifest to run a model or algorithm." : editorCan("register an adapter")}} />
      ) : (
        <div className="int-list">
          {filtered.map((e) => (
            <button
              key={e.id + "/" + e.version}
              className="int-row"
              onClick={() => {
                // A bookmarked version may have disappeared since the last poll.
                if (requested !== null) dismiss();
                pick(e.id + "/" + e.version);
              }}
            >
              <span>
                <strong>{e.name}</strong>
                <small>
                  {e.id} · {e.version}
                </small>
              </span>
              <span>{e.kind}</span>
              <code>{e.adapter}</code>
              <span>{e.archived ? "Archived" : "Active"}</span>
            </button>
          ))}
        </div>
      )}
      {selected && (
        <AdapterInspector
          entry={selected}
          editable={!!data?.can_edit}
          registryDelayed={!!error || delayed}
          close={() => { pick(null); if (requested) dismiss(); }}
          refresh={refresh}
        />
      )}
      {register && data?.can_edit && (
        <ActionDialog readOnly={!mayEdit}
          title="Register adapter"
          label="Register version"
          icon="branch"
          close={() => setRegister(false)}
          submit={async (f) => {
            const manifest=JSON.parse(String(f.get("manifest")));
            const wheel=f.get("wheel");
            await change(adaptersPath, wheel ? {manifest,wheel_digest:wheel} : manifest);
            refresh();
          }}
        >
          <p>
            Give each implementation an ID and a version. Installed runtimes:{" "}
            {data.runtimes
              .map((r) => r.id + (r.available ? "" : " (unavailable)"))
              .join(", ")}
            .
          </p>
          {data.templates && data.templates.length > 1 && template && (
            <Field label="Manifest template">
              <Select
                aria-label="Manifest template"
                value={template.id}
                onValueChange={chooseTemplate}
              >
                {data.templates.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </Select>
            </Field>
          )}
          {!!data.wheel_sets?.length && <Field label="Runtime source">
            <select name="wheel" defaultValue="">
              <option value="">Site runtime</option>
              {data.wheel_sets.map(w=><option key={w.digest} value={w.digest}>
                {w.distribution} {w.version} · {w.runtimes.join(", ")} · {w.digest.slice(0,12)}
              </option>)}
            </select></Field>}
          {template && <ManifestFields key={template.id} template={template} />}
        </ActionDialog>
      )}
    </div>
  );
}
