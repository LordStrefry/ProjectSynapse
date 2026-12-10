import { useSyncExternalStore } from "react";

/** An error from the SYNAPSE server ({"error": "..."}), or status 0 when the server could not be reached. */
export class ApiError extends Error {
  status: number;
  data: any;
  constructor(status: number, message: string, data: any = null) {
    super(message);
    this.status = status;
    this.data = data;
  }
}

export const UNREACHABLE = "Cannot reach the SYNAPSE server on your computer.";

// ---------------------------------------------------------------------------------------- connection state
export type Conn = "unknown" | "online" | "offline";
let conn: Conn = "unknown";
const connSubs = new Set<() => void>();

export function setConn(next: Conn): void {
  if (next === conn) return;
  conn = next;
  connSubs.forEach((f) => f());
}

export const getConn = (): Conn => conn;

export function useConn(): Conn {
  return useSyncExternalStore(
    (f) => {
      connSubs.add(f);
      return () => connSubs.delete(f);
    },
    () => conn,
  );
}

const authSubs = new Set<() => void>();
/** Called when the server answers 401: this browser is not (or no longer) paired. */
export function onUnauthorized(f: () => void): () => void {
  authSubs.add(f);
  return () => authSubs.delete(f);
}
export function notifyUnauthorized(): void {
  authSubs.forEach((f) => f());
}

// ---------------------------------------------------------------------------------------- requests
export interface RequestOptions {
  method?: string;
  body?: unknown;
  raw?: BodyInit;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  blob?: boolean;
}

export async function api<T = any>(path: string, o: RequestOptions = {}): Promise<T> {
  const method = o.method ?? (o.body !== undefined || o.raw !== undefined ? "POST" : "GET");
  const headers: Record<string, string> = { Accept: "application/json", ...o.headers };
  // Every write carries this header: a cross-site form cannot set it, which is part of the server's CSRF defence.
  if (method !== "GET") headers["X-SYNAPSE"] = "1";
  let body: BodyInit | undefined = o.raw;
  if (o.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(o.body);
  }
  let res: Response;
  try {
    res = await fetch(path, { method, headers, body, signal: o.signal, credentials: "same-origin", cache: "no-store" });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    setConn("offline");
    throw new ApiError(0, UNREACHABLE);
  }
  setConn("online");
  const type = res.headers.get("content-type") ?? "";
  let data: any = null;
  if (o.blob && res.ok) data = await res.blob();
  else if (type.includes("json")) data = await res.json().catch(() => null);
  else data = await res.text().catch(() => "");
  if (!res.ok) {
    if (res.status === 401) notifyUnauthorized();
    const message = data && typeof data === "object" && data.error ? String(data.error) : `${res.status} ${res.statusText}`;
    throw new ApiError(res.status, message, data);
  }
  return data as T;
}

export const get = <T = any>(path: string, signal?: AbortSignal) => api<T>(path, { signal });
export const post = <T = any>(path: string, body: unknown = {}) => api<T>(path, { method: "POST", body });
export const put = <T = any>(path: string, body: unknown = {}) => api<T>(path, { method: "PUT", body });
export const patch = <T = any>(path: string, body: unknown = {}) => api<T>(path, { method: "PATCH", body });
export const del = <T = any>(path: string) => api<T>(path, { method: "DELETE" });

/** A query string from the defined, non-empty values: qs({q: "x", limit: 5}) is "?q=x&limit=5". */
export function qs(params: Record<string, unknown>): string {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === "" || v === false) continue;
    u.set(k, String(v));
  }
  const s = u.toString();
  return s ? `?${s}` : "";
}

export function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** Wait for a background job (202 {"job": id}) to finish; resolves with the job record. */
export async function waitForJob(id: string, onProgress?: (job: any) => void, signal?: AbortSignal): Promise<any> {
  for (let delay = 400; ; delay = Math.min(delay * 1.4, 2500)) {
    const job = await get(`/api/jobs/${encodeURIComponent(id)}`, signal);
    onProgress?.(job);
    if (["done", "failed", "cancelled", "error"].includes(job.status)) return job;
    await new Promise((r) => setTimeout(r, delay));
    if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
  }
}
