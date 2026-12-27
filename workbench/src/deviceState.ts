import type { DeviceHistory } from "./hostTelemetry";
import { armPowerState } from "./spatial/monitorPresence";

export const NO_DATA = "Connected · no data";

/** The one rule every surface uses to name a device's state from its latest archive observation. */
export function deviceState(snapshot: DeviceHistory | null, id: string, slack = 0) {
  const stamp = snapshot?.devices[id];
  if (!snapshot || !stamp) return "Unknown";
  if (stamp.state === "disabled") return "Not monitored";
  if (stamp.observed_at == null) return "Unknown";
  const age = snapshot.now - stamp.observed_at + (performance.now() - snapshot.receivedMs) / 1000;
  if (stamp.state === "stale" || !(age >= 0 && age <= snapshot.stale_s + slack)) return "Stale";
  if ((id === "arm_A" || id === "arm_B") && stamp.state === "online") return armPowerState(stamp.voltage_v);
  // The camera service answers, but this observation measured no capture: the Onboard Computer records empty
  // rates when the monitor's metrics are missing or stale, and a zero rate when no frame arrived.
  if (id === "camera" && stamp.state === "online" && stamp.capture_hz !== undefined && !((stamp.capture_hz ?? 0) > 0)) return NO_DATA;
  return stamp.state === "online" ? "Online" : stamp.state === "offline" ? "No signal" : "Unknown";
}

/** One color per state name, wherever it is shown. */
export function deviceTone(state: string): "success" | "warn" | "danger" | "neutral" {
  if (state === "Online") return "success";
  if (["No signal", "Not answering", "Voltage out of range", "Unavailable"].includes(state)) return "danger";
  if (["Not monitored", "Unknown", "Waiting for status", "Not linked", "Checking settings…", "Awaiting first report"].includes(state)) return "neutral";
  return "warn";
}
