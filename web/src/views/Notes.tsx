import { useEffect, useMemo, useState } from "react";
import { Icon } from "../components/Icon";
import { Markdown } from "../components/Markdown";
import { Card, Empty, ErrorBox, Modal, Spinner, Status, Toggle, TypeBadge, toast } from "../components/ui";
import { ApiError, errorText, get, post, put, qs } from "../lib/api";
import { useServerEvents } from "../lib/events";
import { fmtDateTime, fmtWhen, humanize } from "../lib/format";
import { useApi, useDebounced } from "../lib/hooks";
import { snippetHtml } from "../lib/markdown";
import { cachedNote, cachedNotesList, cacheNote, enqueue } from "../lib/offline";
import { Link, navigate, useLocation } from "../lib/router";
import { domainLabel, typeLabel, useLabels } from "../lib/labels";

const PRIVACY_LABEL: Record<string, string> = {
  public: "Public", personal: "Personal", private: "Private", "academic-confidential": "Academic confidential", restricted: "Restricted",
};

/** The page header already shows the title, so drop a leading "# Title" that repeats it. */
function withoutTitleHeading(body: string, title: string): string {
  const m = /^\s*#\s+(.+?)\s*#*\s*(?:\r?\n|$)/.exec(body);
  return m && m[1].trim().toLowerCase() === (title ?? "").trim().toLowerCase() ? body.slice(m[0].length) : body;
}

function reasonText(r: any): string {
  switch (r.kind) {
    case "keyword":
      return r.matched?.length ? `matches “${[].concat(r.matched).slice(0, 4).join("”, “")}”` : `keyword match (rank ${r.rank})`;
    case "semantic":
      return `similar in meaning (${Math.round((r.similarity ?? 0) * 100)}%)`;
    case "graph":
      return `linked from “${r.via_title}”${r.rel ? ` (${String(r.rel).replace(/_/g, " ")})` : ""}`;
    case "filter":
      return r.detail ?? "matches the filters";
    default:
      return r.detail ?? r.kind;
  }
}

// --------------------------------------------------------------------------------------------- list & search
export function Notes({ offline, onNewNote }: { offline: boolean; onNewNote: (title?: string) => void }) {
  useLabels();
  const { query } = useLocation();
  const [text, setText] = useState(query.get("q") ?? "");
  const type = query.get("type") ?? "";
  const domain = query.get("domain") ?? "";
  const title = query.get("title");
  const q = useDebounced(text.trim(), 250);
  const types = useApi<any>(offline ? null : "/api/notes/types");
  const [offlineNotes, setOfflineNotes] = useState<{ saved: number; notes: any[] } | null>(null);

  const path = offline || title ? null : q ? `/api/search${qs({ q, limit: 60, type, domain })}` : `/api/notes${qs({ sort: "updated", limit: 120, type, domain })}`;
  const data = useApi<any>(path);
  useServerEvents(["note.added", "note.updated", "note.removed"], () => data.reload(), 800);

  useEffect(() => {
    if (offline) void cachedNotesList().then(setOfflineNotes);
  }, [offline]);

  // [[Wikilink]] targets arrive as ?title=…: open the note with that title or alias, or offer to create it.
  const [missing, setMissing] = useState<string | null>(null);
  useEffect(() => {
    if (!title) return setMissing(null);
    const want = title.toLowerCase();
    const pick = (notes: any[]) => notes.find((n) => n.title?.toLowerCase() === want || (n.aliases ?? []).some((a: string) => a.toLowerCase() === want));
    (offline ? cachedNotesList().then((c) => c?.notes ?? []) : get(`/api/notes${qs({ q: title, limit: 50 })}`).then((r) => r.notes ?? []))
      .then((notes) => {
        const hit = pick(notes);
        if (hit) navigate(`/notes/${encodeURIComponent(hit.id)}`, { replace: true });
        else setMissing(title);
      })
      .catch(() => setMissing(title));
  }, [title, offline]);

  const setFilter = (key: string, value: string) => {
    const p = new URLSearchParams(location.search);
    if (value) p.set(key, value);
    else p.delete(key);
    if (text.trim()) p.set("q", text.trim());
    p.delete("title");
    navigate(`/notes${p.toString() ? "?" + p.toString() : ""}`, { replace: true });
  };

  const rows: any[] = useMemo(() => {
    if (offline) {
      const all = offlineNotes?.notes ?? [];
      const t = text.trim().toLowerCase();
      return all.filter((n) => (!t || n.title?.toLowerCase().includes(t) || n.summary?.toLowerCase().includes(t)) && (!type || n.type === type));
    }
    return q ? data.data?.results ?? [] : data.data?.notes ?? [];
  }, [offline, offlineNotes, data.data, q, text, type]);

  const typeKeys: string[] = Object.keys(types.data?.types ?? {}).filter((t) => t !== "system");

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <div className="kicker">Knowledge</div>
          <h1>Notes</h1>
        </div>
        <button className="btn btn-primary" onClick={() => onNewNote(missing ?? undefined)}>
          <Icon name="plus" size={16} /> New note
        </button>
      </header>

      <div className="search-bar">
        <Icon name="search" />
        <input
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Search everything: words, meaning, or filters like type:concept domain:virology"
          aria-label="Search notes"
          autoFocus={!title}
        />
        {text && (
          <button className="btn btn-icon btn-ghost" onClick={() => setText("")} aria-label="Clear search">
            <Icon name="x" />
          </button>
        )}
      </div>

      {!offline && typeKeys.length > 0 && (
        <div className="filter-row" role="group" aria-label="Filter by type">
          <button className={"chip chip-btn" + (!type ? " active" : "")} onClick={() => setFilter("type", "")}>
            All types
          </button>
          {typeKeys.map((t) => (
            <button key={t} className={"chip chip-btn" + (type === t ? " active" : "")} onClick={() => setFilter("type", type === t ? "" : t)}>
              {typeLabel(t)}
            </button>
          ))}
          {domain && (
            <button className="chip chip-btn active" onClick={() => setFilter("domain", "")}>
              {domainLabel(domain)} <Icon name="x" size={12} />
            </button>
          )}
        </div>
      )}

      {missing && (
        <div className="callout-box info">
          <Icon name="info" />
          <span>
            There is no note called “{missing}” yet.{" "}
            <button className="link-btn" onClick={() => onNewNote(missing)}>
              Create it
            </button>
          </span>
        </div>
      )}

      {offline && (
        <p className="hint">
          Offline copies{offlineNotes ? `, saved ${fmtWhen(new Date(offlineNotes.saved).toISOString())}` : ""}. Restricted and academic-confidential
          notes are never stored on devices.
        </p>
      )}
      <ErrorBox error={data.error} retry={data.reload} />
      {data.loading && !rows.length && <Spinner label="Searching…" />}
      {!data.loading && !rows.length && !missing && (
        <Empty icon="notes" title={q ? "Nothing matches" : offline ? "No offline copies on this device yet" : "No notes yet"}>
          {q ? "Try other words: search also matches meaning when a semantic model is set up." : "Ask a question or add a document to start."}
        </Empty>
      )}

      <ul className="note-list">
        {rows.map((n) => (
          <li key={n.id}>
            <Link to={`/notes/${encodeURIComponent(n.id)}`} className="note-row">
              <div className="note-row-head">
                <TypeBadge type={n.type} />
                <span className="note-title">{n.title}</span>
                <span className="list-meta">{fmtWhen(n.updated)}</span>
              </div>
              {n.snippet ? (
                <div className="note-snippet" dangerouslySetInnerHTML={{ __html: snippetHtml(n.snippet) }} />
              ) : n.summary ? (
                <div className="note-snippet">{n.summary}</div>
              ) : null}
              <div className="note-row-meta">
                {(n.domains?.length ? n.domains : n.domain ? [n.domain] : []).slice(0, 3).map((d: string) => (
                  <span key={d} className="badge">
                    {domainLabel(d)}
                  </span>
                ))}
                {n.status && <span className="badge">{humanize(n.status)}</span>}
                {n.reasons?.length > 0 && <span className="why">Why: {n.reasons.slice(0, 2).map(reasonText).join("; ")}</span>}
              </div>
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

// --------------------------------------------------------------------------------------------- one note
export function NoteView({ id, offline, admin = false }: { id: string; offline: boolean; admin?: boolean }) {
  const [forgetting, setForgetting] = useState(false);
  useLabels();
  const { query } = useLocation();
  const [detail, setDetail] = useState<any>(null);
  const [savedAt, setSavedAt] = useState<number | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [editing, setEditing] = useState(query.get("edit") === "1");
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState<{ text: string; hash: string } | null>(null);
  const [changedOnDisk, setChangedOnDisk] = useState(false);
  const [tick, setTick] = useState(0);
  const status = useApi<any>(offline ? null : "/api/status");

  useEffect(() => {
    let alive = true;
    setError(null);
    const load = offline
      ? cachedNote(id).then((c) => {
          if (!c) throw new Error("This note is not available offline on this device.");
          setSavedAt(c.saved);
          return c.detail;
        })
      : get(`/api/notes/${encodeURIComponent(id)}`).then((d) => {
          void cacheNote(d);
          setSavedAt(null);
          return d;
        });
    load
      .then((d) => {
        if (!alive) return;
        setDetail(d);
        setChangedOnDisk(false);
        if (query.get("edit") === "1") setDraft(d.text);
      })
      .catch((e) => alive && setError(e));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, offline, tick]);

  const [removed, setRemoved] = useState(false);
  useServerEvents(["note.updated", "note.removed"], (kind, data) => {
    if (data?.id !== id) return;
    if (kind === "note.removed") setRemoved(true); // forgotten here, or deleted in Obsidian: nothing left to load
    else if (editing) setChangedOnDisk(true);
    else setTick((t) => t + 1);
  });

  const linkIds = useMemo(() => {
    const m = new Map<string, string>();
    for (const l of detail?.outgoing ?? []) if (l.dst_id && l.dst_name) m.set(String(l.dst_name).toLowerCase(), l.dst_id);
    return m;
  }, [detail]);

  if (removed && !editing)
    return (
      <div className="page">
        <Empty icon="trash" title="This note was removed">
          It was forgotten or deleted from the vault. <Link to="/notes">Back to notes</Link>
        </Empty>
      </div>
    );
  if (error) return <div className="page"><ErrorBox error={error} retry={() => setTick((t) => t + 1)} /></div>;
  if (!detail) return <div className="page"><Spinner label="Opening the note…" /></div>;

  const n = detail.note;
  const fm = detail.frontmatter ?? {};
  const relations = (detail.outgoing ?? []).filter((l: any) => l.kind === "relation");
  const plainLinks = (detail.outgoing ?? []).filter((l: any) => l.kind !== "relation");
  const incoming = detail.incoming ?? [];
  // A plain wikilink from a note that also has a typed relationship to this one adds nothing: show the relationship.
  const typedFrom = new Set(incoming.filter((l: any) => l.kind === "relation").map((l: any) => l.src_id));
  const incomingShown = incoming.filter((l: any, i: number, all: any[]) =>
    l.kind === "relation" ? true : !typedFrom.has(l.src_id) && all.findIndex((x: any) => x.src_id === l.src_id && x.kind !== "relation") === i);
  const vaultPath: string | undefined = status.data?.vault?.path;
  const obsidianUrl = vaultPath && !/iPhone|iPad|Android/.test(navigator.userAgent)
    ? `obsidian://open?path=${encodeURIComponent(vaultPath.replace(/[\\/]+$/, "") + "/" + n.path)}` : null;

  const save = async (text: string, hash: string) => {
    setSaving(true);
    try {
      await put(`/api/notes/${encodeURIComponent(id)}`, { text, expected_hash: hash });
      toast("Saved to the vault.", "good");
      setEditing(false);
      setConflict(null);
      setTick((t) => t + 1);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        const d = e.data ?? {};
        setConflict({ text: d.current_text ?? d.error?.current_text ?? "", hash: d.current_hash ?? d.error?.current_hash ?? "" });
      } else toast(errorText(e), "error");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="page note-page">
      <header className="note-head">
        <div className="note-head-main">
          <div className="note-badges">
            <TypeBadge type={n.type} />
            {n.privacy && <span className={`badge privacy-${n.privacy}`}><Icon name="shield" size={12} />{PRIVACY_LABEL[n.privacy] ?? n.privacy}</span>}
            {n.status && <span className="badge">{humanize(n.status)}</span>}
            {n.evidence && <span className="badge">{humanize(n.evidence)}</span>}
            {(n.domains ?? []).map((d: string) => (
              <Link key={d} to={`/notes?domain=${encodeURIComponent(d)}`} className="badge badge-link">
                {domainLabel(d)}
              </Link>
            ))}
          </div>
          <h1>{n.title}</h1>
          <div className="muted note-path">
            {n.path} · updated {fmtWhen(n.updated)}
            {fm.aliases?.length ? ` · also known as ${[].concat(fm.aliases).join(", ")}` : ""}
          </div>
        </div>
        <div className="note-actions">
          {!editing && (
            <button className="btn" disabled={offline} onClick={() => { setDraft(detail.text); setEditing(true); }}>
              <Icon name="edit" size={15} /> Edit
            </button>
          )}
          <Link className="btn" to={`/graph?focus=${encodeURIComponent(id)}`}>
            <Icon name="graph" size={15} /> Graph
          </Link>
          <Link className="btn" to={`/chat?q=${encodeURIComponent(`What do I know about ${n.title}, and what is still missing?`)}`}>
            <Icon name="chat" size={15} /> Ask
          </Link>
          {obsidianUrl && (
            <a className="btn" href={obsidianUrl} title="Open this note in Obsidian">
              <Icon name="external" size={15} /> Obsidian
            </a>
          )}
          {n.type !== "system" && !editing && (
            <button className="btn btn-ghost" disabled={offline} onClick={() => setForgetting(true)} title="Remove this note and everything derived from it">
              <Icon name="trash" size={15} /> Forget
            </button>
          )}
        </div>
      </header>
      {forgetting && <ForgetNote id={id} title={n.title} type={n.type} admin={admin} onClose={() => setForgetting(false)} />}

      {savedAt && <p className="hint">Offline copy saved {fmtWhen(new Date(savedAt).toISOString())}.</p>}

      <div className="note-grid">
        <div className="note-main">
          {editing ? (
            <div className="editor">
              {changedOnDisk && (
                <div className="callout-box warn">
                  <Icon name="alert" /> This note changed on disk (perhaps in Obsidian) while you were editing. Saving will show you both versions.
                </div>
              )}
              <textarea value={draft} onChange={(e) => setDraft(e.target.value)} spellCheck aria-label="Note text (Markdown)" />
              <div className="row">
                <button className="btn btn-primary" disabled={saving || draft === detail.text} onClick={() => save(draft, detail.hash)}>
                  {saving ? "Saving…" : "Save"}
                </button>
                <button className="btn btn-ghost" onClick={() => setEditing(false)}>
                  Cancel
                </button>
                <span className="hint">Markdown with YAML frontmatter, exactly as in Obsidian. SYNAPSE keeps the previous version.</span>
              </div>
            </div>
          ) : (
            <Card>
              <Markdown text={withoutTitleHeading(detail.body ?? "", n.title)} resolve={(t) => linkIds.get(t.toLowerCase())} />
            </Card>
          )}
        </div>

        <aside className="note-side">
          {relations.length > 0 && (
            <Card title="Relationships">
              <ul className="rel-list">
                {relations.map((l: any, i: number) => (
                  <li key={i}>
                    <span className="rel-label">{l.label}</span>
                    {l.dst_id ? <Link to={`/notes/${encodeURIComponent(l.dst_id)}`}>{l.dst_title ?? l.dst_name}</Link> : <span className="muted">{l.dst_name} (no note yet)</span>}
                    {l.status && l.status !== "accepted" && l.status !== "user" && <span className="badge">{humanize(l.status)}</span>}
                  </li>
                ))}
              </ul>
            </Card>
          )}
          {incoming.length > 0 && (
            <Card title="Linked from">
              <ul className="rel-list">
                {incomingShown.slice(0, 40).map((l: any, i: number) => (
                  <li key={i}>
                    {/* Labels read from this note's side: "is mentioned by <source>". */}
                    {l.kind === "relation" && <span className="rel-label">{l.label}</span>}
                    <Link to={`/notes/${encodeURIComponent(l.src_id)}`}>{l.src_title}</Link>
                  </li>
                ))}
              </ul>
            </Card>
          )}
          {detail.claims?.length > 0 && (
            <Card title="Claims">
              <ul className="claim-list">
                {detail.claims.map((c: any) => (
                  <li key={c.id}>
                    <ClaimStatus status={c.status} />
                    <span>{c.text}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}
          {detail.source && <SourceCard s={detail.source} />}
          {plainLinks.length > 0 && (
            <Card title="Links">
              <div className="chips">
                {plainLinks.slice(0, 40).map((l: any, i: number) =>
                  l.dst_id ? (
                    <Link key={i} className="chip" to={`/notes/${encodeURIComponent(l.dst_id)}`}>
                      {l.dst_title ?? l.dst_name}
                    </Link>
                  ) : (
                    <span key={i} className="chip muted">{l.dst_name}</span>
                  ),
                )}
              </div>
            </Card>
          )}
          {!offline && detail.history?.length > 0 && <History id={id} versions={detail.history} onRestored={() => setTick((t) => t + 1)} />}
        </aside>
      </div>

      {conflict && (
        <Modal title="The note changed elsewhere" onClose={() => setConflict(null)} wide>
          <p className="muted">
            Someone (probably you, in Obsidian) changed this note after you opened it. Nothing was overwritten. Choose what to keep, or copy your text and
            merge by hand.
          </p>
          <div className="conflict-grid">
            <div>
              <h3>Version on disk</h3>
              <textarea readOnly value={conflict.text} />
            </div>
            <div>
              <h3>Your version</h3>
              <textarea value={draft} onChange={(e) => setDraft(e.target.value)} />
            </div>
          </div>
          <div className="row">
            <button className="btn btn-primary" disabled={saving} onClick={() => save(draft, conflict.hash)}>
              Save my version
            </button>
            <button className="btn" onClick={() => { setDraft(conflict.text); setConflict(null); setTick((t) => t + 1); }}>
              Use the version on disk
            </button>
            <button className="btn btn-ghost" onClick={() => navigator.clipboard?.writeText(draft).then(() => toast("Your text was copied.", "good"))}>
              <Icon name="copy" size={14} /> Copy my text
            </button>
          </div>
        </Modal>
      )}
    </div>
  );
}

function ClaimStatus({ status }: { status: string }) {
  const level = ({ verified: "good", supported: "good", established: "good", disputed: "serious", contradicted: "critical", refuted: "critical" } as const)[status as "verified"] ?? (status === "ai-generated" ? "warning" : "neutral");
  return <Status level={level}>{humanize(status || "unverified")}</Status>;
}

function SourceCard({ s }: { s: any }) {
  return (
    <Card title="Source">
      <div className="kv-list">
        {s.authors?.length > 0 && <div><span>Authors</span><span>{s.authors.slice(0, 6).join(", ")}{s.authors.length > 6 ? " et al." : ""}</span></div>}
        {s.venue && <div><span>Published in</span><span>{s.venue}{s.year ? ` (${s.year})` : ""}</span></div>}
        {s.study_design && <div><span>Design</span><span>{humanize(s.study_design)}</span></div>}
        {s.doi && <div><span>DOI</span><a href={`https://doi.org/${s.doi}`} target="_blank" rel="noopener noreferrer">{s.doi}</a></div>}
        {s.pmid && <div><span>PubMed</span><a href={`https://pubmed.ncbi.nlm.nih.gov/${s.pmid}/`} target="_blank" rel="noopener noreferrer">{s.pmid}</a></div>}
        {s.url && !s.doi && <div><span>Link</span><a href={s.url} target="_blank" rel="noopener noreferrer">{new URL(s.url, location.href).hostname}</a></div>}
        {s.retracted ? <Status level="critical">Retracted</Status> : null}
      </div>
    </Card>
  );
}

function History({ id, versions, onRestored }: { id: string; versions: any[]; onRestored: () => void }) {
  const [open, setOpen] = useState(false);
  return (
    <Card title="History" actions={<button className="link-btn" onClick={() => setOpen(!open)}>{open ? "Hide" : `${versions.length} versions`}</button>}>
      {open && (
        <ul className="list">
          {versions.map((v: any) => (
            <li key={v.version ?? v.id ?? v.created} className="list-row">
              <Icon name="history" size={14} />
              <span className="list-title">{fmtDateTime(v.created ?? v.time)}</span>
              <button
                className="btn btn-sm"
                onClick={async () => {
                  if (!confirm("Restore this version? The current text is kept as a version too.")) return;
                  try {
                    await post(`/api/notes/${encodeURIComponent(id)}/restore`, { version: v.version ?? v.id });
                    toast("Restored.", "good");
                    onRestored();
                  } catch (e) {
                    toast(errorText(e), "error");
                  }
                }}
              >
                Restore
              </button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

// --------------------------------------------------------------------------------------------- new note
export function NewNote({ initialTitle, offline, onClose }: { initialTitle?: string; offline: boolean; onClose: () => void }) {
  useLabels();
  const types = useApi<any>(offline ? null : "/api/notes/types");
  const [title, setTitle] = useState(initialTitle ?? "");
  const [type, setType] = useState("concept");
  const [privacy, setPrivacy] = useState("personal");
  const [tags, setTags] = useState("");
  const [body, setBody] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const typeList = Object.entries(types.data?.types ?? { concept: "", note: "", question: "", procedure: "", personal: "" }).filter(
    ([t]) => !["system", "conversation", "source", "analysis", "discovery"].includes(t),
  );
  const privacyList = Object.entries(types.data?.privacy_classes ?? PRIVACY_LABEL);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!title.trim()) return setError("Give the note a title.");
    setBusy(true);
    setError("");
    try {
      if (offline) {
        await enqueue({ kind: "note", title: title.trim(), body, type });
        toast("Saved on this device. It will be added to your vault when the computer is reachable.", "good");
        onClose();
        return;
      }
      const r = await post("/api/notes", { title: title.trim(), type, privacy, body, tags: tags.split(",").map((t) => t.trim()).filter(Boolean) });
      onClose();
      navigate(`/notes/${encodeURIComponent(r.id)}`);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="New note" onClose={onClose}>
      <form onSubmit={submit} className="form">
        <label className="field">
          <span>Title</span>
          <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} required />
        </label>
        <div className="field-row">
          <label className="field">
            <span>Type</span>
            <select value={type} onChange={(e) => setType(e.target.value)}>
              {typeList.map(([t, desc]) => (
                <option key={t} value={t} title={String(desc)}>
                  {typeLabel(t)}
                </option>
              ))}
            </select>
          </label>
          {!offline && (
            <label className="field">
              <span>Privacy</span>
              <select value={privacy} onChange={(e) => setPrivacy(e.target.value)}>
                {privacyList.map(([k, desc]) => (
                  <option key={k} value={k} title={String(desc)}>
                    {PRIVACY_LABEL[k] ?? humanize(k)}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        {!offline && (
          <label className="field">
            <span>Tags (comma separated, optional)</span>
            <input value={tags} onChange={(e) => setTags(e.target.value)} />
          </label>
        )}
        <label className="field">
          <span>Text (Markdown; [[links]] connect notes)</span>
          <textarea value={body} onChange={(e) => setBody(e.target.value)} rows={8} />
        </label>
        <p className="hint">SYNAPSE classifies the note and links it to related concepts automatically; you do not need to file it.</p>
        {error && <div className="callout-box error"><Icon name="alert" />{error}</div>}
        <div className="row">
          <button className="btn btn-primary" disabled={busy}>
            {offline ? "Save on this device" : busy ? "Creating…" : "Create note"}
          </button>
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
        </div>
      </form>
    </Modal>
  );
}

/** Forget a note: the file goes to SYNAPSE's trash and every derived record (index, vectors, links, claims, memories) is removed. */
function ForgetNote({ id, title, type, admin, onClose }: { id: string; title: string; type: string; admin: boolean; onClose: () => void }) {
  const [permanent, setPermanent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const forget = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await post<{ removed: string[]; notes: string[] }>("/api/memory/forget", { target: id, permanent });
      toast(permanent ? `Permanently deleted “${title}”.` : `Forgot “${title}”.`, "good", undefined, 8000);
      for (const note of (r.notes ?? []).slice(0, 2)) toast(note, "info", undefined, 12000);
      navigate("/notes");
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  };
  return (
    <Modal title={`Forget “${title}”?`} onClose={onClose}>
      <div className="form">
        <p>
          SYNAPSE moves the note file to its trash and removes everything derived from it: search entries, meaning vectors, graph links, claims and
          memories{type === "conversation" ? ", and the conversation's messages" : ""}. Other notes that link to it are not edited.
        </p>
        {admin ? (
          <Toggle checked={permanent} onChange={setPermanent} label="Delete permanently" />
        ) : (
          <p className="hint">Permanent deletion, which also clears version history and backups, is available on your computer.</p>
        )}
        {permanent ? (
          <p className="callout-box warn">
            <Icon name="alert" />
            It is also removed from version history, the trash and every backup snapshot. This cannot be undone.
          </p>
        ) : (
          <p className="hint">
            Until the trash is emptied it can be restored with <code>synapse trash</code>. Copies in existing backups remain until those backups expire.
          </p>
        )}
        {error && <div className="callout-box error"><Icon name="alert" />{error}</div>}
        <div className="row">
          <button className="btn btn-danger" onClick={forget} disabled={busy}>
            <Icon name="trash" size={15} /> {busy ? "Forgetting…" : permanent ? "Delete permanently" : "Forget"}
          </button>
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={busy}>
            Cancel
          </button>
        </div>
      </div>
    </Modal>
  );
}
