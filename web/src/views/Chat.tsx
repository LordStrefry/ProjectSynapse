import { useCallback, useEffect, useRef, useState } from "react";
import { Icon, type IconName } from "../components/Icon";
import { CortexPanel, mergeStep, type CortexStep } from "../components/Cortex";
import { Markdown } from "../components/Markdown";
import { Empty, Spinner, Status, Toggle, TypeBadge, toast } from "../components/ui";
import { ApiError, api, errorText, get, post, qs } from "../lib/api";
import { useServerEvents } from "../lib/events";
import { fmtWhen, humanize } from "../lib/format";
import { useApi, useDebounced, useMediaQuery, useStored } from "../lib/hooks";
import { enqueue } from "../lib/offline";
import { Link, navigate, useLocation } from "../lib/router";
import { streamAsk } from "../lib/stream";

interface Step {
  key: string;
  label: string;
  status: string;
  detail?: string;
  ms?: number;
}

interface Turn {
  id: string;
  role: "user" | "assistant";
  text: string;
  streaming?: boolean;
  steps?: Step[];
  warnings?: string[];
  result?: any;
  briefing?: { agent: string; text: string } | null;
  calculators?: any[];
  planned?: string;
  error?: string;
  queued?: boolean;
  agent?: string;
  cortexSteps?: CortexStep[];
}

interface Options {
  agent: string;
  mode: string;
  level: string;
  research: "auto" | "on" | "off";
  private: boolean;
  reasoning?: "auto" | "quick" | "standard" | "deep";
}

interface Book {
  id: string;
  title: string;
}

interface BookPassage {
  n: number;
  title: string;
  page_name: string;
  section: string | null;
  text: string;
  note_id: string | null;
}

const DEPTHS = [
  ["auto", "Automatic", "SYNAPSE chooses: quick for simple questions, standard or deep for scientific ones"],
  ["quick", "Quick (no appraisal)", "Answer from your notes and sources, without the appraisal steps"],
  ["standard", "Standard appraisal", "Appraise study quality, check the numbers and record open questions"],
  ["deep", "Deep appraisal", "Every CORTEX step, including a search for contradicting evidence and claim checks"],
] as const;

const newId = () => Math.random().toString(36).slice(2, 10);

/** Map a stored assistant message (meta) to the shape of a live result, so history renders like a fresh answer. */
function fromStored(m: any): Turn {
  const meta = m.meta ?? {};
  if (m.role !== "assistant") return { id: m.id, role: "user", text: m.content };
  return {
    id: m.id,
    role: "assistant",
    text: m.content,
    agent: m.agent,
    steps: meta.steps,
    warnings: meta.warnings ?? [],
    result: {
      answer: m.content, sources: meta.sources ?? [], notes_used: meta.notes_used ?? [], provider: meta.attribution,
      book: meta.book, book_passages: meta.book_passages,
      follow_ups: meta.follow_ups ?? [], knowledge: meta.knowledge, segment_stats: meta.segments, memory_suggestions: [],
      mode: meta.mode ? { key: meta.mode, label: humanize(meta.mode) } : null, created: m.created, cortex: meta.cortex,
    },
  };
}

export function Chat({ conversationId, offline }: { conversationId?: string; offline: boolean }) {
  const { query } = useLocation();
  const [turns, setTurns] = useState<Turn[]>([]);
  const [cid, setCid] = useState<string | undefined>(conversationId);
  const [loadingConv, setLoadingConv] = useState(false);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [opts, setOpts] = useStored<Options>("chat.options", { agent: "core", mode: "", level: "", research: "auto", private: false });
  const [showHistory, setShowHistory] = useState(false);
  const agents = useApi<any>(offline ? null : "/api/agents");
  const modes = useApi<any>(offline ? null : "/api/modes");
  const books = useApi<{ books: Book[] }>(offline ? null : "/api/library/books");
  const [book, setBook] = useState<Book | null>(null);
  useServerEvents(["library.progress", "library.done", "library.removed"], books.reload, 600);
  const abort = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const cidRef = useRef<string | undefined>(conversationId);
  const autoSent = useRef(false);
  const [historyTick, setHistoryTick] = useState(0);

  // Load a stored conversation when the route names one we are not already showing (our own new one included).
  useEffect(() => {
    if (!conversationId) {
      if (cidRef.current && !busy) {
        cidRef.current = undefined;
        setCid(undefined);
        setTurns([]);
      }
      return;
    }
    if (conversationId === cidRef.current && turns.length) return;
    cidRef.current = conversationId;
    setCid(conversationId);
    if (offline) return;
    setLoadingConv(true);
    get(`/api/conversations/${encodeURIComponent(conversationId)}`)
      .then((r) => setTurns((r.messages ?? []).map(fromStored)))
      .catch((e) => toast(errorText(e), "error"))
      .finally(() => setLoadingConv(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId, offline]);

  const scrollDown = useCallback(() => {
    requestAnimationFrame(() => scroller.current?.scrollTo({ top: scroller.current.scrollHeight }));
  }, []);

  const update = (id: string, f: (t: Turn) => Turn) => setTurns((ts) => ts.map((t) => (t.id === id ? f(t) : t)));

  const send = useCallback(
    async (question: string, override: Partial<Options> = {}) => {
      const q = question.trim();
      if (!q || busy) return;
      if (book && offline) {
        toast("Reconnect to ask from the selected book.", "info");
        return;
      }
      const o = { ...opts, ...override };
      setInput("");
      const userTurn: Turn = { id: newId(), role: "user", text: q };
      if (offline) {
        await enqueue({ kind: "question", question: q, private: o.private, agent: o.agent, mode: o.mode || undefined });
        setTurns((ts) => [...ts, userTurn, { id: newId(), role: "assistant", text: "", queued: true }]);
        scrollDown();
        return;
      }
      const aid = newId();
      setTurns((ts) => [...ts, userTurn, { id: aid, role: "assistant", text: "", streaming: true, steps: [], warnings: [], agent: o.agent }]);
      setBusy(true);
      scrollDown();
      const ctl = new AbortController();
      abort.current = ctl;
      let pending = "";
      let frame = 0;
      const flush = () => {
        frame = 0;
        const chunk = pending;
        pending = "";
        if (chunk) update(aid, (t) => ({ ...t, text: t.text + chunk }));
      };
      try {
        const result = await streamAsk(
          {
            question: q, conversation_id: book ? undefined : cidRef.current,
            agent: book ? "core" : o.agent, mode: book ? "local" : o.mode || undefined, level: o.level || undefined,
            book_id: book?.id, private: o.private, research: o.research === "auto" ? null : o.research === "on",
            reasoning: o.reasoning && o.reasoning !== "auto" ? o.reasoning : undefined,
          },
          (kind, data) => {
            if (kind === "token") {
              pending += data.text ?? "";
              if (!frame) frame = requestAnimationFrame(flush);
            } else if (kind === "reset") {
              pending = "";
              update(aid, (t) => ({ ...t, text: "" }));
            } else if (kind === "step") {
              update(aid, (t) => {
                const steps = [...(t.steps ?? [])];
                const i = steps.findIndex((s) => s.key === data.key);
                if (i >= 0) steps[i] = { ...steps[i], ...data };
                else steps.push(data);
                return { ...t, steps };
              });
            } else if (kind === "warning") update(aid, (t) => ({ ...t, warnings: [...(t.warnings ?? []), data.text] }));
            else if (kind === "briefing") update(aid, (t) => ({ ...t, briefing: data }));
            else if (kind === "calculators") update(aid, (t) => ({ ...t, calculators: data.calculators }));
            else if (kind === "provider") update(aid, (t) => ({ ...t, planned: data.planned }));
            else if (kind === "cortex-step") update(aid, (t) => ({ ...t, cortexSteps: mergeStep(t.cortexSteps, data) }));
            else if (kind === "conversation" && data.conversation?.id && !book) {
              cidRef.current = data.conversation.id;
              setCid(data.conversation.id);
              if (!data.conversation.private) navigate(`/chat/${encodeURIComponent(data.conversation.id)}`, { replace: true });
            }
          },
          ctl.signal,
        );
        if (frame) cancelAnimationFrame(frame);
        update(aid, (t) => ({ ...t, streaming: false, text: result.answer, result, steps: result.steps ?? t.steps, warnings: result.warnings ?? t.warnings }));
        setHistoryTick((x) => x + 1);
      } catch (e) {
        if (frame) cancelAnimationFrame(frame);
        const stopped = (e as Error).name === "AbortError";
        update(aid, (t) => ({ ...t, streaming: false, error: stopped ? "Stopped." : errorText(e) }));
        if (!book && e instanceof ApiError && e.status === 0) {
          await enqueue({ kind: "question", question: q, private: o.private, agent: o.agent, mode: o.mode || undefined });
          toast("The desktop went away, so the question was queued on this device.", "info");
        }
      } finally {
        setBusy(false);
        abort.current = null;
        scrollDown();
      }
    },
    [busy, opts, offline, scrollDown, book],
  );

  // ?q=... (from the command palette or the dashboard) asks immediately, once.
  useEffect(() => {
    const q = query.get("q");
    if (q && !autoSent.current) {
      autoSent.current = true;
      const research = query.get("research") === "1" ? { research: "on" as const } : {};
      navigate(location.pathname, { replace: true });
      void send(q, research);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const agentList: any[] = agents.data?.agents ?? [];
  const agent = agentList.find((a) => a.key === opts.agent);

  return (
    <div className="chat-layout">
      <ConversationList open={showHistory} onClose={() => setShowHistory(false)} current={cid} tick={historyTick} offline={offline} />
      <div className="chat">
        <header className="chat-head">
          <button className="btn btn-icon btn-ghost only-mobile" onClick={() => setShowHistory(true)} aria-label="Conversation history">
            <Icon name="history" />
          </button>
          <div className="chat-title">
            <h1>{agent ? agent.name : "Ask SYNAPSE"}</h1>
            {agent && <span className="muted">{agent.role}</span>}
          </div>
          <Link to="/chat" className="btn btn-sm" onClick={() => setTurns([])}>
            <Icon name="plus" size={14} /> New
          </Link>
        </header>

        <div className="chat-scroll" ref={scroller}>
          {loadingConv && <Spinner label="Loading the conversation…" />}
          {!turns.length && !loadingConv && <ChatIntro onAsk={(q) => send(q)} agent={agent} />}
          {turns.map((t) =>
            t.role === "user" ? (
              <div key={t.id} className="turn turn-user">
                <div className="bubble">{t.text}</div>
              </div>
            ) : (
              <AssistantTurn key={t.id} turn={t} agents={agentList} onAsk={(q) => send(q)} />
            ),
          )}
        </div>

        <Composer
          value={input}
          onChange={setInput}
          onSend={() => send(input)}
          onStop={() => abort.current?.abort()}
          busy={busy}
          offline={offline}
          opts={opts}
          setOpts={setOpts}
          agents={agentList}
          modes={modes.data}
          book={book}
          books={books.data?.books ?? []}
          setBook={setBook}
          reloadBooks={books.reload}
        />
      </div>
    </div>
  );
}

function ChatIntro({ onAsk, agent }: { onAsk: (q: string) => void; agent?: any }) {
  const examples = [
    "What makes antibody-dependent enhancement dangerous in dengue?",
    "What have I learned about extremophiles?",
    "Could Wolbachia-mediated interventions reduce dengue transmission?",
    "Make me a study guide on vaccine efficacy",
  ];
  return (
    <div className="chat-intro">
      <h2>{agent?.description ?? "Ask a question. SYNAPSE starts from what you already know, researches what is missing, and files what it learns."}</h2>
      <div className="examples">
        {examples.map((e) => (
          <button key={e} className="example" onClick={() => onAsk(e)}>
            {e}
          </button>
        ))}
      </div>
      <p className="hint">
        Answers separate <span className="seg-chip seg-cited">evidence from sources</span>, <span className="seg-chip seg-synthesis">AI synthesis</span> and{" "}
        <span className="seg-chip seg-speculation">speculation</span>, and name the engine that wrote them.
      </p>
    </div>
  );
}

const STEP_ICON: Record<string, IconName> = { done: "check", running: "spark", failed: "alert", skipped: "chevronRight", pending: "dot" };
const SEG: Record<string, { label: string; icon: IconName }> = {
  cited: { label: "Evidence from sources", icon: "quote" },
  synthesis: { label: "AI synthesis", icon: "spark" },
  speculation: { label: "Speculation", icon: "help" },
};

function AssistantTurn({ turn, agents, onAsk }: { turn: Turn; agents: any[]; onAsk: (q: string) => void }) {
  const [stepsOpen, setStepsOpen] = useState(false);
  const r = turn.result;
  const agent = agents.find((a) => a.key === (r?.agent?.key ?? turn.agent));
  const scrollTo = (ref: string) => {
    const el = document.getElementById(`${turn.id}-cite-${ref}`);
    if (el instanceof HTMLDetailsElement) {
      el.open = true;
      el.querySelector("summary")?.focus({ preventScroll: true });
    }
    el?.scrollIntoView({ behavior: "smooth", block: "center" });
    el?.classList.add("flash");
    setTimeout(() => el?.classList.remove("flash"), 1200);
  };
  const noteIds = new Map<string, string>((r?.notes_used ?? []).map((n: any) => [String(n.title).toLowerCase(), n.id]));
  const resolve = (title: string) => noteIds.get(title.toLowerCase());

  if (turn.queued)
    return (
      <div className="turn turn-ai">
        <div className="answer queued">
          <Icon name="clock" /> Queued on this device. It will be answered when the SYNAPSE server on your computer is reachable; the answer will
          appear in your conversation history.
        </div>
      </div>
    );

  const steps = turn.steps ?? [];
  const totalMs = steps.reduce((a, s) => a + (s.ms ?? 0), 0);
  return (
    <div className="turn turn-ai">
      <div className="answer">
        <div className="answer-head">
          <span className="agent-chip" style={{ ["--agent" as any]: agent?.color ?? "#4fd1e8" }}>
            <Icon name="spark" size={13} /> {agent?.name ?? "SYNAPSE"}
          </span>
          {r?.mode?.label && <span className="muted">{r.mode.label}</span>}
          {turn.streaming && turn.planned && <span className="muted">· writing with {turn.planned}</span>}
        </div>

        {steps.length > 0 && (
          <div className={"steps" + (turn.streaming || stepsOpen ? " open" : "")}>
            {!turn.streaming && (
              <button className="link-btn" onClick={() => setStepsOpen(!stepsOpen)} aria-expanded={stepsOpen}>
                <Icon name={stepsOpen ? "chevronDown" : "chevronRight"} size={14} />
                {steps.length} steps{totalMs ? ` · ${(totalMs / 1000).toFixed(1)} s` : ""}
              </button>
            )}
            {(turn.streaming || stepsOpen) && (
              <ol>
                {steps.map((s) => (
                  <li key={s.key} className={`step step-${s.status}`}>
                    <Icon name={STEP_ICON[s.status] ?? "dot"} size={14} />
                    <span className="step-label">{s.label}</span>
                    {s.detail && <span className="step-detail">{s.detail}</span>}
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}

        {turn.briefing?.text && (
          <details className="briefing">
            <summary>Briefing from {turn.briefing.agent}</summary>
            <Markdown text={turn.briefing.text} />
          </details>
        )}

        {(turn.warnings ?? []).map((w, i) => (
          <div key={i} className="callout-box warn">
            <Icon name="alert" />
            {w}
          </div>
        ))}

        {turn.calculators && turn.calculators.length > 0 && (
          <div className="callout-box info">
            <Icon name="beaker" />
            <div>
              Deterministic calculators fit this question:{" "}
              {turn.calculators.map((c: any) => (
                <span key={c.key} className="badge" title={c.summary}>
                  {c.title} · <code>synapse calc {c.key}</code>
                </span>
              ))}
            </div>
          </div>
        )}

        {r?.segments?.length ? (
          <div className="segments">
            {r.segments.map((sg: any, i: number) => (
              <div key={i} className={`segment seg-${sg.label}`}>
                {sg.label !== "synthesis" || r.segments.some((x: any) => x.label !== "synthesis") ? (
                  <span className={`seg-tag seg-${sg.label}`}>
                    <Icon name={SEG[sg.label]?.icon ?? "dot"} size={12} />
                    {SEG[sg.label]?.label ?? sg.label}
                  </span>
                ) : null}
                <Markdown text={sg.text} cite onCite={scrollTo} resolve={resolve} />
              </div>
            ))}
          </div>
        ) : turn.text ? (
          <Markdown text={turn.text} cite onCite={scrollTo} resolve={resolve} className={turn.streaming ? "streaming" : ""} />
        ) : turn.streaming ? (
          <div className="thinking">
            <span />
            <span />
            <span />
          </div>
        ) : null}

        {turn.error && (
          <div className="callout-box error">
            <Icon name="alert" />
            {turn.error}
          </div>
        )}

        <CortexPanel cortex={r?.cortex} live={turn.cortexSteps} streaming={turn.streaming} />

        {r && <AnswerDetails turn={turn} onAsk={onAsk} />}
      </div>
    </div>
  );
}

function AnswerDetails({ turn, onAsk }: { turn: Turn; onAsk: (q: string) => void }) {
  const r = turn.result;
  const sources: any[] = r.sources ?? [];
  const notes: any[] = r.book ? [] : r.notes_used ?? [];
  const bookPassages: BookPassage[] = r.book_passages ?? [];
  const kn = r.knowledge;
  const stats = r.segment_stats;
  const p = r.provider;
  const followUps: any[] = r.follow_ups ?? [];
  const [speaking, setSpeaking] = useState(false);

  const speak = async () => {
    if (speaking) {
      speechSynthesis?.cancel();
      setSpeaking(false);
      return;
    }
    const plain = (r.answer ?? turn.text).replace(/\[(N?\d+)\]/g, "").replace(/[*_#>`|]/g, "");
    try {
      const status = await get("/api/voice/status");
      if (status?.tts?.engine === "piper") {
        const blob = await api<Blob>("/api/voice/speak", { method: "POST", body: { text: r.answer ?? turn.text }, blob: true });
        const audio = new Audio(URL.createObjectURL(blob));
        setSpeaking(true);
        audio.onended = () => setSpeaking(false);
        await audio.play();
        return;
      }
    } catch {
      /* fall back to the device's own voices */
    }
    if (!("speechSynthesis" in window)) return toast("This browser cannot read text aloud.", "error");
    const u = new SpeechSynthesisUtterance(plain);
    u.onend = () => setSpeaking(false);
    setSpeaking(true);
    speechSynthesis.speak(u);
  };

  return (
    <div className="details">
      {stats && (stats.cited || stats.synthesis || stats.speculation) ? (
        <div className="seg-stats">
          <span className="seg-chip seg-cited">{stats.cited ?? 0} cited</span>
          <span className="seg-chip seg-synthesis">{stats.synthesis ?? 0} synthesis</span>
          <span className="seg-chip seg-speculation">{stats.speculation ?? 0} speculation</span>
        </div>
      ) : null}

      {sources.length > 0 && (
        <div className="sources">
          <h3>Sources</h3>
          <ol>
            {sources.map((s) => (
              <li key={s.n} id={`${turn.id}-cite-${s.n}`}>
                <span className="src-n">{s.n}</span>
                <div>
                  {s.url ? (
                    <a href={s.url} target="_blank" rel="noopener noreferrer" className="src-title">
                      {s.title} <Icon name="external" size={12} />
                    </a>
                  ) : (
                    <span className="src-title">{s.title}</span>
                  )}
                  <div className="src-meta">
                    {[s.venue, s.year].filter(Boolean).join(" · ")}
                    {s.evidence && <span className="badge">{s.evidence}</span>}
                    {s.peer_reviewed === false && <span className="badge badge-warn">not peer reviewed</span>}
                    {s.retracted && <Status level="critical">Retracted</Status>}
                    {s.injection_flag && <Status level="serious">Contained instructions (ignored)</Status>}
                    {s.doi && (
                      <a href={`https://doi.org/${s.doi}`} target="_blank" rel="noopener noreferrer">
                        doi:{s.doi}
                      </a>
                    )}
                    {s.pmid && (
                      <a href={`https://pubmed.ncbi.nlm.nih.gov/${s.pmid}/`} target="_blank" rel="noopener noreferrer">
                        PMID {s.pmid}
                      </a>
                    )}
                    {s.note_id && <Link to={`/notes/${encodeURIComponent(s.note_id)}`}>source note</Link>}
                  </div>
                </div>
              </li>
            ))}
          </ol>
        </div>
      )}

      {bookPassages.length > 0 && (
        <section className="notes-used book-passages" aria-label="Book passages">
          <h3>From {r.book.title}</h3>
          {bookPassages.map((passage) => (
            <details key={passage.n} id={`${turn.id}-cite-N${passage.n}`}>
              <summary><span className="src-n">N{passage.n}</span> {passage.page_name}</summary>
              {passage.section && <p className="muted">{passage.section}</p>}
              <blockquote>{passage.text}</blockquote>
              {passage.note_id && <Link to={`/notes/${encodeURIComponent(passage.note_id)}`}>Open book note</Link>}
            </details>
          ))}
        </section>
      )}

      {notes.length > 0 && (
        <div className="notes-used">
          <h3>From your notes</h3>
          <div className="chips">
            {notes.map((n) => (
              <Link key={n.id} id={`${turn.id}-cite-N${n.n}`} to={`/notes/${encodeURIComponent(n.id)}`} className="chip">
                <span className="src-n">N{n.n}</span>
                {n.title}
              </Link>
            ))}
          </div>
        </div>
      )}

      {kn && <KnowledgeSaved kn={kn} />}

      {followUps.length > 0 && (
        <div className="followups">
          <h3>Explore next</h3>
          <div className="chips">
            {followUps.map((f, i) => {
              const q = f.kind === "gap" ? `What is ${String(f.title).replace(/^Explore:\s*/, "")}?` : f.title;
              return (
                <button key={i} className="chip chip-btn" onClick={() => onAsk(q)} title={f.detail || q}>
                  <Icon name="discover" size={12} />
                  {String(f.title).replace(/^Explore:\s*/, "")}
                </button>
              );
            })}
          </div>
        </div>
      )}

      {(r.memory_suggestions ?? []).map((m: any, i: number) => (
        <MemorySuggestion key={i} m={m} />
      ))}

      <div className="answer-foot">
        {p && (
          <span className="attribution" title={(p.attempts ?? []).map((a: any) => `${a.provider}: ${a.status} (${a.reason})`).join("\n")}>
            <Icon name="cpu" size={13} />
            {p.provider_label}
            {p.model ? ` · ${p.model}` : ""}
            {p.external ? " · external service" : " · on your computer"}
            {p.billable ? ` · billed $${Number(p.cost_usd ?? 0).toFixed(4)}` : " · no charge"}
          </span>
        )}
        <span className="foot-actions">
          <button className="btn btn-icon btn-ghost" onClick={speak} aria-label={speaking ? "Stop reading" : "Read aloud"} title={speaking ? "Stop" : "Read aloud"}>
            <Icon name={speaking ? "stop" : "volume"} />
          </button>
          <button className="btn btn-icon btn-ghost" aria-label="Copy answer" title="Copy"
            onClick={() => navigator.clipboard?.writeText(r.answer ?? turn.text).then(() => toast("Copied.", "good"))}>
            <Icon name="copy" />
          </button>
        </span>
      </div>
    </div>
  );
}

function KnowledgeSaved({ kn }: { kn: any }) {
  const concepts: any[] = kn.concepts ?? [];
  const relations: any[] = kn.relations ?? [];
  const parts: string[] = [];
  if (kn.sources?.length) parts.push(`${kn.sources.length} source note${kn.sources.length === 1 ? "" : "s"}`);
  const created = concepts.filter((c) => c.created).length;
  if (created) parts.push(`${created} new concept${created === 1 ? "" : "s"}`);
  if (concepts.length - created) parts.push(`${concepts.length - created} updated`);
  if (kn.claims_added) parts.push(`${kn.claims_added} claim${kn.claims_added === 1 ? "" : "s"}`);
  if (relations.length) parts.push(`${relations.length} relationship${relations.length === 1 ? "" : "s"}`);
  if (kn.review_items) parts.push(`${kn.review_items} for review`);
  if (!kn.conversation_note && !parts.length) return null;
  return (
    <div className="saved">
      <Icon name="database" size={14} />
      <span>
        Saved to your vault
        {kn.conversation_note && (
          <>
            {": "}
            <Link to={`/notes/${encodeURIComponent(kn.conversation_note.id)}`}>conversation note</Link>
          </>
        )}
        {parts.length ? ` · ${parts.join(" · ")}` : ""}
      </span>
      {concepts.length > 0 && (
        <div className="chips">
          {concepts.slice(0, 8).map((c) => (
            <Link key={c.id} to={`/notes/${encodeURIComponent(c.id)}`} className="chip">
              <TypeBadge type={c.type ?? "concept"} />
              {c.title}
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}

function MemorySuggestion({ m }: { m: any }) {
  const [text, setText] = useState(m.text ?? "");
  const [state, setState] = useState<"idle" | "saving" | "saved" | "dismissed">("idle");
  if (state === "dismissed") return null;
  return (
    <div className="memory-suggest">
      <div className="kicker">Remember this? (saved only if you approve)</div>
      <textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} disabled={state === "saved"} />
      <div className="row">
        {state === "saved" ? (
          <Status level="good">Saved to your Profile</Status>
        ) : (
          <>
            <button className="btn btn-sm btn-primary" disabled={state === "saving" || !text.trim()}
              onClick={async () => {
                setState("saving");
                try {
                  await post("/api/memory/remember", { text: text.trim(), section: m.section });
                  setState("saved");
                } catch (e) {
                  toast(errorText(e), "error");
                  setState("idle");
                }
              }}>
              Remember
            </button>
            <button className="btn btn-sm btn-ghost" onClick={() => setState("dismissed")}>
              Not now
            </button>
          </>
        )}
      </div>
    </div>
  );
}

function Composer(props: {
  value: string;
  onChange: (v: string) => void;
  onSend: () => void;
  onStop: () => void;
  busy: boolean;
  offline: boolean;
  opts: Options;
  setOpts: (o: Options) => void;
  agents: any[];
  modes: any;
  book: Book | null;
  books: Book[];
  setBook: (book: Book | null) => void;
  reloadBooks: () => void;
}) {
  const { value, onChange, onSend, onStop, busy, offline, opts, setOpts, agents, modes, book, books, setBook, reloadBooks } = props;
  const ta = useRef<HTMLTextAreaElement>(null);
  const touch = useMediaQuery("(pointer: coarse)");
  const [showOpts, setShowOpts] = useState(false);
  useEffect(() => {
    const el = ta.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(220, el.scrollHeight) + "px";
  }, [value]);
  const set = (patch: Partial<Options>) => setOpts({ ...opts, ...patch });
  return (
    <div className="composer">
      <div className={"composer-opts" + (showOpts ? " open" : "")}>
        <label>
          <span>Evidence</span>
          <select aria-label="Evidence" value={book?.id ?? ""} disabled={offline || busy} onFocus={reloadBooks}
            onChange={(e) => setBook(books.find((item) => item.id === e.target.value) ?? null)}>
            <option value="">Default sources</option>
            {book && !books.some((item) => item.id === book.id) && <option value={book.id}>{book.title}</option>}
            {books.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
          </select>
        </label>
        <label>
          <span>Agent</span>
          <select value={opts.agent} onChange={(e) => set({ agent: e.target.value })} disabled={!!book || (offline && !agents.length)}>
            {(agents.length ? agents : [{ key: "core", name: "SYNAPSE CORE" }]).map((a) => (
              <option key={a.key} value={a.key}>
                {a.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Mode</span>
          <select value={opts.mode} disabled={!!book} onChange={(e) => set({ mode: e.target.value })}>
            <option value="">Agent default</option>
            {(modes?.modes ?? []).map((m: any) => (
              <option key={m.key} value={m.key} title={m.description}>
                {m.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Level</span>
          <select value={opts.level} onChange={(e) => set({ level: e.target.value })}>
            <option value="">Default{modes?.default_level ? ` (${modes.default_level})` : ""}</option>
            {(modes?.levels ?? []).map((l: string) => (
              <option key={l} value={l}>
                {humanize(l)}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span>Appraisal</span>
          <select value={opts.reasoning ?? "auto"} disabled={!!book} onChange={(e) => set({ reasoning: e.target.value as Options["reasoning"] })}
            title="How thoroughly CORTEX appraises the evidence behind an answer">
            {DEPTHS.map(([k, label, hint]) => (
              <option key={k} value={k} title={hint}>
                {label}
              </option>
            ))}
          </select>
        </label>
        <div className="seg-control" role="group" aria-label="External research">
          <span>Research</span>
          {(["auto", "on", "off"] as const).map((v) => (
            <button key={v} className={(book ? v === "off" : opts.research === v) ? "active" : ""} onClick={() => set({ research: v })} aria-pressed={book ? v === "off" : opts.research === v} disabled={!!book}
              title={v === "auto" ? "SYNAPSE decides when outside sources are needed" : v === "on" ? "Always search scholarly sources" : "Only your own knowledge"}>
              {humanize(v)}
            </button>
          ))}
        </div>
        {!book && <Toggle checked={opts.private} onChange={(v) => set({ private: v })} label="Private"
          hint="A private conversation is never saved to memory, the vault or the graph" />}
      </div>
      <div className={"composer-box" + (opts.private ? " is-private" : "")}>
        <button className="btn btn-icon btn-ghost" onClick={() => setShowOpts(!showOpts)} aria-label="Question options" aria-expanded={showOpts}>
          <Icon name="settings" />
        </button>
        <textarea
          ref={ta}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !touch && !e.nativeEvent.isComposing) {
              e.preventDefault();
              onSend();
            }
          }}
          rows={1}
          placeholder={book ? "Ask from this book…" : offline ? "Write a question: it will be queued until your computer is reachable" : opts.private ? "Private question (not remembered)…" : "Ask anything…"}
          aria-label="Your question"
        />
        <VoiceButton disabled={offline || busy} onText={(t) => onChange(value ? value + " " + t : t)} />
        {busy ? (
          <button className="btn btn-icon btn-danger" onClick={onStop} aria-label="Stop">
            <Icon name="stop" />
          </button>
        ) : (
          <button className="btn btn-icon btn-primary" onClick={onSend} disabled={!value.trim() || (!!book && offline)} aria-label={offline ? "Queue question" : "Send"}>
            <Icon name="send" />
          </button>
        )}
      </div>
      {book && (
        <div className="private-note">
          <Icon name="eyeOff" size={13} /> {book.title} · Local, private book search
        </div>
      )}
      {opts.private && !book && (
        <div className="private-note">
          <Icon name="eyeOff" size={13} /> Private: this conversation will not be saved to memory, the vault or the graph.
        </div>
      )}
    </div>
  );
}

/** Push-to-talk: records only while active, sends the clip to the local Whisper model, keeps nothing by default. */
function VoiceButton({ disabled, onText }: { disabled: boolean; onText: (t: string) => void }) {
  const [state, setState] = useState<"idle" | "recording" | "transcribing">("idle");
  const [seconds, setSeconds] = useState(0);
  const rec = useRef<MediaRecorder | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  const start = async () => {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined")
      return toast("Voice input needs a secure connection (https or this computer) and a browser with microphone support.", "error");
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      return toast("Microphone permission was denied.", "error");
    }
    const type = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((t) => MediaRecorder.isTypeSupported?.(t));
    const r = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
    const chunks: Blob[] = [];
    r.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    r.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      if (timer.current) clearInterval(timer.current);
      const blob = new Blob(chunks, { type: r.mimeType || type || "audio/webm" });
      if (!blob.size) return setState("idle");
      setState("transcribing");
      try {
        const res = await api<any>("/api/voice/transcribe", { method: "POST", raw: blob, headers: { "Content-Type": blob.type } });
        if (res.text?.trim()) onText(res.text.trim());
        else toast("No speech was recognised.", "info");
      } catch (e) {
        toast(errorText(e), "error");
      } finally {
        setState("idle");
      }
    };
    rec.current = r;
    r.start();
    setSeconds(0);
    timer.current = setInterval(() => setSeconds((s) => s + 1), 1000);
    setState("recording");
  };

  const stop = () => rec.current?.state === "recording" && rec.current.stop();

  return (
    <button
      className={"btn btn-icon btn-ghost mic" + (state === "recording" ? " recording" : "")}
      disabled={disabled || state === "transcribing"}
      onClick={() => (state === "recording" ? stop() : start())}
      aria-label={state === "recording" ? `Stop recording (${seconds} s)` : "Speak your question"}
      title={state === "recording" ? "Recording: click to stop" : "Push to talk (transcribed on your computer)"}
    >
      {state === "transcribing" ? <span className="spinner" /> : <Icon name={state === "recording" ? "stop" : "mic"} />}
      {state === "recording" && <span className="rec-time">{seconds}s</span>}
    </button>
  );
}

function ConversationList({ open, onClose, current, tick, offline }: { open: boolean; onClose: () => void; current?: string; tick: number; offline: boolean }) {
  const [q, setQ] = useState("");
  const dq = useDebounced(q.trim(), 250);
  const list = useApi<any>(offline ? null : `/api/conversations${qs({ q: dq, limit: 60 })}`);
  useEffect(() => {
    if (tick) list.reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tick]);
  const items: any[] = list.data?.conversations ?? [];
  return (
    <aside className={"conv-list" + (open ? " open" : "")}>
      <div className="conv-head">
        <h2>Conversations</h2>
        <button className="btn btn-icon btn-ghost only-mobile" onClick={onClose} aria-label="Close history">
          <Icon name="x" />
        </button>
      </div>
      <input className="search-input" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search conversations" aria-label="Search conversations" />
      {offline && <p className="hint">History is on your computer and unavailable offline.</p>}
      {!offline && !items.length && !list.loading && <Empty icon="chat" title={dq ? "No matches" : "No conversations yet"} />}
      <ul>
        {items.map((c) => (
          <li key={c.id}>
            <Link to={`/chat/${encodeURIComponent(c.id)}`} className={"conv" + (c.id === current ? " active" : "")} onClick={onClose}>
              <span className="conv-title">{c.title}</span>
              <span className="conv-meta">
                {humanize(c.agent)} · {fmtWhen(c.updated)}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </aside>
  );
}
