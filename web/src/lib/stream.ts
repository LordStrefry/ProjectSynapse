import { ApiError, notifyUnauthorized, setConn, UNREACHABLE } from "./api";

export interface SSEEvent {
  event: string;
  data: string;
}

/**
 * Incremental parser for Server-Sent Events (the WHATWG event-stream format). /api/ask streams from a POST, which
 * EventSource cannot send, so the answer is read with fetch and parsed here. Feed it decoded text in any chunking.
 */
export class SSEParser {
  private buf = "";
  private event = "";
  private data: string[] = [];

  push(chunk: string): SSEEvent[] {
    this.buf += chunk;
    const out: SSEEvent[] = [];
    for (;;) {
      const nl = this.buf.search(/[\r\n]/);
      if (nl < 0) break;
      // A trailing \r may be the first half of \r\n split across chunks: wait for the next chunk.
      if (this.buf[nl] === "\r" && nl + 1 === this.buf.length) break;
      const width = this.buf[nl] === "\r" && this.buf[nl + 1] === "\n" ? 2 : 1;
      const line = this.buf.slice(0, nl);
      this.buf = this.buf.slice(nl + width);
      this.line(line, out);
    }
    return out;
  }

  /** Flush at end of stream: a final event without its blank line is still delivered. */
  end(): SSEEvent[] {
    const out: SSEEvent[] = [];
    if (this.buf) this.line(this.buf.replace(/\r$/, ""), out);
    this.buf = "";
    this.line("", out);
    return out;
  }

  private line(line: string, out: SSEEvent[]): void {
    if (line === "") {
      if (this.data.length) out.push({ event: this.event || "message", data: this.data.join("\n") });
      this.event = "";
      this.data = [];
      return;
    }
    if (line.startsWith(":")) return; // comment / keep-alive
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    let value = colon < 0 ? "" : line.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") this.event = value;
    else if (field === "data") this.data.push(value);
  }
}

/** Parse every event of an SSE body; JSON payloads only (that is all SYNAPSE sends). */
export async function readEvents(body: ReadableStream<Uint8Array>, on: (kind: string, data: any) => void): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  const parser = new SSEParser();
  const deliver = (events: SSEEvent[]) => {
    for (const ev of events) {
      let data: any;
      try {
        data = JSON.parse(ev.data);
      } catch {
        continue;
      }
      on(ev.event, data);
    }
  };
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    deliver(parser.push(decoder.decode(value, { stream: true })));
  }
  deliver(parser.push(decoder.decode()));
  deliver(parser.end());
}

/** Ask a question with streaming progress. Resolves with the final result (the `done` event). */
export async function streamAsk(body: Record<string, unknown>, on: (kind: string, data: any) => void,
                                signal?: AbortSignal): Promise<any> {
  let res: Response;
  try {
    res = await fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream", "X-SYNAPSE": "1" },
      body: JSON.stringify({ ...body, stream: true }),
      signal,
      credentials: "same-origin",
    });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    setConn("offline");
    throw new ApiError(0, UNREACHABLE);
  }
  setConn("online");
  if (!res.ok || !res.body) {
    const data = await res.json().catch(() => null);
    if (res.status === 401) notifyUnauthorized();
    throw new ApiError(res.status, data?.error ?? `${res.status} ${res.statusText}`, data);
  }
  let result: any = null;
  let failure: ApiError | null = null;
  await readEvents(res.body, (kind, data) => {
    if (kind === "done") result = data;
    if (kind === "error") failure = new ApiError(500, data?.error ?? "The answer failed.", data);
    on(kind, data);
  });
  if (failure) throw failure;
  if (!result) throw new ApiError(0, "The connection closed before the answer was finished.");
  return result;
}
