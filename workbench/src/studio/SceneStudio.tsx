import { Menu } from "../ui/Menu";
import { Banner, Icon, PageHeader } from "../ui";
import { WorldTransferPage } from "./WorldTransferPage";
import { graspTask, rememberTransfer } from "./worldTransfer";
import { navigateInApp } from "../appNavigation";
import { routeHref } from "../routes";
import { AssetSourceDialog } from "./AssetSourceDialog";
import { site } from "../site";
import { SceneFilesDialog } from "./SceneFilesDialog";
import { SceneRuns } from "./SceneRuns";
import { SceneWorkspace } from "./SceneWorkspace";
import { useSceneEditor, displayedName } from "./useSceneEditor";
import { rememberOnlineLibrary, rememberStudio, replaceStudioLocation, sceneApi, sceneRequest, type SceneRecord, type SceneFile } from "./sceneApi";
import "./studio.css";

export default function SceneStudio() {
  const editor = useSceneEditor();
  const {
    entry, narrow, catalog, catalogError, name, setName, objects, saved, setSaved, sceneRun, setSceneRun, busy, tell,
    sourceOpen, setSourceOpen, openLibrary, setOpenLibrary, transferOpen, setTransferOpen, arrival,
    runFormVersion, runControls, search, filterSource, refreshCatalog, ask, prompt, dirty,
    archived, applyScene, assets, readonly, blocked, scenePending, context, saveDisabled,
    discard, commit, travel, history, perform, save, allowed, showTransfer, remountRunForm
  } = editor;
  return (
    <div className={"page scene-studio" + (transferOpen ? " showing-transfer" : "")}>
      {narrow && <Banner tone="info" icon="lock">Open this page on a wider screen to edit.</Banner>}
      {transferOpen && <WorldTransferPage scene={saved} catalog={catalog} clean={!dirty && !archived}
        catalogError={catalogError} retryCatalog={() => refreshCatalog(n => n + 1)}
        openExample={(layout) => {
          if (saved || dirty || blocked) return;
          if (!layout.objects.every(o => assets.some(a => a.id === o.asset_id && a.installed) && allowed(o))) {
            throw Error("Install the RoArm-M3 and Yellow cube assets before loading the example.");
          }
          setName(layout.name);
          commit(layout.objects);
          setTransferOpen(false);
          rememberTransfer("", "", false);
          tell("Example layout loaded. Save scene, then open World transfer and choose Use simulated capture.");
        }}
        close={() => void navigateInApp(routeHref("editor"))}
        openWorld={async (signal, id, nextMode, family, worldId, run) => {
          if (!await discard() || signal.aborted) return;
          const record = await sceneRequest<SceneRecord>(sceneApi + "/" + encodeURIComponent(id), undefined, undefined, signal);
          if (signal.aborted || entry.current.get("scene") !== context.get("scene")) return;
          applyScene(record,run);
          rememberStudio(record.id,run);
          rememberTransfer(family.id,worldId,false);
          const url = new URL(location.href);
          url.searchParams.set("sceneFamily",family.id);
          url.searchParams.set("sceneRobot",family.robot_id);
          url.searchParams.set("sceneTarget",family.target_id);
          url.searchParams.set("sceneWorld",worldId);
          url.searchParams.set("sceneTask",graspTask);
          url.searchParams.set("sceneMode",nextMode);
          replaceStudioLocation(url);
          arrival.current = "runs";
          setTransferOpen(false);
          remountRunForm(i => i + 1);
        }}/>}
      <div className="scene-studio-editor" hidden={transferOpen}>
      <PageHeader compact title="Scene editor">
        <Menu align="start" label="Scene files" trigger={<><Icon name="folder" /><span className="studio-title">{name}</span></>}>
          <button
            className="btn"
            disabled={blocked}
            onClick={async () => {
              if (await discard()) {
                applyScene(null);
                rememberStudio();
              }
            }}
          >
            <Icon name="plus" />
            New scene
          </button>
          <button
            className="btn"
            disabled={!!busy || !catalog}
            onClick={() => setOpenLibrary(true)}
          >
            <Icon name="folder" />
            Open scene
          </button>
        </Menu>
        {!scenePending && <span
          className={"studio-save-state " + (dirty ? "unsaved" : "")}
        >
          {dirty
            ? "Unsaved changes"
            : saved
              ? (saved.file.trashed ? "In Trash" : saved.file.head === saved.id ? "Saved version" : "Historical version")
              : "New scene"}
        </span>}
        <span className="studio-history" role="group" aria-label="Edit history">
          {([["Undo", "undo", true, history.current.past], ["Redo", "redo", false, history.current.future]] as const).map(
            ([label, icon, back, steps]) => (
              <button key={label} type="button" className="icon-btn" aria-label={label}
                title={label + (back ? " (Ctrl+Z or ⌘Z)" : " (Shift+Ctrl+Z, Ctrl+Y or Shift+⌘Z)")}
                disabled={blocked || !steps.length} onClick={() => travel(back)}>
                <Icon name={icon} size={15} />
              </button>
            ))}
        </span>
        {site.research_components?.studio !== false && <button className="btn" disabled={!!busy}
          onClick={() => {
            const query = new URLSearchParams(location.search);
            showTransfer(query.get("worldExperiment") || "", query.get("world") || "");
          }}><Icon name="world"/>World transfer</button>}
        <button
          className={"btn" + (saveDisabled ? "" : " primary")}
          disabled={saveDisabled}
          onClick={() => void save()}
        >
          <Icon name="check" />
          Save scene
        </button>
        {saved && !readonly && <button className="btn" disabled={blocked} onClick={async () => {
          const copyName = await ask({title:"Save a copy", action:"Save copy", initialName:name + " copy", limit:catalog?.limits.max_name_length});
          if (copyName) void save(copyName);
        }}>Save a copy</button>}
      </PageHeader>
      <SceneWorkspace editor={editor} />
      <SceneRuns key={runFormVersion}
        hidden={transferOpen}
        controls={runControls}
        sceneId={scenePending ? "" : saved?.id || ""}
        catalog={scenePending ? null : catalog}
        pending={scenePending}
        objects={scenePending ? [] : objects}
        assets={scenePending ? [] : assets}
        dirty={dirty}
        archived={archived}
        runId={sceneRun}
        openTransfer={(binding, tab) => showTransfer(binding.family_id, binding.world_id, tab)}
        selectRun={(id) => {
          setSceneRun(id);
          rememberStudio(saved?.id, id);
        }}
      />
      </div>
      {sourceOpen && catalog && (
        <AssetSourceDialog
          catalog={catalog}
          narrow={narrow}
          close={() => {setSourceOpen(false); rememberOnlineLibrary(false);}}
          registered={async (id) => {
            refreshCatalog(n => n + 1);
            filterSource("all");
            search("");
            tell("Asset library updated: " + id + ".");
          }}
        />
      )}
      {prompt}
      {openLibrary && catalog && (
        <SceneFilesDialog catalog={catalog} close={() => setOpenLibrary(false)}
          updated={(file: SceneFile) => {
            if (!saved || saved.file.id !== file.id) return;
            if (saved.id === file.head && name === displayedName(saved)) setName(file.name);
            setSaved({...saved, file});
          }}
          openRevision={async (id) => {
            if (!await discard()) return;
            setOpenLibrary(false);
            void perform("Opening scene", async signal => {
              const rec = await sceneRequest<SceneRecord>(sceneApi + "/" + encodeURIComponent(id), undefined, undefined, signal);
              if (signal.aborted) return;
              applyScene(rec);
              rememberStudio(rec.id, undefined, !saved && runControls.current?.demonstrating);
            });
          }}
        />
      )}
    </div>
  );
}
