import { useState } from "react";
import { StatTile } from "../components/Charts";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorBox, Spinner, Status, toast } from "../components/ui";
import { errorText, post } from "../lib/api";
import { fmtNum } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link, navigate } from "../lib/router";

/*
 * GENESIS: the curricula and how much of each the vault covers. Every number is measured by the server from the
 * vault's notes (see synapse_os/genesis/coverage.py); none is estimated here. Coverage counts notes, not understanding.
 */

type Totals = { concepts: number; acquired: number; indexed: number; synthesized: number; verified: number; connected: number; review: number };
type Level = { key: string; label: string };
type DisciplineSummary = {
  id: string; title: string; summary: string; totals: Totals; by_level: Record<string, Totals>; units: number;
  units_covered: number;
};
type Summary = {
  measured: string; states: Record<string, string>; levels: Level[]; disciplines: DisciplineSummary[]; totals: Totals;
  links: { total: number; both_acquired: number; linked: number }; note: string; covered_share: number;
};
type Concept = {
  name: string; note_id: string | null; note_title?: string; acquired: boolean; indexed: boolean; synthesized: boolean;
  verified: boolean; connected: boolean; review: boolean; words?: number;
  claims?: { claims: number; verified: number; contradicted: number; unchecked: number };
};
type Unit = {
  id: string; title: string; level: string; level_label: string; area: string; equations: string[]; open: string[];
  requires_units: { id: string; title: string; discipline: string }[]; concepts: Concept[]; totals: Totals; covered: boolean;
};
type CurriculumLink = {
  from: string; rel: string; to: string; why: string; from_note: string | null; to_note: string | null;
  both_acquired: boolean; linked: boolean; disciplines: string[];
};
type Discipline = DisciplineSummary & {
  references: { title: string; publisher?: string }[]; unit_list: Unit[]; links: CurriculumLink[];
};

const LEVELS: [string, string][] = [
  ["introductory", "Introductory"],
  ["undergraduate", "Undergraduate"],
  ["advanced-undergraduate", "Advanced undergraduate"],
  ["graduate", "Graduate"],
  ["research", "Research"],
];

const pct = (part: number, whole: number) => (whole ? Math.round((100 * part) / whole) : 0);

function totalsLine(t: Totals): string {
  return `${t.acquired} of ${t.concepts} concepts have a note; ${t.synthesized} explained, ${t.verified} with verified claims, ` +
    `${t.connected} connected, ${t.review} awaiting review`;
}

async function learn(body: Record<string, string>) {
  try {
    const out = await post("/api/genesis/learn", { ...body, when: "tonight" });
    toast(out.duplicate ? `Already in the research queue: “${out.task.title}”.` : `Queued for tonight: “${out.task.title}”.`,
      out.duplicate ? "info" : "good", { label: "Open the queue", run: () => navigate("/research") });
  } catch (e) {
    toast(errorText(e), "error");
  }
}

export function Curricula({ offline }: { offline: boolean }) {
  const data = useApi<Summary>(offline ? null : "/api/genesis");
  const growth = useApi<{ days: { day: string; acquired: number; total: number }[] }>(offline ? null : "/api/genesis/growth?days=90");
  if (offline) {
    return (
      <div className="page">
        <Empty icon="offline" title="Curricula need your computer">Coverage is measured from your vault on the computer running SYNAPSE.</Empty>
      </div>
    );
  }
  const s = data.data;
  const days = growth.data?.days ?? [];
  const last30 = days.slice(-30).reduce((n, d) => n + d.acquired, 0);
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <div className="kicker">GENESIS</div>
          <h1>Curricula</h1>
          <p className="muted">
            Structured outlines of {s ? s.disciplines.length : "the"} disciplines, from introductory foundations to research
            level, with how much of each your notes cover. {s?.note}
          </p>
        </div>
      </header>
      <ErrorBox error={data.error} retry={data.reload} />
      {data.loading && !s && <Spinner label="Measuring coverage…" />}
      {s && (
        <>
          <Card>
            <div className="kpis">
              <StatTile label="Curriculum concepts" value={s.totals.concepts} sub={`in ${s.disciplines.length} disciplines`} />
              <StatTile label="With a note" value={s.totals.acquired} sub={`${pct(s.totals.acquired, s.totals.concepts)}% · ${fmtNum(last30)} in the last 30 days`}
                spark={days.length > 1 ? days.map((d) => d.total) : undefined}
                sparkLabel={`Curriculum concepts with a note, last ${days.length} days: from ${days[0]?.total ?? 0} to ${days[days.length - 1]?.total ?? 0}`} />
              <StatTile label="Explained" value={s.totals.synthesized} sub="notes of 80 words or more" />
              <StatTile label="Claims verified" value={s.totals.verified} sub="and none contradicted" />
              <StatTile label="Connected" value={s.totals.connected} sub="linked to another note" />
              <StatTile label="Awaiting review" value={s.totals.review} sub="items, links or claims to check" />
            </div>
          </Card>
          <Card title="Coverage by level" kicker="Concepts with a note, of those in the curriculum">
            <div className="table-scroll">
              <table className="data-table coverage-table">
                <thead>
                  <tr>
                    <th scope="col">Discipline</th>
                    {LEVELS.map(([key, label]) => <th key={key} scope="col" className="num lvl">{label}</th>)}
                    <th scope="col" className="num">All levels</th>
                    <th scope="col" className="num" title={`A unit counts as covered when ${Math.round(s.covered_share * 100)}% of its concepts have a note that explains them`}>Units covered</th>
                  </tr>
                </thead>
                <tbody>
                  {s.disciplines.map((d) => (
                    <tr key={d.id}>
                      <th scope="row"><Link to={`/curricula/${d.id}`}>{d.title}</Link></th>
                      {LEVELS.map(([key, label]) => {
                        const t = d.by_level[key];
                        if (!t || !t.concepts) return <td key={key} className="num muted lvl">–</td>;
                        return <CoverageCell key={key} t={t} title={`${d.title}, ${label.toLowerCase()}: ${totalsLine(t)}`} className="lvl" />;
                      })}
                      <CoverageCell t={d.totals} title={`${d.title}, all levels: ${totalsLine(d.totals)}`} />
                      <td className="num">{d.units_covered} of {d.units}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="muted small">
              Cross-disciplinary links in the curricula: {s.links.total}; both ends have a note for {s.links.both_acquired}, and
              your vault links {s.links.linked} of them. Measured {s.measured.slice(0, 16).replace("T", " ")} UTC.
            </p>
          </Card>
        </>
      )}
    </div>
  );
}

function CoverageCell({ t, title, className = "" }: { t: Totals; title: string; className?: string }) {
  return (
    <td className={`num ${className}`} title={title}>
      <span className="cov-count">{t.acquired}/{t.concepts}</span>
      <span className="cov-meter" aria-hidden="true"><span style={{ width: `${pct(t.acquired, t.concepts)}%` }} /></span>
    </td>
  );
}

function ConceptChip({ c }: { c: Concept }) {
  const facts = c.acquired
    ? [
        "has a note",
        c.synthesized ? "explained" : `not yet explained (${c.words ?? 0} words)`,
        c.claims?.claims ? `${c.claims.verified} of ${c.claims.claims} claims verified${c.claims.contradicted ? `, ${c.claims.contradicted} contradicted` : ""}` : "no claims recorded",
        c.connected ? "linked to other notes" : "not linked",
        ...(c.review ? ["awaiting review"] : []),
      ]
    : ["no note yet"];
  const marks = c.acquired ? [c.synthesized && "explained", c.verified && "verified", c.review && "to review"].filter(Boolean) : [];
  const body = (
    <>
      {c.acquired && <Icon name="check" size={12} />}
      {c.name}
      {marks.length > 0 && <span className="chip-note">{marks.join(" · ")}</span>}
    </>
  );
  const title = `${c.name}: ${facts.join("; ")}`;
  return c.acquired && c.note_id ? (
    <Link to={`/notes/${encodeURIComponent(c.note_id)}`} className="chip concept-chip have" title={title}>{body}</Link>
  ) : (
    <span className="chip concept-chip" title={title}>{body}</span>
  );
}

function UnitCard({ u }: { u: Unit }) {
  const [busy, setBusy] = useState(false);
  return (
    <div className="unit-card">
      <div className="unit-head">
        <div>
          <div className="unit-title">{u.title}</div>
          <div className="muted small">{u.area}{u.requires_units.length > 0 && <> · builds on {u.requires_units.map((r) => r.title).join(", ")}</>}</div>
        </div>
        <div className="unit-actions">
          {u.covered && <Status level="good">Covered by your notes</Status>}
          <button className="btn btn-sm" disabled={busy} onClick={async () => { setBusy(true); await learn({ unit: u.id }); setBusy(false); }}>
            <Icon name="beaker" size={14} /> Learn this unit
          </button>
        </div>
      </div>
      <div className="chips">{u.concepts.map((c) => <ConceptChip key={c.name} c={c} />)}</div>
      <div className="muted small">{totalsLine(u.totals)}.</div>
      {(u.equations.length > 0 || u.open.length > 0) && (
        <details className="unit-more">
          <summary>{[u.equations.length && `${u.equations.length} equation(s)`, u.open.length && `${u.open.length} open question(s) named by the curriculum`].filter(Boolean).join(" · ")}</summary>
          {u.equations.length > 0 && <ul className="equations">{u.equations.map((e) => <li key={e}><code>{e}</code></li>)}</ul>}
          {u.open.length > 0 && <ul>{u.open.map((q) => <li key={q}>{q}</li>)}</ul>}
        </details>
      )}
    </div>
  );
}

const REL_LABEL: Record<string, string> = {
  prerequisite_for: "is a prerequisite for", relevant_to: "is relevant to", application_of: "is an application of",
  analogous_to: "is analogous to",
};

export function CurriculumView({ id, offline }: { id: string; offline: boolean }) {
  const d = useApi<Discipline>(offline ? null : `/api/genesis/${encodeURIComponent(id)}`);
  const [busy, setBusy] = useState<string | null>(null);
  if (offline) return <div className="page"><Empty icon="offline" title="Curricula need your computer" /></div>;
  const c = d.data;
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <div className="kicker"><Link to="/curricula">Curricula</Link> · GENESIS</div>
          <h1>{c?.title ?? "Curriculum"}</h1>
          {c && <p className="muted">{c.summary}</p>}
        </div>
      </header>
      <ErrorBox error={d.error} retry={d.reload} />
      {d.loading && !c && <Spinner label="Measuring coverage…" />}
      {c && (
        <>
          <Card>
            <div className="kpis">
              <StatTile label="Concepts" value={c.totals.concepts} sub={`${c.units} units`} />
              <StatTile label="With a note" value={c.totals.acquired} sub={`${pct(c.totals.acquired, c.totals.concepts)}%`} />
              <StatTile label="Explained" value={c.totals.synthesized} />
              <StatTile label="Claims verified" value={c.totals.verified} />
              <StatTile label="Connected" value={c.totals.connected} />
              <StatTile label="Units covered" value={c.units_covered} sub={`of ${c.units}`} />
            </div>
          </Card>
          {LEVELS.map(([key, label]) => {
            const units = c.unit_list.filter((u) => u.level === key);
            if (!units.length) return null;
            const t = c.by_level[key];
            return (
              <Card key={key} title={label} kicker={t ? `${t.acquired} of ${t.concepts} concepts have a note` : undefined}
                actions={
                  <button className="btn btn-sm" disabled={busy === key}
                    onClick={async () => { setBusy(key); await learn({ discipline: c.id, level: key }); setBusy(null); }}>
                    <Icon name="beaker" size={14} /> Learn this level
                  </button>
                }>
                <div className="unit-list">{units.map((u) => <UnitCard key={u.id} u={u} />)}</div>
              </Card>
            );
          })}
          {c.links.length > 0 && (
            <Card title="Connections to other disciplines" kicker="From the curriculum; none of them is read as a cause">
              <ul className="list">
                {c.links.map((lk) => (
                  <li key={`${lk.from}-${lk.to}`} className="curriculum-link">
                    <div><strong>{lk.from}</strong> {REL_LABEL[lk.rel] ?? lk.rel.replace(/_/g, " ")} <strong>{lk.to}</strong></div>
                    <div className="muted small">{lk.why}</div>
                    <div>
                      {lk.linked ? <Status level="good">Linked in your vault</Status>
                        : lk.both_acquired ? <Status level="neutral">Both have notes, not linked yet</Status>
                          : <Status level="neutral">Not yet in your vault</Status>}
                    </div>
                  </li>
                ))}
              </ul>
            </Card>
          )}
          {c.references.length > 0 && (
            <Card title="Outline based on">
              <ul>{c.references.map((r) => <li key={r.title}>{r.title}{r.publisher ? ` — ${r.publisher}` : ""}</li>)}</ul>
              <p className="muted small">These works shaped the outline. SYNAPSE has not read them unless they are in your vault.</p>
            </Card>
          )}
        </>
      )}
    </div>
  );
}
