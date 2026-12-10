import { useEffect, useRef } from "react";

export interface FieldNode {
  color: string;
  r?: number;
}

/**
 * The animated network behind the pairing screen and the command-center header. Decorative only (aria-hidden):
 * when given `nodes`/`links` it draws the shape of the real knowledge graph; it never presents activity as data.
 * Stills itself for reduced motion.
 */
export function NeuralBackdrop({ nodes, links, className }: { nodes?: FieldNode[]; links?: [number, number][]; className?: string }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches || document.documentElement.dataset.motion === "reduced";
    const palette = ["#4fd1e8", "#2dd4bf", "#a78bfa", "#338ced"];
    const count = nodes?.length ?? 46;
    const pts = Array.from({ length: count }, (_, i) => ({
      x: Math.random(),
      y: Math.random(),
      vx: (Math.random() - 0.5) * 0.00035,
      vy: (Math.random() - 0.5) * 0.00035,
      c: nodes?.[i]?.color ?? palette[i % palette.length],
      r: nodes?.[i]?.r ?? 1.2 + Math.random() * 1.8,
    }));
    let w = 0;
    let h = 0;
    const resize = () => {
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      w = canvas.clientWidth;
      h = canvas.clientHeight;
      canvas.width = w * dpr;
      canvas.height = h * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(canvas);
    let frame = 0;
    const draw = () => {
      ctx.clearRect(0, 0, w, h);
      const pairs: [number, number][] = links ?? [];
      if (!links) {
        for (let i = 0; i < pts.length; i++)
          for (let j = i + 1; j < pts.length; j++) {
            const dx = (pts[i].x - pts[j].x) * w;
            const dy = (pts[i].y - pts[j].y) * h;
            if (dx * dx + dy * dy < 120 * 120) pairs.push([i, j]);
          }
      }
      ctx.lineWidth = 1;
      for (const [a, b] of pairs) {
        const p = pts[a];
        const q = pts[b];
        if (!p || !q) continue;
        ctx.strokeStyle = "rgba(79, 209, 232, 0.12)";
        ctx.beginPath();
        ctx.moveTo(p.x * w, p.y * h);
        ctx.lineTo(q.x * w, q.y * h);
        ctx.stroke();
      }
      for (const p of pts) {
        ctx.fillStyle = p.c;
        ctx.globalAlpha = 0.75;
        ctx.beginPath();
        ctx.arc(p.x * w, p.y * h, p.r, 0, Math.PI * 2);
        ctx.fill();
        ctx.globalAlpha = 1;
        if (!reduced) {
          p.x += p.vx;
          p.y += p.vy;
          if (p.x < 0.02 || p.x > 0.98) p.vx *= -1;
          if (p.y < 0.02 || p.y > 0.98) p.vy *= -1;
        }
      }
      if (!reduced && !document.hidden) frame = requestAnimationFrame(draw);
    };
    draw();
    const vis = () => {
      cancelAnimationFrame(frame);
      if (!document.hidden && !reduced) frame = requestAnimationFrame(draw);
    };
    document.addEventListener("visibilitychange", vis);
    return () => {
      cancelAnimationFrame(frame);
      ro.disconnect();
      document.removeEventListener("visibilitychange", vis);
    };
  }, [nodes, links]);
  return <canvas ref={ref} className={"neural " + (className ?? "")} aria-hidden="true" />;
}
