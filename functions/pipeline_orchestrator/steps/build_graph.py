"""FUNCTION 3 — build_graph
Catalyst component: Job Function (Python), step 3 of the pipeline Circuit.

Materialises the criminal network as edge tables:
  PersonEdge   co-accused pairs (hashes) with co-occurrence weight
  PersonStats  per-hash case count + degree + community id (union-find)
No graph database required — the point the architecture makes.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations

from common.db import insert_rows, log_step, truncate, zcql_all
from common.unionfind import UnionFind


def run(app, payload: dict) -> dict:
    by_case: dict = defaultdict(list)
    case_count: Counter = Counter()
    for r in zcql_all(app, "SELECT CaseMasterID, PersonHash FROM Accused"):
        by_case[r["CaseMasterID"]].append(r["PersonHash"])
        case_count[r["PersonHash"]] += 1

    edges: Counter = Counter()
    for hashes in by_case.values():
        for a, b in combinations(sorted(set(hashes)), 2):
            edges[(a, b)] += 1

    uf = UnionFind()
    degree: Counter = Counter()
    for (a, b), w in edges.items():
        uf.union(a, b)
        degree[a] += 1
        degree[b] += 1

    truncate(app, "PersonEdge")
    n_edges = insert_rows(app, "PersonEdge", [
        {"HashA": a, "HashB": b, "Weight": w, "EdgeType": "CO_ACCUSED"}
        for (a, b), w in edges.items()])

    comp_of = {n: root for root, members in uf.components().items() for n in members}
    truncate(app, "PersonStats")
    n_person = insert_rows(app, "PersonStats", [
        {"PersonHash": h, "CaseCount": c, "Degree": degree.get(h, 0),
         "CommunityID": comp_of.get(h, h)[:12]}
        for h, c in case_count.items()])

    log_step(app, "build_graph", len(case_count), n_edges + n_person)
    communities = {}
    for root, members in uf.components().items():
        if len(members) >= 3:
            communities[root[:12]] = len(members)
    return {"status": "ok", "edges": n_edges, "persons": n_person,
            "communities_3plus": len(communities)}
