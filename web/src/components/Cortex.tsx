import { useState } from "react";
import { Icon, type IconName } from "./Icon";
import { Markdown } from "./Markdown";

export interface CortexStep {
  key: string;
  agent: string;
  agent_name: string;
  label: string;
  status: string;
  detail?: string;
  provider?: string;
  ms?: number;
}

const STATUS_ICON: Record<string, IconName> = { running: "clock", done: "check", skipped: "dot", failed: "alert", warning: "alert" };
const SEVERITY_ICON: Record<string, IconName> = { important: "alert", warning: "alert", note: "info" };

/** Merge a live "cortex-step" event into the list of steps (a running step is replaced when it finishes). */
export function mergeStep(steps: CortexStep[] | undefined, step: CortexStep): CortexStep[] {
  const out = [...(steps ?? [])];
  const i = out.findIndex((s) => s.key === step.key);
  if (i >= 0) out[i] = { ...out[i], ...step };
  else out.push(step);
  return out;
}

/**
 * The CORTEX appraisal of an answer: which agents did which step, what the automated critic found, the evidence
 * profile and the final synthesis. Everything shown comes from the server's record of the investigation; the label
 * says plainly that it is an automated checklist, not an expert review.
 */
export function CortexPanel({ cortex, live, streaming }: { cortex?: any; live?: CortexStep[]; streaming?: boolean }) {
  const [open, setOpen] = useState(false);
  const steps: CortexStep[] = cortex?.steps ?? live ?? [];
  if (!cortex && !steps.length) return null;
  const findings: any[] = cortex?.findings ?? [];
  const serious = findings.filter((f) => f.severity === "important" || f.severity === "warning");
  const ran = steps.filter((s) => s.status !== "skipped");
  const final = cortex?.final;
  const revision = final?.revision;
  const missing: string[] = cortex?.prerequisites?.missing ?? [];

  if (streaming && !cortex) {
    const current = [...steps].reverse().find((s) => s.status === "running");
    return (
      <div className="cortex cortex-live" aria-live="polite">
        <Icon name="cpu" size={14} /> CORTEX · {ran.length} step{ran.length === 1 ? "" : "s"}
        {current ? <span className="muted"> · {current.agent_name}: {current.label.toLowerCase()}…</span> : null}
      </div>
    );
  }

  return (
    <div className={"cortex" + (serious.some((f) => f.severity === "important") ? " cortex-important" : "")}>
      <button className="cortex-head link-btn" onClick={() => setOpen(!open)} aria-expanded={open}>
        <Icon name={open ? "chevronDown" : "chevronRight"} size={14} />
        <Icon name="cpu" size={14} />
        <span>
          CORTEX appraisal · {cortex?.depth ?? "quick"} investigation · {ran.length} step{ran.length === 1 ? "" : "s"}
          {findings.length ? ` · ${findings.length} finding${findings.length === 1 ? "" : "s"}` : " · no concerns raised"}
        </span>
      </button>
      {!open && serious.length > 0 && (
        <ul className="cortex-findings compact">
          {serious.slice(0, 3).map((f) => (
            <li key={f.key} className={`finding finding-${f.severity}`}>
              <Icon name={SEVERITY_ICON[f.severity] ?? "info"} size={13} /> {f.title}
            </li>
          ))}
        </ul>
      )}
      {open && (
        <div className="cortex-body">
          <p className="muted small">{cortex?.label}</p>
          {cortex?.depth_reason && <p className="small">Depth: {cortex.depth} ({cortex.depth_reason}).</p>}
          {cortex?.frame?.reasoning?.length ? (
            <p className="small">Reasoning used: {cortex.frame.reasoning.join(", ")}{cortex.frame.interdisciplinary ? " · interdisciplinary" : ""}.</p>
          ) : null}

          {findings.length > 0 && (
            <>
              <h4>What the checks found</h4>
              <ul className="cortex-findings">
                {findings.map((f) => (
                  <li key={f.key} className={`finding finding-${f.severity}`}>
                    <Icon name={SEVERITY_ICON[f.severity] ?? "info"} size={13} />
                    <div>
                      <strong>{f.title}</strong> <span className="muted small">({f.agent?.toUpperCase()})</span>
                      {f.detail && <div className="small">{f.detail}</div>}
                    </div>
                  </li>
                ))}
              </ul>
            </>
          )}

          {(cortex?.evidence ?? []).length > 0 && (
            <>
              <h4>Evidence</h4>
              <ul className="cortex-lines">{cortex.evidence.map((l: string, i: number) => <li key={i}>{l}</li>)}</ul>
            </>
          )}

          {(final?.summary ?? []).length > 0 && (
            <>
              <h4>Final synthesis</h4>
              <ul className="cortex-lines">{final.summary.map((l: string, i: number) => <li key={i}>{l}</li>)}</ul>
            </>
          )}

          {revision?.text ? (
            <details className="cortex-revision">
              <summary>Revised answer, written by {revision.provider_label ?? "a model"} to address these concerns</summary>
              <Markdown text={revision.text} />
            </details>
          ) : revision?.reason ? (
            <p className="muted small cortex-note">Not revised: {revision.reason}.</p>
          ) : null}

          {missing.length > 0 && !(final?.summary ?? []).length && <p className="small">Not yet in your knowledge base: {missing.join(", ")}.</p>}

          <h4>Steps</h4>
          <ol className="cortex-steps">
            {steps.map((s) => (
              <li key={s.key} className={`step step-${s.status}`}>
                <Icon name={STATUS_ICON[s.status] ?? "dot"} size={13} />
                <span className="cortex-agent">{s.agent_name}</span>
                <span className="step-label">{s.label}</span>
                {s.detail && <span className="step-detail">{s.detail}</span>}
                {s.provider && s.provider !== "deterministic" && s.status !== "skipped" && !(s.detail ?? "").includes(s.provider) && (
                  <span className="badge">{s.provider}</span>
                )}
              </li>
            ))}
          </ol>
        </div>
      )}
    </div>
  );
}
