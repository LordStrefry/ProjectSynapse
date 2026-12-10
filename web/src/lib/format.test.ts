import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fmtBytes, fmtNum, fmtWhen, humanize } from "./format";

describe("fmtWhen", () => {
  const now = new Date("2026-12-10T12:00:00Z");
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(now);
  });
  afterEach(() => vi.useRealTimers());
  const at = (seconds: number) => new Date(now.getTime() + seconds * 1000).toISOString();

  it("describes recent times relative to now", () => {
    expect(fmtWhen(at(-10))).toBe("just now");
    expect(fmtWhen(at(-5 * 60))).toBe("5 min ago");
    expect(fmtWhen(at(-3 * 3600))).toBe("3 h ago");
    expect(fmtWhen(at(-30 * 3600))).toBe("yesterday");
  });

  it("describes future times, such as when a session or a pairing code expires", () => {
    expect(fmtWhen(at(10 * 60))).toBe("in 10 min");
    expect(fmtWhen(at(5 * 3600))).toBe("in 5 h");
    expect(fmtWhen(at(9 * 86400))).toBe("in 9 days");
    expect(fmtWhen(at(90 * 86400))).toMatch(/2027/);
  });

  it("passes through missing or unreadable values", () => {
    expect(fmtWhen(null)).toBe("–");
    expect(fmtWhen("not a date")).toBe("not a date");
  });
});

describe("number and label formatting", () => {
  it("formats counts and sizes", () => {
    expect(fmtNum(950)).toBe("950");
    expect(fmtBytes(0)).toBe("0 B");
    expect(fmtBytes(2048)).toMatch(/^2(\.0)? KB$/);
  });

  it("turns keys into labels", () => {
    expect(humanize("source-supported")).toBe("Source supported");
    expect(humanize("academic_confidential")).toBe("Academic confidential");
  });
});
