// Human labels for domain, group and note-type keys, fetched once from the server and kept for offline use.
import { useEffect, useState } from "react";
import { get } from "./api";
import { humanize } from "./format";

type Labels = { domains: Record<string, string>; groups: Record<string, string> };
const STORE = "synapse.labels";
let cache: Labels | null = (() => {
  try {
    return JSON.parse(localStorage.getItem(STORE) ?? "null");
  } catch {
    return null;
  }
})();
let pending: Promise<void> | null = null;
const listeners = new Set<() => void>();

function load(): void {
  if (pending) return;
  pending = get<any>("/api/notes/types")
    .then((d) => {
      cache = { domains: d.domains ?? {}, groups: d.groups ?? {} };
      try {
        localStorage.setItem(STORE, JSON.stringify(cache));
      } catch {
        /* storage full or disabled: labels still work for this visit */
      }
      listeners.forEach((f) => f());
    })
    .catch(() => {
      pending = null;
    });
}

export const domainLabel = (k?: string | null): string => (k ? cache?.domains[k] ?? humanize(k) : "");
export const groupLabel = (k?: string | null): string => (k ? cache?.groups[k] ?? humanize(k) : "");
export const typeLabel = (t?: string | null): string => (t === "moc" ? "Map of content" : humanize(t ?? ""));

/** Re-renders the caller once the server's labels arrive. */
export function useLabels(): void {
  const [, force] = useState(0);
  useEffect(() => {
    const f = () => force((x) => x + 1);
    listeners.add(f);
    load();
    return () => {
      listeners.delete(f);
    };
  }, []);
}
