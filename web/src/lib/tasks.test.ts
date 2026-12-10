import { describe, expect, it } from "vitest";
import { TASK_FILTERS, stateLevel, taskActions, usageLines, whenLine } from "./tasks";

describe("taskActions", () => {
  it("offers what the server allows in each state", () => {
    expect(taskActions({ state: "awaiting-approval" })).toEqual(["approve", "cancel"]);
    expect(taskActions({ state: "paused" })).toEqual(["resume", "cancel"]);
    expect(taskActions({ state: "queued" })).toEqual(["run-now", "pause", "cancel"]);
    expect(taskActions({ state: "retrieving" })).toEqual(["pause", "cancel"]);
    expect(taskActions({ state: "waiting" })).toEqual(["pause", "cancel"]);
    expect(taskActions({ state: "failed" })).toEqual(["retry", "remove"]);
    expect(taskActions({ state: "completed" })).toEqual(["remove"]);
  });

  it("never offers removal of a sub-task", () => {
    expect(taskActions({ state: "failed", parent_id: "tsk_1" })).toEqual(["retry"]);
    expect(taskActions({ state: "completed", parent_id: "tsk_1" })).toEqual([]);
  });
});

describe("task display", () => {
  it("maps states to status levels", () => {
    expect(stateLevel("completed")).toBe("good");
    expect(stateLevel("flagged")).toBe("warning");
    expect(stateLevel("failed")).toBe("critical");
    expect(stateLevel("queued")).toBe("neutral");
  });

  it("covers every task state in the filters", () => {
    const all = new Set(TASK_FILTERS.flatMap((f) => f.states));
    for (const s of ["queued", "awaiting-approval", "paused", "monitoring", "waiting", "planning", "retrieving", "processing",
      "analyzing", "verifying", "completed", "flagged", "failed", "cancelled"])
      expect(all.has(s)).toBe(true);
  });

  it("says when a task runs next", () => {
    const now = Date.parse("2026-12-10T12:00:00Z");
    expect(whenLine({ state: "queued", scheduled_for: "2026-12-10T22:00:00Z" }, now)).toBe("Scheduled for 2026-12-10T22:00:00Z");
    expect(whenLine({ state: "queued", next_attempt: "2026-12-10T12:05:00Z" }, now)).toContain("after an error");
    expect(whenLine({ state: "queued", scheduled_for: "2026-12-09T22:00:00Z" }, now)).toBe("Runs when its queue is allowed to run");
    expect(whenLine({ state: "completed", scheduled_for: "2026-12-11T22:00:00Z" }, now)).toBeNull();
  });

  it("reports usage against the budget", () => {
    const lines = usageLines({ usage: { requests: 12, model_calls: 0, seconds: 90, notes_created: 1 },
      budget: { max_requests: 150, max_model_calls: 40, max_minutes: 30 } });
    expect(lines).toEqual(["12 of 150 outside requests", "0 of 40 model calls", "1.5 of 30 minutes", "1 note written"]);
    expect(usageLines({})).toEqual([]);
  });
});
