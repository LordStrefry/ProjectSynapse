import Graphology from "graphology";
import { useEffect, useMemo, useRef, useState } from "react";
import Sigma, { DEFAULT_STYLES } from "sigma";
import { Icon } from "../components/Icon";
import { Empty, ErrorBox, Spinner, Status, Toggle, TypeBadge, toast } from "../components/ui";
import { errorText, get, put, qs } from "../lib/api";
import { useServerEvents } from "../lib/events";
import { fmtNum, fmtWhen, humanize } from "../lib/format";
import { useApi } from "../lib/hooks";
import { Link, navigate, useLocation } from "../lib/router";
import { domainLabel, groupLabel, useLabels } from "../lib/labels";

/*
 * The interactive knowledge graph (Sigma.js on WebGL + graphology). Universe view: the most connected notes coloured
 * by discipline. Focus view (?focus=id): a note's neighbourhood. Connection: the most meaningful chains of typed
 * relationships between two notes. Group colours are never the only cue: the legend names them and filters by them.
 */
const DIM_NODE = "#1b2638";
const DIM_EDGE = "rgba(80, 100, 130, 0.12)";
const LIMIT = 1500;

interface GNode {
  id: string;
  title: string;
  type: string;
  group: string;
  color: string;
  domain_label?: string;
  degree: number;
  status?: string;
  evidence?: string;
  updated?: string;
  cluster?: string;
  position?: { x: number; y: number } | null;
  hop?: number;
}

interface GEdge {
  id: number | string;
  source: string;
  target: string;
  rel: string;
  label: string;
  category: string;
  kind: string;
  status?: string;
  strength: number;
  color: string;
  directed?: boolean;
}

export function Graph({ offline }: { offline: boolean }) {
  useLabels();
  const { query } = useLocation();
  const focus = query.get("focus");
  const [links, setLinks] = useState(true);
  const [proposed, setProposed] = useState(true);
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState<string | null>(focus);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [hover, setHover] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [layoutState, setLayoutState] = useState<{ done: number; total: number } | null>(null);
  const [pathMode, setPathMode] = useState(false);
  const [path, setPath] = useState<{ nodes: Set<string>; edges: Set<string>; text: string } | null>(null);
  const container = useRef<HTMLDivElement>(null);
  const sigmaRef = useRef<Sigma | null>(null);
  const graphRef = useRef<Graphology | null>(null);
  const hiddenRef = useRef<Set<string>>(new Set());
  const highlight = useRef<{ focus: string | null; neighbors: Set<string>; path: typeof path; edge: string | null }>({
    focus: null, neighbors: new Set(), path: null, edge: null,
  });

  const url = offline ? null : focus
    ? `/api/graph/node/${encodeURIComponent(focus)}${qs({ depth: 2, limit: 400 })}`
    : `/api/graph/subgraph${qs({ limit: LIMIT, include_links: links ? "true" : "false" })}`;
  const data = useApi<{ nodes: GNode[]; edges: GEdge[]; total: number; truncated: boolean }>(url);
  const [stale, setStale] = useState(false);
  useServerEvents(["index", "note.added", "note.removed"], () => setStale(true), 1500);

  const nodes = data.data?.nodes ?? [];
  const edges = useMemo(
    () => (data.data?.edges ?? []).filter((e) => (links || e.kind === "relation") && (proposed || e.status !== "proposed")),
    [data.data, links, proposed],
  );

  const groups = useMemo(() => {
    const m = new Map<string, { group: string; color: string; n: number }>();
    for (const n of nodes) {
      const g = m.get(n.group) ?? { group: n.group, color: n.color, n: 0 };
      g.n++;
      m.set(n.group, g);
    }
    return [...m.values()].sort((a, b) => b.n - a.n);
  }, [nodes]);

  // Build the graph + renderer whenever the data changes.
  useEffect(() => {
    if (!container.current || !nodes.length) return;
    const g = new Graphology({ multi: true, type: "mixed" });
    const clusters = [...new Set(nodes.map((n) => n.cluster ?? n.group))];
    const needLayout = nodes.some((n) => !n.position);
    nodes.forEach((n, i) => {
      const c = clusters.indexOf(n.cluster ?? n.group);
      const angle = (c / Math.max(1, clusters.length)) * Math.PI * 2;
      const pos = n.position ?? {
        x: Math.cos(angle) * 100 + (Math.random() - 0.5) * 60 + (i % 7),
        y: Math.sin(angle) * 100 + (Math.random() - 0.5) * 60,
      };
      g.addNode(n.id, {
        x: pos.x, y: pos.y, label: n.title, color: n.color, size: 4 + Math.min(16, Math.sqrt(n.degree || 0) * 2.6),
        group: n.group, ntype: n.type,
      });
    });
    for (const e of edges) {
      if (!g.hasNode(e.source) || !g.hasNode(e.target) || e.source === e.target) continue;
      const key = String(e.id);
      if (g.hasEdge(key)) continue;
      g.addEdgeWithKey(key, e.source, e.target, {
        color: e.kind === "relation" ? e.color : "rgba(120, 140, 170, 0.22)",
        size: e.kind === "relation" ? 0.8 + e.strength * 1.6 : 0.6,
        rel: e.label, kind: e.kind, status: e.status,
      });
    }
    graphRef.current = g;

    const sigma = new Sigma(g, container.current, {
      settings: {
        // sigma v4 measures sizes in graph units by default; SYNAPSE sizes nodes in screen pixels.
        itemSizesReference: "screen",
        enableCameraRotation: false,
        renderEdgeLabels: false,
        enableEdgeEvents: true,
        // Small graphs label every node; large ones label only the bigger nodes, spread over a grid.
        labelRenderedSizeThreshold: g.order <= 150 ? 0 : 8,
        labelDensity: g.order > 150 ? 0.6 : container.current.clientWidth < 600 ? 0.5 : 1,
        minEdgeThickness: 1,
        hideEdgesOnMove: g.size > 3000,
        stagePadding: 40,
      } as any,
      styles: {
        nodes: [
          DEFAULT_STYLES.nodes as any,
          { labelColor: "#dbe6f3", labelFont: "Segoe UI, system-ui, sans-serif", labelSize: 12, backdropColor: "#121b2e", backdropShadowColor: "rgba(0,0,0,0.6)" },
        ],
        edges: DEFAULT_STYLES.edges as any,
      } as any,
      nodeReducer: (key: string, d: any) => {
        const h = highlight.current;
        const out: any = { ...d };
        if (hiddenRef.current.has(g.getNodeAttribute(key, "group"))) return { ...out, visibility: "hidden" };
        if (h.path) {
          if (!h.path.nodes.has(key)) Object.assign(out, { color: DIM_NODE, labelVisibility: "hidden" });
          else Object.assign(out, { labelVisibility: "visible", zIndex: 2 });
        } else if (h.focus) {
          if (key === h.focus) Object.assign(out, { labelVisibility: "visible", zIndex: 3 });
          else if (h.neighbors.has(key)) Object.assign(out, { labelVisibility: "visible", zIndex: 2 });
          else Object.assign(out, { color: DIM_NODE, labelVisibility: "hidden", zIndex: 0 });
        }
        return out;
      },
      edgeReducer: (key: string, d: any) => {
        const h = highlight.current;
        const out: any = { ...d };
        const [s, t] = g.extremities(key);
        if (h.path) {
          if (!h.path.edges.has(key)) Object.assign(out, { color: DIM_EDGE });
          else Object.assign(out, { size: (d.size ?? 1) + 1.5, zIndex: 2 });
        } else if (key === h.edge) {
          Object.assign(out, { size: (d.size ?? 1) + 1.5, zIndex: 2 });
        } else if (h.focus && s !== h.focus && t !== h.focus) Object.assign(out, { color: DIM_EDGE });
        return out;
      },
    } as any);
    sigmaRef.current = sigma;
    sigma.on("enterNode", ({ node }: any) => setHover(node));
    sigma.on("leaveNode", () => setHover(null));
    sigma.on("clickNode", ({ node }: any) => { setSelected(node); setSelectedEdge(null); });
    sigma.on("clickEdge", ({ edge }: any) => setSelectedEdge(edge));
    sigma.on("clickStage", () => { setSelected(null); setSelectedEdge(null); });

    let worker: Worker | null = null;
    if (needLayout && g.order > 1) {
      const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches || document.documentElement.dataset.motion === "reduced";
      const order = g.nodes();
      const iterations = g.order > 2000 ? 180 : g.order > 500 ? 300 : 400;
      worker = new Worker(new URL("./graph/layout.worker.ts", import.meta.url), { type: "module" });
      worker.onmessage = (ev: MessageEvent<{ positions: Float32Array; done: number; total: number }>) => {
        const { positions, done, total } = ev.data;
        if (!reduced || done === total) {
          order.forEach((id: string, i: number) => g.mergeNodeAttributes(id, { x: positions[2 * i], y: positions[2 * i + 1] }));
        }
        setLayoutState(done >= total ? null : { done, total });
        if (done >= total) void sigma.getCamera().reset({ duration: 400 });
      };
      worker.postMessage({
        nodes: order.map((id: string) => ({ id, x: g.getNodeAttribute(id, "x"), y: g.getNodeAttribute(id, "y"), size: g.getNodeAttribute(id, "size") })),
        edges: g.mapEdges((_k: string, a: any, s: string, t: string) => ({ source: s, target: t, weight: a.kind === "relation" ? 2 : 1 })),
        iterations,
        chunk: reduced ? iterations : 20,
      });
      setLayoutState({ done: 0, total: iterations });
    }
    return () => {
      worker?.terminate();
      sigma.kill();
      sigmaRef.current = null;
      graphRef.current = null;
      setLayoutState(null);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodes, edges]);

  // Hidden groups (applied in the node reducer; edges of hidden nodes are not drawn).
  useEffect(() => {
    hiddenRef.current = hidden;
    sigmaRef.current?.refresh({ skipIndexation: false });
  }, [hidden]);

  // Highlight: hovered or selected node and its neighbours, or the chosen path.
  useEffect(() => {
    const g = graphRef.current;
    const f = hover ?? selected;
    highlight.current = {
      focus: f && g?.hasNode(f) ? f : null,
      neighbors: f && g?.hasNode(f) ? new Set(g.neighbors(f)) : new Set(),
      path,
      edge: selectedEdge,
    };
    sigmaRef.current?.refresh({ skipIndexation: true });
  }, [hover, selected, selectedEdge, path]);

  // Move the camera to the selected node.
  useEffect(() => {
    const sigma = sigmaRef.current;
    if (!sigma || !selected || !graphRef.current?.hasNode(selected)) return;
    const d = sigma.getNodeDisplayData(selected);
    if (d) sigma.getCamera().animate({ x: d.x, y: d.y, ratio: Math.min(sigma.getCamera().ratio, 0.6) }, { duration: 500 });
  }, [selected, layoutState === null]);

  useEffect(() => {
    setSelectedEdge(null);
  }, [focus, pathMode]);

  const find = (e: React.FormEvent) => {
    e.preventDefault();
    const t = search.trim().toLowerCase();
    if (!t) return;
    const hit = nodes.find((n) => n.title.toLowerCase() === t) ?? nodes.find((n) => n.title.toLowerCase().includes(t));
    if (hit) {
      setSelected(hit.id);
      setSelectedEdge(null);
    } else toast(`No note matching “${search}” in this view.`, "info");
  };

  const saveLayout = async () => {
    const g = graphRef.current;
    if (!g) return;
    try {
      const positions = g.mapNodes((id, a) => ({ node_id: id, x: a.x, y: a.y }));
      await put("/api/graph/positions", { positions });
      toast("Layout saved: the graph will open this way next time.", "good");
    } catch (err) {
      toast(errorText(err), "error");
    }
  };

  if (offline)
    return (
      <div className="page">
        <Empty icon="offline" title="The graph needs the SYNAPSE server">The knowledge graph is computed on your computer. Notes are available offline.</Empty>
      </div>
    );

  return (
    <div className="graph-page">
      <div className="graph-toolbar">
        <form onSubmit={find} className="graph-search">
          <Icon name="search" />
          <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Find a note in the graph" aria-label="Find a note" list="graph-titles" />
          <datalist id="graph-titles">
            {nodes.slice(0, 400).map((n) => (
              <option key={n.id} value={n.title} />
            ))}
          </datalist>
        </form>
        <div className="graph-modes" role="group" aria-label="View">
          <button className={!focus && !pathMode ? "active" : ""} onClick={() => { setPathMode(false); setPath(null); navigate("/graph"); }}>
            <Icon name="graph" size={14} /> Universe
          </button>
          <button className={focus && !pathMode ? "active" : ""} disabled={!selected && !focus}
            onClick={() => { setPathMode(false); setPath(null); if (selected) navigate(`/graph?focus=${encodeURIComponent(selected)}`); }}>
            <Icon name="target" size={14} /> Focus
          </button>
          <button className={pathMode ? "active" : ""} onClick={() => { setPathMode(!pathMode); setPath(null); }}>
            <Icon name="route" size={14} /> Connection
          </button>
        </div>
        <div className="graph-toggles">
          <Toggle checked={links} onChange={setLinks} label="Plain links" hint="Show untyped [[wikilinks]] as well as typed relationships" />
          <Toggle checked={proposed} onChange={setProposed} label="Unreviewed" hint="Show relationships proposed by AI that nobody has reviewed yet" />
          <button className="btn btn-sm" onClick={saveLayout} disabled={!nodes.length || layoutState !== null} title="Keep this arrangement">
            Save layout
          </button>
          {stale && (
            <button className="btn btn-sm btn-primary" onClick={() => { setStale(false); data.reload(); }}>
              <Icon name="refresh" size={14} /> New knowledge: refresh
            </button>
          )}
        </div>
      </div>

      <div className="graph-body">
        <div className="graph-canvas" ref={container} role="img"
          aria-label={`Knowledge graph with ${nodes.length} notes and ${edges.length} links. Use the search box or the list view to reach notes by keyboard.`} />
        {data.loading && !nodes.length && <div className="graph-overlay"><Spinner label="Loading the graph…" /></div>}
        {data.error && <div className="graph-overlay"><ErrorBox error={data.error} retry={data.reload} /></div>}
        {!data.loading && !data.error && !nodes.length && (
          <div className="graph-overlay">
            <Empty icon="graph" title="Your graph is empty">Notes and their relationships appear here as you learn.</Empty>
          </div>
        )}
        {layoutState && (
          <div className="graph-progress">
            Arranging {fmtNum(nodes.length)} notes… {Math.round((layoutState.done / layoutState.total) * 100)}%
          </div>
        )}

        <div className="graph-legend" aria-label="Disciplines (click to show or hide)">
          {groups.map((g) => (
            <button key={g.group} className={"legend-item" + (hidden.has(g.group) ? " off" : "")} aria-pressed={!hidden.has(g.group)}
              onClick={() => setHidden((h) => { const n = new Set(h); if (n.has(g.group)) n.delete(g.group); else n.add(g.group); return n; })}
              onDoubleClick={() => setHidden(new Set(groups.filter((x) => x.group !== g.group).map((x) => x.group)))}
              title="Click to hide or show; double-click to show only this discipline">
              <span className="swatch" style={{ background: g.color }} />
              {groupLabel(g.group)} <span className="muted">{g.n}</span>
            </button>
          ))}
          {data.data?.truncated && (
            <span className="hint">Showing the {fmtNum(nodes.length)} most connected of {fmtNum(data.data.total)} notes. Focus a note to see its neighbourhood.</span>
          )}
        </div>

        {pathMode && <PathPanel nodes={nodes} graph={graphRef} onPath={setPath} onClose={() => { setPathMode(false); setPath(null); }} />}
        {!pathMode && selectedEdge ? (
          <RelationshipPanel edgeId={selectedEdge} key={selectedEdge} onClose={() => setSelectedEdge(null)} />
        ) : !pathMode && selected ? (
          <NodePanel id={selected} onClose={() => setSelected(null)} onRelationship={setSelectedEdge} />
        ) : null}
      </div>
    </div>
  );
}

interface NoteLabel {
  id: string;
  title: string;
}

interface RelationshipDetail extends GEdge {
  source_note: NoteLabel;
  target_note: NoteLabel;
  declaring_note: NoteLabel;
  by: string | null;
  evidence: string | null;
  sources: { reference: string; note: NoteLabel | null }[];
}

function RelationshipPanel({ edgeId, onClose }: { edgeId: string; onClose: () => void }) {
  const data = useApi<RelationshipDetail>(`/api/graph/edge/${encodeURIComponent(edgeId)}`);
  const edge = data.data;
  const noteLink = (note: NoteLabel) => <Link to={`/notes/${encodeURIComponent(note.id)}`}>{note.title}</Link>;
  return (
    <aside className="graph-panel relationship-panel" aria-label="Relationship details"
      onKeyDown={(e) => { if (e.key === "Escape") onClose(); }}>
      <button autoFocus className="btn btn-icon btn-ghost panel-close" onClick={onClose} aria-label="Close relationship details">
        <Icon name="x" />
      </button>
      <h2>Relationship</h2>
      {data.error ? <ErrorBox error={data.error} /> : !edge ? <Spinner /> : (
        <>
          <div className="relationship-endpoints">
            {noteLink(edge.source_note)}
            <span className="relationship-label">{edge.label} <span aria-hidden="true">{edge.directed ? "→" : "↔"}</span></span>
            {noteLink(edge.target_note)}
          </div>
          <dl className="relationship-facts">
            <dt>Status</dt><dd>{edge.status ? humanize(edge.status) : "No status recorded"}</dd>
            <dt>Recorded by</dt><dd>{edge.by?.toLowerCase() === "ai" ? "AI" : edge.by ? humanize(edge.by) : "Unknown"}</dd>
            <dt>Recorded in</dt><dd>{noteLink(edge.declaring_note)}</dd>
          </dl>
          <h3>Attached evidence</h3>
          {edge.evidence && <p className="relationship-evidence">{edge.evidence}</p>}
          {edge.sources.length ? (
            <ul className="relationship-sources">
              {edge.sources.map(({ reference, note }) => (
                <li key={reference}>{note ? noteLink(note) : <span>{reference} <span className="muted">(unresolved)</span></span>}</li>
              ))}
            </ul>
          ) : !edge.evidence && <p className="muted">No evidence attached to this relationship.</p>}
        </>
      )}
    </aside>
  );
}

function NodePanel({ id, onClose, onRelationship }: {
  id: string;
  onClose: () => void;
  onRelationship: (id: string) => void;
}) {
  const d = useApi<any>(`/api/graph/node/${encodeURIComponent(id)}${qs({ depth: 1, limit: 60 })}`);
  const center = d.data?.nodes?.find((n: any) => n.id === id);
  const byId = new Map<string, any>((d.data?.nodes ?? []).map((n: any) => [n.id, n]));
  const rels = (d.data?.edges ?? []).filter((e: any) => e.kind === "relation" && (e.source === id || e.target === id));
  return (
    <aside className="graph-panel" aria-label="Selected note">
      <button className="btn btn-icon btn-ghost panel-close" onClick={onClose} aria-label="Close">
        <Icon name="x" />
      </button>
      {!center ? (
        <Spinner />
      ) : (
        <>
          <TypeBadge type={center.type} />
          <h2>{center.title}</h2>
          <div className="muted">
            {center.domain_label ?? domainLabel(center.domain)} · {center.degree} connection{center.degree === 1 ? "" : "s"} · updated {fmtWhen(center.updated)}
          </div>
          <div className="row">
            <Link className="btn btn-sm btn-primary" to={`/notes/${encodeURIComponent(id)}`}>Open note</Link>
            <Link className="btn btn-sm" to={`/graph?focus=${encodeURIComponent(id)}`}>Focus</Link>
            <Link className="btn btn-sm" to={`/chat?q=${encodeURIComponent(`What do I know about ${center.title}?`)}`}>Ask</Link>
          </div>
          {rels.length > 0 && (
            <>
              <h3>Relationships</h3>
              <ul className="rel-list">
                {rels.map((e: any) => {
                  const out = e.source === id;
                  const other = byId.get(out ? e.target : e.source);
                  return (
                    <li key={e.id}>
                      {!out && other && <Link to={`/notes/${encodeURIComponent(other.id)}`}>{other.title}</Link>}
                      <button type="button" className="btn btn-sm rel-label" onClick={() => onRelationship(String(e.id))}
                        aria-label={`Inspect relationship with ${other?.title ?? "linked note"}: ${e.label}`}>
                        {e.label}
                      </button>
                      {out && other && <Link to={`/notes/${encodeURIComponent(other.id)}`}>{other.title}</Link>}
                      {!out && <span className="muted">this</span>}
                      {e.status === "proposed" && <span className="badge">unreviewed</span>}
                    </li>
                  );
                })}
              </ul>
            </>
          )}
          <h3>Neighbours</h3>
          <div className="chips">
            {(d.data?.nodes ?? []).filter((n: any) => n.id !== id).slice(0, 30).map((n: any) => (
              <Link key={n.id} className="chip" to={`/notes/${encodeURIComponent(n.id)}`}>
                <span className="swatch" style={{ background: n.color }} />
                {n.title}
              </Link>
            ))}
          </div>
        </>
      )}
    </aside>
  );
}

function PathPanel({ nodes, graph, onPath, onClose }: {
  nodes: GNode[]; graph: React.RefObject<Graphology | null>; onPath: (p: { nodes: Set<string>; edges: Set<string>; text: string } | null) => void; onClose: () => void;
}) {
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [established, setEstablished] = useState(false);
  const [result, setResult] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [active, setActive] = useState(0);
  const idFor = (title: string) => nodes.find((n) => n.title.toLowerCase() === title.trim().toLowerCase())?.id;

  const show = (p: any, i: number) => {
    setActive(i);
    const ids: string[] = (p.nodes ?? []).map((n: any) => (typeof n === "string" ? n : n.id));
    const g = graph.current;
    const edgeKeys = new Set<string>();
    if (g)
      for (let k = 0; k + 1 < ids.length; k++)
        if (g.hasNode(ids[k]) && g.hasNode(ids[k + 1])) g.edges(ids[k], ids[k + 1]).concat(g.edges(ids[k + 1], ids[k])).forEach((e) => edgeKeys.add(e));
    onPath({ nodes: new Set(ids), edges: edgeKeys, text: p.text });
  };

  const run = async (e: React.FormEvent) => {
    e.preventDefault();
    const s = idFor(from);
    const t = idFor(to);
    if (!s || !t) return toast("Choose two notes from the list (both must be in the current view).", "info");
    setBusy(true);
    try {
      const r = await get(`/api/graph/paths${qs({ source: s, target: t, k: 3, established_only: established ? "true" : "" })}`);
      setResult(r);
      if (r.paths?.length) show(r.paths[0], 0);
      else onPath(null);
    } catch (err) {
      toast(errorText(err), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <aside className="graph-panel" aria-label="Find a connection">
      <button className="btn btn-icon btn-ghost panel-close" onClick={onClose} aria-label="Close">
        <Icon name="x" />
      </button>
      <h2>Connection</h2>
      <p className="muted">The most meaningful chains of relationships between two ideas.</p>
      <form onSubmit={run} className="form">
        <label className="field"><span>From</span><input value={from} onChange={(e) => setFrom(e.target.value)} list="graph-titles" /></label>
        <label className="field"><span>To</span><input value={to} onChange={(e) => setTo(e.target.value)} list="graph-titles" /></label>
        <Toggle checked={established} onChange={setEstablished} label="Reviewed relationships only" />
        <button className="btn btn-primary" disabled={busy}>{busy ? "Searching…" : "Find connection"}</button>
      </form>
      {result && !result.paths?.length && <p className="muted">{result.note ?? "No chain of relationships connects these notes yet."}</p>}
      {result?.paths?.length > 0 && (
        <ol className="path-list">
          {result.paths.map((p: any, i: number) => (
            <li key={i}>
              <button className={"path" + (i === active ? " active" : "")} onClick={() => show(p, i)}>
                <span>{p.text}</span>
                <span className="path-meta">
                  {p.hops} step{p.hops === 1 ? "" : "s"} ·{" "}
                  {p.established ? <Status level="good">reviewed links</Status> : <Status level="warning">includes unreviewed links</Status>}
                </span>
              </button>
            </li>
          ))}
        </ol>
      )}
    </aside>
  );
}
