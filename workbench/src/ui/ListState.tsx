import type { ComponentProps } from "react";
import { Banner, EmptyState, PanelPending, Time } from "./index";
import { CLEAR_FILTERS, NO_MATCH } from "./copy";

/** First reads replace the list. A failed refresh belongs beside the last authorized rows. */
export function ListState({ pending, error, retry, total, shown, label, empty, filtered, clear }: {
  pending: boolean; error?: string; retry?: () => void;
  total: number; shown: number; label: string; empty: ComponentProps<typeof EmptyState>;
  filtered?: boolean; clear?: () => void;
}) {
  if (!total && (pending || error)) return <PanelPending label={label} error={error} retry={retry} />;
  if (!total && !filtered) return <EmptyState {...empty} />;
  if (!shown) return <EmptyState icon="search" title={NO_MATCH} action={clear &&
    <button type="button" className="btn" onClick={clear}>{CLEAR_FILTERS}</button>} />;
  return null;
}

/** A failed refresh keeps the verified rows and identifies their source and receipt time. */
export function ReadWarning({ source, lastRead, retry }: {
  source: string; lastRead?: number | null; retry: () => void;
}) {
  return <Banner tone="warn" action={<button type="button" className="btn sm" onClick={retry}>Retry</button>}>
    {source} could not be read.{lastRead != null && <> Showing data received at <Time at={lastRead / 1000} style="seconds" />.</>}
  </Banner>;
}
