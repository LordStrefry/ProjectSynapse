/// <reference lib="es2022" />
import Graph from "graphology";
import forceAtlas2 from "graphology-layout-forceatlas2";

/*
 * ForceAtlas2 in our own module worker. The library's bundled worker is created from a blob: URL, which the
 * interface's Content-Security-Policy (worker-src 'self') forbids, so the layout runs here instead. Positions
 * stream back every few iterations so the graph settles visibly (or once, at the end, for reduced motion).
 */
interface Job {
  nodes: { id: string; x: number; y: number; size: number }[];
  edges: { source: string; target: string; weight: number }[];
  iterations: number;
  chunk: number;
}

const ctx = self as unknown as { postMessage(m: unknown): void; onmessage: ((e: MessageEvent<Job>) => void) | null };

ctx.onmessage = (e) => {
  const { nodes, edges, iterations, chunk } = e.data;
  const g = new Graph({ multi: true, type: "mixed" });
  for (const n of nodes) g.addNode(n.id, { x: n.x, y: n.y, size: n.size });
  for (const ed of edges) if (g.hasNode(ed.source) && g.hasNode(ed.target) && ed.source !== ed.target) g.addEdge(ed.source, ed.target, { weight: ed.weight });
  const settings = { ...forceAtlas2.inferSettings(g), barnesHutOptimize: g.order > 400, adjustSizes: false, gravity: 1.2, scalingRatio: 6, slowDown: 2 };
  let done = 0;
  while (done < iterations) {
    const step = Math.min(chunk, iterations - done);
    forceAtlas2.assign(g, { iterations: step, settings, getEdgeWeight: "weight" });
    done += step;
    const positions = new Float32Array(g.order * 2);
    let i = 0;
    g.forEachNode((_k, a) => {
      positions[i++] = a.x;
      positions[i++] = a.y;
    });
    ctx.postMessage({ positions, done, total: iterations });
  }
};
