"""SECTIONS 5 and 6 - neighbourhood scanning, connected components, merging (SM).

HOW IT WORKS
    1. SCAN: for each occupied section, visit its 26 neighbours (3x3x3 minus centre). Empty
       neighbours are marked EMPTY_NEIGHBOUR; occupied ones are compared with the centre.
    2. COMPONENT CONTINUATION: an object appearing in two neighbouring sections is ONE
       component continuing across the boundary (same original CAD object id). Union-find merges
       the fragments, so recursion/"repeat scan for newly found sections" is automatic and
       terminates (each section is visited once; a `scan_limit` guards pathological input).
    3. TOPOLOGICAL CONNECTION BETWEEN DIFFERENT OBJECTS (assemblies such as beam+column) is
       created ONLY by explicit `connects_to` metadata. Spatial proximity alone never connects
       objects (spec 5.4) - they are recorded as `close_pairs` for clearance analysis instead.
    4. MERGE: each component's section list becomes its SM<...> representation with bounds,
       volume estimate and state COMPONENT_IDENTIFIED (or INCOMPLETE if the limit was hit).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..core.geometry import AABB


class UnionFind:
    def __init__(self): self.p = {}
    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]; x = self.p[x]
        return x
    def union(self, a, b): self.p[self.find(a)] = self.find(b)


@dataclass
class Component:
    """A reconstructed engineering component (spec 6.4): merged fragments of one CAD object."""
    id: str
    object_id: str
    sections: list = field(default_factory=list)      # SM<...>: list of section q tuples
    bounds: AABB = None
    group_id: str = ""                                # connected assembly (explicit topology only)
    state: str = "COMPONENT_DETECTED"
    unprocessed: list = field(default_factory=list)


@dataclass
class ScanResult:
    components: dict                  # component id -> Component
    groups: dict                      # group id -> [component ids]
    candidate_pairs: set              # frozenset({objA,objB}) of objects within neighbouring sections
    section_links: dict               # section q -> {neighbour q: [shared object ids]}
    empty_neighbours: int = 0
    unknown_relationships: list = field(default_factory=list)


def scan_and_merge(model, matrix, scan_limit: int = 10_000_000, radius_cells: int = 1) -> ScanResult:
    objs = model.by_id()
    links, pair_t, empty_n, visits = {}, set(), 0, 0
    incomplete = False
    for sec in matrix.occupied():
        visits += 1
        if visits > scan_limit:                       # spec 6.3 "scanning limit reached"
            incomplete = True
            break
        for nq, _kind in matrix.neighbours_of(sec.q, radius_cells):
            nsec = matrix.sections.get(nq)
            if nsec is None or nsec.empty:
                empty_n += 1                          # EMPTY_NEIGHBOUR - skip all geometry work
                continue
            shared = sorted(set(sec.fragments) & set(nsec.fragments)) if radius_cells == 1 or max(abs(a - b) for a, b in zip(sec.q, nq)) == 1 else []
            if shared:
                links.setdefault(sec.q, {})[nq] = shared
                sec.neighbours[nq] = {"shared_objects": shared}
            if nq > sec.q:                            # each neighbouring cell pair is visited once (symmetric)
                for a in sec.fragments:               # different objects nearby -> clearance candidates only
                    for b in nsec.fragments:
                        if a != b:
                            pair_t.add((a, b) if a < b else (b, a))
        fr = sorted(sec.fragments)
        for i, a in enumerate(fr):                    # objects sharing the SAME section
            for b in fr[i + 1:]:
                pair_t.add((a, b))
    pairs = {frozenset(t) for t in pair_t}

    # Components: one per CAD object, merged across all its sections (union-find over sections).
    uf = UnionFind()
    for q, nbrs in links.items():
        for nq, shared in nbrs.items():
            for oid in shared:
                uf.union((oid, q), (oid, nq))
    comps, by_obj_root = {}, {}
    for sec in matrix.occupied():
        for oid in sec.fragments:
            by_obj_root.setdefault((oid, uf.find((oid, sec.q))), []).append(sec.q)
    for (oid, _root), qs in by_obj_root.items():
        cid = oid if oid not in comps else f"{oid}#{len(comps)}"
        box = None
        for q in qs:
            b = matrix.sections[q].bounds
            box = b if box is None else box.union(b)
        comps[cid] = Component(cid, oid, sorted(qs), objs[oid].aabb(),
                               state="INCOMPLETE" if incomplete else "COMPONENT_IDENTIFIED",
                               unprocessed=[] if not incomplete else ["scan limit reached"])
    # Assemblies: explicit topology only (never proximity).
    g = UnionFind()
    for o in model.objects:
        g.find(o.id)
        for other in o.connects_to:
            if other in objs:
                g.union(o.id, other)
    groups = {}
    for c in comps.values():
        gid = "G:" + g.find(c.object_id)
        c.group_id = gid
        groups.setdefault(gid, []).append(c.id)
    return ScanResult(comps, groups, pairs, links, empty_n)
