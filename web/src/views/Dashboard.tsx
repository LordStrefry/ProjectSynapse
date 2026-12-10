import { useMemo, useState } from "react";
import type { Device } from "../App";
import { LineChart, RankedBars, StatTile } from "../components/Charts";
import { Icon, type IconName } from "../components/Icon";
import { NeuralBackdrop } from "../components/NeuralBackdrop";
import { Card, Empty, ErrorBox, Spinner, Status, TypeBadge, toast } from "../components/ui";
import { errorText, post } from "../lib/api";
import { useServerEvents } from "../lib/events";
import { fmtBytes, fmtNum, fmtWhen, humanize, plural } from "../lib/format";
import { useApi, useStored } from "../lib/hooks";
import { Link, navigate } from "../lib/router";

interface Module {
  key: string;
  title: string;
  span: "full" | "wide" | "narrow" | "half";
}

const MODULES: Module[] = [
  { key: "kpis", title: "Knowledge at a glance", span: "full" },
  { key: "growth", title: "Knowledge growth", span: "wide" },
  { key: "discoveries", title: "Recommended discoveries", span: "narrow" },
  { key: "recent", title: "Recently acquired knowledge", span: "half" },
  { key: "research", title: "Research sessions", span: "half" },
  { key: "domains", title: "Top domains", span: "half" },
  { key: "claims", title: "Claims by verification status", span: "half" },
  { key: "documents", title: "Recent documents", span: "half" },
  { key: "intelligence", title: "Intelligence", span: "half" },
  { key: "system", title: "System status", span: "full" },
];

interface Layout {
  order: string[];
  hidden: string[];
}

function greeting(): string {
  const h = new Date().getHours();
  return h < 5 ? "Working late" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

export function Dashboard({ offline, device, onNewNote }: { offline: boolean; device: Device | null; onNewNote: (t?: string) => void }) {
  const status = useApi<any>(offline ? null : "/api/status");
  const activity = useApi<any>(offline ? null : "/api/activity?limit=8");
  const timeline = useApi<any>(offline ? null : "/api/graph/timeline?bucket=week");
  const discoveries = useApi<any>(offline ? null : "/api/discoveries?limit=4");
  const docs = useApi<any>(offline ? null : "/api/ingest?limit=5");
  const sample = useApi<any>(offline ? null : "/api/graph/subgraph?limit=70");
  const [layout, setLayout] = useStored<Layout>("dashboard", { order: MODULES.map((m) => m.key), hidden: [] });
  const [editing, setEditing] = useState(false);
  const [q, setQ] = useState("");

  useServerEvents(["note.added", "note.updated", "note.removed", "index", "job.updated", "ingest.done", "review.added", "review.resolved"], () => {
    status.reload();
    activity.reload();
    timeline.reload();
    docs.reload();
  }, 1200);
  useServerEvents(["discoveries.updated"], () => discoveries.reload());

  const order = useMemo(() => {
    const known = layout.order.filter((k) => MODULES.some((m) => m.key === k));
    return [...known, ...MODULES.map((m) => m.key).filter((k) => !known.includes(k))];
  }, [layout.order]);

  const move = (key: string, dir: -1 | 1) => {
    const o = [...order];
    const i = o.indexOf(key);
    const j = i + dir;
    if (j < 0 || j >= o.length) return;
    [o[i], o[j]] = [o[j], o[i]];
    setLayout({ ...layout, order: o });
  };
  const toggle = (key: string) =>
    setLayout({ ...layout, hidden: layout.hidden.includes(key) ? layout.hidden.filter((k) => k !== key) : [...layout.hidden, key] });

  const field = useMemo(() => {
    const nodes = sample.data?.nodes ?? [];
    if (nodes.length < 3) return null;
    const idx = new Map<string, number>(nodes.map((n: any, i: number) => [n.id, i]));
    const links = (sample.data?.edges ?? [])
      .map((e: any) => [idx.get(e.source), idx.get(e.target)])
      .filter((p: any[]) => p[0] !== undefined && p[1] !== undefined) as [number, number][];
    return { nodes: nodes.map((n: any) => ({ color: n.color, r: 1.4 + Math.min(3, Math.sqrt(n.degree || 0)) })), links };
  }, [sample.data]);

  const s = status.data;
  const k = s?.knowledge;
  const engine = s?.intelligence?.best?.standard as string | undefined;

  const render = (key: string) => {
    switch (key) {
      case "kpis":
        return <Kpis k={k} />;
      case "growth":
        return (
          <LineChart
            label="Total notes in your knowledge base, by week"
            yLabel="notes"
            points={(timeline.data?.series ?? []).slice(-26).map((r: any) => ({ x: r.period, y: r.total, detail: `+${fmtNum(r.added)} that week` }))}
          />
        );
      case "discoveries":
        return <DiscoveryList data={discoveries.data} reload={discoveries.reload} offline={offline} />;
      case "recent":
        return <RecentNotes notes={activity.data?.recent_notes ?? []} />;
      case "research":
        return <ResearchList sessions={activity.data?.research_sessions ?? []} />;
      case "domains":
        return (
          <RankedBars
            unit="notes"
            bars={(k?.top_domains ?? []).slice(0, 8).map((d: any) => ({
              key: d.domain,
              label: d.label ?? humanize(d.domain),
              value: d.n,
              onClick: () => navigate(`/notes?domain=${encodeURIComponent(d.domain)}`),
            }))}
          />
        );
      case "claims":
        return <ClaimBars byStatus={k?.claims_by_status ?? {}} />;
      case "documents":
        return <RecentDocs files={docs.data?.files ?? []} />;
      case "intelligence":
        return <Intelligence s={s} />;
      case "system":
        return <SystemStatus s={s} device={device} />;
    }
    return null;
  };

  return (
    <div className="page dashboard">
      <section className="hero">
        {field && <NeuralBackdrop nodes={field.nodes} links={field.links} className="hero-field" />}
        <div className="hero-inner">
          <div className="kicker">Command center</div>
          <h1>{greeting()}.</h1>
          <form
            className="hero-ask"
            onSubmit={(e) => {
              e.preventDefault();
              if (q.trim()) navigate(`/chat?q=${encodeURIComponent(q.trim())}`);
            }}
          >
            <Icon name="spark" />
            <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Ask SYNAPSE anything: it starts from what you already know" aria-label="Ask a question" />
            <button className="btn btn-primary" disabled={!q.trim()}>
              {offline ? "Queue" : "Ask"}
            </button>
          </form>
          <div className="hero-meta">
            {engine && (
              <span className="engine" title="Which engine answers standard questions right now">
                <Icon name="cpu" size={14} /> Answers by: {engine}
              </span>
            )}
            {s?.cost?.zero_cost_mode && <Status level="good">Zero-cost mode on</Status>}
            <span className="hero-actions">
              <button className="btn btn-sm" onClick={() => onNewNote()}>
                <Icon name="plus" size={14} /> New note
              </button>
              <Link className="btn btn-sm" to="/ingest">
                <Icon name="upload" size={14} /> Add document
              </Link>
              <Link className="btn btn-sm" to="/graph">
                <Icon name="graph" size={14} /> Graph
              </Link>
              <button className={"btn btn-sm btn-ghost" + (editing ? " active" : "")} onClick={() => setEditing(!editing)} aria-pressed={editing}>
                <Icon name="layers" size={14} /> {editing ? "Done" : "Customize"}
              </button>
            </span>
          </div>
        </div>
      </section>

      {offline && (
        <Card title="Offline">
          <p className="muted">
            Live statistics come from the SYNAPSE server on your computer. Browse your offline copies in <Link to="/notes">Notes</Link>, or
            write a question in <Link to="/chat">Ask</Link>: it will be answered when the computer is reachable.
          </p>
        </Card>
      )}
      {!offline && <ErrorBox error={status.error} retry={status.reload} />}
      {!offline && !s && status.loading && <Spinner label="Loading your knowledge base…" />}

      {!offline && s && (
        <div className="grid">
          {order
            .filter((key) => editing || !layout.hidden.includes(key))
            .map((key) => {
              const m = MODULES.find((x) => x.key === key)!;
              const hidden = layout.hidden.includes(key);
              return (
                <Card
                  key={key}
                  className={`span-${m.span}${hidden ? " is-hidden" : ""}`}
                  title={m.title}
                  actions={
                    editing ? (
                      <span className="module-tools">
                        <button className="btn btn-icon btn-ghost" onClick={() => move(key, -1)} aria-label={`Move ${m.title} earlier`}>
                          <Icon name="chevronLeft" />
                        </button>
                        <button className="btn btn-icon btn-ghost" onClick={() => move(key, 1)} aria-label={`Move ${m.title} later`}>
                          <Icon name="chevronRight" />
                        </button>
                        <button className="btn btn-sm" onClick={() => toggle(key)}>
                          {hidden ? "Show" : "Hide"}
                        </button>
                      </span>
                    ) : key === "discoveries" ? (
                      <Link to="/discover" className="link-btn">
                        All
                      </Link>
                    ) : key === "recent" ? (
                      <Link to="/notes" className="link-btn">
                        Browse
                      </Link>
                    ) : undefined
                  }
                >
                  {hidden ? <p className="muted">Hidden. Click Show to bring it back.</p> : render(key)}
                </Card>
              );
            })}
        </div>
      )}
    </div>
  );
}

function Kpis({ k }: { k: any }) {
  if (!k) return null;
  const types = k.notes_by_type ?? {};
  const knowledge = Object.entries(types).reduce((a, [t, n]) => a + (t === "system" ? 0 : Number(n)), 0);
  const weeks = (k.notes_per_week ?? []).slice(-12).map((w: any) => w.n);
  const claims = k.claims_by_status ?? {};
  const checked = (claims.verified ?? 0) + (claims.supported ?? 0) + (claims.established ?? 0);
  return (
    <div className="kpis">
      <StatTile label="Notes" value={knowledge} spark={weeks} sparkLabel={`Notes added per week, last ${weeks.length} weeks: ${weeks.join(", ")}`}
        sub={k.notes_per_week?.length ? `${fmtNum(k.notes_per_week.at(-1).n)} this week` : undefined} />
      <StatTile label="Sources" value={k.sources} sub={`${fmtNum(k.documents)} documents`} />
      <StatTile label="Claims" value={k.claims} sub={`${fmtNum(checked)} verified or supported`} />
      <StatTile label="Relationships" value={k.relations} sub={k.proposed_relations ? `${fmtNum(k.proposed_relations)} awaiting review` : "typed links"} />
      <StatTile label="Conversations" value={k.conversations} sub={`${fmtNum(k.research_sessions)} research sessions`} />
      <StatTile label="Open questions" value={k.open_questions} sub={`${fmtNum(Object.values(k.review_open ?? {}).reduce((a: number, b: any) => a + Number(b), 0))} in review queue`} />
    </div>
  );
}

const CLAIM_LEVEL: Record<string, "good" | "warning" | "serious" | "critical" | "neutral"> = {
  verified: "good", supported: "good", established: "good", "ai-generated": "warning", preliminary: "warning",
  disputed: "serious", contradicted: "critical", refuted: "critical", outdated: "neutral",
};

function ClaimBars({ byStatus }: { byStatus: Record<string, number> }) {
  const rows = Object.entries(byStatus).sort((a, b) => b[1] - a[1]);
  if (!rows.length) return <div className="chart-empty">No claims yet. Claims are extracted from answers and papers.</div>;
  return (
    <>
      <RankedBars bars={rows.map(([st, n]) => ({ key: st, label: humanize(st), value: n }))} unit="claims" />
      <div className="legend-line">
        {rows.map(([st]) => (
          <Status key={st} level={CLAIM_LEVEL[st] ?? "neutral"}>
            {humanize(st)}
          </Status>
        ))}
      </div>
      <p className="hint">AI-generated claims stay unverified until a source or you confirm them.</p>
    </>
  );
}

function RecentNotes({ notes }: { notes: any[] }) {
  if (!notes.length) return <Empty icon="notes" title="Nothing yet">Ask a question or add a document: what you learn appears here.</Empty>;
  return (
    <ul className="list">
      {notes.map((n) => (
        <li key={n.id}>
          <Link to={`/notes/${encodeURIComponent(n.id)}`} className="list-row">
            <TypeBadge type={n.type} />
            <span className="list-title">{n.title}</span>
            <span className="list-meta">{fmtWhen(n.updated)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function ResearchList({ sessions }: { sessions: any[] }) {
  if (!sessions.length)
    return (
      <Empty icon="beaker" title="No research yet">
        Ask a question with research on, or approve a discovery, and SYNAPSE will search scholarly sources.
      </Empty>
    );
  return (
    <ul className="list">
      {sessions.map((r) => (
        <li key={r.id}>
          <Link to={r.conversation_id ? `/chat/${encodeURIComponent(r.conversation_id)}` : r.note_id ? `/notes/${r.note_id}` : "/chat"} className="list-row">
            <Icon name="beaker" size={15} />
            <span className="list-title">{r.question}</span>
            <span className="list-meta">{humanize(r.mode)} · {fmtWhen(r.created)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function RecentDocs({ files }: { files: any[] }) {
  if (!files.length) return <Empty icon="upload" title="No documents yet">Add papers, PDFs, spreadsheets or web pages in <Link to="/ingest">Add documents</Link>.</Empty>;
  return (
    <ul className="list">
      {files.map((f) => (
        <li key={f.id}>
          <Link to={f.note_id ? `/notes/${encodeURIComponent(f.note_id)}` : "/ingest"} className="list-row">
            <Icon name="notes" size={15} />
            <span className="list-title">{f.title || f.filename || f.source}</span>
            <span className="list-meta">{f.size ? fmtBytes(f.size) + " · " : ""}{fmtWhen(f.created ?? f.ingested)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

export function DiscoveryList({ data, reload, offline }: { data: any; reload: () => void; offline: boolean }) {
  const [busy, setBusy] = useState<string | null>(null);
  const items: any[] = data?.items ?? [];
  if (!items.length)
    return (
      <Empty icon="discover" title="No suggestions right now">
        SYNAPSE suggests connections, gaps and claims to check from your own notes, locally. <Link to="/discover">Refresh</Link>
      </Empty>
    );
  const act = async (id: string, what: "approve" | "dismiss") => {
    setBusy(id);
    try {
      if (what === "approve") {
        await post(`/api/discoveries/${id}/approve`, { research: true, mode: "standard" });
        toast("Research approved and started. The answer will appear in your conversations.", "good");
      } else {
        await post(`/api/discoveries/${id}/dismiss`, {});
      }
      reload();
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(null);
    }
  };
  return (
    <ul className="disc-list">
      {items.map((d) => (
        <li key={d.id} className="disc">
          <div className="disc-kind">{d.kind_label ?? humanize(d.kind)}</div>
          <div className="disc-title">{d.title}</div>
          {d.description && <div className="disc-desc">{d.description}</div>}
          <div className="disc-actions">
            <button className="btn btn-sm btn-primary" disabled={offline || busy === d.id} onClick={() => act(d.id, "approve")}
              title="Authorise external research on this question">
              <Icon name="beaker" size={14} /> Research
            </button>
            <button className="btn btn-sm btn-ghost" disabled={offline || busy === d.id} onClick={() => act(d.id, "dismiss")}>
              Dismiss
            </button>
          </div>
        </li>
      ))}
    </ul>
  );
}

function Intelligence({ s }: { s: any }) {
  const providers: any[] = s?.intelligence?.providers ?? [];
  const sources: any[] = s?.research_sources ?? [];
  const ready = sources.filter((x) => x.enabled && x.available).length;
  return (
    <div className="stack">
      <ul className="prov-list">
        {providers.map((p) => (
          <li key={p.name}>
            <div className="prov-head">
              <span className="prov-name">{p.label}</span>
              {p.available ? <Status level="good">Ready</Status> : <Status level="neutral">{p.enabled ? "Unavailable" : "Off"}</Status>}
            </div>
            <div className="prov-detail">
              {p.detail}
              {p.metered && <span className="badge badge-warn">metered: never used without your approval</span>}
              {p.external && !p.metered && <span className="badge">external</span>}
              {p.local && <span className="badge">on this computer</span>}
            </div>
          </li>
        ))}
      </ul>
      <div className="kv">
        <span>Research sources</span>
        <span>
          {ready} of {sources.length} ready
        </span>
      </div>
      <p className="hint">
        Zero-cost mode {s?.cost?.zero_cost_mode ? "is on: SYNAPSE never uses a billable service." : "is off."} Each answer names the engine that wrote it.
      </p>
    </div>
  );
}

function SystemStatus({ s, device }: { s: any; device: Device | null }) {
  if (!s) return null;
  const rows: [IconName, string, React.ReactNode][] = [
    ["database", "Vault", <>
      <code className="path">{s.vault?.path}</code>{" "}
      {s.vault?.watching ? <Status level="good">Watching for Obsidian edits</Status> : <Status level="warning">Not watching</Status>}
    </>],
    ["search", "Search", <>Keyword index ready{s.search?.neural?.ready ? ` · semantic model ${s.search.neural.model}` : " · semantic search not set up"}</>],
    ["shield", "Backups", s.backup?.enabled ? <>
      {plural(s.backup.snapshots ?? 0, "snapshot")}{s.backup.latest ? ` · latest ${fmtWhen(s.backup.latest.created ?? s.backup.latest)}` : ""}
    </> : <Status level="warning">Automatic backups are off</Status>],
    ["mic", "Voice", s.voice?.enabled ? s.voice?.stt?.message ?? "push-to-talk" : "Off"],
    ["phone", "Devices", <>{plural(s.devices ?? 0, "paired device")}{device ? ` · this is “${device.name}”` : ""}</>],
    ["clock", "Background jobs", s.jobs_running ? `${s.jobs_running} running` : "idle"],
  ];
  return (
    <ul className="sys-list">
      {rows.map(([icon, label, value]) => (
        <li key={label}>
          <Icon name={icon} size={15} />
          <span className="sys-label">{label}</span>
          <span className="sys-value">{value}</span>
        </li>
      ))}
    </ul>
  );
}
