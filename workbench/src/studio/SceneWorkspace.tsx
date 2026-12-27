import { useRef, useState } from "react";
import { Banner, FieldError, invalidProps, PanelPending, Icon, type IconName } from "../ui";
import { Select } from "../ui/Select";
import { AssetThumbnail } from "./AssetThumbnail";
import { SceneStage } from "./SceneStage";
import { rememberOnlineLibrary, type Asset, type Vec3 } from "./sceneApi";
import { type SceneEditor, modes, needsUsd, kindLabel, openingScene } from "./useSceneEditor";

const assetIcon: Record<Asset["kind"], IconName> = {
  robot: "joint",
  box: "spatial",
  table: "layers",
  usd: "sim",
};
const fields = [
  ["position_m", "Position", "m"],
  ["rotation_deg", "Rotation", "°"],
  ["scale", "Scale", "×"],
] as const;
const axes = ["X", "Y", "Z"];
function Coordinate({
  value,
  disabled,
  label,
  min,
  max,
  step,
  change,
}: {
  value: number;
  disabled: boolean;
  label: string;
  min: number;
  max: number;
  step: number | string;
  change: (n: number) => void;
}) {
  const [editing, setEditing] = useState(false),
    [draft, setDraft] = useState("");
  // Keep partially typed negative/decimal values until blur. Enter commits the same validation.
  return (
    <input
      aria-label={label}
      type="number"
      step={step}
      min={min}
      max={max}
      disabled={disabled}
      value={editing ? draft : String(value)}
      onFocus={(e) => {
        setEditing(true);
        setDraft(e.target.value);
      }}
      onChange={(e) => {
        setDraft(e.target.value);
        const n = e.currentTarget.valueAsNumber;
        if (Number.isFinite(n) && n >= min && n <= max) change(n);
      }}
      onKeyDown={(e) => {
        if (e.key === "Enter") e.currentTarget.blur();
      }}
      onBlur={(e) => {
        const n = e.currentTarget.valueAsNumber;
        if (
          e.currentTarget.value !== "" &&
          Number.isFinite(n) &&
          n >= min &&
          n <= max
        )
          change(n);
        setEditing(false);
      }}
    />
  );
}

function Objects({editor}: {editor: SceneEditor}) {
  const {
    objects, selected, assets, scenePending, pick
  } = editor;
  return <>
    <section className="card studio-tree" aria-label="Scene objects">
      <details open>
      <summary><span className="h2">Objects</span>
        <span className="mono label">{scenePending ? "—" : objects.length}</span>
      </summary>
      {scenePending || (objects.length ? (
        <ul>
          {objects.map((o) => (
            <li key={o.id}>
              <button
                type="button"
                aria-pressed={o.id === selected}
                onClick={() => pick(o.id)}
              >
                <Icon
                  name={
                    assetIcon[
                      assets.find((a) => a.id === o.asset_id)?.kind ||
                        "box"
                    ]
                  }
                  size={15}
                />
                {o.id}
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="label">Scene is empty.</p>
      ))}
      </details>
    </section>
  </>;
}

function AssetLibrary({editor}: {editor: SceneEditor}) {
  const {
    catalog, busy, setSourceOpen, query, search, sourceFilter, filterSource, matches,
    blocked, libraryPending, add, install
  } = editor;
  return <>
    <section className="card studio-assets" aria-label="Asset library">
      <details open>
      <summary><span className="h2">Asset library</span>
        <button
          className="icon-btn" aria-label="Browse online library" title="Browse online library"
          disabled={!!busy || !catalog}
          onClick={e => {e.preventDefault(); setSourceOpen(true); rememberOnlineLibrary(true);}}
        >
          <Icon name="link" size={14} />
        </button>
      </summary>
      <label className="studio-search">
        <Icon name="search" size={14} />
        <input
          type="search"
          placeholder="Find an asset"
          aria-label="Search assets"
          value={query}
          onChange={(e) => search(e.target.value)}
        />
      </label>
      <label className="field">
        <span className="visually-hidden">Source</span>
        <Select
          value={sourceFilter}
          onValueChange={filterSource}
        >
          <option value="all">All sources</option>
          <option value="builtins">Built-in assets</option>
          {[...new Set(catalog?.sources.map((s) => s.repository))].map(
            (repo) => (
              <option key={repo} value={repo}>
                {repo}
              </option>
            ),
          )}
        </Select>
      </label>
      <div className="studio-assets-list">
        {libraryPending}
        {catalog && matches.map((a) => (
          <article
            key={a.id}
            className={
              "studio-asset" + (a.installed ? " available" : "")
            }
            draggable={a.installed && !blocked}
            onDragStart={(e) => {
              e.dataTransfer.setData("application/x-dozo-asset", a.id);
              e.dataTransfer.effectAllowed = "copy";
            }}
            data-asset={a.id}
          >
            <AssetThumbnail className={"studio-swatch swatch-" + a.kind}
              src={a.thumbnail_url} icon={assetIcon[a.kind]} />
            <div>
              <strong>{a.label}</strong>
              <small>{needsUsd(a) ? "USD runtime disabled" : kindLabel[a.kind]}</small>
            </div>
            <button
              type="button"
              className="icon-btn sm"
              disabled={blocked || needsUsd(a) || (!a.installed && !catalog.can_manage_assets)}
              title={(a.installed ? "Place " : "Download ") + a.label}
              aria-label={
                (a.installed ? "Place " : "Download ") + a.label
              }
              onClick={() => (a.installed ? add(a.id) : install(a))}
            >
              <Icon
                name={a.installed ? "plus" : "download"}
                size={15}
              />
            </button>
          </article>
        ))}
      </div>
      {catalog && !matches.length && <p className="label">No matching assets.</p>}
      </details>
    </section>
  </>;
}

function Properties({editor}: {editor: SceneEditor}) {
  const {
    catalog, name, setName, tell, object, asset, blocked, scenePending, saveIssue, nameField, setNameSubmitted, transform, remove
  } = editor;
  return <>
    <header className="studio-scenehead">
      <h2 className="h2">{object ? object.id : "Scene properties"}</h2>
    </header>
    <label className="field">
      <span>Scene name</span>
      <input
        id="studio-name"
        ref={nameField}
        {...invalidProps("studio-save-issue", saveIssue)}
        className="input"
        aria-label="Scene name"
        value={scenePending ? "" : name}
        maxLength={catalog?.limits.max_name_length}
        onChange={(e) => {
          setName(e.target.value);
          setNameSubmitted(false);
          tell("");
        }}
        disabled={blocked}
      />
    </label>
    <FieldError id="studio-save-issue">{saveIssue}</FieldError>
    {catalog && object && asset && (
      <section
        className="card studio-transform"
        aria-label="Transform inspector"
      >
        <header>
          <h2 className="h2">Transform</h2>
          <button
            type="button"
            className="icon-btn"
            aria-label={"Remove " + object.id}
            title="Remove object"
            disabled={blocked}
            onClick={remove}
          >
            <Icon name="trash" size={15} />
          </button>
        </header>
        <code>{object.id}</code>
        {fields.map(([key, label, unit]) => (
          <fieldset key={key}>
            <legend>
              {label} <small>{unit}</small>
            </legend>
            <div className="studio-triple">
              {axes.map((axis, i) => (
                <label key={axis}>
                  <span>{axis}</span>
                  <Coordinate
                    value={object[key][i]}
                    label={label + " " + axis}
                    disabled={
                      blocked ||
                      (asset.kind === "robot" && key === "scale")
                    }
                    step="any"
                    min={
                      key === "scale"
                        ? catalog.limits.min_scale
                        : key === "rotation_deg"
                          ? -catalog.limits.max_rotation_deg
                          : i === 2
                            ? 0
                            : -catalog.limits.max_position_m
                    }
                    max={
                      key === "scale"
                        ? catalog.limits.max_scale
                        : key === "rotation_deg"
                          ? catalog.limits.max_rotation_deg
                          : catalog.limits.max_position_m
                    }
                    change={(v) => {
                      if (v === object[key][i]) return;
                      const vec = [...object[key]] as Vec3;
                      vec[i] = v;
                      transform(object.id, { [key]: vec });
                    }}
                  />
                </label>
              ))}
            </div>
          </fieldset>
        ))}
        {asset.kind === "usd" && !asset.preview_url && !asset.material_url && (
          <p className="label">Editor preview shows source bounds.</p>
        )}
        {asset.source && (
          <details>
            <summary>Asset provenance</summary>
            <p>
              {asset.source.repository} · {asset.source.license}
            </p>
            <code>{asset.source.revision}</code>
          </details>
        )}
      </section>
    )}
  </>;
}

function EditorNotices({editor}: {editor: SceneEditor}) {
  const {
    catalog, catalogError, sceneRun, busy, error, notice, runControls, refresh, refreshCatalog, dirty,
    changedFile, archived, readonly, blocked, context, recordingSetup, recordingStep, saveLabel
  } = editor;
  return <>
    {changedFile && dirty && !error && <Banner tone="warn">This file changed on the server. Save a copy to keep your draft, or open the current version from Scene files.</Banner>}
    {(error || (catalog && catalogError)) && (
      <Banner
        tone="danger"
        action={
          !catalog && (
            <button className="btn sm" onClick={() => { if (catalogError) refreshCatalog(n => n + 1); if (error) refresh(n => n + 1); }}>
              Retry
            </button>
          )
        }
      >
        {error || catalogError}
      </Banner>
    )}
    {busy && busy !== openingScene && (
      <p className="studio-message" role="status">
        <Icon name="running" />
        {busy}…
      </p>
    )}
    {notice && (
      <p className="studio-message" role="status">
        <Icon name="ok" />
        {notice}
      </p>
    )}
    {readonly && catalog && !editor.narrow && (
      <Banner icon="lock" tone="info">
        Read-only access to the scene library.
      </Banner>
    )}
    {!blocked && !archived && !sceneRun && !error && !catalogError && !context.has("sceneFamily") && !context.has("templateRevision") && (
      <div className="studio-recording">
        <Icon name="video" size={16} />
        <span aria-live="polite" aria-atomic="true">
          {recordingSetup && <strong>Demonstration setup · Step {recordingStep} of 3</strong>}
          {recordingStep === 1 && (recordingSetup
            ? <>Use <b>+</b> beside a robot in the <b>Asset library</b> to enable Demonstrations. Select <b>{saveLabel}</b>, then review the recording settings.</>
            : <>To record a demonstration, place a robot from the Asset library and select <b>{saveLabel}</b>.</>)}
          {recordingStep === 2 && (recordingSetup
            ? <>Robot placed. Select <b>{saveLabel}</b> to continue to the recording settings.</>
            : <>Choose <b>{saveLabel}</b> before recording a demonstration.</>)}
          {recordingStep === 3 && <>Open <b>Demonstrations</b> in Scene simulation. Check the task, engine and robot, then select <b>Run simulation</b> to record.</>}
        </span>
        {recordingStep === 3 && (
          <button type="button" className="btn sm" aria-controls="scene-simulation-settings"
            onClick={() => runControls.current?.prepareDemonstration()}>
            Set up a demonstration <Icon name="arrow-down" size={14} />
          </button>
        )}
      </div>
    )}
  </>;
}

export function SceneWorkspace({editor}: {editor: SceneEditor}) {
  const [showLeft, toggleLeft] = useState(false);
  const opener = useRef<HTMLButtonElement>(null);
  function closeAssets() {
    toggleLeft(false);
    opener.current?.focus();
  }
  const {
    catalog, objects, saved, selected, mode, setMode, transferOpen, viewport, viewportError,
    retryViewport, assets, object, asset, blocked, scenePending, add, transform, pick
  } = editor;
  return <div className="studio-layout card" onKeyDown={e => {
    if (e.key === "Escape" && showLeft) closeAssets();
  }}>
    <aside id="studio-catalog" className={"studio-catalog" + (showLeft ? " open" : "")}>
      <button className="btn sm studio-show-assets" onClick={closeAssets}>Close objects and assets</button>
      <Objects editor={editor} />
      <AssetLibrary editor={editor} />
    </aside>
    <section className="card studio-editor" aria-label="Scene canvas">
      <div className="studio-tools" role="group" aria-label="Transform tool">
        <button ref={opener} type="button" className="studio-show-assets" aria-expanded={showLeft} aria-controls="studio-catalog" onClick={() => toggleLeft(!showLeft)}>Objects and assets</button>
        {modes.map(([key, label]) => (
          <button
            key={key}
            type="button"
            aria-pressed={key === mode}
            onClick={() => setMode(key)}
            disabled={
              blocked ||
              (!object && key !== "translate") ||
              (asset?.kind === "robot" && key === "scale")
            }
          >
            {label}
          </button>
        ))}
        <span className="label studio-tool-hint">{object ? "Orbit · drag background" : "Select an object first."}</span>
      </div>
      {!transferOpen && (catalog && !scenePending && viewport ? <viewport.SceneViewport
        reconstructed={saved?.reconstructed_meshes}
        cacheBudget={catalog.limits.preview_browser_cache_bytes}
        objects={objects}
        assets={assets}
        selected={selected}
        mode={mode}
        disabled={blocked}
        onSelect={pick}
        onTransform={transform}
        onAdd={add}
      /> : <SceneStage>
        <div className="studio-stage-pending">
          {scenePending || <PanelPending label="Loading the 3D viewer…" error={viewportError} retry={() => retryViewport(n => n + 1)} />}
        </div>
      </SceneStage>)}
    </section>
    <aside className="studio-inspector">
      <Properties editor={editor} />
      <EditorNotices editor={editor} />
    </aside>
  </div>;
}
