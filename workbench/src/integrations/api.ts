import { transferTimeout, writeJson } from "../write";

export const adaptersPath = "/api/integrations/adapters";
export const importsPath = "/api/hub/imports";
export type Json = Record<string, unknown>;
export type Tensor = {
  dtype: string;
  shape: number[];
  features: string[];
  units: string[];
  frame: string;
};
export type Entry = {
  id: string;
  name: string;
  version: string;
  kind: "model" | "algorithm";
  adapter: string;
  archived: boolean;
  digest: string;
  inputs: Record<string, Tensor>;
  outputs: Record<string, Tensor>;
};
export type WheelSet = {digest: string; distribution: string; version: string; runtimes: string[]};
export type Adapters = {
  wheel_sets?: WheelSet[];
  max_wheel_bytes?: number;
  entries: Entry[];
  can_edit: boolean;
  example: Json & { id: string; name: string };
  templates?: (Json & { id: string; name: string })[];
  runtimes: { id: string; label: string; available: boolean }[];
};
export type AdapterDetail = { entry: Entry; manifest: Json };
export type ImportRow = {
  id: string;
  kind: "model" | "dataset";
  repository: string;
  revision: string;
  commit: string;
  state: string;
  downloaded_bytes: number;
  total_bytes: number;
  file_count: number;
  error?: string;
  local_path?: string;
};
export type ImportFile = { path: string; size: number; sha256: string };
export type ImportDetail = {
  import: ImportRow;
  files: ImportFile[];
  matched_files: number;
};
export type Imports = { imports: ImportRow[]; can_edit: boolean };
export function change<T>(path: string, body: unknown) {
  const hub = path.startsWith(importsPath);
  // Cold inference may build a runtime image and then start a worker.
  const timeout = path.endsWith("/predict") ? Math.max(420_000, transferTimeout())
    : hub || path.endsWith("/wheels") ? transferTimeout() : undefined;
  return writeJson<T>(path, {action: hub ? "hub" : "adapter", body, timeout});
}
export const pretty = (value: unknown) => JSON.stringify(value, null, 2);
export const entryPath = (e: Entry) =>
  adaptersPath +
  "/" +
  encodeURIComponent(e.id) +
  "/" +
  encodeURIComponent(e.version);
