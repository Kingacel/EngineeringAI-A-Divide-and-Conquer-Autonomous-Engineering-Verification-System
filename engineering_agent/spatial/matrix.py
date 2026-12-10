"""SECTION 4 - 3D segmentation and the spatial matrix M[Q1][Q2][Q3].

HOW IT WORKS
    The model's bounding box is cut into a regular grid of `cell` mm. Cell (q1,q2,q3) is the
    section M<q1,q2,q3> with explicit min/max X,Y,Z. Each object contributes one GEOMETRY
    FRAGMENT to every cell its parts overlap (a pipe contributes per-segment boxes, so a long
    diagonal pipe does not claim cells it never visits). Cells with no fragments are stored as
    EMPTY so spatial positions are kept but no geometry work is done there (spec 4.4).
    The matrix is a dict keyed by (q1,q2,q3) - a sparse 3D array, so huge sites stay cheap.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from ..core import states as S
from ..core.geometry import AABB


@dataclass
class Section:
    """One spatial section M<Q1,Q2,Q3> (spec 4.2 data structure)."""
    q: tuple
    bounds: AABB
    fragments: dict = field(default_factory=dict)      # object_id -> number of fragment boxes in this cell
    status: str = "EMPTY_SECTION"
    neighbours: dict = field(default_factory=dict)     # neighbour q -> relationship info
    verification: str = "PENDING"
    results: list = field(default_factory=list)

    @property
    def id(self): return "M<%d,%d,%d>" % self.q
    @property
    def empty(self): return not self.fragments


class SpatialMatrix:
    def __init__(self, bounds: AABB, cell: float):
        if cell <= 0:
            raise ValueError("cell size must be positive")
        self.cell, self.origin = float(cell), bounds.lo
        size = bounds.size
        self.dims = tuple(max(1, math.ceil(s / cell)) for s in size)     # section count per axis
        self.sections: dict = {}
        self.state = "SEGMENTATION_PENDING"

    # -- coordinates --------------------------------------------------------------------
    def index_of(self, p):
        return tuple(min(self.dims[i] - 1, max(0, int((p[i] - self.origin[i]) // self.cell))) for i in range(3))

    def cell_bounds(self, q):
        lo = tuple(self.origin[i] + q[i] * self.cell for i in range(3))
        return AABB(lo, tuple(v + self.cell for v in lo))

    def section(self, q):
        """Get or lazily create a section (EMPTY until a fragment is added)."""
        if q not in self.sections:
            self.sections[q] = Section(q, self.cell_bounds(q), status="EMPTY_SECTION")
        return self.sections[q]

    def inside(self, q): return all(0 <= q[i] < self.dims[i] for i in range(3))

    # -- segmentation -------------------------------------------------------------------
    def insert(self, object_id, shape):
        """Spec 4.4: assign every part of the object to the cells it overlaps."""
        touched = set()
        for box in shape.parts():
            lo, hi = self.index_of(box.lo), self.index_of(box.hi)
            for i in range(lo[0], hi[0] + 1):
                for j in range(lo[1], hi[1] + 1):
                    for k in range(lo[2], hi[2] + 1):
                        sec = self.section((i, j, k))
                        sec.fragments[object_id] = sec.fragments.get(object_id, 0) + 1
                        sec.status = "SECTION_READY"
                        touched.add((i, j, k))
        return touched

    def occupied(self): return [s for s in self.sections.values() if not s.empty]

    def cells_for_radius(self, radius_mm: float) -> int:
        """Plan 6.4: number of cells to look out for a search radius - never hard-code 1 (27 cells)."""
        return max(1, math.ceil(radius_mm / self.cell)) if radius_mm else 1

    def neighbours_of(self, q, radius: int = 1):
        """Spec 5.1 / plan 6.1: surrounding positions (26 for radius 1), skipping those outside the matrix.
        radius=1 labels face/edge/corner neighbours; larger radii (clearance > one cell) label them 'near'."""
        out, r = [], int(radius)
        for dx in range(-r, r + 1):
            for dy in range(-r, r + 1):
                for dz in range(-r, r + 1):
                    if dx == dy == dz == 0:
                        continue
                    n = (q[0] + dx, q[1] + dy, q[2] + dz)
                    if self.inside(n):
                        kind = {1: "face", 2: "edge", 3: "corner"}[abs(dx) + abs(dy) + abs(dz)] if r == 1 else "near"
                        out.append((n, kind))
        return out

    def scan_neighbourhood(self, q, radius_mm: float | None = None) -> dict:
        """Plan 6.2/6.3: candidate object ids from the 3x3x3 block around cell q (or wider if radius_mm
        needs it). It only RETRIEVES candidates - a geometry engine must decide about collisions."""
        r = self.cells_for_radius(radius_mm) if radius_mm else 1
        cells = [q] + [n for n, _ in self.neighbours_of(q, r)]
        existing = [c for c in cells if c in self.sections and not self.sections[c].empty]
        ids = set()
        for c in existing:
            ids.update(self.sections[c].fragments)         # deduplicated: an object spans many cells
        total = (2 * r + 1) ** 3
        return {"center": q, "radius_cells": r, "cells_in_block": total, "cells_inside_project": 1 + len(self.neighbours_of(q, r)),
                "occupied_cells": existing, "candidate_ids": sorted(ids)}


def segment_model(model, cell_mm: float) -> SpatialMatrix:
    """Build the matrix for a whole CadModel; returns it in state SEGMENTATION_COMPLETED."""
    m = SpatialMatrix(model.bounds(), cell_mm)
    m.state = "SEGMENTING"
    for obj in model.objects:
        m.insert(obj.id, obj.shape)
    m.state = "SEGMENTATION_COMPLETED"
    return m
