import { createContext, useContext, type ReactNode } from "react";
import type { Tone } from "./index";

/**
 * One toast.
 * - `tone`: the icon and color, "neutral" by default. A danger toast is announced at once (role alert), sorts above
 *   the others, and replaces an identical danger toast (same title, and the same body and action by identity)
 *   instead of stacking a copy. Every other tone is announced politely (role status).
 * - `title`: one short line, e.g. "Checkpoint saved".
 * - `body`: optional detail under the title.
 * - `action`: one text button, such as Open; a click runs `onClick` and dismisses the toast.
 */
export type ToastMessage = {
  tone?: Tone;
  title: string;
  body?: ReactNode;
  action?: { label: string; onClick: () => void };
};
// The push function. Without a provider it does nothing.
export const ToastContext = createContext<(message: ToastMessage) => () => void>(() => () => {});
/**
 * The function that pushes a toast. It returns a function that dismisses that toast early, for example when the
 * work it reports is over. Keep action errors in toasts and retry controls in their panel.
 * @example
 *   const toast = useToast();
 *   toast({ tone: "danger", title: "Rename failed", body: message });
 */
export const useToast = () => useContext(ToastContext);

// A workspace change remounts the signed-in application with a new provider. A notice queued before
// the change is shown when the target workspace mounts; the returned function withdraws it if the change is canceled.
export const carried = new Map<ToastMessage, string>();
/**
 * Queue a toast for the destination workspace, for work that ends in a workspace change
 * (notifications/api.ts opens a notification from another workspace this way). Returns a function that withdraws
 * the toast if the change is canceled before a provider shows it.
 */
export function carryNotice(workspace: string, message: ToastMessage) {
  carried.set(message, workspace);
  return () => { carried.delete(message); };
}
