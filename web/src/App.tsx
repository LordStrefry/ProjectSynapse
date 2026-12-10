import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { Icon, Logo, type IconName } from "./components/Icon";
import { Palette } from "./components/Palette";
import { Spinner, Toasts, toast } from "./components/ui";
import { ApiError, errorText, get, onUnauthorized, post, useConn } from "./lib/api";
import { startEvents, stopEvents } from "./lib/events";
import { deviceName, isMobileUA } from "./lib/format";
import { useStored } from "./lib/hooks";
import { loadQueue, refreshOfflineCopies, syncQueue, useQueue } from "./lib/offline";
import { Link, match, navigate, useLocation } from "./lib/router";
import { Chat } from "./views/Chat";
import { Dashboard } from "./views/Dashboard";
import { Discover } from "./views/Discover";
import { Ingest } from "./views/Ingest";
import { NewNote, NoteView, Notes } from "./views/Notes";
import { Pairing } from "./views/Pairing";
import { Research } from "./views/Research";
import { Curricula, CurriculumView } from "./views/Curricula";
import { Review } from "./views/Review";
import { Settings } from "./views/Settings";
import { pairCodeFromHash } from "./lib/pairing";

// The graph view brings the WebGL renderer and layout code; load it only when it is opened.
const Graph = lazy(() => import("./views/Graph").then((m) => ({ default: m.Graph })));

export interface Device {
  id: string;
  name: string;
  kind: string;
  scopes: string[];
  expires?: string;
}

type Auth =
  | { phase: "checking" }
  | { phase: "pair"; message?: string; locked?: number }
  | { phase: "ready"; device: Device }
  | { phase: "offline"; device: Device | null };

const NAV: { to: string; icon: IconName; label: string; short?: string }[] = [
  { to: "/", icon: "home", label: "Command center", short: "Home" },
  { to: "/chat", icon: "chat", label: "Ask SYNAPSE", short: "Ask" },
  { to: "/notes", icon: "notes", label: "Notes" },
  { to: "/graph", icon: "graph", label: "Knowledge graph", short: "Graph" },
  { to: "/research", icon: "beaker", label: "Research queue", short: "Research" },
  { to: "/curricula", icon: "book", label: "Curricula" },
  { to: "/review", icon: "check", label: "Review center", short: "Review" },
  { to: "/discover", icon: "discover", label: "Discoveries" },
  { to: "/ingest", icon: "upload", label: "Add documents" },
  { to: "/settings", icon: "settings", label: "Settings" },
];

const savedDevice = (): Device | null => {
  try {
    return JSON.parse(localStorage.getItem("synapse.device") ?? "null");
  } catch {
    return null;
  }
};

export function App() {
  const [auth, setAuth] = useState<Auth>({ phase: "checking" });
  const [motion] = useStored<"full" | "reduced">("motion", "full");

  useEffect(() => {
    document.documentElement.dataset.motion = motion;
  }, [motion]);

  const boot = useCallback(async () => {
    const code = pairCodeFromHash(location.hash);
    if (code) {
      history.replaceState(null, "", location.pathname + location.search); // the code must not stay in the URL
      try {
        const r = await post<{ device: Device }>("/api/auth/pair", { code, name: deviceName(), kind: isMobileUA() ? "phone" : "browser" });
        localStorage.setItem("synapse.device", JSON.stringify(r.device));
        setAuth({ phase: "ready", device: r.device });
        toast(`Paired as “${r.device.name}”.`, "good");
        return;
      } catch (e) {
        setAuth({ phase: "pair", message: errorText(e) });
        return;
      }
    }
    try {
      const st = await get<{ paired: boolean; device: Device | null; pairing_locked_seconds: number }>("/api/auth/state");
      if (st.paired && st.device) {
        localStorage.setItem("synapse.device", JSON.stringify(st.device));
        setAuth({ phase: "ready", device: st.device });
      } else setAuth({ phase: "pair", locked: st.pairing_locked_seconds });
    } catch (e) {
      if (e instanceof ApiError && e.status === 0) setAuth({ phase: "offline", device: savedDevice() });
      else setAuth({ phase: "pair", message: errorText(e) });
    }
  }, []);

  useEffect(() => {
    void boot();
    void loadQueue();
  }, [boot]);

  useEffect(
    () =>
      onUnauthorized(() => {
        localStorage.removeItem("synapse.device");
        stopEvents();
        setAuth({ phase: "pair", message: "This device is not signed in (it was signed out, or its session expired). Pair it again." });
      }),
    [],
  );

  // While offline, check every 10 s whether the desktop is back.
  useEffect(() => {
    if (auth.phase !== "offline") return;
    const t = setInterval(() => {
      get("/api/health").then(() => boot(), () => undefined);
    }, 10_000);
    return () => clearInterval(t);
  }, [auth.phase, boot]);

  if (auth.phase === "checking")
    return (
      <div className="boot">
        <Logo size={44} />
        <Spinner label="Connecting to SYNAPSE…" />
      </div>
    );
  if (auth.phase === "pair")
    return (
      <>
        <Pairing message={auth.message} locked={auth.locked} onPaired={(d) => setAuth({ phase: "ready", device: d })} />
        <Toasts />
      </>
    );
  return <Shell device={auth.phase === "ready" ? auth.device : auth.device} offline={auth.phase === "offline"} onReconnect={boot} />;
}

function Shell({ device, offline, onReconnect }: { device: Device | null; offline: boolean; onReconnect: () => void }) {
  const { path } = useLocation();
  const conn = useConn();
  const queue = useQueue();
  const [palette, setPalette] = useState(false);
  const [newNote, setNewNote] = useState<{ title?: string } | null>(null);
  const unreachable = offline || conn === "offline";
  const wasUnreachable = useRef(unreachable);

  useEffect(() => {
    if (offline) return;
    startEvents();
    const t = setTimeout(() => void refreshOfflineCopies().catch(() => undefined), 4000);
    return () => clearTimeout(t);
  }, [offline]);

  // When the desktop becomes reachable again: send what was queued meanwhile.
  useEffect(() => {
    if (wasUnreachable.current && !unreachable) {
      if (offline) onReconnect();
      else
        syncQueue()
          .then((r) => r.length && toast(`Sent ${r.length} queued item${r.length === 1 ? "" : "s"} to SYNAPSE.`, "good"))
          .catch(() => undefined);
    }
    wasUnreachable.current = unreachable;
  }, [unreachable, offline, onReconnect]);

  useEffect(() => {
    if (!offline && queue.length) void syncQueue().catch(() => undefined);
    // run once when the shell comes up online
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [offline]);

  // Keyboard: Ctrl/Cmd+K palette; "g" then a letter to jump (g h, g c, g n, g g, g r, g v, g d, g u, g s).
  useEffect(() => {
    let g = 0;
    const jump: Record<string, string> = { h: "/", c: "/chat", n: "/notes", g: "/graph", r: "/research", v: "/review", d: "/discover", u: "/ingest", s: "/settings" };
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((p) => !p);
        return;
      }
      const t = e.target as HTMLElement;
      if (t.closest("input, textarea, select, [contenteditable=true]") || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "g") g = Date.now();
      else if (Date.now() - g < 1200 && jump[e.key]) {
        navigate(jump[e.key]);
        g = 0;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const openNewNote = useCallback((title?: string) => setNewNote({ title }), []);
  const active = (to: string) => (to === "/" ? path === "/" : path === to || path.startsWith(to + "/"));

  let view: React.ReactNode;
  let p: Record<string, string> | null;
  if (path === "/") view = <Dashboard offline={unreachable} device={device} onNewNote={openNewNote} />;
  else if (path === "/chat") view = <Chat offline={unreachable} key="chat" />;
  else if ((p = match("/chat/:id", path))) view = <Chat offline={unreachable} conversationId={p.id} key="chat" />;
  else if (path === "/notes") view = <Notes offline={unreachable} onNewNote={openNewNote} />;
  else if ((p = match("/notes/:id", path))) view = <NoteView id={p.id} offline={unreachable} admin={Boolean(device?.scopes?.includes("admin"))} key={p.id} />;
  else if (path === "/graph")
    view = (
      <Suspense fallback={<div className="page"><Spinner label="Loading the graph…" /></div>}>
        <Graph offline={unreachable} />
      </Suspense>
    );
  else if (path === "/research") view = <Research offline={unreachable} />;
  else if (path === "/curricula") view = <Curricula offline={unreachable} />;
  else if ((p = match("/curricula/:id", path))) view = <CurriculumView id={p.id} offline={unreachable} key={p.id} />;
  else if (path === "/review") view = <Review offline={unreachable} />;
  else if (path === "/discover") view = <Discover offline={unreachable} />;
  else if (path === "/ingest") view = <Ingest offline={unreachable} />;
  else if (path === "/settings") view = <Settings device={device} offline={unreachable} />;
  else
    view = (
      <div className="page">
        <h1>Not found</h1>
        <Link to="/">Back to the command center</Link>
      </div>
    );

  return (
    <div className="app">
      <aside className="sidebar">
        <Link to="/" className="brand" aria-label="SYNAPSE command center">
          <Logo />
          <span>SYNAPSE</span>
        </Link>
        <button className="palette-trigger" onClick={() => setPalette(true)}>
          <Icon name="search" />
          <span>Search or ask…</span>
          <kbd>{/Mac|iPhone|iPad/.test(navigator.platform) ? "⌘K" : "Ctrl K"}</kbd>
        </button>
        <nav className="nav" aria-label="Main">
          {NAV.map((n) => (
            <Link key={n.to} to={n.to} className={"nav-item" + (active(n.to) ? " active" : "")} aria-current={active(n.to) ? "page" : undefined}>
              <Icon name={n.icon} />
              <span>{n.label}</span>
            </Link>
          ))}
        </nav>
        <div className="sidebar-foot">
          <ConnBadge unreachable={unreachable} queued={queue.length} />
          {device && (
            <div className="device-line" title={`Signed in as ${device.name}`}>
              <Icon name={device.kind === "phone" ? "phone" : "monitor"} size={14} />
              {device.name}
            </div>
          )}
        </div>
      </aside>

      <main className="main" id="main">
        {unreachable && (
          <div className="offline-banner" role="status">
            <Icon name="offline" />
            <div>
              <strong>The SYNAPSE server on your computer is unreachable.</strong> You are seeing offline copies. Questions and
              notes you write now are queued on this device and sent when the computer is back
              {queue.length ? ` (${queue.length} queued)` : ""}.
            </div>
          </div>
        )}
        {view}
      </main>

      <nav className="tabbar" aria-label="Main">
        {NAV.slice(0, 4).map((n) => (
          <Link key={n.to} to={n.to} className={"tab" + (active(n.to) ? " active" : "")} aria-current={active(n.to) ? "page" : undefined}>
            <Icon name={n.icon} size={20} />
            <span>{n.short ?? n.label}</span>
          </Link>
        ))}
        <button className={"tab" + (["/research", "/curricula", "/review", "/discover", "/ingest", "/settings"].some(active) ? " active" : "")} onClick={() => setPalette(true)}>
          <Icon name="menu" size={20} />
          <span>More</span>
        </button>
      </nav>

      <Palette open={palette} onClose={() => setPalette(false)} onNewNote={openNewNote} />
      {newNote && <NewNote initialTitle={newNote.title} offline={unreachable} onClose={() => setNewNote(null)} />}
      <Toasts />
    </div>
  );
}

function ConnBadge({ unreachable, queued }: { unreachable: boolean; queued: number }) {
  return (
    <div className={"conn " + (unreachable ? "conn-off" : "conn-on")}>
      <span className="conn-dot" aria-hidden="true" />
      {unreachable ? "Desktop unreachable" : "Connected to desktop"}
      {queued > 0 && <span className="badge">{queued} queued</span>}
    </div>
  );
}
