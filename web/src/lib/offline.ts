import { createStore, del, get as idbGet, set as idbSet } from "idb-keyval";
import { useSyncExternalStore } from "react";
import { get, post } from "./api";

/**
 * The phone's offline copy, kept in this browser's IndexedDB: recently updated notes (never Restricted or
 * Academic Confidential ones) and a queue of questions, research requests and notes written while the desktop was
 * unreachable.
 * The queue is sent to POST /api/offline/sync when SYNAPSE is reachable again.
 */
const store = typeof indexedDB === "undefined" ? undefined : createStore("synapse-offline", "kv");
const NOT_OFFLINE = new Set(["restricted", "academic-confidential"]);
const PREFETCH = 60;
const REFRESH_MS = 30 * 60 * 1000;

export interface QueueItem {
  id: string;
  kind: "question" | "note" | "research";
  captured: string;
  question?: string;
  private?: boolean;
  agent?: string;
  mode?: string;
  title?: string;
  body?: string;
  type?: string;
  // research requests: queued in NOCTURNE when they arrive (``when`` defaults to tonight's research window)
  request?: string;
  when?: string;
  task_kind?: string;
  level?: string;
}

export interface SyncResult {
  id: string;
  status: string;
  error?: string;
  title?: string;
  question?: string;
  result?: any;
}

// ------------------------------------------------------------------------------------------- queue store
let queueCache: QueueItem[] = [];
const subs = new Set<() => void>();
const emit = () => subs.forEach((f) => f());

export async function loadQueue(): Promise<QueueItem[]> {
  queueCache = ((await idbGet("queue", store)) as QueueItem[] | undefined) ?? [];
  emit();
  return queueCache;
}

async function saveQueue(items: QueueItem[]): Promise<void> {
  queueCache = items;
  await idbSet("queue", items, store);
  emit();
}

export function useQueue(): QueueItem[] {
  return useSyncExternalStore(
    (f) => {
      subs.add(f);
      return () => subs.delete(f);
    },
    () => queueCache,
  );
}

const newId = () =>
  (crypto.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`).slice(0, 40);

export async function enqueue(item: Omit<QueueItem, "id" | "captured">): Promise<QueueItem> {
  const full = { ...item, id: newId(), captured: new Date().toISOString() } as QueueItem;
  await saveQueue([...(await loadQueue()), full]);
  return full;
}

export async function removeQueued(id: string): Promise<void> {
  await saveQueue((await loadQueue()).filter((i) => i.id !== id));
}

let syncing: Promise<SyncResult[]> | null = null;

/** Send the queue; items the server accepted, refused or rejected leave it, deferred ones stay for next time. */
export function syncQueue(): Promise<SyncResult[]> {
  if (syncing) return syncing;
  syncing = (async () => {
    const items = await loadQueue();
    if (!items.length) return [];
    const { results } = await post<{ results: SyncResult[] }>("/api/offline/sync", { items: items.slice(0, 200) });
    const done = new Set(results.filter((r) => r.status !== "deferred").map((r) => r.id));
    await saveQueue((await loadQueue()).filter((i) => !done.has(i.id)));
    const history = (((await idbGet("results", store)) as SyncResult[] | undefined) ?? []).filter((r) => !done.has(r.id));
    await idbSet("results", [...results.filter((r) => r.status !== "deferred"), ...history].slice(0, 50), store);
    return results;
  })().finally(() => {
    syncing = null;
  });
  return syncing;
}

export async function syncHistory(): Promise<SyncResult[]> {
  return ((await idbGet("results", store)) as SyncResult[] | undefined) ?? [];
}

// ------------------------------------------------------------------------------------------- note copies
export async function cacheNotesList(notes: any[]): Promise<void> {
  if (!store) return;
  await idbSet("notes", { saved: Date.now(), notes: notes.filter((n) => !NOT_OFFLINE.has(n.privacy)) }, store);
}

export async function cachedNotesList(): Promise<{ saved: number; notes: any[] } | null> {
  return ((await idbGet("notes", store)) as { saved: number; notes: any[] } | undefined) ?? null;
}

export async function cacheNote(detail: any): Promise<void> {
  if (!store || !detail?.note || NOT_OFFLINE.has(detail.note.privacy)) return;
  const { history: _h, ...rest } = detail;
  await idbSet("note:" + detail.note.id, { saved: Date.now(), detail: rest }, store);
}

export async function cachedNote(id: string): Promise<{ saved: number; detail: any } | null> {
  return ((await idbGet("note:" + id, store)) as { saved: number; detail: any } | undefined) ?? null;
}

export async function forgetNote(id: string): Promise<void> {
  await del("note:" + id, store);
}

/** Refresh the offline copies (at most every 30 minutes): the notes list and the most recently updated notes. */
export async function refreshOfflineCopies(force = false): Promise<number> {
  if (!store) return 0;
  // The time of the last refresh is kept with the copies themselves, so copies the browser cleared are fetched again.
  const previous = await cachedNotesList();
  if (!force && previous && Date.now() - previous.saved < REFRESH_MS) return 0;
  const { notes } = await get<{ notes: any[] }>("/api/notes?limit=500&sort=updated");
  await cacheNotesList(notes);
  let fetched = 0;
  for (const n of notes.filter((x) => !NOT_OFFLINE.has(x.privacy)).slice(0, PREFETCH)) {
    const have = await cachedNote(n.id);
    if (have && have.detail?.note?.updated === n.updated) continue;
    try {
      await cacheNote(await get(`/api/notes/${encodeURIComponent(n.id)}`));
      fetched++;
    } catch {
      break; // the desktop went away mid-refresh; try again next time
    }
  }
  return fetched;
}
