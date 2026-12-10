"""The knowledge graph that the visualisation modes, connection search and discovery are computed from.

Nodes are notes; edges are the links the indexer extracted from them (typed relationships, wikilinks, source
references, project membership). Everything is derived from the vault, so the graph is never a second source of
truth: it is rebuilt when the vault index changes. Analyses are cached against the index epoch, so a vault with
tens of thousands of notes is analysed once per change, not once per request.

Edges follow the meaning of a relationship, not the file it is written in: "caused_by:: [[Dengue virus]]" in the
Dengue note becomes the edge Dengue virus → causes → Dengue.

Link suggestions are hypotheses computed from the structure of your own notes (shared neighbours) and the
similarity of their text. They are labelled as such and are never written to the vault without your approval.
"""

from __future__ import annotations

import heapq
import math
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

import networkx as nx
import numpy as np

from ..schema import relation_info
from ..util import iso, loads, normalize_name
from .taxonomy import domain_color, domain_group, domain_label

HIDDEN_TYPES = {"system"}
MAX_SUBGRAPH = 5000
HUB_DEGREE = 200  # notes with more links than this are not used as evidence that their neighbours are related
ESTABLISHED = {"accepted", "user", "verified", "source-supported", ""}


def edge_strength(kind: str, rel: str, status: str | None, confidence: float | None) -> float:
    """How strongly a link ties two notes together, from 0 (excluded) to 1 (an established relationship)."""
    status = (status or "").lower()
    if status in ("rejected", "retracted"):
        return 0.0
    if kind == "relation":
        base = 1.0 if status in ESTABLISHED else 0.45  # proposed by AI and not yet reviewed
        if isinstance(confidence, (int, float)):
            base *= max(0.3, min(1.0, float(confidence)))
        if relation_info(rel).category == "topical":
            base *= 0.6
        return round(base, 3)
    if rel == "supported_by":
        return 0.6
    return {"wikilink": 0.5, "embed": 0.5, "source_ref": 0.6}.get(kind, 0.35)


@dataclass
class _Graph:
    epoch: str
    nodes: dict[str, dict]
    edges: list[dict]
    g: nx.Graph
    adjacency: dict[str, list[int]] = field(default_factory=dict)  # node -> indexes into edges
    communities: dict[str, str] | None = None
    cluster_info: dict[str, dict] | None = None
    suggestions: list[dict] | None = None


class GraphService:
    def __init__(self, app):
        self.app = app
        self.db = app.db
        self._lock = threading.Lock()
        self._graph: _Graph | None = None

    # ------------------------------------------------------------------------------------------ building
    def _epoch(self) -> str:
        return self.db.get_meta("index_epoch") or "0"

    def graph(self) -> _Graph:
        epoch = self._epoch()
        with self._lock:
            if self._graph is None or self._graph.epoch != epoch:
                self._graph = self._build(epoch)
            return self._graph

    def _build(self, epoch: str) -> _Graph:
        nodes: dict[str, dict] = {}
        for r in self.db.query("SELECT id, title, type, domain, domains, status, evidence, privacy, importance, created, "
                               "updated, word_count, path FROM notes"):
            if r["type"] in HIDDEN_TYPES:
                continue
            domain = r["domain"]
            nodes[r["id"]] = {
                "id": r["id"], "title": r["title"], "type": r["type"], "domain": domain,
                "domain_label": domain_label(domain) if domain else None, "group": domain_group(domain),
                "color": domain_color(domain), "domains": loads(r["domains"], []), "status": r["status"],
                "evidence": r["evidence"], "privacy": r["privacy"], "importance": r["importance"],
                "created": r["created"], "updated": r["updated"], "words": r["word_count"], "path": r["path"],
                "degree": 0, "strength": 0.0,
            }
        g = nx.Graph()
        g.add_nodes_from(nodes)
        edges: list[dict] = []
        adjacency: dict[str, list[int]] = defaultdict(list)
        for r in self.db.query("SELECT id, src_id, dst_id, rel, kind, status, confidence, evidence, reversed, by "
                               "FROM links WHERE dst_id IS NOT NULL ORDER BY id"):
            src, dst = r["src_id"], r["dst_id"]
            if src not in nodes or dst not in nodes or src == dst:
                continue
            weight = edge_strength(r["kind"], r["rel"], r["status"], r["confidence"])
            if weight <= 0:
                continue
            start, end = (dst, src) if r["reversed"] else (src, dst)
            info = relation_info(r["rel"])
            edges.append({
                "id": r["id"], "source": start, "target": end, "rel": info.key, "label": info.label,
                "category": info.category, "directed": info.directed, "kind": r["kind"], "status": r["status"],
                "confidence": r["confidence"], "evidence": r["evidence"], "strength": weight, "color": info.color,
                "by": r["by"], "declared_in": src,
            })
            index = len(edges) - 1
            adjacency[start].append(index)
            adjacency[end].append(index)
            if g.has_edge(start, end):
                g[start][end]["weight"] = min(2.0, g[start][end]["weight"] + weight)
            else:
                g.add_edge(start, end, weight=weight)
        for a, b, data in g.edges(data=True):
            data["distance"] = 1.0 / data["weight"]
        for node_id, node in nodes.items():
            node["degree"] = g.degree(node_id)
            node["strength"] = round(g.degree(node_id, weight="weight"), 3)
        return _Graph(epoch=epoch, nodes=nodes, edges=edges, g=g, adjacency=dict(adjacency))

    # ------------------------------------------------------------------------------------------ clusters
    def _clusters(self, graph: _Graph) -> tuple[dict[str, str], dict[str, dict]]:
        with self._lock:
            if graph.communities is not None:
                return graph.communities, graph.cluster_info
        connected = graph.g.subgraph([n for n in graph.g if graph.g.degree(n) > 0])
        membership: dict[str, str] = {}
        if connected.number_of_nodes():
            parts = nx.community.louvain_communities(connected, weight="weight", resolution=1.0, seed=7)
            for part in sorted(parts, key=lambda p: (-len(p), min(p))):
                cid = f"c{len(set(membership.values())) + 1}"
                for n in part:
                    membership[n] = cid
        # Notes without links are grouped by discipline instead of becoming thousands of one-note clusters.
        for n, node in graph.nodes.items():
            if n not in membership:
                membership[n] = f"isolated:{node['domain'] or 'none'}"
        members: dict[str, list[str]] = defaultdict(list)
        for n, cid in membership.items():
            members[cid].append(n)
        info: dict[str, dict] = {}
        for cid, ids in members.items():
            domains = Counter(graph.nodes[n]["domain"] or "uncategorized" for n in ids)
            main_domain = domains.most_common(1)[0][0]
            top = sorted(ids, key=lambda n: (-graph.nodes[n]["strength"], -(graph.nodes[n]["importance"] or 0),
                                             graph.nodes[n]["title"]))
            isolated = cid.startswith("isolated:")
            hub = graph.nodes[top[0]]["title"]
            label = (f"Unlinked · {domain_label(main_domain) if main_domain != 'uncategorized' else 'Uncategorized'}"
                     if isolated else f"{hub} · {domain_label(main_domain) if main_domain != 'uncategorized' else 'mixed'}")
            internal = graph.g.subgraph(ids).number_of_edges() if not isolated else 0
            info[cid] = {
                "id": cid, "label": label, "size": len(ids), "isolated": isolated, "domain": main_domain,
                "group": domain_group(main_domain), "color": domain_color(main_domain),
                "domains": dict(domains.most_common(6)), "internal_edges": internal,
                "top": [{"id": n, "title": graph.nodes[n]["title"], "degree": graph.nodes[n]["degree"]} for n in top[:6]],
            }
        with self._lock:
            graph.communities, graph.cluster_info = membership, info
        return membership, info

    def overview(self) -> dict:
        """Universe mode: disciplines and clusters ("galaxies") and how strongly they are connected."""
        graph = self.graph()
        membership, info = self._clusters(graph)
        between: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0])
        for e in graph.edges:
            a, b = membership[e["source"]], membership[e["target"]]
            if a != b:
                key = (a, b) if a < b else (b, a)
                between[key][0] += e["strength"]
                between[key][1] += 1
        groups: dict[str, dict] = {}
        for node in graph.nodes.values():
            group = groups.setdefault(node["group"], {"group": node["group"], "notes": 0,
                                                      "color": domain_color(node["domain"])})
            group["notes"] += 1
        clusters = sorted(info.values(), key=lambda c: (c["isolated"], -c["size"]))
        return {
            "epoch": graph.epoch,
            "counts": {"notes": len(graph.nodes), "links": len(graph.edges),
                       "clusters": sum(1 for c in clusters if not c["isolated"]),
                       "unlinked_notes": sum(c["size"] for c in clusters if c["isolated"])},
            "clusters": clusters,
            "cluster_links": [{"source": a, "target": b, "strength": round(v[0], 3), "links": v[1]}
                              for (a, b), v in sorted(between.items(), key=lambda kv: -kv[1][0])],
            "groups": sorted(groups.values(), key=lambda gr: -gr["notes"]),
        }

    # ------------------------------------------------------------------------------------------ subgraphs
    def _payload(self, graph: _Graph, ids: set[str], *, extra: dict[str, dict] | None = None,
                 edge_filter=None, total: int | None = None) -> dict:
        membership, _info = self._clusters(graph)
        positions = self.positions(ids)
        nodes = []
        for n in ids:
            node = dict(graph.nodes[n])
            node["cluster"] = membership.get(n)
            if n in positions:
                node["position"] = positions[n]
            if extra and n in extra:
                node.update(extra[n])
            nodes.append(node)
        seen, edges = set(), []
        for n in ids:
            for index in graph.adjacency.get(n, []):
                if index in seen:
                    continue
                e = graph.edges[index]
                if e["source"] in ids and e["target"] in ids and (edge_filter is None or edge_filter(e)):
                    seen.add(index)
                    edges.append(e)
        nodes.sort(key=lambda x: (-x["strength"], x["title"]))
        return {"epoch": graph.epoch, "nodes": nodes, "edges": edges, "total": total if total is not None else len(nodes),
                "truncated": total is not None and total > len(nodes)}

    @staticmethod
    def _edge_filter(categories: list[str] | None, include_links: bool, min_strength: float):
        def keep(e: dict) -> bool:
            if e["strength"] < min_strength:
                return False
            if not include_links and e["kind"] != "relation":
                return False
            return not categories or e["category"] in categories
        return keep

    def subgraph(self, *, cluster: str | None = None, domain: str | None = None, group: str | None = None,
                 types: list[str] | None = None, since: str | None = None, until: str | None = None,
                 evidence: list[str] | None = None, statuses: list[str] | None = None,
                 categories: list[str] | None = None, include_links: bool = True, min_strength: float = 0.0,
                 query: str | None = None, limit: int = 1500) -> dict:
        """Notes matching the filters, the most connected first, with the links among them."""
        graph = self.graph()
        membership, _info = self._clusters(graph) if cluster else ({}, {})
        needle = (query or "").strip().casefold()
        matches = []
        for n, node in graph.nodes.items():
            if cluster and membership.get(n) != cluster:
                continue
            if domain and node["domain"] != domain and domain not in node["domains"]:
                continue
            if group and node["group"] != group:
                continue
            if types and node["type"] not in types:
                continue
            created = (node["created"] or "")[:10]
            if since and (not created or created < since[:10]):
                continue
            if until and (not created or created > until[:10]):
                continue
            if evidence and (node["evidence"] or "unknown") not in evidence:
                continue
            if statuses and (node["status"] or "none") not in statuses:
                continue
            if needle and needle not in node["title"].casefold():
                continue
            matches.append(n)
        limit = max(1, min(limit, MAX_SUBGRAPH))
        matches.sort(key=lambda n: (-graph.nodes[n]["strength"], -(graph.nodes[n]["importance"] or 0)))
        return self._payload(graph, set(matches[:limit]), total=len(matches),
                             edge_filter=self._edge_filter(categories, include_links, min_strength))

    def neighborhood(self, node_id: str, *, depth: int = 1, limit: int = 250, include_links: bool = True) -> dict:
        """Focus mode: a note and its intellectual neighbourhood, strongest connections first."""
        graph = self.graph()
        if node_id not in graph.nodes:
            raise KeyError(node_id)
        depth = max(1, min(depth, 3))
        limit = max(1, min(limit, MAX_SUBGRAPH))
        hops = {node_id: 0}
        best = {node_id: 1.0}
        frontier = [(-1.0, node_id)]
        while frontier and len(hops) < limit:
            neg, n = heapq.heappop(frontier)
            if -neg < best.get(n, 0) - 1e-9 or hops[n] >= depth:
                continue
            for index in graph.adjacency.get(n, []):
                e = graph.edges[index]
                if not include_links and e["kind"] != "relation":
                    continue
                other = e["target"] if e["source"] == n else e["source"]
                score = -neg * e["strength"]
                if score > best.get(other, 0):
                    best[other] = score
                    hops[other] = min(hops.get(other, 99), hops[n] + 1)
                    heapq.heappush(frontier, (-score, other))
        chosen = sorted(hops, key=lambda n: -best[n])[:limit]
        extra = {n: {"hop": hops[n], "relevance": round(best[n], 3)} for n in chosen}
        out = self._payload(graph, set(chosen), extra=extra, total=len(hops),
                            edge_filter=None if include_links else self._edge_filter(None, False, 0.0))
        out["center"] = node_id
        return out

    # ------------------------------------------------------------------------------------------ connections
    def relationship(self, edge_id: int) -> dict:
        """Describe one indexed connection and resolve its attached note references."""
        from ..vault.markdown import link_target

        row = self.db.one("SELECT src_id, sources FROM links WHERE id = ?", (edge_id,))
        if row is None:
            raise KeyError(edge_id)
        graph = self.graph()
        edge = next((graph.edges[i] for i in graph.adjacency.get(row["src_id"], [])
                     if graph.edges[i]["id"] == edge_id), None)
        if edge is None:
            raise KeyError(edge_id)

        sources = []
        for ref in dict.fromkeys(loads(row["sources"], [])):
            name = ref.removeprefix("[[").removesuffix("]]").split("|", 1)[0].split("#", 1)[0].strip()
            note = self.db.one("SELECT id, title FROM notes WHERE id = ? OR path = ? LIMIT 1", (name, name))
            if note is None:
                candidates = self.db.query(
                    "SELECT DISTINCT n.id, n.title FROM note_names nn JOIN notes n ON n.id = nn.note_id "
                    "WHERE nn.name = ? LIMIT 2", (normalize_name(link_target(name)),))
                note = candidates[0] if len(candidates) == 1 else None
            sources.append({"reference": ref, "note": dict(note) if note else None})

        def note_label(note_id: str) -> dict:
            return {"id": note_id, "title": graph.nodes[note_id]["title"]}

        return {**edge, "source_note": note_label(edge["source"]), "target_note": note_label(edge["target"]),
                "declaring_note": note_label(edge["declared_in"]), "sources": sources}

    def paths(self, source: str, target: str, *, k: int = 3, max_hops: int = 6, established_only: bool = False) -> dict:
        """Connection mode: the most meaningful chains of relationships between two notes."""
        graph = self.graph()
        for n in (source, target):
            if n not in graph.nodes:
                raise KeyError(n)
        g = graph.g
        if established_only:
            keep = {(e["source"], e["target"]) for e in graph.edges if e["kind"] == "relation" and
                    (e["status"] or "") in ESTABLISHED}
            g = nx.Graph()
            g.add_nodes_from(graph.g)
            g.add_edges_from((a, b, graph.g[a][b]) for a, b in graph.g.edges if (a, b) in keep or (b, a) in keep)
        found = []
        try:
            for path in nx.shortest_simple_paths(g, source, target, weight="distance"):
                if len(path) - 1 > max_hops:
                    break
                found.append(path)
                if len(found) >= max(1, min(k, 5)):
                    break
        except nx.NetworkXNoPath:
            pass
        out_paths = []
        for path in found:
            steps, weakest = [], 1.0
            for a, b in zip(path, path[1:]):
                step = self._best_edge(graph, a, b)
                weakest = min(weakest, step["strength"])
                steps.append(step)
            out_paths.append({
                "nodes": [{"id": n, "title": graph.nodes[n]["title"], "type": graph.nodes[n]["type"],
                           "domain": graph.nodes[n]["domain"]} for n in path],
                "steps": steps, "hops": len(path) - 1, "weakest": weakest,
                "established": all(s["kind"] == "relation" and (s["status"] or "") in ESTABLISHED for s in steps),
                "text": self._narrate(graph, path, steps),
            })
        return {"source": source, "target": target, "paths": out_paths,
                "note": None if out_paths else "No chain of links connects these notes within "
                                               f"{max_hops} steps" + (" using established relationships only." if
                                                                      established_only else ".")}

    @staticmethod
    def _best_edge(graph: _Graph, a: str, b: str) -> dict:
        candidates = [graph.edges[i] for i in graph.adjacency.get(a, [])
                      if {graph.edges[i]["source"], graph.edges[i]["target"]} == {a, b}]
        e = max(candidates, key=lambda x: (x["kind"] == "relation", x["strength"]))
        forward = e["source"] == a
        info = relation_info(e["rel"])
        return {"from": a, "to": b, "rel": e["rel"], "reads": info.label if forward else info.inverse,
                "kind": e["kind"], "status": e["status"], "strength": e["strength"], "category": e["category"],
                "edge": e["id"]}

    @staticmethod
    def _narrate(graph: _Graph, path: list[str], steps: list[dict]) -> str:
        text = graph.nodes[path[0]]["title"]
        for step, n in zip(steps, path[1:]):
            verb = step["reads"] if step["kind"] == "relation" else "is linked to"
            if step["kind"] == "relation" and (step["status"] or "") not in ESTABLISHED:
                verb += " (proposed, unreviewed)"
            text += f" —{verb}→ {graph.nodes[n]['title']}"
        return text

    # ------------------------------------------------------------------------------------------ time
    def timeline(self, *, bucket: str = "month") -> dict:
        """Timeline mode: how the knowledge base grew, by discipline group and note type."""
        graph = self.graph()
        bucket = bucket if bucket in ("day", "month", "year") else "month"
        width = {"day": 10, "month": 7, "year": 4}[bucket]
        by_bucket: dict[str, Counter] = defaultdict(Counter)
        by_type: dict[str, Counter] = defaultdict(Counter)
        undated = 0
        for node in graph.nodes.values():
            created = (node["created"] or "")[:width]
            if len(created) < width:
                undated += 1
                continue
            by_bucket[created][node["group"]] += 1
            by_type[created][node["type"]] += 1
        conversations = Counter((r["created"] or "")[:width] for r in self.db.query(
            "SELECT created FROM conversations WHERE private = 0"))
        series, total = [], 0
        for key in sorted(by_bucket):
            added = sum(by_bucket[key].values())
            total += added
            series.append({"period": key, "added": added, "total": total, "groups": dict(by_bucket[key]),
                           "types": dict(by_type[key]), "conversations": conversations.get(key, 0)})
        return {"bucket": bucket, "series": series, "undated": undated}

    # ------------------------------------------------------------------------------------------ research & projects
    def research_view(self, note_id: str, *, limit: int = 200) -> dict:
        """Research mode: the sources, claims, evidence, hypotheses and contradictions around a topic."""
        graph = self.graph()
        if note_id not in graph.nodes:
            raise KeyError(note_id)
        around = self.neighborhood(note_id, depth=1, limit=limit)
        ids = {n["id"] for n in around["nodes"]}
        nodes = {n["id"]: n for n in around["nodes"]}
        edges = list(around["edges"])
        marks = ",".join("?" * len(ids))
        claim_rows = self.db.query(f"SELECT * FROM claims WHERE note_id IN ({marks}) ORDER BY note_id, line", tuple(ids))
        evidence_levels: Counter = Counter()
        claim_status: Counter = Counter()
        for c in claim_rows[:400]:
            cid = f"claim:{c['id']}"
            status = c["status"] or "unknown"
            claim_status[status] += 1
            nodes[cid] = {"id": cid, "title": c["text"][:160], "type": "claim", "status": status,
                          "evidence": c["evidence"], "confidence": c["confidence"], "note_id": c["note_id"],
                          "by": c["by"], "color": "#e2e8f0", "degree": 1, "strength": 0.0}
            edges.append({"id": f"{cid}:in", "source": c["note_id"], "target": cid, "rel": "states", "label": "states",
                          "category": "evidential", "directed": True, "kind": "claim", "status": status,
                          "strength": 0.5})
            for src in loads(c["sources"], []):
                if src in graph.nodes:
                    if src not in nodes:
                        nodes[src] = dict(graph.nodes[src])
                    edges.append({"id": f"{cid}:{src}", "source": cid, "target": src, "rel": "supported_by",
                                  "label": "is supported by", "category": "evidential", "directed": True,
                                  "kind": "citation", "status": status, "strength": 0.6})
        source_ids = [n for n in nodes if nodes[n].get("type") in ("source", "document")]
        if source_ids:
            marks = ",".join("?" * len(source_ids))
            for s in self.db.query(f"SELECT note_id, evidence_level, study_design, retracted, peer_reviewed, year "
                                   f"FROM sources WHERE note_id IN ({marks})", tuple(source_ids)):
                level = s["evidence_level"] or s["study_design"] or "unknown"
                evidence_levels[level] += 1
                nodes[s["note_id"]].update({"evidence_level": level, "retracted": bool(s["retracted"]),
                                            "peer_reviewed": s["peer_reviewed"], "year": s["year"]})
        contradictions = [e for e in edges if e.get("rel") == "contradicts"]
        disputed = [n for n in nodes.values() if n.get("type") == "claim" and
                    (n.get("status") or "") in ("disputed", "contradicted", "superseded", "retracted")]
        questions = [n for n in nodes.values() if n.get("type") in ("question", "hypothesis")]
        return {
            "center": note_id, "nodes": list(nodes.values()), "edges": edges,
            "summary": {"sources": len(source_ids), "claims": sum(claim_status.values()),
                        "claim_status": dict(claim_status), "evidence_levels": dict(evidence_levels),
                        "contradictions": len(contradictions), "disputed_claims": len(disputed),
                        "open_questions": len(questions)},
        }

    def project_view(self, project_id: str, *, limit: int = 300) -> dict:
        """Project mode: what a project draws on — its notes, documents, questions and the concepts around them."""
        graph = self.graph()
        if project_id not in graph.nodes:
            raise KeyError(project_id)
        members = {project_id}
        for index in graph.adjacency.get(project_id, []):
            e = graph.edges[index]
            members.add(e["target"] if e["source"] == project_id else e["source"])
        core = set(members)
        for n in list(core):
            if n == project_id:
                continue
            for index in sorted(graph.adjacency.get(n, []), key=lambda i: -graph.edges[i]["strength"])[:8]:
                e = graph.edges[index]
                if e["kind"] == "relation":
                    members.add(e["target"] if e["source"] == n else e["source"])
            if len(members) >= limit:
                break
        extra = {n: {"in_project": n in core} for n in members}
        out = self._payload(graph, set(list(members)[:limit]), extra=extra)
        out["center"] = project_id
        marks = ",".join("?" * len(core))
        out["tasks"] = [dict(r) for r in self.db.query(
            f"SELECT t.*, n.title AS note_title FROM tasks t JOIN notes n ON n.id = t.note_id "
            f"WHERE t.note_id IN ({marks}) ORDER BY t.done, t.due IS NULL, t.due", tuple(core))]
        out["questions"] = [dict(r) for r in self.db.query(
            f"SELECT q.*, n.title AS note_title FROM questions q JOIN notes n ON n.id = q.note_id "
            f"WHERE q.note_id IN ({marks}) ORDER BY q.answered, n.title", tuple(core))]
        return out

    # ------------------------------------------------------------------------------------------ discovery
    def note_vectors(self) -> tuple[list[str], np.ndarray, str, bool] | None:
        """One vector per note (the mean of its passages). Returns ids, unit vectors, model, semantic?"""
        search = self.app.search
        candidates = []
        if getattr(search, "neural", None) is not None:
            candidates.append((search.neural.name, True))
        candidates.append((search.lexical.name, False))
        graph = self.graph()
        for model, semantic in candidates:
            loaded = search.vectors.load("chunks", model)
            if loaded.matrix is None:
                continue
            sums: dict[str, np.ndarray] = {}
            counts: Counter = Counter()
            for note_id, vec in zip(loaded.note_ids, loaded.matrix):
                if note_id not in graph.nodes:
                    continue
                sums[note_id] = sums[note_id] + vec if note_id in sums else vec.astype(np.float32).copy()
                counts[note_id] += 1
            if semantic and len(sums) < 0.6 * max(1, len(graph.nodes)):
                continue  # too few notes have neural vectors yet; fall back to vocabulary overlap
            ids = sorted(sums)
            if not ids:
                continue
            matrix = np.vstack([sums[i] / counts[i] for i in ids]).astype(np.float32)
            norms = np.linalg.norm(matrix, axis=1, keepdims=True)
            matrix = matrix / np.where(norms == 0, 1.0, norms)
            return ids, matrix, model, semantic
        return None

    def suggest_links(self, *, limit: int = 40, refresh: bool = False) -> list[dict]:
        """Plausible but unrecorded relationships between your notes (Discovery mode). Hypotheses, not facts."""
        graph = self.graph()
        with self._lock:
            if graph.suggestions is not None and not refresh:
                return graph.suggestions[:limit]
        g = graph.g
        pairs: dict[tuple[str, str], dict] = {}

        def entry(a: str, b: str) -> dict:
            key = (a, b) if a < b else (b, a)
            return pairs.setdefault(key, {"shared": [], "adamic_adar": 0.0, "similarity": None})

        for connector in g:
            degree = g.degree(connector)
            if degree < 2 or degree > HUB_DEGREE:
                continue
            weight = 1.0 / math.log(degree + 1)
            neighbours = sorted(g.neighbors(connector))
            for i, a in enumerate(neighbours):
                for b in neighbours[i + 1:]:
                    if g.has_edge(a, b):
                        continue
                    item = entry(a, b)
                    item["adamic_adar"] += weight
                    if len(item["shared"]) < 5:
                        item["shared"].append(connector)
        vectors = self.note_vectors()
        model, semantic = None, False
        if vectors is not None:
            ids, matrix, model, semantic = vectors
            threshold = 0.78 if semantic else 0.45
            for start in range(0, len(ids), 1024):
                block = matrix[start:start + 1024] @ matrix.T
                for row_index, row in enumerate(block):
                    a_index = start + row_index
                    row[a_index] = -1.0
                    top = np.argpartition(-row, min(5, len(ids) - 1))[:6] if len(ids) > 6 else np.argsort(-row)
                    for b_index in top:
                        sim = float(row[b_index])
                        if sim < threshold or b_index == a_index:
                            continue
                        a, b = ids[a_index], ids[int(b_index)]
                        if g.has_edge(a, b):
                            continue
                        item = entry(a, b)
                        item["similarity"] = round(max(sim, item["similarity"] or 0.0), 3)
        if not pairs:
            with self._lock:
                graph.suggestions = []
            return []
        top_aa = max((p["adamic_adar"] for p in pairs.values()), default=0.0) or 1.0
        out = []
        for (a, b), p in pairs.items():
            na, nb = graph.nodes[a], graph.nodes[b]
            if "source" in (na["type"], nb["type"]) and "document" in (na["type"], nb["type"]):
                continue
            structural = p["adamic_adar"] / top_aa
            textual = p["similarity"] or 0.0
            if structural < 0.15 and textual == 0.0:
                continue
            cross = na["group"] != nb["group"] or (na["domain"] or "") != (nb["domain"] or "")
            score = 0.55 * structural + 0.45 * (textual if semantic else textual * 0.6)
            if p["shared"] and p["similarity"]:
                score += 0.1  # both kinds of evidence agree
            if na["group"] != nb["group"]:
                score *= 1.15  # interdisciplinary connections are what discovery is for
            reasons = []
            if p["shared"]:
                names = ", ".join(graph.nodes[s]["title"] for s in p["shared"][:3])
                reasons.append(f"both are linked to {names}")
            if p["similarity"]:
                reasons.append(("their notes discuss closely related ideas" if semantic else
                                "their notes share much of their vocabulary") + f" (similarity {p['similarity']:.2f})")
            out.append({
                "a": {"id": a, "title": na["title"], "domain": na["domain"], "group": na["group"], "type": na["type"]},
                "b": {"id": b, "title": nb["title"], "domain": nb["domain"], "group": nb["group"], "type": nb["type"]},
                "score": round(min(score, 1.0), 3), "shared": p["shared"], "similarity": p["similarity"],
                "similarity_model": model if p["similarity"] else None, "semantic": semantic if p["similarity"] else None,
                "interdisciplinary": na["group"] != nb["group"], "cross_domain": cross,
                "why": "; ".join(reasons), "status": "hypothesis",
            })
        out.sort(key=lambda s: -s["score"])
        out = out[:500]
        with self._lock:
            graph.suggestions = out
        return out[:limit]

    # ------------------------------------------------------------------------------------------ statistics
    def stats(self) -> dict:
        graph = self.graph()
        g = graph.g
        by_type = Counter(n["type"] for n in graph.nodes.values())
        by_group = Counter(n["group"] for n in graph.nodes.values())
        by_domain = Counter(n["domain"] or "uncategorized" for n in graph.nodes.values())
        categories = Counter(e["category"] for e in graph.edges if e["kind"] == "relation")
        statuses = Counter((e["status"] or "none") for e in graph.edges if e["kind"] == "relation")
        unresolved = [{"name": r["dst_name"], "references": r["n"]} for r in self.db.query(
            "SELECT dst_name, COUNT(DISTINCT src_id) AS n FROM links WHERE dst_id IS NULL AND kind IN "
            "('relation', 'wikilink', 'embed') GROUP BY lower(dst_name) ORDER BY n DESC, dst_name LIMIT 25")]
        hubs = sorted(graph.nodes.values(), key=lambda n: -n["strength"])[:10]
        components = nx.number_connected_components(g) if g.number_of_nodes() else 0
        isolated = sum(1 for n in g if g.degree(n) == 0)
        return {
            "epoch": graph.epoch, "notes": len(graph.nodes), "links": len(graph.edges),
            "relations": sum(categories.values()), "relation_categories": dict(categories),
            "relation_status": dict(statuses), "by_type": dict(by_type), "by_group": dict(by_group),
            "top_domains": dict(by_domain.most_common(15)),
            "average_degree": round(2 * g.number_of_edges() / g.number_of_nodes(), 2) if g.number_of_nodes() else 0,
            "components": components, "unlinked_notes": isolated,
            "hubs": [{"id": n["id"], "title": n["title"], "degree": n["degree"]} for n in hubs],
            "missing_notes": unresolved,
        }

    # ------------------------------------------------------------------------------------------ layout
    def positions(self, ids: set[str] | None = None) -> dict[str, dict]:
        if ids is not None and not ids:
            return {}
        if ids is not None and len(ids) <= 900:
            marks = ",".join("?" * len(ids))
            rows = self.db.query(f"SELECT * FROM layout_positions WHERE node_id IN ({marks})", tuple(ids))
        else:
            rows = self.db.query("SELECT * FROM layout_positions")
        out = {}
        for r in rows:
            if ids is None or r["node_id"] in ids:
                out[r["node_id"]] = {"x": r["x"], "y": r["y"], "z": r["z"]}
        return out

    def save_positions(self, items: list[dict[str, Any]]) -> int:
        """Remember where the interface placed notes, so the layout is stable between visits and devices."""
        graph = self.graph()
        now = iso()
        rows = []
        for item in items[:50_000]:
            node_id = str(item.get("id") or "")
            if node_id not in graph.nodes:
                continue
            try:
                x, y = float(item["x"]), float(item["y"])
                z = float(item["z"]) if item.get("z") is not None else None
            except (KeyError, TypeError, ValueError):
                continue
            if not all(math.isfinite(v) for v in (x, y) + ((z,) if z is not None else ())):
                continue
            rows.append((node_id, x, y, z, now))
        if rows:
            with self.db.transaction():
                self.db.executemany("INSERT OR REPLACE INTO layout_positions(node_id, x, y, z, updated) "
                                    "VALUES(?,?,?,?,?)", rows)
        return len(rows)
