import { useState } from "react";
import { useToast } from "./ui/toastState";

/** Render only for a live, editable run, keyed by its ID. Acknowledgement starts cleanup.
 * The status poll removes the button once the worker has actually stopped. */
export function CancelRun({ cancelling, cancel, refresh }: {
  cancelling?: boolean;
  cancel: () => Promise<unknown>;
  refresh: () => void;
}) {
  const [pending, setPending] = useState(false);
  const toast = useToast();
  async function request() {
    setPending(true);
    try {
      await cancel();
    } catch (error) {
      setPending(false);
      toast({tone:"danger", title:"Cancellation failed", body:error instanceof Error ? error.message : String(error)});
    } finally {
      refresh();
    }
  }
  return <button className="btn sm" type="button" disabled={pending || cancelling} onClick={request}>
      {pending || cancelling ? "Cancelling…" : "Cancel"}
    </button>;
}
