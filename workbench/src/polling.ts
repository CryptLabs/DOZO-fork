import { useRef, useState } from "react";
import { site } from "./site";

// The collapsed summary refreshes twice per library interval, at most 15 seconds
// apart on the default site. A faster reader always takes precedence.
export const summaryInterval = Math.max(site.ui.telemetry_poll_ms, Math.min(15_000, site.ui.library_poll_ms / 2));

export function sharedCadence(update: (interval: number) => void) {
  const readers = new Map<symbol, number>();
  const publish = () => update(readers.size ? Math.min(...readers.values()) : 0);
  return (interval: number) => {
    const key = Symbol();
    readers.set(key, interval);
    publish();
    return () => { readers.delete(key); publish(); };
  };
}

export function useCadence() {
  const [interval, update] = useState(0);
  const subscribe = useRef<ReturnType<typeof sharedCadence> | null>(null);
  if (!subscribe.current) subscribe.current = sharedCadence(update);
  return [interval, subscribe.current] as const;
}
