import { useEffect, useRef, useSyncExternalStore, type ReactNode } from "react";
import { Icon, type IconName } from "./Icon";
import { typeLabel } from "../lib/labels";

// ------------------------------------------------------------------------------------------------ toasts
export interface Toast {
  id: number;
  text: string;
  kind: "info" | "good" | "error";
  action?: { label: string; run: () => void };
}
let toasts: Toast[] = [];
let nextId = 1;
const subs = new Set<() => void>();
const emit = () => subs.forEach((f) => f());

export function toast(text: string, kind: Toast["kind"] = "info", action?: Toast["action"], ms = 5000): void {
  const t = { id: nextId++, text, kind, action };
  toasts = [...toasts.slice(-3), t];
  emit();
  setTimeout(() => {
    toasts = toasts.filter((x) => x.id !== t.id);
    emit();
  }, kind === "error" ? Math.max(ms, 8000) : ms);
}

export function Toasts() {
  const list = useSyncExternalStore(
    (f) => {
      subs.add(f);
      return () => subs.delete(f);
    },
    () => toasts,
  );
  return (
    <div className="toasts" role="status" aria-live="polite">
      {list.map((t) => (
        <div key={t.id} className={`toast toast-${t.kind}`}>
          <Icon name={t.kind === "error" ? "alert" : t.kind === "good" ? "check" : "info"} />
          <span>{t.text}</span>
          {t.action && (
            <button className="btn btn-sm" onClick={t.action.run}>
              {t.action.label}
            </button>
          )}
        </div>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------ bits
export function Spinner({ label }: { label?: string }) {
  return (
    <span className="spinner-wrap" role="status">
      <span className="spinner" aria-hidden="true" />
      {label && <span>{label}</span>}
    </span>
  );
}

export function Empty({ icon = "info", title, children }: { icon?: IconName; title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <Icon name={icon} size={26} />
      <div className="empty-title">{title}</div>
      {children && <div className="empty-body">{children}</div>}
    </div>
  );
}

export function ErrorBox({ error, retry }: { error: unknown; retry?: () => void }) {
  if (!error) return null;
  return (
    <div className="callout-box error" role="alert">
      <Icon name="alert" />
      <span>{error instanceof Error ? error.message : String(error)}</span>
      {retry && (
        <button className="btn btn-sm" onClick={retry}>
          Try again
        </button>
      )}
    </div>
  );
}

export function Card(props: { title?: ReactNode; kicker?: string; actions?: ReactNode; className?: string; children: ReactNode; id?: string }) {
  return (
    <section className={"card " + (props.className ?? "")} id={props.id}>
      {(props.title || props.actions || props.kicker) && (
        <header className="card-head">
          <div>
            {props.kicker && <div className="kicker">{props.kicker}</div>}
            {props.title && <h2 className="card-title">{props.title}</h2>}
          </div>
          {props.actions && <div className="card-actions">{props.actions}</div>}
        </header>
      )}
      {props.children}
    </section>
  );
}

/** A status that is never colour alone: icon + label, in the reserved status hues. */
export function Status({ level, children }: { level: "good" | "warning" | "serious" | "critical" | "neutral"; children: ReactNode }) {
  const icon: IconName = level === "good" ? "check" : level === "neutral" ? "dot" : "alert";
  return (
    <span className={`status status-${level}`}>
      <Icon name={icon} size={14} />
      {children}
    </span>
  );
}

export function Modal({ title, onClose, children, wide }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    const key = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", key);
    ref.current?.querySelector<HTMLElement>("input, textarea, select, button")?.focus();
    return () => {
      window.removeEventListener("keydown", key);
      prev?.focus?.();
    };
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={"modal" + (wide ? " modal-wide" : "")} role="dialog" aria-modal="true" aria-label={title} ref={ref}>
        <header className="modal-head">
          <h2>{title}</h2>
          <button className="btn btn-icon btn-ghost" onClick={onClose} aria-label="Close">
            <Icon name="x" />
          </button>
        </header>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  );
}

export function Toggle({ checked, onChange, label, hint }: { checked: boolean; onChange: (v: boolean) => void; label: string; hint?: string }) {
  return (
    <label className="toggle" title={hint}>
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} />
      <span className="toggle-track" aria-hidden="true">
        <span className="toggle-thumb" />
      </span>
      <span>{label}</span>
    </label>
  );
}

export const TYPE_ICON: Record<string, IconName> = {
  concept: "layers", source: "book", conversation: "chat", question: "help", project: "target", research: "beaker",
  personal: "shield", procedure: "route", analysis: "beaker", document: "notes", discovery: "discover",
};

export function TypeBadge({ type }: { type: string }) {
  return (
    <span className={`badge badge-type t-${type}`}>
      <Icon name={TYPE_ICON[type] ?? "notes"} size={12} />
      {typeLabel(type)}
    </span>
  );
}
