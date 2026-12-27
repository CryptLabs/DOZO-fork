// Preserve the browser's normal new-tab, download and context-menu gestures.
export const opensElsewhere = (event: Pick<MouseEvent, "button" | "ctrlKey" | "metaKey" | "altKey" | "shiftKey">) =>
  event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey;
