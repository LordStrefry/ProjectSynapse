import qrcode from "qrcode-generator";
import { useEffect, useState } from "react";
import type { Device } from "../App";
import { Icon } from "../components/Icon";
import { Card, Empty, Spinner, Status, Toggle, toast } from "../components/ui";
import { del, errorText, patch, post, waitForJob } from "../lib/api";
import { fmtBytes, fmtDateTime, fmtWhen, humanize } from "../lib/format";
import { useApi, useStored } from "../lib/hooks";
import { refreshOfflineCopies, syncHistory, useQueue, removeQueued, type SyncResult } from "../lib/offline";
import { useServerEvents } from "../lib/events";
import { Link } from "../lib/router";

export function Settings({ device, offline }: { device: Device | null; offline: boolean }) {
  const admin = device?.scopes?.includes("admin");
  const status = useApi<any>(offline ? null : "/api/status");
  const [motion, setMotion] = useStored<"full" | "reduced">("motion", "full");
  useEffect(() => {
    if (location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
  }, []);

  return (
    <div className="page settings">
      <header className="page-head">
        <div>
          <div className="kicker">System</div>
          <h1>Settings</h1>
        </div>
      </header>

      <Card title="This device" id="device">
        {device ? (
          <div className="kv-list">
            <div><span>Name</span><span>{device.name}</span></div>
            <div><span>Kind</span><span>{humanize(device.kind)}</span></div>
            <div><span>Allowed to</span><span>{device.scopes.map(humanize).join(", ")}</span></div>
            {device.expires && <div><span>Session expires</span><span>{fmtDateTime(device.expires)}</span></div>}
          </div>
        ) : (
          <p className="muted">Offline: device details come from the server.</p>
        )}
        <div className="row">
          <button className="btn btn-danger" disabled={offline} onClick={async () => {
            if (!confirm("Sign out this device? You will need a new pairing code to use it again.")) return;
            try {
              await post("/api/auth/logout", {});
            } finally {
              localStorage.removeItem("synapse.device");
              location.href = "/";
            }
          }}>
            <Icon name="logout" size={15} /> Sign out this device
          </button>
        </div>
      </Card>

      {admin && !offline && <Devices />}
      <OfflineCard offline={offline} />

      {!offline && status.data && (
        <Card title="Intelligence and cost" id="intelligence">
          <div className="kv-list">
            <div><span>Zero-cost mode</span><span>{status.data.cost?.zero_cost_mode ? <Status level="good">On: no billable service is ever used</Status> : <Status level="warning">Off</Status>}</span></div>
            <div><span>Light tasks</span><span>{status.data.intelligence?.best?.light}</span></div>
            <div><span>Standard answers</span><span>{status.data.intelligence?.best?.standard}</span></div>
            <div><span>Advanced reasoning</span><span>{status.data.intelligence?.best?.advanced}</span></div>
            <div><span>Sent to external AI</span><span>{(status.data.privacy?.external_ai_allowed ?? []).map(humanize).join(", ") || "nothing"} notes only</span></div>
          </div>
          <p className="hint">
            Change providers with <code>synapse config</code> or <code>synapse doctor</code> on the computer. For full answers for free, install Ollama; Claude
            can use your knowledge through the SYNAPSE MCP server in Claude Desktop (<code>synapse mcp --config</code>).
          </p>
          <button className="btn btn-sm" onClick={async () => { await post("/api/providers/refresh", {}).catch(() => undefined); status.reload(); }}>
            <Icon name="refresh" size={14} /> Check providers again
          </button>
        </Card>
      )}

      {admin && !offline && <Backups />}
      {admin && !offline && <Activity />}

      <Card title="Appearance and accessibility">
        <Toggle checked={motion === "reduced"} onChange={(v) => setMotion(v ? "reduced" : "full")} label="Reduce motion"
          hint="Stops the animated network and graph settling animations" />
        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn btn-sm" onClick={() => { localStorage.removeItem("synapse.dashboard"); toast("Dashboard layout reset.", "good"); }}>
            Reset the dashboard layout
          </button>
        </div>
        <h3>Keyboard shortcuts</h3>
        <ul className="shortcuts">
          <li><kbd>Ctrl</kbd>/<kbd>⌘</kbd> <kbd>K</kbd> command palette: search, ask, create, jump</li>
          <li><kbd>g</kbd> then <kbd>h</kbd> home · <kbd>c</kbd> chat · <kbd>n</kbd> notes · <kbd>g</kbd> graph · <kbd>d</kbd> discoveries · <kbd>u</kbd> add documents · <kbd>s</kbd> settings</li>
          <li><kbd>Enter</kbd> send · <kbd>Shift</kbd> <kbd>Enter</kbd> new line</li>
        </ul>
      </Card>
    </div>
  );
}

function Qr({ text, size = 176 }: { text: string; size?: number }) {
  const qr = qrcode(0, "M");
  qr.addData(text);
  qr.make();
  const n = qr.getModuleCount();
  const cells: string[] = [];
  for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (qr.isDark(r, c)) cells.push(`M${c + 2},${r + 2}h1v1h-1z`);
  return (
    <svg width={size} height={size} viewBox={`0 0 ${n + 4} ${n + 4}`} className="qr" role="img" aria-label={`QR code for ${text}`} shapeRendering="crispEdges">
      <rect width={n + 4} height={n + 4} fill="#fff" />
      <path d={cells.join("")} fill="#000" />
    </svg>
  );
}

function Devices() {
  const list = useApi<any>("/api/devices");
  const [code, setCode] = useState<any>(null);
  const [label, setLabel] = useState("iPhone");
  const [allowAdmin, setAllowAdmin] = useState(false);
  const [busy, setBusy] = useState(false);

  const create = async () => {
    setBusy(true);
    try {
      const scopes = ["read", "write", "ask", "voice", ...(allowAdmin ? ["admin"] : [])];
      setCode(await post("/api/devices/pairing-code", { label, scopes }));
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(false);
    }
  };
  const local = code && /\/\/(127\.0\.0\.1|localhost)(:|\/)/.test(code.base_url);

  return (
    <Card title="Devices" id="devices">
      {list.loading && !list.data && <Spinner />}
      <ul className="device-list">
        {(list.data?.devices ?? []).map((d: any) => (
          <li key={d.id}>
            <Icon name={d.kind === "phone" ? "phone" : "monitor"} />
            <div className="device-main">
              <strong>{d.name}</strong> {d.current && <span className="badge">this device</span>}
              <div className="muted">
                {d.scopes?.map(humanize).join(", ")} · last seen {fmtWhen(d.last_seen)} · expires {fmtWhen(d.expires)}
              </div>
            </div>
            <button className="btn btn-sm btn-ghost" onClick={async () => {
              const name = prompt("New name for this device", d.name);
              if (!name?.trim()) return;
              try { await patch(`/api/devices/${d.id}`, { name: name.trim() }); list.reload(); } catch (e) { toast(errorText(e), "error"); }
            }}>Rename</button>
            {!d.current && (
              <button className="btn btn-sm btn-danger" onClick={async () => {
                if (!confirm(`Sign out “${d.name}”? It will need a new pairing code.`)) return;
                try { await del(`/api/devices/${d.id}`); list.reload(); } catch (e) { toast(errorText(e), "error"); }
              }}>Sign out</button>
            )}
          </li>
        ))}
      </ul>

      <h3>Pair a phone or another browser</h3>
      <div className="field-row">
        <label className="field"><span>Name</span><input value={label} onChange={(e) => setLabel(e.target.value)} maxLength={60} /></label>
        <Toggle checked={allowAdmin} onChange={setAllowAdmin} label="Allow administration" hint="Devices, backups, exports and settings. Leave off for phones." />
      </div>
      <button className="btn btn-primary" onClick={create} disabled={busy}><Icon name="phone" size={15} /> Create pairing code</button>

      {code && (
        <div className="pair-out">
          <div className="pair-steps">
            <div className="pair-step">
              <div className="step-n">1</div>
              <Qr text={code.base_url} />
              <p>On the phone, open <strong>{code.base_url}</strong> in Safari (scan this code with the Camera app).</p>
            </div>
            <div className="pair-step">
              <div className="step-n">2</div>
              <p>Tap <em>Share</em> → <em>Add to Home Screen</em>, then open SYNAPSE from the home screen.</p>
            </div>
            <div className="pair-step">
              <div className="step-n">3</div>
              <div className="big-code">{code.code}</div>
              <p>Enter this code in the app. It works once and expires {code.expires ? fmtWhen(code.expires) : "soon"}.</p>
            </div>
          </div>
          <details>
            <summary>Use it in a browser without installing</summary>
            <Qr text={code.url} size={140} />
            <p className="hint">This link pairs whichever browser opens it. Do not share it.</p>
          </details>
          {local && (
            <div className="callout-box warn">
              <Icon name="alert" />
              <div>
                This address only works on this computer. To reach SYNAPSE from your phone, run <code>synapse remote</code> on the computer: it sets up private
                access through Tailscale (free), so the server is never exposed to the public internet.
              </div>
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

function OfflineCard({ offline }: { offline: boolean }) {
  const queue = useQueue();
  const [history, setHistory] = useState<SyncResult[]>([]);
  useEffect(() => { void syncHistory().then(setHistory); }, [queue.length]);
  // Online, the server's record is authoritative: it says whether a queued question has been answered yet.
  const server = useApi<{ items: SyncResult[] }>(offline ? null : "/api/offline/queue?limit=20");
  useServerEvents(["offline.updated", "job.updated"], () => server.reload(), 1500);
  const sent = !offline && server.data?.items ? server.data.items : history;
  return (
    <Card title="Offline use on this device" id="offline">
      <p className="muted">
        This device keeps copies of your recently updated notes (never Restricted or Academic Confidential ones) so you can read them when the computer is
        off. Questions, research requests and notes written offline wait here until SYNAPSE is reachable. This is separate from syncing the Obsidian vault itself.
      </p>
      {queue.length > 0 ? (
        <ul className="list">
          {queue.map((q) => (
            <li key={q.id} className="list-row">
              <Icon name={q.kind === "question" ? "chat" : q.kind === "research" ? "beaker" : "notes"} size={15} />
              <span className="list-title">{q.kind === "research" ? `Research: ${q.request}` : q.question ?? q.title}</span>
              <span className="list-meta">{fmtWhen(q.captured)}</span>
              <button className="btn btn-sm btn-ghost" onClick={() => removeQueued(q.id)}>Remove</button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="hint">Nothing queued.</p>
      )}
      {sent.length > 0 && (
        <>
          <h3>Recently sent</h3>
          <ul className="list">
            {sent.slice(0, 8).map((r) => (
              <li key={r.id} className="list-row">
                <Status level={r.status === "answered" || r.status === "created" || r.status === "queued" ? "good" : r.status === "deferred" ? "neutral" : "serious"}>
                  {humanize(r.status)}
                </Status>
                <span className="list-title">{r.question ?? r.title ?? r.id}</span>
                {r.status === "queued" && <span className="list-meta">being answered…</span>}
                {r.result?.conversation_id && <Link to={`/chat/${r.result.conversation_id}`}>Read the answer</Link>}
                {r.error && <span className="list-meta">{r.error}</span>}
              </li>
            ))}
          </ul>
        </>
      )}
      <button className="btn btn-sm" disabled={offline} onClick={async () => {
        try { const n = await refreshOfflineCopies(true); toast(`Offline copies refreshed (${n} updated).`, "good"); } catch (e) { toast(errorText(e), "error"); }
      }}>
        <Icon name="download" size={14} /> Refresh offline copies now
      </button>
    </Card>
  );
}

function Backups() {
  const data = useApi<any>("/api/backups");
  const [busy, setBusy] = useState<string | null>(null);
  const [download, setDownload] = useState<string | null>(null);
  const run = async (what: "backup" | "export") => {
    setBusy(what);
    try {
      const r = await post(what === "backup" ? "/api/backups" : "/api/export", what === "backup" ? { label: "manual" } : {});
      const job = r.job ? await waitForJob(r.job) : { status: "done", result: r };
      if (job.status !== "done") throw new Error(job.error ?? "The job failed.");
      if (what === "export") setDownload(job.result?.download ?? null);
      toast(what === "backup" ? "Backup created." : "Export ready.", "good");
      data.reload();
    } catch (e) {
      toast(errorText(e), "error");
    } finally {
      setBusy(null);
    }
  };
  const st = data.data?.status;
  const snaps: any[] = data.data?.snapshots ?? [];
  return (
    <Card title="Backups and export" id="backups">
      {st && (
        <div className="kv-list">
          <div><span>Automatic backups</span><span>{st.enabled ? <Status level="good">On{st.next_due ? ` · next ${fmtDateTime(st.next_due)}` : ""}</Status> : <Status level="warning">Off (turn on with synapse config)</Status>}</span></div>
          <div><span>Stored</span><span>{snaps.length} snapshot{snaps.length === 1 ? "" : "s"} · {fmtBytes(st.stored_bytes)}</span></div>
          <div><span>Folder</span><code className="path">{st.directory}</code></div>
          {st.last_error && <div><span>Last error</span><span className="error-text">{st.last_error}</span></div>}
        </div>
      )}
      <div className="row">
        <button className="btn" onClick={() => run("backup")} disabled={busy !== null}><Icon name="shield" size={15} /> {busy === "backup" ? "Backing up…" : "Back up now"}</button>
        <button className="btn" onClick={() => run("export")} disabled={busy !== null}><Icon name="download" size={15} /> {busy === "export" ? "Exporting…" : "Export everything (ZIP)"}</button>
        {download && <a className="btn btn-primary" href={download}>Download the export</a>}
      </div>
      <p className="hint">
        Exports contain Markdown, JSON, CSV and GraphML (Restricted notes are left out by default). Backups stay on this computer; deleting knowledge removes it
        from the vault and indexes, but older backups keep it until they expire. Restore with <code>synapse backup restore</code>.
      </p>
      {snaps.length > 0 ? (
        <ul className="list">
          {snaps.slice(0, 6).map((s) => (
            <li key={s.id} className="list-row">
              <Icon name="history" size={14} />
              <span className="list-title">{s.label || humanize(s.kind ?? s.reason ?? "snapshot")}</span>
              <span className="list-meta">{fmtDateTime(s.created)}{s.size ? ` · ${fmtBytes(s.size)}` : ""}</span>
            </li>
          ))}
        </ul>
      ) : (
        data.data && <Empty icon="shield" title="No backups yet" />
      )}
    </Card>
  );
}

const CHANNEL_LABEL: Record<string, string> = { ai: "AI provider", research: "Research" };

/** The local log of everything sent off this computer (research requests and external AI calls), blocked attempts included. */
function Activity() {
  const data = useApi<{ transmissions: any[] }>("/api/transmissions?limit=50");
  const rows = data.data?.transmissions ?? [];
  return (
    <Card title="Outbound activity" id="activity">
      <p className="hint">
        Every research request and every call to an AI provider outside this computer, newest first, including attempts that SYNAPSE blocked and why. Questions
        answered on this computer alone do not appear here. Downloads of the optional search and speech models are not listed.
      </p>
      {data.error ? (
        <div className="callout-box error"><Icon name="alert" />{errorText(data.error)}</div>
      ) : rows.length > 0 ? (
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr><th>When</th><th>Kind</th><th>To</th><th>Purpose</th><th>Result</th></tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td className="nowrap" title={fmtDateTime(r.ts)}>{fmtWhen(r.ts)}</td>
                  <td className="nowrap">{CHANNEL_LABEL[r.channel] ?? humanize(r.channel)}</td>
                  <td className="nowrap"><code>{r.destination}</code></td>
                  <td>{r.purpose}{r.summary ? <div className="muted small">{r.summary}</div> : null}</td>
                  <td>
                    {r.allowed ? (
                      <Status level="good">Sent{r.bytes_out ? ` · ${fmtBytes(r.bytes_out)}` : ""}</Status>
                    ) : (
                      <Status level="warning">Blocked{r.reason ? `: ${r.reason}` : ""}</Status>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : data.data ? (
        <Empty icon="shield" title="Nothing has been sent off this computer yet" />
      ) : (
        <Spinner />
      )}
    </Card>
  );
}
