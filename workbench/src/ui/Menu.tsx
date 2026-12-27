import { useEffect, useId, useRef, useState, type ReactNode } from "react";

// A disclosure with ordinary links and buttons. Tab follows document order.
export function Menu({label, trigger, align = "end", children, title, triggerClass = "btn", id}: {
  label: string; trigger: ReactNode; align?: "start" | "end"; children: ReactNode;
  title?: string; triggerClass?: string; id?: string;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const generated = useId();
  const panel = id ?? generated;
  useEffect(() => {
    if (!open) return;
    const away = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const leave = () => setOpen(false);
    document.addEventListener("pointerdown", away);
    document.addEventListener("focusin", away);
    window.addEventListener("popstate", leave);
    return () => {
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("focusin", away);
      window.removeEventListener("popstate", leave);
    };
  }, [open]);
  function close() {
    setOpen(false);
    button.current?.focus({preventScroll:true});
  }
  return <div className="user-menu-root" ref={root} onKeyDown={event => {
    if (!open || event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    close();
  }}>
    <button type="button" className={triggerClass} ref={button} title={title ?? label}
      aria-label={label} aria-controls={panel} aria-expanded={open} onClick={() => setOpen(!open)}>
      {trigger}
    </button>
    {open && <div className="user-menu" id={panel} data-align={align} onClick={event => {
      if (!event.defaultPrevented && (event.target as Element).closest("a,button:enabled")) close();
    }}>{children}</div>}
  </div>;
}
