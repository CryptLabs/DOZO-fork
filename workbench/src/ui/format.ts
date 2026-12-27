/** Use binary units for stored files, preserving a genuine zero separately from missing metadata. */
export function formatBytes(size: number | null | undefined, missing = "—") {
  if (size == null || !Number.isFinite(size) || size < 0) return missing;
  if (size < 1024) return size + " B";
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let value = size / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit++;
  }
  return value.toFixed(1) + " " + units[unit];
}
