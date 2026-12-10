import { useEffect, useRef } from "react";

type Handler = (kind: string, data: any) => void;
const handlers = new Set<Handler>();
let source: EventSource | null = null;

const KINDS = [
  "note.added", "note.updated", "note.removed", "index", "review.added", "review.resolved", "job.updated", "discoveries.updated",
  "ingest.done", "offline.updated", "backup.created", "backup.restored",
  "library.progress", "library.done", "library.removed",
];

/** One shared connection to /api/events (server push of vault and job changes) for the whole interface. */
export function startEvents(): void {
  if (source || typeof EventSource === "undefined") return;
  source = new EventSource("/api/events");
  for (const kind of KINDS) {
    source.addEventListener(kind, (ev) => {
      let data: any = null;
      try {
        data = JSON.parse((ev as MessageEvent).data);
      } catch {
        /* ignore malformed */
      }
      handlers.forEach((h) => h(kind, data));
    });
  }
}

export function stopEvents(): void {
  source?.close();
  source = null;
}

/** Call `onEvent` for server events of the given kinds; debounced so a burst of file changes refreshes once. */
export function useServerEvents(kinds: string[], onEvent: (kind: string, data: any) => void, debounceMs = 400): void {
  const ref = useRef(onEvent);
  ref.current = onEvent;
  const key = kinds.join(",");
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    let lastKind = "";
    let lastData: any = null;
    const h: Handler = (kind, data) => {
      if (!key.split(",").includes(kind)) return;
      lastKind = kind;
      lastData = data;
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => ref.current(lastKind, lastData), debounceMs);
    };
    handlers.add(h);
    return () => {
      handlers.delete(h);
      if (timer) clearTimeout(timer);
    };
  }, [key, debounceMs]);
}
