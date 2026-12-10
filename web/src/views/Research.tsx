import { useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorBox, Modal, Spinner, Status, toast } from "../components/ui";
import { del, errorText, post, qs } from "../lib/api";
import { useServerEvents } from "../lib/events";
import { fmtDateTime, fmtWhen, humanize } from "../lib/format";
import { useApi, type ApiState } from "../lib/hooks";
import { enqueue } from "../lib/offline";
import { Link } from "../lib/router";
import { ACTION_LABEL, TASK_FILTERS, TERMINAL, stateLevel, taskActions, usageLines, whenLine, type TaskAction } from "../lib/tasks";

const WHEN = [
  ["tonight", "Tonight (in the research window)"],
  ["now", "As soon as possible"],
] as const;

/**
 * NOCTURNE: research you asked SYNAPSE to do in the background. Everything here comes from the server's task queue;
 * offline, a request is kept on this device and queued when the desktop is reachable again.
 */
export function Research({ offline }: { offline: boolean }) {
  const [filter, setFilter] = useState("open");
  const [open, setOpen] = useState<string | null>(null);
  const states = TASK_FILTERS.find((f) => f.key === filter)?.states ?? [];
  const tasks = useApi<any>(offline ? null : `/api/tasks${qs({ state: states.join(","), limit: 100 })}`);
  const status = useApi<any>(offline ? null : "/api/nocturne/status");
  const gaps = useApi<any>(offline ? null : "/api/gaps?status=open&limit=30");
  useServerEvents(["task.updated", "gap.added"], () => {
    tasks.reload();
    status.reload();
    gaps.reload();
  }, 900);

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <div className="kicker">NOCTURNE</div>
          <h1>Research queue</h1>
          <p className="muted">
            Research you asked SYNAPSE to do in the background. It runs on your computer, within the schedule and limits in
            Settings, and asks before anything that needs your approval.
          </p>
        </div>
      </header>

      <SubmitCard offline={offline} kinds={tasks.data?.kinds} onDone={() => { tasks.reload(); status.reload(); }} />

      {offline ? (
        <Empty icon="offline" title="The research queue lives on your computer">
          Requests you queue now are kept on this device and sent when the desktop is reachable.
        </Empty>
      ) : (
        <div className="grid">
          <div className="span-wide">
            <Card title="Tasks" kicker={status.data ? `${status.data.counts?.running ?? 0} running · ${status.data.counts?.waiting ?? 0} waiting` : undefined}>
              <div className="tabs" role="tablist">
                {TASK_FILTERS.map((f) => {
                  const n = f.states.reduce((a, s) => a + (tasks.data?.counts?.by_state?.[s] ?? 0), 0);
                  return (
                    <button key={f.key} role="tab" aria-selected={filter === f.key} className={filter === f.key ? "active" : ""} onClick={() => setFilter(f.key)}>
                      {f.label} {n ? <span className="badge">{n}</span> : null}
                    </button>
                  );
                })}
              </div>
              <ErrorBox error={tasks.error} retry={tasks.reload} />
              {tasks.loading && !tasks.data && <Spinner />}
              {tasks.data && !tasks.data.tasks.length && <Empty icon="beaker" title="No tasks here" />}
              <ul className="list task-list">
                {(tasks.data?.tasks ?? []).map((t: any) => (
                  <TaskRow key={t.id} task={t} onOpen={() => setOpen(t.id)} onChanged={() => { tasks.reload(); status.reload(); }} />
                ))}
              </ul>
            </Card>
          </div>
          <div className="span-narrow stack">
            <StatusCard status={status} />
            <GapsCard gaps={gaps} onChanged={() => { gaps.reload(); tasks.reload(); }} />
          </div>
        </div>
      )}
      {open && <TaskDetail id={open} onClose={() => setOpen(null)} onChanged={() => tasks.reload()} />}
    </div>
  );
}

function SubmitCard({ offline, kinds, onDone }: { offline: boolean; kinds?: Record<string, string>; onDone: () => void }) {
  const [request, setRequest] = useState("");
  const [when, setWhen] = useState<string>("tonight");
  const [kind, setKind] = useState("");
  const [journals, setJournals] = useState<Journal[]>([]);
  const [busy, setBusy] = useState(false);
  const taskKind = journals.length ? "monitor" : kind || undefined;

  const submit = async () => {
    const text = request.trim();
    if (text.length < 3 || busy) return;
    setBusy(true);
    try {
      if (offline) {
        // Offline the request text carries the journals, in the form the server reads: "(journals: NEJM, JAMA)".
        const withJournals = journals.length ? `${text} (journals: ${journals.map((j) => j.short).join(", ")})` : text;
        await enqueue({ kind: "research", request: withJournals, when, task_kind: taskKind });
        toast("Kept on this device: it will be queued for research when your computer is reachable.", "info");
      } else {
        const out = await post("/api/tasks", {
          request: text, when, kind: taskKind, journals: journals.length ? journals.map((j) => j.id) : undefined,
        });
        toast(out.duplicate ? `Already in the queue: “${out.task.title}”.` : `Queued: “${out.task.title}”.`, out.duplicate ? "info" : "good");
        onDone();
      }
      setRequest("");
      setJournals([]);
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Ask for research" kicker="Runs in the background">
      <div className="form">
        <label className="field">
          <span>What should SYNAPSE research or learn?</span>
          <textarea rows={2} value={request} maxLength={4000}
            placeholder={journals.length ? "A topic, for example antimicrobial resistance (or leave the topic broad)" : "Investigate recent developments in dengue vaccine research"}
            onChange={(e) => setRequest(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) void submit(); }} />
        </label>
        <div className="field-row">
          <label className="field">
            <span>When</span>
            <select value={when} onChange={(e) => setWhen(e.target.value)}>
              {WHEN.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
          </label>
          <label className="field">
            <span>Kind of task</span>
            <select value={taskKind ?? ""} onChange={(e) => setKind(e.target.value)} disabled={journals.length > 0}
              title={journals.length ? "Watching journals is a task that looks for new publications every week" : undefined}>
              <option value="">Decide from the request</option>
              {Object.entries(kinds ?? {}).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
            </select>
          </label>
          <button className="btn btn-primary" onClick={submit} disabled={busy || request.trim().length < 3}>
            <Icon name="beaker" size={15} /> {offline ? "Keep for later" : busy ? "Queuing…" : "Queue research"}
          </button>
        </div>
        {!offline && <JournalPicker chosen={journals} onChange={setJournals} />}
        <p className="muted small">
          Broad requests (“learn biochemistry”) are split into smaller questions when the task runs. Outside sources are free
          scholarly services; nothing that costs money is used.
        </p>
      </div>
    </Card>
  );
}

type Journal = { id: string; short: string; name: string; group: string; field: string; index_label: string };

/** Journals a monitoring task can watch. The list is loaded only when opened. */
function JournalPicker({ chosen, onChange }: { chosen: Journal[]; onChange: (journals: Journal[]) => void }) {
  const [open, setOpen] = useState(false);
  const list = useApi<{ journals: Journal[]; groups: string[]; note: string }>(open ? "/api/journals" : null);
  const isChosen = (j: Journal) => chosen.some((c) => c.id === j.id);
  const toggle = (j: Journal) => onChange(isChosen(j) ? chosen.filter((c) => c.id !== j.id) : [...chosen, j]);
  return (
    <details className="journal-picker" onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}>
      <summary>Watch particular journals{chosen.length ? ` · ${chosen.map((j) => j.short).join(", ")}` : ""}</summary>
      {list.loading && <Spinner label="Loading the list of journals" />}
      <ErrorBox error={list.error} retry={list.reload} />
      {list.data && (
        <div className="journal-groups">
          {list.data.groups.map((group) => (
            <div key={group} className="journal-group">
              <div className="muted small">{group}</div>
              <div className="chips">
                {list.data!.journals.filter((j) => j.group === group).map((j) => (
                  <button key={j.id} type="button" className={`chip chip-btn${isChosen(j) ? " active" : ""}`}
                    aria-pressed={isChosen(j)} title={`${j.name}: ${j.field}; new records from ${j.index_label}`}
                    onClick={() => toggle(j)}>
                    {j.short}
                  </button>
                ))}
              </div>
            </div>
          ))}
          <p className="muted small">
            {list.data.note} Choosing journals makes this a task that looks for new publications every week; leave the
            topic broad to see everything new.
          </p>
        </div>
      )}
    </details>
  );
}

function TaskRow({ task, onOpen, onChanged }: { task: any; onOpen: () => void; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const act = async (a: TaskAction) => {
    if (a === "remove" && !confirm("Remove this task from the list? Notes it wrote stay in your vault.")) return;
    setBusy(true);
    try {
      if (a === "remove") await del(`/api/tasks/${task.id}`);
      else await post(`/api/tasks/${task.id}/${a}`);
      onChanged();
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(false);
    }
  };
  const when = whenLine(task, Date.now(), fmtDateTime);
  const running = !TERMINAL.has(task.state) && task.progress > 0;
  return (
    <li className="task-row">
      <div className="task-main">
        <button className="link-btn task-title" onClick={onOpen}>{task.title}</button>
        <div className="task-meta">
          <Status level={stateLevel(task.state)}>{task.state_label}</Status>
          <span className="muted">{task.kind_label} · {humanize(task.queue)} queue{task.origin !== "user" ? ` · from ${humanize(task.origin)}` : ""}</span>
          {task.recurrence && <span className="badge">repeats {task.recurrence}</span>}
        </div>
        {task.state === "awaiting-approval" && task.approval_reason && <p className="task-note warn">{task.approval_reason}</p>}
        {task.message && task.state !== "awaiting-approval" && <p className="task-note">{task.message}</p>}
        {task.last_error && !["completed", "flagged"].includes(task.state) && <p className="task-note bad">{task.last_error}</p>}
        {when && <p className="task-note muted"><Icon name="clock" size={13} /> {when}</p>}
      </div>
      <div className="task-side">
        {running && (
          <div className="progress" title={`${Math.round(task.progress * 100)}%`} aria-label={`${Math.round(task.progress * 100)}% done`}>
            <span style={{ width: `${Math.round(task.progress * 100)}%` }} />
          </div>
        )}
        <div className="row">
          {taskActions(task).map((a) => (
            <button key={a} className={"btn btn-sm" + (a === "approve" ? " btn-primary" : a === "remove" || a === "cancel" ? " btn-ghost" : "")}
              disabled={busy} onClick={() => act(a)}>
              {ACTION_LABEL[a]}
            </button>
          ))}
        </div>
      </div>
    </li>
  );
}

function TaskDetail({ id, onClose, onChanged }: { id: string; onClose: () => void; onChanged: () => void }) {
  const d = useApi<any>(`/api/tasks/${encodeURIComponent(id)}`);
  useServerEvents(["task.updated"], () => d.reload(), 900);
  const t = d.data?.task;
  return (
    <Modal title={t?.title ?? "Research task"} onClose={onClose} wide>
      <ErrorBox error={d.error} retry={d.reload} />
      {!t ? <Spinner /> : (
        <div className="stack">
          <div className="task-meta">
            <Status level={stateLevel(t.state)}>{t.state_label}</Status>
            <span className="muted">{t.kind_label} · {humanize(t.queue)} queue · created {fmtWhen(t.created)}</span>
          </div>
          {t.request !== t.title && <p>{t.request}</p>}
          <div className="kv-list">
            {t.level && <div><span>Level</span><span>{humanize(t.level)}</span></div>}
            <div><span>Privacy</span><span>{humanize(t.privacy)}</span></div>
            <div><span>Attempts</span><span>{t.attempts} of {t.max_attempts}{t.interruptions ? ` · interrupted ${t.interruptions}×` : ""}</span></div>
            {usageLines(t).length > 0 && <div><span>Used</span><span>{usageLines(t).join(" · ")}</span></div>}
            {t.budget?.local_only && <div><span>Models</span><span>Local models only (zero-cost mode)</span></div>}
            {t.note && <div><span>Report</span><Link to={`/notes/${encodeURIComponent(t.note.id)}`} onClick={onClose}>{t.note.title}</Link></div>}
            {t.conversation_id && <div><span>Conversation</span><Link to={`/chat/${encodeURIComponent(t.conversation_id)}`} onClick={onClose}>Read the answer</Link></div>}
          </div>
          {(t.children ?? []).length > 0 && (
            <div>
              <h3>Sub-tasks</h3>
              <ul className="list">
                {t.children.map((c: any) => (
                  <li key={c.id} className="list-row">
                    <Status level={stateLevel(c.state)}>{c.state_label}</Status>
                    <span className="list-title">{c.title}</span>
                    {c.note_id && <Link to={`/notes/${encodeURIComponent(c.note_id)}`} onClick={onClose} className="list-meta">note</Link>}
                  </li>
                ))}
              </ul>
            </div>
          )}
          <div>
            <h3>History</h3>
            <ol className="task-events">
              {(t.events ?? []).map((e: any) => (
                <li key={e.id}>
                  <span className="muted">{fmtDateTime(e.ts)}</span> {e.state ? <strong>{humanize(e.state)}</strong> : null} {e.message}
                </li>
              ))}
            </ol>
          </div>
          <div className="row">
            {taskActions(t).filter((a) => a !== "remove").map((a) => (
              <button key={a} className={"btn btn-sm" + (a === "approve" ? " btn-primary" : "")} onClick={async () => {
                try {
                  await post(`/api/tasks/${t.id}/${a}`);
                  d.reload();
                  onChanged();
                } catch (e) {
                  toast(errorText(e), "error");
                }
              }}>{ACTION_LABEL[a]}</button>
            ))}
          </div>
        </div>
      )}
    </Modal>
  );
}

function StatusCard({ status }: { status: ApiState<any> }) {
  const s = status.data;
  if (status.error) return <Card title="Scheduler"><ErrorBox error={status.error} retry={status.reload} /></Card>;
  if (!s) return <Card title="Scheduler"><Spinner /></Card>;
  const today = s.today ?? {};
  const lim = s.limits ?? {};
  return (
    <Card title="Scheduler" kicker={s.enabled ? (s.scheduler === "running" ? "Running on this computer" : "Not running") : "Turned off in Settings"}>
      <ul className="list">
        {Object.entries(s.queues ?? {}).map(([k, q]: [string, any]) => (
          <li key={k} className="queue-gate">
            <div className="list-row">
              <Status level={q.gate?.ok ? "good" : "neutral"}>{q.gate?.ok ? "May run" : "Waiting"}</Status>
              <span className="list-title">{q.label}</span>
            </div>
            {(q.gate?.reasons ?? []).filter((r: any) => !r.ok || !q.gate.ok).map((r: any) => (
              <p key={r.check} className="task-note muted">{humanize(r.check)}: {r.detail}</p>
            ))}
          </li>
        ))}
      </ul>
      <div className="kv-list small-kv">
        <div><span>Outside requests today</span><span>{today.requests ?? 0} of {lim.max_requests_per_day ?? "?"}</span></div>
        <div><span>Tasks finished today</span><span>{today.tasks_finished ?? 0}</span></div>
        <div><span>Notes written today</span><span>{today.notes_created ?? 0} of {lim.max_new_notes_per_day ?? "?"}</span></div>
        <div><span>Tasks SYNAPSE proposed today</span><span>{today.tasks_proposed ?? 0} of {lim.max_auto_tasks_per_day ?? "?"}</span></div>
        <div><span>Models</span><span>{lim.local_models_only ? "Local only" : "Local, or Claude where allowed"}</span></div>
      </div>
      {s.scheduler !== "running" && s.enabled && (
        <p className="task-note muted">The scheduler runs inside the SYNAPSE server (<code>synapse start</code>); tasks wait until it is running.</p>
      )}
    </Card>
  );
}

function GapsCard({ gaps, onChanged }: { gaps: ApiState<any>; onChanged: () => void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const act = async (id: string, research: boolean) => {
    setBusy(id);
    try {
      if (research) {
        const out = await post(`/api/gaps/${id}/research`);
        toast(`Queued: “${out.task?.title ?? "research"}”.`, "good");
      } else await post(`/api/gaps/${id}`, { status: "dismissed" });
      onChanged();
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(null);
    }
  };
  const items: any[] = gaps.data?.gaps ?? [];
  return (
    <Card title="Knowledge gaps" kicker="Found while answering and researching">
      <ErrorBox error={gaps.error} retry={gaps.reload} />
      {gaps.data && !items.length && <p className="muted">No open gaps.</p>}
      <ul className="list">
        {items.map((g) => (
          <li key={g.id} className="gap-row">
            <div className="gap-topic">{g.topic}</div>
            <div className="muted small">
              {g.kind === "vault-gap" ? "Not in your knowledge base" : g.kind === "literature-gap" ? "Little evidence found" : "Open question"}
              {g.mentions > 1 ? ` · came up ${g.mentions} times` : ""}
            </div>
            <div className="row">
              <button className="btn btn-sm" disabled={busy === g.id} onClick={() => act(g.id, true)}>Research this</button>
              <button className="btn btn-sm btn-ghost" disabled={busy === g.id} onClick={() => act(g.id, false)}>Dismiss</button>
            </div>
          </li>
        ))}
      </ul>
    </Card>
  );
}
