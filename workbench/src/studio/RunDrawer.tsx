import { useEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { loadSetting, saveSetting } from "../data";
import { PageTabs, StatusBadge } from "../ui";
import { experimentNames, policyOutcome, type SceneRun } from "./sceneApi";

export type DrawerView = "run" | "train" | null;
const heightKey = "dozo.scene.drawer.height";
const clamp = (height: number) => Math.min(75, Math.max(22, height));

/** A viewport-relative height survives window and monitor changes. Only the handle captures the drag. */
export function RunDrawer({tab, select, last, canTrain, children}: {
  tab: DrawerView; select:(view:DrawerView) => void; last?: SceneRun; canTrain:boolean; children:ReactNode;
}) {
  const [height, setHeight] = useState(() => {
    const saved = loadSetting(heightKey, 40);
    return Number.isFinite(saved) ? clamp(saved) : 40;
  });
  const drag = useRef<{y:number; height:number} | null>(null);
  const frame = useRef(0);
  useEffect(() => () => cancelAnimationFrame(frame.current), []);
  function resize(value:number, save = false) {
    const next = clamp(Math.round(value));
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => setHeight(next));
    if (save) saveSetting(heightKey, next);
  }
  function move(y:number, end = false) {
    if (!drag.current) return;
    resize(drag.current.height + 100 * (drag.current.y - y) / innerHeight, end);
    if (end) drag.current = null;
  }
  return <section className="studio-drawer card" aria-label="Scene simulation" style={tab ? {"--drawer-height": height + "dvh"} as CSSProperties : undefined}>
    {tab && <div role="separator" className="studio-drag" tabIndex={0} aria-label="Resize scene drawer"
      aria-valuenow={height} aria-valuemin={22} aria-valuemax={75} aria-orientation="horizontal"
      onPointerDown={e => {e.currentTarget.setPointerCapture(e.pointerId); drag.current = {height, y:e.clientY};}}
      onPointerMove={e => move(e.clientY)} onPointerUp={e => move(e.clientY, true)}
      onPointerCancel={() => { drag.current = null; }}
      onKeyDown={e => {
        const next = {ArrowUp:height+5, ArrowDown:height-5, Home:22, End:75}[e.key];
        if (next != null) { e.preventDefault(); resize(next, true); }
      }} />}
    <div className="studio-drawer-top">
      <PageTabs<"run" | "train" | ""> label="Scene actions" value={tab ?? ""}
        onChange={next => select(next || null)} options={canTrain ? [["run", "Run"], ["train", "Train"]] : [["run", "Run"]]} />
      <div className="studio-last label">{last ? <>
        <StatusBadge status={last.state} />
        <span>{experimentNames[last.mode]} · {policyOutcome(last) || last.stage || last.id.slice(-8)}</span>
      </> : "No runs for this revision"}</div>
      <button className="btn sm" aria-expanded={!!tab} onClick={() => select(tab ? null : "run")}>
        {tab ? "Collapse" : "Run settings"}
      </button>
    </div>
    {tab && <div className="studio-runs">{children}</div>}
  </section>;
}
