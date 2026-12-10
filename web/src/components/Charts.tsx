import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fmtNum } from "../lib/format";

/*
 * Charts follow the data-visualisation rules in DESIGN_SYSTEM.md: one hue for magnitude, 2px lines, a ~10% area
 * fill, hairline gridlines, thin bars with a 4px rounded data end, hover tooltips, and a table view for every chart.
 */
const LINE = "#4fd1e8";

/** Width of an element, tracked with a callback ref so it also works when the element appears after the first render. */
function useWidth<T extends HTMLElement>(): [(el: T | null) => void, number] {
  const [w, setW] = useState(0);
  const observer = useRef<ResizeObserver | null>(null);
  const ref = useCallback((el: T | null) => {
    observer.current?.disconnect();
    observer.current = null;
    if (!el) return;
    setW(Math.floor(el.getBoundingClientRect().width));
    observer.current = new ResizeObserver(([e]) => setW(Math.floor(e.contentRect.width)));
    observer.current.observe(el);
  }, []);
  useEffect(() => () => observer.current?.disconnect(), []);
  return [ref, w];
}

export function Sparkline({ values, label }: { values: number[]; label: string }) {
  const w = 120;
  const h = 34;
  if (values.length < 2) return null;
  const max = Math.max(...values, 1);
  const pts = values.map((v, i) => [(i / (values.length - 1)) * w, h - 3 - (v / max) * (h - 6)] as const);
  const d = pts.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(1)},${y.toFixed(1)}`).join("");
  return (
    <svg className="sparkline" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" role="img" aria-label={label}>
      <path d={`${d}L${w},${h}L0,${h}Z`} fill={LINE} opacity="0.1" />
      <path d={d} fill="none" stroke={LINE} strokeWidth="2" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
    </svg>
  );
}

export function StatTile({ label, value, sub, spark, sparkLabel }: { label: string; value: number | null | undefined; sub?: string; spark?: number[]; sparkLabel?: string }) {
  return (
    <div className="stat">
      <div className="stat-label">{label}</div>
      <div className="stat-value">{fmtNum(value)}</div>
      {sub && <div className="stat-sub">{sub}</div>}
      {spark && spark.length > 1 && <Sparkline values={spark} label={sparkLabel ?? label} />}
    </div>
  );
}

export interface Point {
  x: string;
  y: number;
  detail?: string;
}

/** A single-series line chart with crosshair + tooltip, and a table view. */
export function LineChart({ points, label, height = 180, yLabel }: { points: Point[]; label: string; height?: number; yLabel?: string }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const [table, setTable] = useState(false);
  const pad = { l: 40, r: 12, t: 10, b: 24 };
  const geo = useMemo(() => {
    const max = Math.max(1, ...points.map((p) => p.y));
    const step = niceStep(max / 4);
    const top = Math.ceil(max / step) * step;
    const iw = Math.max(10, width - pad.l - pad.r);
    const ih = height - pad.t - pad.b;
    const x = (i: number) => pad.l + (points.length < 2 ? iw / 2 : (i / (points.length - 1)) * iw);
    const y = (v: number) => pad.t + ih - (v / top) * ih;
    const ticks = Array.from({ length: Math.round(top / step) + 1 }, (_, i) => i * step);
    return { x, y, ticks, iw, ih };
  }, [points, width, height]);
  if (!points.length) return <div className="chart-empty">No data yet.</div>;
  const d = points.map((p, i) => `${i ? "L" : "M"}${geo.x(i).toFixed(1)},${geo.y(p.y).toFixed(1)}`).join("");
  const area = `${d}L${geo.x(points.length - 1)},${geo.y(0)}L${geo.x(0)},${geo.y(0)}Z`;
  const labelIdx = new Set([0, points.length - 1, Math.floor((points.length - 1) / 2)]);
  const onMove = (e: React.PointerEvent<SVGSVGElement>) => {
    const r = (e.currentTarget as SVGSVGElement).getBoundingClientRect();
    const rel = (e.clientX - r.left - pad.l) / Math.max(1, geo.iw);
    setHover(Math.max(0, Math.min(points.length - 1, Math.round(rel * (points.length - 1)))));
  };
  const h = hover !== null ? points[hover] : null;
  return (
    <div className="chart" ref={ref}>
      <div className="chart-tools">
        <button className="link-btn" onClick={() => setTable(!table)} aria-pressed={table}>
          {table ? "Chart" : "Table"}
        </button>
      </div>
      {table ? (
        <table className="data-table">
          <thead>
            <tr>
              <th>Period</th>
              <th className="num">{yLabel ?? "Value"}</th>
            </tr>
          </thead>
          <tbody>
            {points.map((p) => (
              <tr key={p.x}>
                <td>{p.x}</td>
                <td className="num">{fmtNum(p.y)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        width > 0 && (
          <svg width={width} height={height} role="img" aria-label={label} onPointerMove={onMove} onPointerLeave={() => setHover(null)}>
            {geo.ticks.map((t) => (
              <g key={t}>
                <line x1={pad.l} x2={width - pad.r} y1={geo.y(t)} y2={geo.y(t)} className="grid" />
                <text x={pad.l - 8} y={geo.y(t) + 4} className="axis" textAnchor="end">
                  {fmtNum(t)}
                </text>
              </g>
            ))}
            {points.map((p, i) =>
              labelIdx.has(i) ? (
                <text key={p.x} x={geo.x(i)} y={height - 6} className="axis" textAnchor={i === 0 ? "start" : i === points.length - 1 ? "end" : "middle"}>
                  {p.x}
                </text>
              ) : null,
            )}
            <path d={area} fill={LINE} opacity="0.1" />
            <path d={d} fill="none" stroke={LINE} strokeWidth="2" strokeLinejoin="round" />
            {/* Markers when there are too few points to form a line, and a direct label on the latest value. */}
            {points.length <= 3 &&
              points.map((p, i) => <circle key={p.x} cx={geo.x(i)} cy={geo.y(p.y)} r="4" fill={LINE} stroke="#0c1322" strokeWidth="2" />)}
            {hover === null && (
              <text
                x={geo.x(points.length - 1) + (points.length < 2 ? 10 : -6)}
                y={geo.y(points[points.length - 1].y) - 10}
                className="value-label"
                textAnchor={points.length < 2 ? "start" : "end"}
              >
                {fmtNum(points[points.length - 1].y)}
              </text>
            )}
            {h && hover !== null && (
              <g>
                <line x1={geo.x(hover)} x2={geo.x(hover)} y1={pad.t} y2={geo.y(0)} className="crosshair" />
                <circle cx={geo.x(hover)} cy={geo.y(h.y)} r="5" fill={LINE} stroke="#0c1322" strokeWidth="2" />
              </g>
            )}
          </svg>
        )
      )}
      {!table && h && hover !== null && (
        <div className="chart-tip" style={{ left: Math.min(Math.max(geo.x(hover), 70), width - 70) }}>
          <strong>{fmtNum(h.y)}</strong> {yLabel}
          <span>{h.x}</span>
          {h.detail && <span>{h.detail}</span>}
        </div>
      )}
    </div>
  );
}

function niceStep(raw: number): number {
  if (raw <= 1) return 1;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const f = raw / mag;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * mag;
}

export interface Bar {
  key: string;
  label: string;
  value: number;
  /** Identity colour shown as a small swatch beside the label (the bar itself stays in the magnitude hue). */
  swatch?: string;
  onClick?: () => void;
}

/** Ranked horizontal bars: magnitude in one hue, values as text, a hover title per bar. */
export function RankedBars({ bars, unit }: { bars: Bar[]; unit?: string }) {
  if (!bars.length) return <div className="chart-empty">No data yet.</div>;
  const max = Math.max(1, ...bars.map((b) => b.value));
  return (
    <ul className="bars">
      {bars.map((b) => (
        <li key={b.key} title={`${b.label}: ${fmtNum(b.value)}${unit ? " " + unit : ""}`}>
          <button className="bar-row" onClick={b.onClick} disabled={!b.onClick}>
            <span className="bar-label">
              {b.swatch && <span className="swatch" style={{ background: b.swatch }} aria-hidden="true" />}
              {b.label}
            </span>
            <span className="bar-track">
              <span className="bar-fill" style={{ width: `${Math.max(2, (b.value / max) * 100)}%` }} />
            </span>
            <span className="bar-value">{fmtNum(b.value)}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}
