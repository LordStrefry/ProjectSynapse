/**
 * Research-queue helpers for the Research screen: which actions a task offers in its current state, how its state
 * reads, and how its budget has been used. The rules mirror synapse_os/nocturne/store.py, which enforces them;
 * a button shown here is one the server accepts for that state.
 */

export type Level = "good" | "warning" | "serious" | "critical" | "neutral";
export type TaskAction = "approve" | "resume" | "run-now" | "pause" | "cancel" | "retry" | "remove";

export const ACTIVE = new Set(["planning", "retrieving", "processing", "analyzing", "verifying"]);
export const TERMINAL = new Set(["completed", "flagged", "failed", "cancelled"]);

/** The filter tabs, each a set of task states the API's ``state`` parameter accepts. */
export const TASK_FILTERS: { key: string; label: string; states: string[] }[] = [
  { key: "open", label: "In progress and waiting", states: ["queued", "awaiting-approval", "paused", "monitoring", "waiting", ...ACTIVE] },
  { key: "approval", label: "Needs your approval", states: ["awaiting-approval"] },
  { key: "done", label: "Finished", states: ["completed", "flagged"] },
  { key: "failed", label: "Failed or cancelled", states: ["failed", "cancelled"] },
];

export function stateLevel(state: string): Level {
  if (state === "completed" || ACTIVE.has(state)) return "good";
  if (state === "flagged" || state === "awaiting-approval") return "warning";
  if (state === "failed") return "critical";
  return "neutral";
}

export const ACTION_LABEL: Record<TaskAction, string> = {
  approve: "Approve and run",
  resume: "Resume",
  "run-now": "Start now",
  pause: "Pause",
  cancel: "Cancel",
  retry: "Try again",
  remove: "Remove from the list",
};

/** The actions the server allows for a task in its state, most useful first. */
export function taskActions(task: { state: string; parent_id?: string | null }): TaskAction[] {
  const s = task.state;
  const top = !task.parent_id;
  if (s === "awaiting-approval") return ["approve", "cancel"];
  if (s === "paused") return ["resume", "cancel"];
  if (s === "queued" || s === "monitoring") return ["run-now", "pause", "cancel"];
  if (s === "waiting" || ACTIVE.has(s)) return ["pause", "cancel"];
  if (s === "failed" || s === "cancelled") return top ? ["retry", "remove"] : ["retry"];
  if (s === "completed" || s === "flagged") return top ? ["remove"] : [];
  return [];
}

/** When the task will run next, in words, or null when it is not waiting for a time. */
export function whenLine(task: any, now = Date.now(), fmt: (iso: string) => string = (x) => x): string | null {
  if (TERMINAL.has(task.state)) return null;
  if (task.next_attempt && Date.parse(task.next_attempt) > now) return `Next attempt ${fmt(task.next_attempt)} (after an error)`;
  if (task.scheduled_for && Date.parse(task.scheduled_for) > now) return `Scheduled for ${fmt(task.scheduled_for)}`;
  if (task.state === "queued") return "Runs when its queue is allowed to run";
  return null;
}

const USAGE: [string, string, string][] = [
  ["requests", "max_requests", "outside requests"],
  ["model_calls", "max_model_calls", "model calls"],
  ["seconds", "max_minutes", "minutes"],
];

/** "12 of 150 outside requests" lines, from what the task used and the budget it was given. */
export function usageLines(task: any): string[] {
  const usage = task.usage ?? {};
  const budget = task.budget ?? {};
  const out: string[] = [];
  for (const [used, max, label] of USAGE) {
    if (usage[used] === undefined) continue;
    const value = used === "seconds" ? Math.round((Number(usage[used]) / 60) * 10) / 10 : Number(usage[used]);
    out.push(budget[max] !== undefined ? `${value} of ${budget[max]} ${label}` : `${value} ${label}`);
  }
  if (usage.notes_created) out.push(`${usage.notes_created} note${usage.notes_created === 1 ? "" : "s"} written`);
  if (usage.sources_added) out.push(`${usage.sources_added} source${usage.sources_added === 1 ? "" : "s"} added`);
  if (usage.claims_checked) out.push(`${usage.claims_checked} claim${usage.claims_checked === 1 ? "" : "s"} checked`);
  return out;
}
