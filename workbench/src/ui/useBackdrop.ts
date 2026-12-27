import { useRef, type PointerEvent } from "react";

/** A drag that crosses a dialog boundary also generates a click on the dialog. Require both endpoints outside. */
export function useBackdrop(close: () => void) {
  const pressed = useRef<number | null>(null);
  return {
    onPointerDown(event: PointerEvent<HTMLElement>) {
      pressed.current = event.button === 0 && event.target === event.currentTarget ? event.pointerId : null;
    },
    onPointerCancel() { pressed.current = null; },
    onPointerUp(event: PointerEvent<HTMLElement>) {
      const startedOutside = event.pointerId === pressed.current;
      pressed.current = null;
      if (startedOutside && event.button === 0 && event.target === event.currentTarget) close();
    },
  };
}
