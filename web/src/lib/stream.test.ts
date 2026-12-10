import { describe, expect, it } from "vitest";
import { SSEParser, type SSEEvent } from "./stream";

/** Feed text to a fresh parser in chunks of the given size and collect every event, including the final flush. */
function parse(text: string, chunk: number): SSEEvent[] {
  const p = new SSEParser();
  const out: SSEEvent[] = [];
  for (let i = 0; i < text.length; i += chunk) out.push(...p.push(text.slice(i, i + chunk)));
  out.push(...p.end());
  return out;
}

describe("SSEParser", () => {
  const stream =
    'event: step\ndata: {"key":"retrieve","status":"done"}\n\n' +
    ": keep-alive\n\n" +
    'event: token\ndata: {"text":"Dengue "}\n\n' +
    'event: done\ndata: {"ok":true}\n\n';
  const expected: SSEEvent[] = [
    { event: "step", data: '{"key":"retrieve","status":"done"}' },
    { event: "token", data: '{"text":"Dengue "}' },
    { event: "done", data: '{"ok":true}' },
  ];

  it("gives the same events however the stream is split into chunks", () => {
    for (let size = 1; size <= stream.length; size++) expect(parse(stream, size)).toEqual(expected);
  });

  it("accepts CRLF line endings, including a \\r and \\n that arrive in different chunks", () => {
    const crlf = stream.replace(/\n/g, "\r\n");
    for (let size = 1; size <= 12; size++) expect(parse(crlf, size)).toEqual(expected);
  });

  it("accepts bare CR line endings", () => {
    expect(parse(stream.replace(/\n/g, "\r"), 7)).toEqual(expected);
  });

  it("joins multi-line data with newlines and names unnamed events 'message'", () => {
    expect(parse("data: first\ndata: second\n\n", 3)).toEqual([{ event: "message", data: "first\nsecond" }]);
  });

  it("delivers a last event whose blank line never arrived", () => {
    expect(parse('event: done\ndata: {"ok":true}', 5)).toEqual([{ event: "done", data: '{"ok":true}' }]);
  });

  it("ignores comments, unknown fields and events without data", () => {
    expect(parse(": hello\nid: 7\nretry: 4000\nevent: ping\n\nevent: x\ndata:y\n\n", 4)).toEqual([{ event: "x", data: "y" }]);
  });

  it("removes only one space after the colon", () => {
    expect(parse("data:  indented\n\n", 2)).toEqual([{ event: "message", data: " indented" }]);
  });
});
