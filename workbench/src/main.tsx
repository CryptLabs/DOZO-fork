import { DeviceParticipationProvider } from "./hardware/DeviceParticipation";
import { LabStatusProvider } from "./hardware/labStatus";
import { installAppNavigation } from "./appNavigation";
import { NavigationConfirmations } from "./ui/ConfirmAction";
import { site, workcellConfigured } from "./site";
import React, { useEffect, useState } from "react";
import { useAuth, useWorkcellAccess } from "./auth";
import { SettingsHost, normalizeSettingsLink } from "./settings/SettingsHost";
import { navRoute, routeAvailable, routeById, routeFromLocation } from "./routes";
import { ErrorPreview, ForbiddenPage, NotFoundPage, PageBoundary } from "./errors/pages";
import { ConnectedNav } from "./shell/ConnectedNav";
import { HistoryProvider, MonitorProvider } from "./spatial/workcellReadings";
import { RunNotices } from "./shell/RunNotices";
import { EmptyState } from "./ui";
import { ToastProvider } from "./shell/Toasts";
import { AssistantWindow, pages, PrefetchPages } from "./pages";
import { PageLoading } from "./ui/LoadingState";
import "./theme.css";
import "./style.css";
import "./pages.css";
// The optional window must never suspend the page or replace it with the startup error screen.
class AssistantBoundary extends React.Component<{children: React.ReactNode}, {failed: boolean}> {
  override state = {failed: false};
  static getDerivedStateFromError() { return {failed: true}; }
  override render() { return this.state.failed ? null : this.props.children; }
}

function Workbench() {
  // The address the page was resolved from; the history listeners below replace it on every navigation.
  const [address, setAddress] = useState(() => new URL(location.href));
  const viewQuery = address.search;
  const located = routeFromLocation(address.hash, viewQuery);
  // Without a workcell a Spatial or depth camera bookmark opens Monitoring.
  const routed = (located === "depth" || located === "spatial") && !workcellConfigured ? "monitoring" : located;
  // A page of a research component that is not installed does not exist here.
  const page = routed && routeAvailable(routed, site.research_components, workcellConfigured) ? routed : null;
  const mayObserve = useWorkcellAccess();
  const identity=useAuth();
  useEffect(() => {
    // The 404 page titles itself.
    const label = page && navRoute(page, workcellConfigured).label;
    if (!page && routed === "rsi") document.title = "RSI · DOZO";
    if (label) document.title = label + " · DOZO";
  }, [page, routed]);
  // Pages and panel windows that show workcell measurements.
  const physicalRoute = page === "spatial" || page === "depth" || page === "monitoring" || new URLSearchParams(location.search).has("panel");
  useEffect(() => {
    const update = () => setAddress(current => current.href === location.href ? current : new URL(location.href));
    window.addEventListener("hashchange", update);
    window.addEventListener("popstate", update);
    update();
    return () => {
      window.removeEventListener("hashchange", update);
      window.removeEventListener("popstate", update);
    };
  }, []);
  // The floating assistant window needs a signed-in account with an active workspace.
  const assistant = identity.status === "signed-in" && identity.workspace &&
    <AssistantBoundary><React.Suspense fallback={null}>
      <AssistantWindow page={page} />
    </React.Suspense></AssistantBoundary>;
  // An unknown address, or a page this installation does not include.
  if (!page) return <div className="app"><ConnectedNav active={null}/>{assistant}
    <main className="app-main" tabIndex={-1}>{routed === "rsi" ?
      <EmptyState icon="folder" title="RSI is not installed on this site."
        action={<a className="btn" href="./#home">Home</a>}>Ask a platform administrator to enable the RSI component.</EmptyState> :
      <NotFoundPage />}</main></div>;
  // Signed in without a workspace grant: only Account & access, the User guide and Notifications work.
  if (page!=="access" && page!=="handbook" && page!=="notifications" && identity.status==="signed-in" && !identity.workspace) return <div className="app"><ConnectedNav active={page}/>
    <main className="app-main" tabIndex={-1}><EmptyState icon="folder" title="No workspace assigned"
      action={<a className="btn" href="./#access">Account & access</a>}>Ask a platform administrator for a workspace grant.</EmptyState></main></div>;
  // `?error-preview=<kind>` shows an error page inside the shell for review.
  const preview = new URLSearchParams(viewQuery).get("error-preview");
  if (preview) return <div className="app"><ConnectedNav active={page}/>{assistant}
    <main className="app-main" tabIndex={-1}><ErrorPreview kind={preview} /></main></div>;
  // Workcell measurements need the workcell workspace or an administrator (or an installation without accounts).
  if (physicalRoute && !mayObserve) return <div className="app"><ConnectedNav active={page}/>{assistant}
    <main className="app-main" tabIndex={-1}><ForbiddenPage user={identity.user} workspace={identity.workspace}
      role={identity.workspaces.find(w => w.id === identity.workspace)?.role} /></main></div>;
  // Keep the Training reader and its active measurements across views. World transfer
  // also shares its page with the Scene editor so the current scene draft stays mounted.
  // Studies remounts whenever its query changes, so each address opens a fresh view; Simulation remounts when it
  // switches between runs and the Scene editor (`studio`); other pages keep their instance and read `viewQuery`.
  const pageKey = routeById[page].hash;
  const solo = new URLSearchParams(viewQuery).get("panel");
  const LocalPage = pages[solo ? "spatial" : pageKey]?.Component;
  const content = LocalPage ? (
    <React.Suspense fallback={<PageLoading title={routeById[page].label} />}>
      <PageBoundary key={pageKey}>
        <LocalPage viewQuery={viewQuery} key={pageKey === "studies" ? viewQuery : pageKey === "simulation" ? new URLSearchParams(viewQuery).get("studio") : undefined} />
      </PageBoundary>
      <PrefetchPages />
    </React.Suspense>
  ) : <NotFoundPage />;
  if (solo) return <HistoryProvider>{content}</HistoryProvider>;
  return <HistoryProvider>
    <div className={page === "spatial" ? "app spatial-app" : "app"}>
      <ConnectedNav active={page} />
      {assistant}
      <main className="app-main" tabIndex={-1}>{content}</main>
    </div>
  </HistoryProvider>;
}

// Before the first render: open a `#settings` address as the Settings dialog over its page, and keep ordinary
// workbench links inside this document (appNavigation.ts).
export function prepareWorkbench() {
  normalizeSettingsLink();
  installAppNavigation();
}

/**
 * The signed-in application, loaded lazily by AuthEntry.tsx and remounted when the account, workspace or role
 * changes. Provides toasts, Device participation, the shared Hardware status and the shared monitor reader to
 * every page, and mounts the run notices, the Settings dialog and the navigation confirmations beside the
 * workbench.
 */
export default function Application() {
  const { workspace } = useAuth();
  return <ToastProvider workspace={workspace}><DeviceParticipationProvider><LabStatusProvider><MonitorProvider>
    <RunNotices />
    <SettingsHost />
    <NavigationConfirmations />
    <Workbench />
  </MonitorProvider></LabStatusProvider></DeviceParticipationProvider></ToastProvider>;
}
