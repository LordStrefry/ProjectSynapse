import { useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorBox, Spinner, toast } from "../components/ui";
import { errorText, post, qs } from "../lib/api";
import { useServerEvents } from "../lib/events";
import { fmtWhen, humanize } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link } from "../lib/router";
import { domainLabel, useLabels } from "../lib/labels";

const TABS = [
  ["new", "Suggested"],
  ["approved", "Approved"],
  ["dismissed", "Dismissed"],
] as const;

export function Discover({ offline }: { offline: boolean }) {
  useLabels();
  const [tab, setTab] = useState<string>("new");
  const [mode, setMode] = useState("standard");
  const [busy, setBusy] = useState<string | null>(null);
  const data = useApi<any>(offline ? null : `/api/discoveries${qs({ status: tab, limit: 100 })}`);
  const modes = useApi<any>(offline ? null : "/api/modes");
  useServerEvents(["discoveries.updated", "job.updated"], () => data.reload(), 800);

  const act = async (id: string, path: string, body: object, done: string) => {
    setBusy(id);
    try {
      await post(`/api/discoveries/${id}/${path}`, body);
      toast(done, "good");
      data.reload();
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(null);
    }
  };

  const refresh = async () => {
    setBusy("refresh");
    try {
      const r = await post("/api/discoveries/refresh", {});
      toast(`${r.created} new suggestion${r.created === 1 ? "" : "s"} from your notes.`, "good");
      data.reload();
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(null);
    }
  };

  if (offline) return <div className="page"><Empty icon="offline" title="Discoveries are computed on your computer" /></div>;
  const items: any[] = data.data?.items ?? [];
  const counts = data.data?.counts ?? {};

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <div className="kicker">Hybrid autonomy</div>
          <h1>Discoveries</h1>
          <p className="muted">
            Connections, gaps, contradictions and claims to check, found by analysing your own notes on your computer. Nothing is researched
            outside until you approve it.
          </p>
        </div>
        <button className="btn" onClick={refresh} disabled={busy === "refresh"}>
          <Icon name="refresh" size={15} /> {busy === "refresh" ? "Analysing…" : "Find new suggestions"}
        </button>
      </header>

      <div className="tabs" role="tablist">
        {TABS.map(([k, label]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "active" : ""} onClick={() => setTab(k)}>
            {label} {counts[k] ? <span className="badge">{counts[k]}</span> : null}
          </button>
        ))}
        <label className="field inline push-right">
          <span>Research mode</span>
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            {(modes.data?.modes ?? [{ key: "standard", label: "Standard Research" }]).map((m: any) => (
              <option key={m.key} value={m.key}>{m.label}</option>
            ))}
          </select>
        </label>
      </div>

      <ErrorBox error={data.error} retry={data.reload} />
      {data.loading && !items.length && <Spinner />}
      {!data.loading && !items.length && (
        <Empty icon="discover" title={tab === "new" ? "No suggestions right now" : `Nothing ${tab}`}>
          {tab === "new" ? "Click “Find new suggestions” after adding knowledge." : null}
        </Empty>
      )}

      <div className="disc-grid">
        {items.map((d) => (
          <Card key={d.id} className="disc-card" kicker={d.kind_label ?? humanize(d.kind)} title={d.title}>
            {d.description && <p>{d.description}</p>}
            {d.question && (
              <p className="disc-q">
                <Icon name="help" size={14} /> {d.question}
              </p>
            )}
            <div className="disc-meta">
              {(d.data?.domains ?? []).map((x: string) => <span key={x} className="badge">{domainLabel(x)}</span>)}
              {d.data?.note_id && <Link to={`/notes/${encodeURIComponent(d.data.note_id)}`}>{d.data.note_title ?? "related note"}</Link>}
              <span className="muted">score {Math.round((d.score ?? 0) * 100)} · {fmtWhen(d.created)}</span>
            </div>
            {d.data?.conversation_id && (
              <Link to={`/chat/${encodeURIComponent(d.data.conversation_id)}`} className="btn btn-sm">
                <Icon name="chat" size={14} /> Read the research
              </Link>
            )}
            {tab === "new" && (
              <div className="row">
                <button className="btn btn-sm btn-primary" disabled={busy === d.id}
                  onClick={() => act(d.id, "approve", { research: true, mode }, "Approved: research has started and will appear in your conversations.")}>
                  <Icon name="beaker" size={14} /> Approve research
                </button>
                <button className="btn btn-sm" disabled={busy === d.id} onClick={() => act(d.id, "approve", { research: false, mode }, "Kept, without outside research.")}>
                  Keep, no research
                </button>
                <button className="btn btn-sm btn-ghost" disabled={busy === d.id} onClick={() => act(d.id, "dismiss", {}, "Dismissed.")}>
                  Dismiss
                </button>
              </div>
            )}
            <div className="feedback" aria-label="Was this suggestion useful?">
              <button className={"btn btn-icon btn-ghost" + (d.feedback === "useful" || d.feedback === true ? " active" : "")}
                onClick={() => act(d.id, "feedback", { useful: true }, "Thanks: similar suggestions will rank higher.")} aria-label="Useful">
                <Icon name="thumbUp" size={15} />
              </button>
              <button className={"btn btn-icon btn-ghost" + (d.feedback === "not useful" || d.feedback === false ? " active" : "")}
                onClick={() => act(d.id, "feedback", { useful: false }, "Noted: similar suggestions will rank lower.")} aria-label="Not useful">
                <Icon name="thumbDown" size={15} />
              </button>
            </div>
          </Card>
        ))}
      </div>

      {(data.data?.interests ?? []).length > 0 && (
        <Card title="What shapes your suggestions" kicker="Learned from your feedback">
          <div className="chips">
            {data.data.interests.map((i: any) => (
              <span key={i.key} className={"chip " + (i.weight < 0 ? "neg" : "")}>
                {humanize(String(i.key).replace(/^[a-z]+:/, ""))} <span className="muted">{i.weight > 0 ? "+" : ""}{Number(i.weight).toFixed(1)}</span>
              </span>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
}
