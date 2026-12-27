export const NO_MATCH = "No results match these filters.";
export const CLEAR_FILTERS = "Clear filters";
export const NO_ANSWER = "The server did not answer. Check whether the change was saved before trying again.";
export const CHANGED_ELSEWHERE = "This record changed while you were editing. Your edits are kept. Review and save again.";
export const editorCan = (action: string) => `A workspace editor can ${action}.`;

/** Source readings are Unix seconds. Clamp a small host clock lead to zero. */
export function staleLabel(at: number, now = Date.now() / 1000) {
  const seconds = Math.max(0, Math.floor(now - at));
  const age = seconds < 60 ? seconds + " s" : seconds < 3600 ? Math.floor(seconds / 60) + " min"
    : seconds < 86400 ? Math.floor(seconds / 3600) + " h" : Math.floor(seconds / 86400) + " d";
  return "Stale · " + age;
}
