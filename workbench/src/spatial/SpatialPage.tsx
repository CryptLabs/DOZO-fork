import { uiScale } from "../ui/useUiScale";
import { Dialog, Banner } from "../ui";
import { navigateInApp } from "../appNavigation";
import { Select } from "../ui/Select";
import { siteLabels, workcellConfigured } from "../site";
import React, { useEffect, useState } from "react";
import { type  Layout } from "react-grid-layout";
import { loadSetting, saveSetting, useWidth } from "../data";
import { ChartPath } from "../chartSpecs";
import { DeviceSelect, isDevicePanel, metricGroups, spatialMetricNames, useMonitoringSources } from "../hardware/SpatialMonitoring";
import { SceneLoading } from "./SceneTools";
import { useLastObservation, useSpatialCloudMemory, useMonitorReading, useMonitorReadStatus } from "./workcellReadings";
import { EmptyState, Icon, Mark } from "../ui";
import Grid from "./WindowGrid";
import { PageHeader } from "../ui";
import { NotFoundPage } from "../errors/pages";
import { config, defaultLayout, layoutKey, panels, panelIcons, placeNewPanel, readLayout, workspacePanels, instrumentTabs } from "./layout";
import { ArmFeedback, TaskPanel, Health, HistoryChart, Instruments, WorkcellCamera } from "./panels";
import "./scene.css";
// The 3D world (three.js) loads inside the Spatial viewport.
const Scene = React.lazy(() =>
  import("./Scene").then((module) => ({ default: module.Scene })),
);

type SceneProps = Omit<React.ComponentProps<typeof Scene>, "monitor" | "monitorPending" | "lastObservation" | "cloudMemory">;
// The 3D Spatial view with the current monitor reading, the last accepted observation and the shared point-cloud
// memory. A monitor access denial remounts it, so no private geometry survives.
function WorkcellScene(props: SceneProps) {
  const monitor = useMonitorReading();
  const {pending, denied} = useMonitorReadStatus();
  const last = useLastObservation();
  const cloudMemory = useSpatialCloudMemory();
  return <React.Suspense fallback={<SceneLoading {...props} />}>
    <Scene key={denied ? "denied" : "workcell"} monitor={monitor} monitorPending={pending} lastObservation={last} cloudMemory={cloudMemory ?? undefined} {...props} />
  </React.Suspense>;
}

// The signed-in shell and router. It resolves the page from the address, applies the guards (an unknown or
// uninstalled page is not found; an account without a workspace reaches only Account & access, the User guide
export default function SpatialPage() {
  const panelButton = React.useRef<HTMLButtonElement>(null);
  const panelMenu = React.useRef<HTMLElement>(null);
  const catalog = useMonitoringSources();
  const [panelSource, setPanelSource] = useState(() => loadSetting("dozo.panels.source", "all"));
  const [panelQuery, searchPanels] = useState("");
  const panelName = (id:string) => panels[id] ?? catalog.names[id.slice(5)] ?? "Device readings";
  const panelGroups = [
    {name:"Workspace", ids:workspacePanels},
    ...metricGroups(catalog, panelSource).map(group => ({name:group.name, ids:group.metrics.map(id => "plot-" + id)})),
  ].map(group => ({...group, ids:group.ids.filter(id =>
    panelName(id).toLocaleLowerCase().includes(panelQuery.trim().toLocaleLowerCase()))})).filter(group => group.ids.length);
  const matching = panelGroups.flatMap(group => group.ids);
  const [layout, setLayout] = useState<Layout[]>(readLayout),
    [menu, showMenu] = useState<"panels" | null>(null),
    [expanded, expand] = useState(""),
    [hud, setHud] = useState(true),
    [full, setFull] = useState(!!document.fullscreenElement),
    [fullError, setFullError] = useState("");
  const { ref, width } = useWidth();
  React.useLayoutEffect(() => {
    if (!menu) return;
    const opener = panelButton.current;
    panelMenu.current?.querySelector("button")?.focus();
    return () => opener?.focus({preventScroll: true});
  }, [menu]);
  // Panels detached from Instruments in this session, and the one that just landed.
  const [loose, setLoose] = useState<string[]>([]),
    [landed, setLanded] = useState("");
  const [toolbar, setToolbar] = useState<HTMLDivElement | null>(null),
    [statusbar, setStatusbar] = useState<HTMLDivElement | null>(null);
  useEffect(() => {
    // Without a workcell there is no Spatial page and no arrangement to keep.
    if (new URLSearchParams(location.search).has("panel") || !workcellConfigured) return;
    saveSetting(layoutKey, layout);
    const positions = loadSetting<Record<string, Layout>>(
      "dozo.window.positions",
      {},
    );
    for (const panel of layout) positions[panel.i] = panel;
    saveSetting("dozo.window.positions", positions);
  }, [layout]);
  // The highlight on a window that just moved or docked fades after 1.4 s.
  useEffect(() => {
    if (!landed) return;
    const timer = setTimeout(() => setLanded(""), 1400);
    return () => clearTimeout(timer);
  }, [landed]);
  useEffect(() => {
    const fullscreen = () => setFull(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", fullscreen);
    // Escape closes the panels menu and the expanded panel, unless a dialog or an open list handles the key.
    const esc = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented && !e.composedPath().some(item => item instanceof Element && item.closest('[role="listbox"]')) && !document.querySelector('dialog[open], [role="listbox"]')) {
        showMenu(null);
        expand("");
      }
    };
    window.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("fullscreenchange", fullscreen);
      window.removeEventListener("keydown", esc);
    };
  }, []);
  const open = (id: string) => layout.some((l) => l.i === id);
  // Open or close a window. Its detached mark is cleared either way.
  const toggle = (id: string) => {
    expand("");
    setLoose((all) => all.filter((p) => p !== id));
    setLayout((old) =>
      old.some((p) => p.i === id)
        ? old.filter((p) => p.i !== id)
        : [
            ...old,
            placeNewPanel(id, old),
          ],
    );
  };
  const [front, raise] = useState("");
  // Open an Instruments tab or chart as its own window: at the drop cell when dragged (`at`, grid column and
  // row), otherwise where a newly opened window goes (or where it already is); then raise and highlight it.
  const detach = (id: string, at?: { x: number; y: number }) => {
    if (!Object.hasOwn(panels, id) && !Object.hasOwn(catalog.names,id.slice(5))) return;
    if (at) {
      setLayout((old) => {
        const item = old.find((p) => p.i === id) ?? config(id);
        return [
          ...old.filter((p) => p.i !== id),
          {
            ...item,
            x: Math.max(0, Math.min(12 - item.w, at.x)),
            y: Math.max(0, at.y),
          },
        ];
      });
    } else if (!open(id)) toggle(id);
    setLoose((all) => (all.includes(id) ? all : [...all, id]));
    setLanded(id);
    raise(id);
  };
  // Store the positions the grid reports after a drag or resize; the scene entry is kept as it was.
  const saveWindows = (items: Layout[]) =>
    setLayout((old) => [
      ...old.filter((p) => p.i === "scene"),
      ...items.map((p) => ({ ...p })),
    ]);
  // Return a window to Instruments: save the tab (and a chart's metric, with the source reset to all) for
  // Instruments to read, close the window, reopen Instruments if needed, and tell a mounted Instruments to switch.
  const dock = (id: string) => {
    saveSetting("dozo.instrument.tab", id.startsWith("plot-") ? "trends" : id);
    if (id.startsWith("plot-")) {
      saveSetting("dozo.instrument.source", "all");
      saveSetting("dozo.instrument.metric", id.slice(5));
    }
    setLoose((all) => all.filter((p) => p !== id));
    setLayout((old) => {
      const items = old.filter((p) => p.i !== id);
      return items.some((p) => p.i === "instruments")
        ? items
        : [...items, config("instruments")];
    });
    raise("instruments");
    setLanded("instruments");
    window.dispatchEvent(new CustomEvent("dozo-dock", { detail: id }));
  };
  // A panel opened in its own browser window (`?panel=<id>`) shows only that panel, without the shell.
  const solo = new URLSearchParams(location.search).get("panel");
  const spatial = !solo;
  // The body of a panel. The world gets the page's toolbar and status bar slots only on Spatial itself, and keeps
  // its controls clear of windows along the bottom rows or the upper right while the instruments are shown.
  // In a solo window, detaching from Instruments opens another browser window instead.
  const content = (id: string) =>
    id === "scene" ? (
      <WorkcellScene
        toolbar={!solo && spatial ? toolbar : null}
        statusbar={!solo && spatial ? statusbar : null}
        bottomRail={
          !solo &&
          !expanded &&
          hud &&
          layout.some(
            (p) =>
              p.i !== "scene" && (width < 720 || (p.y >= 11 && p.y < 18)),
          )
        }
        sideRail={
          !solo &&
          !expanded &&
          width >= 720 &&
          hud &&
          layout.some((p) => p.i !== "scene" && p.x >= 8 && p.y < 8)
        }
      />
    ) : id === "video" ? (
      <WorkcellCamera />
    ) : id === "instruments" ? (
      <Instruments
        catalog={catalog}
        isDetached={(id) => !solo && open(id)}
        dock={dock}
        detach={(id) => {
          if (solo)
            window.open(
              "?panel=" + encodeURIComponent(id),
              "_blank",
              "noopener",
            );
          else detach(id);
        }}
      />
    ) : id === "health" ? (
      <Health />
    ) : id === "arms" ? (
      <ArmFeedback />
    ) : id === "tasks" ? (
      <TaskPanel />
    ) : (
      <HistoryChart id={id.slice(5)} />
    );
  const glyph = (id: string) => (
    <Icon name={panelIcons[id.replace(/^plot-/, "")] ?? "activity"} size={15} />
  );
  // A chart window is titled with its metric path; other panels with their name.
  const name = (id: string) =>
    id.startsWith("plot-") && !isDevicePanel(id) ? <ChartPath id={id.slice(5)} /> : panelName(id);
  // For a metric both computers report, a picker that switches the chart between the Onboard Computer and the
  // Simulation Computer. A solo window navigates to the other panel; on Spatial the window keeps its place.
  const chartHostSwitch = (id:string) => {
    if (!id.startsWith("plot-") || !workcellConfigured) return null;
    const metric = id.slice(5).replace(/^rtx-/, "");
    if (!Object.hasOwn(spatialMetricNames,metric) || !Object.hasOwn(spatialMetricNames,"rtx-" + metric)) return null;
    const selected = id.startsWith("plot-rtx-") ? "research" : "workcell";
    return <Select className="chart-host-switch" aria-label="Chart monitoring source" value={selected} onValueChange={value => {
      if (value === selected) return;
      const next = "plot-" + (value === "research" ? "rtx-" : "") + metric;
      if (solo) {
        const url = new URL(location.href);
        url.searchParams.set("panel",next);
        navigateInApp(url);
        return;
      }
      // Both computers can show the same metric side by side. Swapping sources exchanges the two windows' IDs,
      // so both stay open.
      const swap = (key:string) => key === id ? next : key === next ? id : key;
      setLayout(old => old.map(item => ({...item, i:swap(item.i)})));
      setLoose(old => old.map(swap));
      expand(old => old === id ? next : old);
      raise(next);
    }}>
      <option value="workcell">{siteLabels.workcell}</option>
      <option value="research">{siteLabels.research}</option>
    </Select>;
  };
  // A window's title bar, which is also its drag handle (buttons, selects and links excepted): source picker,
  // name, Dock for a detached Instruments tab or chart, separate browser window, expand and close.
  const title = (id: string) => {
    const detached = loose.includes(id) && (id.startsWith("plot-") || instrumentTabs.includes(id));
    return (
      <div className="panel-title" tabIndex={compact ? undefined : 0} aria-label={panelName(id) + ". Arrows move, Shift and arrows resize."}
        onKeyDown={event => {
          if (event.currentTarget !== event.target || !event.key.startsWith("Arrow")) return;
          event.preventDefault();
          const dx = Number(event.key === "ArrowRight") - Number(event.key === "ArrowLeft");
          const dy = Number(event.key === "ArrowDown") - Number(event.key === "ArrowUp");
          // Each grid step includes its trailing gutter. Keep fractional coordinates so
          // nudging a window moves exactly 16 CSS pixels, including after a viewport resize.
          const stepX = dx * 16 * 12 / (overlaySize.width + 8);
          const stepY = dy * 16 / (rowHeight + 8);
          const resize = event.shiftKey;
          raise(id);
          setLayout(items => items.map(item => {
            if (item.i !== id) return item;
            if (resize) return {...item,
              w: Math.min(12 - item.x, Math.max(item.minW ?? 1, item.w + stepX)),
              h: Math.max(item.minH ?? 1, item.h + stepY)};
            return {...item, x: Math.min(12 - item.w, Math.max(0, item.x + stepX)), y: Math.max(0, item.y + stepY)};
          }));
        }}>
        <span className="panel-grip" aria-hidden="true">
          <Icon name="grip" stroke={3.5} />
        </span>
        {chartHostSwitch(id)}
        <strong title={panelName(id)}>
          {name(id)}
          {detached && <span className="panel-note">detached from Instruments</span>}
        </strong>
        {detached && (
          <button className="btn sm dock-btn" title={"Dock " + panelName(id) + " in Instruments"} onClick={() => dock(id)}>
            Dock
            <Icon name="arrow-down" size={13} />
          </button>
        )}
        <a
          className="icon-btn sm popout"
          onClick={(e) => {
            // A plain click opens a sized popup without an opener. A modified click, or a blocked popup, falls
            // back to the link, which opens a new tab.
            if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
            const child = window.open(
              e.currentTarget.href,
              "dozo-" + id,
              "popup=yes,width=760,height=540",
            );
            if (child) {
              child.opener = null;
              child.focus();
              e.preventDefault();
            }
          }}
          title={"Open separate window for " + panelName(id)}
          aria-label={"Open separate window for " + panelName(id)}
          href={"?panel=" + encodeURIComponent(id)}
          target="_blank"
          rel="noreferrer"
        >
          <Icon name="external" size={14} />
        </a>
        <button className="icon-btn sm" title={"Expand " + panelName(id)} aria-label={"Expand " + panelName(id)} onClick={() => expand(id)}>
          <Icon name="expand" size={14} />
        </button>
        <button className="icon-btn sm" title={"Close " + panelName(id)} aria-label={"Close " + panelName(id)} onClick={() => toggle(id)}>
          <Icon name="close" size={14} />
        </button>
      </div>
    );
  };
  // A window. Pressing on it raises it above the others; while it is expanded its grid place shows a note.
  const panel = ({ i }: Layout) => (
    <section
      key={i}
      className={
        "panel" +
        (front === i ? " raised" : "") +
        (landed === i ? " landed" : "") +
        (loose.includes(i) ? " detached" : "")
      }
      data-panel={i}
      aria-label={panelName(i)}
      onPointerDownCapture={() => raise(i)}
    >
      {title(i)}
      {expanded === i ? (
        <p className="panel-away label">Expanded · press Esc to return</p>
      ) : (
        content(i)
      )}
    </section>
  );
  // Instrument windows need 720 px of content at the interface scale; below that they become a strip.
  const compact = width / uiScale() < 720;
  // The instrument overlay's size sets the grid width and the row height.
  const [overlay, setOverlay] = useState<HTMLDivElement | null>(null);
  const [overlaySize, setOverlaySize] = useState({ width: 0, height: 0 });
  useEffect(() => {
    if (!overlay) return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setOverlaySize({ width: Math.floor(width), height: Math.floor(height) });
    });
    observer.observe(overlay);
    return () => observer.disconnect();
  }, [overlay]);
  // Fit all 18 instrument rows above the dedicated scene controls, including wrapped phone layouts.
  const rowHeight = Math.max(10, (overlaySize.height + 8) / 18 - 8);
  const instruments = layout.filter((p) => p.i !== "scene");
  // Saved windows that reach below the overlay (after the browser window shrank) make it scroll instead of clipping.
  const scrollWindows = instruments.some(p => (p.y + p.h) * (rowHeight + 8) - 8 > overlaySize.height + 1);
  // Fullscreen for the whole document. Where the browser refuses (an embedded frame, some phones), point to the
  // browser's own command.
  const fullscreen = async () => {
    try {
      setFullError("");
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    } catch {
      setFullError("Use your browser’s fullscreen command.");
    }
  };
  if (solo && (Object.hasOwn(panels, solo) || isDevicePanel(solo)))
    return (
      <main className="solo" data-panel={solo}>
        <header className="panel-title">
          <a className="brand" href="./#spatial" aria-label="DOZO home">
            <Mark size={20} />
          </a>
          {chartHostSwitch(solo)}
          <strong title={panelName(solo)}>{name(solo)}</strong>
          <button
            className="icon-btn sm"
            aria-label="Close window"
            title="Close window"
            onClick={() => {
              window.close();
              if (!window.closed) location.assign("./");
            }}
          >
            <Icon name="close" size={14} />
          </button>
        </header>
        {content(solo)}
      </main>
    );
  if (solo) return <main><NotFoundPage /></main>;
  // Reset layout: the default windows, nothing detached, instruments shown, saved window positions forgotten.
  const resetLayout = () => {
    setLayout(defaultLayout());
    setLoose([]);
    setHud(true);
    saveSetting("dozo.window.positions", {});
    showMenu(null);
  };
  return (
    <>
      {width > 0 && compact && <Banner tone="info">Open this page on a wider screen to edit.</Banner>}
      {menu && <div className="menu-scrim" onClick={() => showMenu(null)} />}
      {menu === "panels" && spatial && (
        <section className="panel-menu" ref={panelMenu} data-select-root id="panels" aria-label="Workspace panels">
          <header>
            <h2>Workspace panels</h2>
            <button className="reset-layout" onClick={resetLayout}>
              <Icon name="retry" size={12} stroke={2} />
              Reset layout
            </button>
            <button
              className="icon-btn sm"
              aria-label="Close panel menu"
              title="Close panel menu"
              onClick={() => showMenu(null)}
            >
              <Icon name="close" size={14} />
            </button>
          </header>
          <div className="panel-source"><DeviceSelect catalog={catalog} value={panelSource} label="Panel monitoring source" onChange={value => {
            setPanelSource(value);
            saveSetting("dozo.panels.source", value);
          }}/></div>
          <input type="search" className="input compact" aria-label="Find a panel" placeholder="Find a panel"
            value={panelQuery} onChange={event => searchPanels(event.target.value)} />
          <div className="panel-bulk">
            <button className="btn sm" disabled={matching.every(open)} onClick={() => {
              setHud(true);
              for (const id of matching) if (!open(id)) toggle(id);
            }}>Show all</button>
            <button className="btn sm" disabled={!matching.some(open)} onClick={() => {
              for (const id of matching) if (open(id)) toggle(id);
            }}>Hide all</button>
          </div>
          {!matching.length && <p className="label">No matching panels.</p>}
          {panelGroups.map((group) => (
            <section key={group.name} aria-label={group.name}>
              <h3 className="cap">{group.name}</h3>
              {group.ids.map((id) => (
                <label key={id} className="panel-choice">
                  <input type="checkbox" checked={open(id)} onChange={() => {
                    if (!open(id)) setHud(true);
                    toggle(id);
                  }} />
                  <span className="panel-glyph">{glyph(id)}</span>
                  <span className="panel-choice-name">{panelName(id)}</span>
                </label>
              ))}
            </section>
          ))}
        </section>
      )}
        {spatial && (
          <PageHeader title="Spatial" compact>
            <div className="spatial-tools" ref={setToolbar} />
            <div className="view-actions">
              {workcellConfigured && <button
                className="btn icon-only"
                aria-pressed={!hud}
                title={hud ? "Hide instruments" : "Show instruments"}
                aria-label={hud ? "Hide instruments" : "Show instruments"}
                onClick={() => setHud(!hud)}
              >
                <Icon name={hud ? "eye" : "eye-off"} size={14} />
              </button>}
              <button
                className="btn panels-trigger" ref={panelButton}
                aria-expanded={menu === "panels"}
                aria-controls="panels"
                aria-label="Panels"
                onClick={() => showMenu(menu === "panels" ? null : "panels")}
              >
                <Icon name="panel" size={14} />
                <span className="btn-text">Panels</span>
              </button>
              <button
                className="btn icon-only"
                title={full ? "Exit fullscreen" : "Enter fullscreen"}
                aria-label={full ? "Exit fullscreen" : "Enter fullscreen"}
                onClick={fullscreen}
              >
                <Icon name={full ? "minimize" : "fullscreen"} size={14} />
              </button>
            </div>
          </PageHeader>
        )}
        {fullError && spatial && (
          <p className="fullscreen-note" role="status">
            {fullError}
          </p>
        )}
        <div
          className="flight-deck"
          onDragOver={(e) => {
            if (e.dataTransfer.types.includes("application/x-dozo-panel"))
              e.preventDefault();
          }}
          onDrop={(e) => {
            // A dropped Instruments tab opens as a window at the drop cell: 12 columns across the overlay and
            // rows of `rowHeight` plus the 8 px margin.
            const id = e.dataTransfer.getData("application/x-dozo-panel");
            if (id) {
              e.preventDefault();
              const overlay = e.currentTarget.querySelector(
                ".flight-instruments",
              );
              const bounds = (
                overlay ?? e.currentTarget
              ).getBoundingClientRect();
              detach(id, {
                x: Math.floor((12 * (e.clientX - bounds.left)) / bounds.width),
                y: Math.floor((e.clientY - bounds.top) / (rowHeight + 8)),
              });
            }
          }}

          ref={ref}
          style={{display:"grid"}}
        >
          {spatial && open("scene") && (
            <section className="spatial-world" aria-label="Spatial viewport">
              {content("scene")}
            </section>
          )}
          {spatial && workcellConfigured && !open("scene") && (
            <div className="restore-world">
              <EmptyState
                icon="spatial"
                title="Spatial view is closed"
                action={
                  <button className="btn" onClick={() => toggle("scene")}>
                    <Icon name="spatial" size={14} />
                    Open spatial view
                  </button>
                }
              >
                The instrument windows stay where you left them.
              </EmptyState>
            </div>
          )}
          {spatial && width > 0 && hud && instruments.length > 0 && (
            <div className={"flight-instruments" + (compact ? " compact-instruments" : scrollWindows ? " scroll-windows" : "")} ref={setOverlay}>
              {compact ? (
                <div className="mobile-panels" aria-label="Instrument windows">
                  {[...instruments]
                    .sort((a, b) => a.y - b.y || a.x - b.x)
                    .map(panel)}
                </div>
              ) : overlaySize.width > 0 && (
                <Grid
                  width={overlaySize.width}
                  cols={12}
                  allowOverlap
                  compactType={null}
                  rowHeight={rowHeight}
                  margin={[8, 8]}
                  containerPadding={[0, 0]}
                  layout={instruments}
                  draggableHandle=".panel-title"
                  draggableCancel="button,select,a"
                  // Dropping a chart or Instruments tab window on the Instruments tab bar docks it; any other
                  // drop saves the new arrangement.
                  onDragStop={(l, _old, p, _placeholder, event) => {
                    const tabs = document
                      .querySelector('[data-panel="instruments"] .line-tabs')
                      ?.getBoundingClientRect();
                    setLanded(p.i);
                    if (
                      (p.i.startsWith("plot-") || instrumentTabs.includes(p.i)) &&
                      tabs &&
                      event.clientX >= tabs.left &&
                      event.clientX <= tabs.right &&
                      event.clientY >= tabs.top &&
                      event.clientY <= tabs.bottom
                    )
                      dock(p.i);
                    else saveWindows(l);
                  }}
                  onResizeStop={(l) => saveWindows(l)}
                >
                  {instruments.map(panel)}
                </Grid>
              )}
            </div>
          )}
          {spatial && open("scene") && <div className="spatial-statusbar" ref={setStatusbar} />}
        </div>
        {expanded && <Dialog open wide title={panelName(expanded)} onClose={() => expand("")}>
          <section className="expanded-panel" data-panel={expanded}>
            {chartHostSwitch(expanded)}
            {content(expanded)}
          </section>
        </Dialog>}
    </>
  );
}
