"""SECTION 6.4 / 7.2 - geometry kernel (pure Python, no dependencies).

HOW IT WORKS
    Three shape kinds cover the engineering objects in the spec:
      * BoxShape  - axis-aligned box (beams, columns, slabs, panels, equipment envelopes)
      * PipeShape - polyline with a radius (pipes, ducts, cables, conduits) = chain of capsules
      * MeshShape - triangle soup; treated through its bounding box (conservative, flagged
                    `approximate=True` so reports never claim exact mesh clearance)
    Every shape offers `parts()` (AABBs used for spatial segmentation) and the module-level
    `signed_distance(a, b)` which returns:
        > 0  separated by that distance (mm)
        = 0  touching
        < 0  overlapping; magnitude is the penetration depth estimate (spec 7.2)
    Pipe-vs-box distance is exact (the distance from a point moving along a segment to a box is
    convex, so a ternary search finds the minimum).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

Vec = tuple


def _sub(a, b): return (a[0] - b[0], a[1] - b[1], a[2] - b[2])
def _add(a, b): return (a[0] + b[0], a[1] + b[1], a[2] + b[2])
def _mul(a, s): return (a[0] * s, a[1] * s, a[2] * s)
def _dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
def _norm(a): return math.sqrt(_dot(a, a))


@dataclass(frozen=True)
class AABB:
    """Axis-aligned bounding box in mm."""
    lo: Vec
    hi: Vec

    def __post_init__(self):
        if any(h < l for l, h in zip(self.lo, self.hi)):
            raise ValueError("AABB hi must be >= lo on every axis")

    @property
    def size(self): return _sub(self.hi, self.lo)
    @property
    def center(self): return tuple((l + h) / 2 for l, h in zip(self.lo, self.hi))
    @property
    def volume(self): s = self.size; return s[0] * s[1] * s[2]

    def union(self, o): return AABB(tuple(min(a, b) for a, b in zip(self.lo, o.lo)),
                                    tuple(max(a, b) for a, b in zip(self.hi, o.hi)))

    def expand(self, m): return AABB(tuple(v - m for v in self.lo), tuple(v + m for v in self.hi))

    def overlap_extents(self, o):
        """Per-axis overlap length (negative = gap)."""
        return tuple(min(a, b) - max(c, d) for a, b, c, d in zip(self.hi, o.hi, self.lo, o.lo))

    def distance(self, o) -> float:
        gaps = [max(c - b, d - a, 0.0) for a, b, c, d in zip(self.hi, o.hi, self.lo, o.lo)]
        return math.sqrt(sum(g * g for g in gaps))

    def signed_distance(self, o) -> float:
        ext = self.overlap_extents(o)
        if all(e > 0 for e in ext):
            return -min(ext)               # overlapping: negative penetration depth
        return self.distance(o)

    def overlap_volume(self, o) -> float:
        ext = self.overlap_extents(o)
        return ext[0] * ext[1] * ext[2] if all(e > 0 for e in ext) else 0.0

    def point_distance(self, p) -> float:
        return math.sqrt(sum(max(l - c, c - h, 0.0) ** 2 for l, h, c in zip(self.lo, self.hi, p)))


@dataclass
class BoxShape:
    box: AABB
    kind: str = "box"
    approximate: bool = False
    def aabb(self): return self.box
    def parts(self): return [self.box]


@dataclass
class PipeShape:
    points: list          # >= 2 xyz points (mm)
    radius: float         # mm (outer radius incl. insulation if modelled)
    kind: str = "pipe"
    approximate: bool = False

    def __post_init__(self):
        if len(self.points) < 2 or self.radius < 0:
            raise ValueError("PipeShape needs >= 2 points and a non-negative radius")

    def segments(self): return list(zip(self.points[:-1], self.points[1:]))
    def parts(self):
        r = self.radius
        return [AABB(tuple(min(a[i], b[i]) - r for i in range(3)), tuple(max(a[i], b[i]) + r for i in range(3)))
                for a, b in self.segments()]
    def aabb(self):
        boxes = self.parts()
        out = boxes[0]
        for b in boxes[1:]:
            out = out.union(b)
        return out
    @property
    def length(self): return sum(_norm(_sub(b, a)) for a, b in self.segments())


@dataclass
class MeshShape:
    vertices: list
    triangles: list
    kind: str = "mesh"
    approximate: bool = True     # clearance is evaluated on the bounding box only

    def aabb(self):
        xs, ys, zs = zip(*self.vertices)
        return AABB((min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs)))
    def parts(self):
        """One AABB per triangle so big meshes still spread over the right sections."""
        out = []
        for t in self.triangles:
            v = [self.vertices[i] for i in t]
            out.append(AABB(tuple(min(p[k] for p in v) for k in range(3)), tuple(max(p[k] for p in v) for k in range(3))))
        return out or [self.aabb()]


def segment_segment_distance(p1, q1, p2, q2) -> float:
    """Closest distance between two 3D segments (Ericson, Real-Time Collision Detection 5.1.9)."""
    d1, d2, r = _sub(q1, p1), _sub(q2, p2), _sub(p1, p2)
    a, e, f = _dot(d1, d1), _dot(d2, d2), _dot(d2, r)
    eps = 1e-12
    if a <= eps and e <= eps:
        return _norm(r)
    if a <= eps:
        s, t = 0.0, max(0.0, min(1.0, f / e))
    else:
        c = _dot(d1, r)
        if e <= eps:
            t, s = 0.0, max(0.0, min(1.0, -c / a))
        else:
            b = _dot(d1, d2)
            denom = a * e - b * b
            s = max(0.0, min(1.0, (b * f - c * e) / denom)) if denom > eps else 0.0
            t = (b * s + f) / e
            if t < 0.0:
                t, s = 0.0, max(0.0, min(1.0, -c / a))
            elif t > 1.0:
                t, s = 1.0, max(0.0, min(1.0, (b - c) / a))
    c1, c2 = _add(p1, _mul(d1, s)), _add(p2, _mul(d2, t))
    return _norm(_sub(c1, c2))


def segment_box_distance(p, q, box: AABB) -> float:
    """Exact min distance from segment pq to a box.

    The distance from p + t*d to the box is convex in t and, between the t values where the point crosses a slab
    boundary (lo/hi on each axis), its square is a plain quadratic. We split [0,1] at those <= 6 breakpoints and take
    the minimum of each quadratic (vertex clamped to its interval) - exact, and far fewer evaluations than the old
    80-step ternary search (kept as `_segment_box_distance_ternary` as the reference for equivalence tests)."""
    d = _sub(q, p)
    ts = {0.0, 1.0}
    for i in range(3):
        if d[i]:
            for edge in (box.lo[i], box.hi[i]):
                t = (edge - p[i]) / d[i]
                if 0.0 < t < 1.0:
                    ts.add(t)
    ts = sorted(ts)
    best = math.inf
    for t0, t1 in zip(ts, ts[1:]):
        tm = (t0 + t1) / 2
        A = B = C = 0.0                      # f(t) = A t^2 + B t + C = squared distance on this interval
        for i in range(3):
            x = p[i] + d[i] * tm
            if x < box.lo[i]:
                off = p[i] - box.lo[i]
            elif x > box.hi[i]:
                off = p[i] - box.hi[i]
            else:
                continue
            A += d[i] * d[i]; B += 2 * off * d[i]; C += off * off
        t_star = t0 if A == 0 else min(max(-B / (2 * A), t0), t1)
        best = min(best, A * t_star * t_star + B * t_star + C)
    if best == math.inf:                     # degenerate segment (p == q)
        return box.point_distance(p)
    return math.sqrt(max(best, 0.0))


def _segment_box_distance_ternary(p, q, box: AABB) -> float:
    """Original implementation (reference for tests)."""
    lo, hi = 0.0, 1.0
    d = _sub(q, p)
    f = lambda t: box.point_distance(_add(p, _mul(d, t)))
    for _ in range(80):
        m1, m2 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if f(m1) < f(m2):
            hi = m2
        else:
            lo = m1
    return f((lo + hi) / 2)


def signed_distance(a, b) -> float:
    """Signed clearance between two shapes in mm (see module docstring)."""
    if isinstance(a, PipeShape) and isinstance(b, PipeShape):
        return min(segment_segment_distance(p, q, r, s) for p, q in a.segments() for r, s in b.segments()) - a.radius - b.radius
    if isinstance(a, PipeShape) or isinstance(b, PipeShape):
        pipe, other = (a, b) if isinstance(a, PipeShape) else (b, a)
        boxes = other.parts() if isinstance(other, MeshShape) is False else [other.aabb()]
        return min(segment_box_distance(p, q, bx) for p, q in pipe.segments() for bx in boxes) - pipe.radius
    return a.aabb().signed_distance(b.aabb())


def overlap_volume(a, b) -> float:
    """Estimated intersection volume (mm^3); exact for box-box, bounding-box estimate otherwise."""
    return sum(pa.overlap_volume(pb) for pa in a.parts() for pb in b.parts()) if (
        not isinstance(a, PipeShape) and not isinstance(b, PipeShape)) else a.aabb().overlap_volume(b.aabb())
