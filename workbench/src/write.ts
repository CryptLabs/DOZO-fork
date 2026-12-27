import { CHANGED_ELSEWHERE, NO_ANSWER } from "./ui/copy";
import { sameReading } from "./catalogReads";
import { useRef, useState } from "react";
import { site } from "./site";

type WriteOptions = {
  action?: string;
  method?: "POST" | "PUT" | "DELETE";
  headers?: Record<string, string>;
  body?: unknown;
  signal?: AbortSignal;
  timeout?: number;
  timeoutMessage?: string;
  /** For endpoints that explicitly acknowledge a command without a JSON record. */
  acknowledge?: number;
};

/** Decode a gateway response. Preserve HTTP status for a non-JSON proxy error and field names for form validation. */
export async function responseJson<T>(response: Response): Promise<T> {
  const value = await response.json().catch(() => null);
  if (!response.ok) {
    throw Object.assign(new Error(value?.error || "Request failed (" + response.status + ")."),
      {httpStatus: response.status, field: typeof value?.field === "string" ? value.field : undefined});
  }
  if (value === null) throw new Error("The server returned an unreadable response.");
  return value as T;
}

/** Bound both sending the request and reading the response. A timeout cannot tell us whether the server committed. */
export async function writeJson<T>(path: string, options: WriteOptions = {}): Promise<T> {
  const {action, body, headers, method = "POST", signal} = options;
  const deadline = AbortSignal.timeout(options.timeout ?? site.ui.action_timeout_ms);
  const combined = signal ? AbortSignal.any([deadline, signal]) : deadline;
  const upload = body instanceof Blob;
  try {
    const response = await fetch(path, {
      method, cache: "no-store", credentials: "same-origin", signal: combined,
      headers: {
        ...(body !== undefined && !upload ? {"Content-Type": "application/json"} : {}),
        ...(action ? {"X-Workcell-Action": action} : {}),
        ...headers,
      },
      body: upload ? body : JSON.stringify(body),
    });
    if (response.ok && (response.status === 204 || response.status === options.acknowledge)) return undefined as T;
    return await responseJson<T>(response);
  } catch (error) {
    if (deadline.aborted && combined.reason === deadline.reason) {
      const message = options.timeoutMessage ?? NO_ANSWER;
      if (error instanceof Error && "httpStatus" in error) {
        throw Object.assign(new Error(message), {httpStatus: error.httpStatus});
      }
      throw new Error(message);
    }
    throw error;
  }
}

/** Allow additional time for uploads and downloads that run inside the request. */
export const transferTimeout = () => site.ui.action_timeout_ms * 10;

export function needsReload(error: unknown) {
  const status = (error as {httpStatus?: number} | null)?.httpStatus;
  return status === 409 || status === 428;
}

/** Retain edited fields, including nested lists as a unit. Unedited fields follow the latest revision. */
export function mergeDraft<T extends object>(draft: T, opened: T, latest: T): T {
  const merged = {...draft};
  for (const key of Object.keys(opened) as (keyof T)[]) {
    if (sameReading(draft[key], opened[key])) merged[key] = latest[key];
  }
  return merged;
}

export const reviewChanges = CHANGED_ELSEWHERE;

/** Copy from a user gesture. A browser can deny clipboard access or omit the API entirely. */
export async function copyText(text: string, label: string, notify: (message: {tone:"success" | "warn"; title:string; body?:string}) => void,
  fallback = text) {
  try {
    await navigator.clipboard.writeText(text);
    notify({tone:"success", title:label + " copied"});
    return true;
  } catch {
    notify({tone:"warn", title:"Copy unavailable", body:fallback});
    return false;
  }
}

/** One form submission at a time, including a second event before React renders the disabled state. */
export function useAction() {
  const active = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run<T>(work: () => Promise<T>): Promise<T | undefined> {
    if (active.current) return;
    active.current = true;
    setBusy(true);
    setError("");
    try { return await work(); }
    catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
    finally { active.current = false; setBusy(false); }
  }
  return {busy, error, run};
}
