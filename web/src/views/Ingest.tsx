import { useRef, useState } from "react";
import { Icon } from "../components/Icon";
import { Card, Empty, Status, Toggle, toast } from "../components/ui";
import { api, errorText, post, qs, waitForJob } from "../lib/api";
import { useServerEvents } from "../lib/events";
import { fmtBytes, fmtWhen, humanize } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link } from "../lib/router";

interface Item {
  key: string;
  name: string;
  size?: number;
  state: "uploading" | "working" | "done" | "failed";
  message?: string;
  progress?: number;
  result?: any;
  retry?: (allowSensitive: boolean) => void;
}

// Ten or more files at once (or a folder) are added as a batch: a quick first pass now, the slower analysis later.
const BATCH_FROM = 10;
const PARALLEL = 3;

async function inParallel<T>(items: T[], n: number, work: (item: T) => Promise<void>) {
  const queue = [...items];
  const worker = async () => {
    while (queue.length) await work(queue.shift() as T);
  };
  await Promise.all(Array.from({ length: Math.min(n, items.length) }, worker));
}

function relPath(f: File): string {
  const rel = (f as any).webkitRelativePath || f.name;
  return rel.length > 250 ? rel.slice(rel.length - 250) : rel;
}

const PRIVACY = [
  ["public", "Public"],
  ["personal", "Personal"],
  ["private", "Private: never sent to external AI"],
  ["academic-confidential", "Academic confidential: local only"],
  ["restricted", "Restricted: local only, excluded from exports"],
] as const;

export function Ingest({ offline }: { offline: boolean }) {
  const [items, setItems] = useState<Item[]>([]);
  const [privacy, setPrivacy] = useState("");
  const [useAi, setUseAi] = useState(true);
  const [analyzeLater, setAnalyzeLater] = useState(true);
  const [url, setUrl] = useState("");
  const [drag, setDrag] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const log = useApi<any>(offline ? null : "/api/ingest?limit=30");
  const status = useApi<any>(offline ? null : "/api/status");
  const docDefault: string = status.data?.privacy?.default_document ?? "private";
  useServerEvents(["ingest.done"], () => log.reload());

  const patch = (key: string, p: Partial<Item>) => setItems((xs) => xs.map((x) => (x.key === key ? { ...x, ...p } : x)));

  const follow = async (key: string, start: () => Promise<any>) => {
    try {
      const r = await start();
      if (!r?.job) {
        patch(key, { state: r?.status === "blocked" ? "failed" : "done", result: r, message: r?.message });
        return;
      }
      patch(key, { state: "working", message: "Queued" });
      const job = await waitForJob(r.job, (j) => patch(key, { message: j.message, progress: j.progress }));
      if (job.status === "done") {
        const res = job.result ?? {};
        patch(key, { state: res.status === "blocked" ? "failed" : "done", result: res, message: res.message });
        log.reload();
      } else patch(key, { state: "failed", message: job.error ?? job.message ?? "Failed" });
    } catch (e) {
      patch(key, { state: "failed", message: errorText(e) });
    }
  };

  const upload = (file: File, allowSensitive = false): Promise<void> => {
    const key = Math.random().toString(36).slice(2);
    const retry = (allow: boolean) => void upload(file, allow);
    const archive = file.name.toLowerCase().endsWith(".zip");
    setItems((xs) => [{ key, name: file.name, size: file.size, state: "uploading", message: "Uploading", retry }, ...xs]);
    return follow(key, () =>
      api(
        `/api/ingest/upload${qs({
          filename: file.name,
          privacy,
          use_ai: useAi ? "" : "false",
          allow_sensitive: allowSensitive ? "true" : "",
          analyze: archive && !analyzeLater ? "false" : "",
        })}`,
        { method: "POST", raw: file, headers: { "Content-Type": file.type || "application/octet-stream" } },
      ),
    );
  };

  // A folder (or many files): open a batch, send each file (three at a time), then close the batch.
  const uploadBatch = async (list: File[], source: string) => {
    const key = Math.random().toString(36).slice(2);
    const total = list.reduce((n, f) => n + f.size, 0);
    setItems((xs) => [{ key, name: source, size: total, state: "working", message: `Preparing ${list.length} files` }, ...xs]);
    try {
      const start = await post("/api/ingest/batches", { source, files: list.length, size: total, privacy: privacy || undefined });
      let sent = 0;
      const lost: string[] = [];
      await inParallel(list, PARALLEL, async (f) => {
        const name = relPath(f);
        try {
          await api(`/api/ingest/upload${qs({ filename: name, batch: start.batch, privacy })}`, {
            method: "POST",
            raw: f,
            headers: { "Content-Type": f.type || "application/octet-stream" },
          });
        } catch (e) {
          lost.push(`${name}: ${errorText(e)}`);
        }
        sent += 1;
        patch(key, { progress: sent / list.length, message: `${sent} of ${list.length}: ${name}` });
      });
      const res = await post(`/api/ingest/batches/${encodeURIComponent(start.batch)}/finish`, { analyze: analyzeLater });
      patch(key, { state: "done", result: { ...res, lost }, message: res.message });
      log.reload();
    } catch (e) {
      patch(key, { state: "failed", message: errorText(e) });
    }
  };

  const addUrl = (e: React.FormEvent, allowSensitive = false) => {
    e.preventDefault();
    const u = url.trim();
    if (!u) return;
    const key = Math.random().toString(36).slice(2);
    setItems((xs) => [{ key, name: u, state: "working", message: "Fetching the page" }, ...xs]);
    setUrl("");
    void follow(key, () => post("/api/ingest/url", { url: u, privacy: privacy || undefined, use_ai: useAi, allow_sensitive: allowSensitive }));
  };

  const files = (list: FileList | null) => {
    if (!list || !list.length) return;
    const all = Array.from(list);
    if (all.length >= BATCH_FROM) void uploadBatch(all, `${all.length} files`);
    else void inParallel(all, PARALLEL, (f) => upload(f));
  };

  const folder = (list: FileList | null) => {
    if (!list || !list.length) return;
    const all = Array.from(list);
    const root = relPath(all[0]).split("/")[0] || "Folder";
    void uploadBatch(all, root);
  };

  if (offline)
    return (
      <div className="page">
        <Empty icon="offline" title="Adding documents needs the SYNAPSE server">Documents are processed on your computer. Try again when it is reachable.</Empty>
      </div>
    );

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <div className="kicker">Ingestion</div>
          <h1>Add documents</h1>
        </div>
      </header>

      <div
        className={"dropzone" + (drag ? " drag" : "")}
        onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); files(e.dataTransfer.files); }}
        onClick={() => input.current?.click()}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && input.current?.click()}
      >
        <Icon name="upload" size={30} />
        <div className="drop-title">Drop papers, PDFs, EPUB books, Word or PowerPoint files, spreadsheets, images, code, chat exports or ZIP archives</div>
        <div className="muted">or click to choose files. They are processed on your computer; nothing is uploaded elsewhere.</div>
        <input ref={input} type="file" multiple hidden onChange={(e) => { files(e.target.files); e.target.value = ""; }} />
      </div>
      <div className="row ingest-folder">
        <button className="btn btn-sm" onClick={() => folderInput.current?.click()}>
          <Icon name="folder" size={14} /> Add a whole folder
        </button>
        <span className="hint">
          A folder, a ZIP archive or {BATCH_FROM} or more files are added quickly first (no model, nothing sent online), then analysed in depth by the
          research queue.
        </span>
        <input
          ref={folderInput}
          type="file"
          hidden
          multiple
          {...({ webkitdirectory: "", directory: "" } as any)}
          onChange={(e) => { folder(e.target.files); e.target.value = ""; }}
        />
      </div>

      <div className="ingest-opts">
        <label className="field inline">
          <span>Privacy</span>
          <select value={privacy} onChange={(e) => setPrivacy(e.target.value)}>
            <option value="">Automatic: {humanize(docDefault)}, or stricter if sensitive data is found</option>
            {PRIVACY.map(([k, label]) => (
              <option key={k} value={k}>{label}</option>
            ))}
          </select>
        </label>
        <Toggle checked={useAi} onChange={setUseAi} label="Extract with AI" hint="Summaries and paper sections by the local model (never an external service for private files)" />
        <Toggle
          checked={analyzeLater}
          onChange={setAnalyzeLater}
          label="Analyse batches in depth later"
          hint="Folders and archives: queue one research task that reads each new document with a model and checks its claims, tonight by default"
        />
      </div>

      <form className="url-form" onSubmit={addUrl}>
        <Icon name="link" />
        <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="…or paste a web page, DOI or arXiv link" aria-label="Web address" />
        <button className="btn btn-primary" disabled={!url.trim()}>Add</button>
      </form>

      <p className="hint">
        SYNAPSE refuses files that look like protected health information or identifiable participant data unless you confirm they are not. Local
        storage alone does not make data handling compliant with institutional rules.
      </p>

      {items.length > 0 && (
        <Card title="This session">
          <ul className="ingest-list">
            {items.map((it) => (
              <li key={it.key} className={`ingest-item st-${it.state}`}>
                <div className="ingest-name">
                  <Icon name={it.state === "done" ? "check" : it.state === "failed" ? "alert" : "clock"} size={16} />
                  <span>{it.name}</span>
                  {it.size ? <span className="muted">{fmtBytes(it.size)}</span> : null}
                </div>
                <div className="ingest-msg">
                  {(it.state === "uploading" || it.state === "working") && (
                    <span className="progress"><span style={{ width: `${Math.round((it.progress ?? 0.05) * 100)}%` }} /></span>
                  )}
                  {it.message}
                </div>
                {it.result?.note && (
                  <div className="row">
                    <Status level={it.result.status === "duplicate" ? "neutral" : "good"}>{humanize(it.result.status)}</Status>
                    <Link to={`/notes/${encodeURIComponent(it.result.note.id)}`}>{it.result.note.title ?? "Open the note"}</Link>
                    {it.result.kind && <span className="badge">{humanize(it.result.kind)}</span>}
                    {it.result.privacy && <span className="badge">{humanize(it.result.privacy)}</span>}
                  </div>
                )}
                {it.result?.status === "batch" && <BatchSummary batch={it.result} />}
                {(it.result?.warnings ?? []).map((w: string, i: number) => (
                  <div key={i} className="callout-box warn"><Icon name="alert" />{w}</div>
                ))}
                {it.result?.status === "blocked" && (it.result.reasons ?? []).map((r: string, i: number) => <div key={i} className="hint">{r}</div>)}
                {it.state === "failed" && it.retry && /sensitive|identif|health|PHI|participant/i.test((it.message ?? "") + (it.result?.reasons ?? []).join(" ")) && (
                  <button className="btn btn-sm" onClick={() => {
                    if (confirm("Only continue if this file does not contain protected health information or identifiable research data. Ingest it anyway?")) it.retry!(true);
                  }}>
                    It is not sensitive: ingest anyway
                  </button>
                )}
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card title="Recently added">
        {!(log.data?.files ?? []).length ? (
          <Empty icon="notes" title="Nothing added yet" />
        ) : (
          <ul className="list">
            {log.data.files.map((f: any) => (
              <li key={f.id} className="list-row">
                <Icon name="notes" size={15} />
                <span className="list-title">
                  {f.note_id ? <Link to={`/notes/${encodeURIComponent(f.note_id)}`}>{f.note_title ?? f.filename}</Link> : f.filename ?? f.source}
                </span>
                <span className="list-meta">
                  {f.kind ? humanize(f.kind) + " · " : ""}
                  {f.size ? fmtBytes(f.size) + " · " : ""}
                  {fmtWhen(f.ingested)}
                </span>
                <button className="btn btn-sm btn-ghost" title="Extract again with the current tools and models"
                  onClick={async () => {
                    try {
                      const r = await post(`/api/ingest/${encodeURIComponent(f.id)}/reprocess`, {});
                      if (r?.job) await waitForJob(r.job);
                      toast("Reprocessed.", "good");
                      log.reload();
                    } catch (e) {
                      toast(errorText(e), "error");
                    }
                  }}>
                  <Icon name="refresh" size={14} /> Reprocess
                </button>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

const LEVEL: Record<string, "good" | "neutral" | "warning" | "serious"> = {
  created: "good",
  updated: "good",
  duplicate: "neutral",
  removed: "neutral",
  skipped: "warning",
  blocked: "warning",
  failed: "serious",
};

function BatchSummary({ batch }: { batch: any }) {
  const items: any[] = batch.items ?? [];
  const added = items.filter((i) => i.status === "created" || i.status === "updated");
  const problems = items.filter((i) => ["skipped", "blocked", "failed"].includes(i.status));
  const lost: string[] = batch.lost ?? [];
  return (
    <div className="batch">
      <div className="row">
        {Object.entries(batch.counts ?? {}).map(([k, n]) => (
          <Status key={k} level={LEVEL[k] ?? "neutral"}>{`${n} ${(batch.labels?.[k] ?? humanize(k)).toLowerCase()}`}</Status>
        ))}
        {batch.task && (
          <Link to="/research">
            Slower analysis: {batch.task.state_label}
          </Link>
        )}
        {!batch.task && batch.awaiting_analysis > 0 && <span className="hint">{batch.awaiting_analysis} document(s) were added quickly and not analysed in depth.</span>}
      </div>
      {added.length > 0 && (
        <details>
          <summary>Added ({added.length})</summary>
          <ul className="batch-items">
            {added.slice(0, 200).map((i) => (
              <li key={i.name}>
                {i.note_id ? <Link to={`/notes/${encodeURIComponent(i.note_id)}`}>{i.note_title ?? i.name}</Link> : i.name}
                <span className="muted"> · {i.name}</span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {(problems.length > 0 || lost.length > 0) && (
        <details open={problems.length + lost.length <= 5}>
          <summary>Not added ({problems.length + lost.length})</summary>
          <ul className="batch-items">
            {problems.slice(0, 200).map((i) => (
              <li key={i.name}>
                <span>{i.name}</span>
                <span className="muted"> · {i.message}</span>
              </li>
            ))}
            {lost.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
