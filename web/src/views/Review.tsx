import { useState, type ReactNode } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, ErrorBox, Spinner, toast } from "../components/ui";
import { errorText, post, qs } from "../lib/api";
import { useServerEvents } from "../lib/events";
import { fmtWhen, humanize } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link } from "../lib/router";

const STATUS = [
  ["open", "Open"],
  ["resolved", "Handled"],
  ["dismissed", "Dismissed"],
] as const;

/**
 * The review center: findings SYNAPSE flagged for a person to look at (contradicting evidence, weak or retracted
 * sources, claims it could not verify, tasks that need approval, missing foundations). Flags wait here instead of
 * interrupting; each decision is carried out by the server and recorded in the note it concerns.
 */
export function Review({ offline }: { offline: boolean }) {
  const [status, setStatus] = useState<string>("open");
  const [category, setCategory] = useState("");
  const [important, setImportant] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const data = useApi<any>(offline ? null : `/api/review${qs({ status, category: category || undefined, severity: important ? "important" : undefined, limit: 300 })}`);
  useServerEvents(["review.added", "review.resolved"], () => data.reload(), 800);

  const act = async (item: any, action: string) => {
    setBusy(item.id);
    try {
      const out = await post(`/api/review/${item.id}`, { action });
      const label = String(item.actions?.[action] ?? "Done");
      toast(out?.result?.task?.title ? `${label}: “${out.result.task.title}”.` : `${label}.`, "good");
      data.reload();
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(null);
    }
  };
  const snooze = async (item: any) => {
    setBusy(item.id);
    try {
      await post(`/api/review/${item.id}/snooze`, { days: 7 });
      toast("Hidden for a week; it will come back by itself.", "info");
      data.reload();
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(null);
    }
  };

  if (offline) return <div className="page"><Empty icon="offline" title="The review center lives on your computer" /></div>;
  const items: any[] = data.data?.items ?? [];
  const summary = data.data?.summary;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <div className="kicker">Review center</div>
          <h1>Things to check</h1>
          <p className="muted">
            What SYNAPSE flagged instead of interrupting you: contradicting evidence, weak or retracted sources, claims it could not verify,
            missing foundations and tasks that need your approval. The flags come from automated checks, not expert review.
          </p>
        </div>
      </header>

      {summary && (
        <div className="review-summary" role="group" aria-label="Filter by category">
          <button className={"chip chip-btn" + (!category ? " active" : "")} onClick={() => setCategory("")} aria-pressed={!category}>
            All open <span className="muted">{summary.total}</span>
          </button>
          {Object.entries(summary.categories ?? {}).map(([k, c]: [string, any]) => (
            <button key={k} className={"chip chip-btn" + (category === k ? " active" : "")} onClick={() => setCategory(category === k ? "" : k)} aria-pressed={category === k}>
              {c.label} <span className="muted">{c.open}</span>
              {c.important > 0 && <span className="badge badge-warn">{c.important} important</span>}
            </button>
          ))}
          {summary.snoozed > 0 && <span className="muted small">{summary.snoozed} hidden for now</span>}
        </div>
      )}

      <div className="tabs" role="tablist">
        {STATUS.map(([k, label]) => (
          <button key={k} role="tab" aria-selected={status === k} className={status === k ? "active" : ""} onClick={() => setStatus(k)}>
            {label} {data.data?.counts?.[k] ? <span className="badge">{data.data.counts[k]}</span> : null}
          </button>
        ))}
        <label className="field inline push-right">
          <input type="checkbox" checked={important} onChange={(e) => setImportant(e.target.checked)} />
          <span>Important only</span>
        </label>
      </div>

      <ErrorBox error={data.error} retry={data.reload} />
      {data.loading && !items.length && <Spinner />}
      {!data.loading && !items.length && (
        <Empty icon="check" title={status === "open" ? "Nothing waiting for you" : `Nothing ${STATUS.find((s) => s[0] === status)?.[1].toLowerCase()}`} />
      )}

      <div className="review-list">
        {items.map((item) => (
          <Card key={item.id} className={"review-card" + (item.severity === "important" ? " important" : "")}
            kicker={`${item.category_label ?? humanize(item.category)} · ${item.kind_label ?? humanize(item.kind)}`} title={item.title}>
            {item.detail && <p className="review-detail">{item.detail}</p>}
            <ReviewLinks data={item.data ?? {}} />
            <div className="review-meta muted small">
              {item.severity === "important" && <span className="badge badge-warn"><Icon name="alert" size={12} /> important</span>}
              <span>{fmtWhen(item.created)}</span>
              {item.origin && <span>from {humanize(item.origin)}</span>}
              {item.status !== "open" && item.resolution && <span>· {item.resolution}</span>}
            </div>
            {item.status === "open" && (
              <div className="row">
                {Object.entries(item.actions ?? {}).map(([action, label]) => (
                  <button key={action} disabled={busy === item.id} onClick={() => act(item, action)}
                    className={"btn btn-sm" + (action === "accept" ? " btn-primary" : action === "dismiss" ? " btn-ghost" : "")}>
                    {String(label)}
                  </button>
                ))}
                <button className="btn btn-sm btn-ghost" disabled={busy === item.id} onClick={() => snooze(item)}>
                  <Icon name="clock" size={13} /> Later
                </button>
              </div>
            )}
          </Card>
        ))}
      </div>
    </div>
  );
}

/** Links to what an item concerns: the note, the research task, the conversation and the outside source. */
function ReviewLinks({ data }: { data: any }) {
  const links: ReactNode[] = [];
  if (data.note_id)
    links.push(<Link key="note" to={`/notes/${encodeURIComponent(data.note_id)}`}><Icon name="notes" size={13} /> {data.note_title ?? "the note"}</Link>);
  if (data.task_id) links.push(<Link key="task" to="/research"><Icon name="beaker" size={13} /> research task</Link>);
  if (data.conversation_id)
    links.push(<Link key="conv" to={`/chat/${encodeURIComponent(data.conversation_id)}`}><Icon name="chat" size={13} /> conversation</Link>);
  const url = data.url ?? (data.doi ? `https://doi.org/${data.doi}` : null);
  if (url && /^https?:\/\//.test(url))
    links.push(<a key="src" href={url} target="_blank" rel="noopener noreferrer"><Icon name="external" size={13} /> {data.source_title ?? "source"}</a>);
  if (data.quote) links.push(<blockquote key="quote" className="review-quote">“{String(data.quote).slice(0, 400)}”</blockquote>);
  return links.length ? <div className="review-links">{links}</div> : null;
}
