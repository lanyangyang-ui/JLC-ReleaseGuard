#!/usr/bin/env python3
"""Independent copper-layer geometry verification tool for JLCEDA Pro V3 (.epcb2).

IMPORTANT DISCLAIMER:
This tool performs independent 2D copper-layer geometric auditing using only
Python's standard library. It is NOT JLCEDA / EasyEDA Pro native DRC.

Core capabilities:
- Parses JLCEDA Pro V3 .epcb2 line-framed JSON documents without relying on any
  hardcoded UUIDs.
- Resolves COMPONENT -> FOOTPRINT (directly via ATTR/attrs or via DEVICE META),
  handling footprint CANVAS origin offsets, component layer (Top/Bottom),
  component/pad rotations, and PAD_NET assignments.
- Evaluates actual copper geometry (not just net names) on copper layers 1 & 2:
  1. Zero copper arcs & explicit separation of copper vs silkscreen vs outline
     vs other non-copper arcs.
  2. Copper trace orientation check (strictly 0 / 45 / 90 / 135 deg).
  3. Exact 2D copper-to-copper physical connectivity graph per layer, bridging
     layers ONLY through plated through-hole (PTH) pads or through-hole VIAs:
     checks same-net pad-to-pad reachability (open nets), physical shorts
     (multi-net shorts, unlabeled bridge shorts, shorts onto NC pads), net-label
     mismatches, and floating copper.
  4. Exact Euclidean different-net copper-to-copper minimum clearance on each
     copper layer (Circle/Via, Capsule/Line/Oval, Oriented-Box/Rect), plus
     NPTH hole clearance and PTH/VIA annular ring checks.
  5. Board outline (POLY on layer 11) validation (closed contour, non-self-
     intersecting, rounded-rect or polygonal outline) and copper containment /
     board-edge clearance.
- Honest reporting: any unsupported copper primitive, pad shape, hole type,
  inner copper layer, copper pour, teardrop, or parse/reference error is
  reported explicitly and prevents a false PASS verdict.
"""

from __future__ import annotations

import argparse
import collections
import dataclasses
import json
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

MIL_TO_MM = 0.0254
EPS = 1e-9

# Default EasyEDA Pro V3 layer catalog fallback (overridden by PCB LAYER records).
DEFAULT_LAYER_TYPES: Dict[int, str] = {
    1: "TOP",
    2: "BOTTOM",
    3: "TOP_SILK",
    4: "BOT_SILK",
    5: "TOP_SOLDER_MASK",
    6: "BOT_SOLDER_MASK",
    7: "TOP_PASTE_MASK",
    8: "BOT_PASTE_MASK",
    9: "TOP_ASSEMBLY",
    10: "BOT_ASSEMBLY",
    11: "OUTLINE",
    12: "MULTI",
    13: "DOCUMENT",
    14: "MECHANICAL",
    47: "HOLE",
    48: "COMPONENT_SHAPE",
    49: "COMPONENT_MARKING",
    50: "PIN_SOLDERING",
    51: "PIN_FLOATING",
}

COPPER_LAYER_TYPES = {"TOP", "BOTTOM", "MULTI", "SIGNAL", "PLANE"}
SUPPORTED_COPPER_LAYERS = {1, 2}
SILK_LAYER_TYPES = {"TOP_SILK", "BOT_SILK"}
OUTLINE_LAYER_TYPES = {"OUTLINE"}

# Record types in PCB doc that are known metadata/non-geometry records.
KNOWN_PCB_NON_GEOM_TYPES = {
    "DOCHEAD",
    "CANVAS",
    "LAYER",
    "LAYER_PHYS",
    "META",
    "ACTIVE_LAYER",
    "NET",
    "RULE_TEMPLATE",
    "RULE",
    "RULE_SELECTOR",
    "PRIMITIVE",
    "SILK_OPTS",
    "PREFERENCE",
    "PANELIZE",
    "ELE_PLACEHOLDER",
    "COMPONENT",
    "PAD_NET",
    "ATTR",
    "GROUP",
    "D3_ATTRIBUTE",
    "DIMENSION",
}


# ---------------------------------------------------------------------------
# Configuration & Report Data Structures
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class AuditConfig:
    min_clearance_mil: float = 5.0
    min_edge_clearance_mil: float = 0.0
    angle_tol_deg: float = 0.5
    connect_tol_mil: float = 0.01
    pad_offset_tol_mil: float = 0.1
    strict_warnings: bool = False
    max_findings_display: int = 50


@dataclasses.dataclass
class Finding:
    severity: str  # "ERROR", "UNSUPPORTED", "WARNING"
    code: str
    message: str
    details: Dict[str, Any] = dataclasses.field(default_factory=dict)


# ---------------------------------------------------------------------------
# Exact 2D Computational Geometry Primitives
# ---------------------------------------------------------------------------

Point = Tuple[float, float]


@dataclasses.dataclass(frozen=True)
class BBox:
    xmin: float
    ymin: float
    xmax: float
    ymax: float


@dataclasses.dataclass(frozen=True)
class CapsuleShape:
    """Exact capsule: segment (x1,y1)-(x2,y2) Minkowski-summed with disk(r).
    When (x1,y1) == (x2,y2), this is an exact circle of radius r."""
    x1: float
    y1: float
    x2: float
    y2: float
    r: float
    bbox: BBox

    @staticmethod
    def circle(cx: float, cy: float, r: float) -> "CapsuleShape":
        return CapsuleShape(
            cx, cy, cx, cy, r, BBox(cx - r, cy - r, cx + r, cy + r)
        )

    @staticmethod
    def make(x1: float, y1: float, x2: float, y2: float, r: float) -> "CapsuleShape":
        return CapsuleShape(
            x1,
            y1,
            x2,
            y2,
            r,
            BBox(
                min(x1, x2) - r,
                min(y1, y2) - r,
                max(x1, x2) + r,
                max(y1, y2) + r,
            ),
        )


@dataclasses.dataclass(frozen=True)
class OBBShape:
    """Exact oriented bounding box (rotated rectangle)."""
    cx: float
    cy: float
    hx: float
    hy: float
    angle_rad: float
    cos_a: float
    sin_a: float
    corners: Tuple[Point, Point, Point, Point]
    bbox: BBox

    @staticmethod
    def make(cx: float, cy: float, width: float, height: float, angle_deg: float) -> "OBBShape":
        hx = width * 0.5
        hy = height * 0.5
        rad = math.radians(angle_deg)
        ca = math.cos(rad)
        sa = math.sin(rad)
        ux, uy = ca * hx, sa * hx
        vx, vy = -sa * hy, ca * hy
        c0 = (cx - ux - vx, cy - uy - vy)
        c1 = (cx + ux - vx, cy + uy - vy)
        c2 = (cx + ux + vx, cy + uy + vy)
        c3 = (cx - ux + vx, cy - uy + vy)
        xs = (c0[0], c1[0], c2[0], c3[0])
        ys = (c0[1], c1[1], c2[1], c3[1])
        return OBBShape(
            cx,
            cy,
            hx,
            hy,
            rad,
            ca,
            sa,
            (c0, c1, c2, c3),
            BBox(min(xs), min(ys), max(xs), max(ys)),
        )


Shape = CapsuleShape | OBBShape


def _cross2(ax: float, ay: float, bx: float, by: float) -> float:
    return ax * by - ay * bx


def dist_point_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx = bx - ax
    vy = by - ay
    l2 = vx * vx + vy * vy
    if l2 <= 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * vx + (py - ay) * vy) / l2
    if t <= 0.0:
        return math.hypot(px - ax, py - ay)
    if t >= 1.0:
        return math.hypot(px - bx, py - by)
    cx = ax + t * vx
    cy = ay + t * vy
    return math.hypot(px - cx, py - cy)


def dist_segment_segment(
    ax: float, ay: float, bx: float, by: float,
    cx: float, cy: float, dx: float, dy: float,
) -> float:
    abx, aby = bx - ax, by - ay
    cdx, cdy = dx - cx, dy - cy
    o1 = _cross2(abx, aby, cx - ax, cy - ay)
    o2 = _cross2(abx, aby, dx - ax, dy - ay)
    o3 = _cross2(cdx, cdy, ax - cx, ay - cy)
    o4 = _cross2(cdx, cdy, bx - cx, by - cy)
    if ((o1 > 0.0 and o2 < 0.0) or (o1 < 0.0 and o2 > 0.0)) and (
        (o3 > 0.0 and o4 < 0.0) or (o3 < 0.0 and o4 > 0.0)
    ):
        return 0.0
    d1 = dist_point_segment(ax, ay, cx, cy, dx, dy)
    if d1 == 0.0:
        return 0.0
    d2 = dist_point_segment(bx, by, cx, cy, dx, dy)
    if d2 == 0.0:
        return 0.0
    d3 = dist_point_segment(cx, cy, ax, ay, bx, by)
    if d3 == 0.0:
        return 0.0
    d4 = dist_point_segment(dx, dy, ax, ay, bx, by)
    return min(d1, d2, d3, d4)


def _point_in_aabb(px: float, py: float, hx: float, hy: float) -> bool:
    return (-hx - EPS <= px <= hx + EPS) and (-hy - EPS <= py <= hy + EPS)


def _dist_point_aabb(px: float, py: float, xmin: float, ymin: float, xmax: float, ymax: float) -> float:
    ex = 0.0
    if px < xmin:
        ex = xmin - px
    elif px > xmax:
        ex = px - xmax
    ey = 0.0
    if py < ymin:
        ey = ymin - py
    elif py > ymax:
        ey = py - ymax
    return math.hypot(ex, ey)


def point_in_obb(px: float, py: float, obb: OBBShape) -> bool:
    dx = px - obb.cx
    dy = py - obb.cy
    lx = dx * obb.cos_a + dy * obb.sin_a
    ly = -dx * obb.sin_a + dy * obb.cos_a
    return _point_in_aabb(lx, ly, obb.hx, obb.hy)


def dist_segment_obb(ax: float, ay: float, bx: float, by: float, obb: OBBShape) -> float:
    dax, day = ax - obb.cx, ay - obb.cy
    lax = dax * obb.cos_a + day * obb.sin_a
    lay = -dax * obb.sin_a + day * obb.cos_a
    if _point_in_aabb(lax, lay, obb.hx, obb.hy):
        return 0.0
    dbx, dby = bx - obb.cx, by - obb.cy
    lbx = dbx * obb.cos_a + dby * obb.sin_a
    lby = -dbx * obb.sin_a + dby * obb.cos_a
    if _point_in_aabb(lbx, lby, obb.hx, obb.hy):
        return 0.0
    hx, hy = obb.hx, obb.hy
    d1 = dist_segment_segment(lax, lay, lbx, lby, -hx, -hy, hx, -hy)
    if d1 == 0.0:
        return 0.0
    d2 = dist_segment_segment(lax, lay, lbx, lby, hx, -hy, hx, hy)
    if d2 == 0.0:
        return 0.0
    d3 = dist_segment_segment(lax, lay, lbx, lby, hx, hy, -hx, hy)
    if d3 == 0.0:
        return 0.0
    d4 = dist_segment_segment(lax, lay, lbx, lby, -hx, hy, -hx, -hy)
    return min(d1, d2, d3, d4)


def dist_obb_obb(o1: OBBShape, o2: OBBShape) -> float:
    for vx, vy in o1.corners:
        if point_in_obb(vx, vy, o2):
            return 0.0
    for vx, vy in o2.corners:
        if point_in_obb(vx, vy, o1):
            return 0.0
    c1 = o1.corners
    c2 = o2.corners
    best = float("inf")
    for i in range(4):
        ax, ay = c1[i]
        bx, by = c1[(i + 1) & 3]
        for j in range(4):
            cx, cy = c2[j]
            dx, dy = c2[(j + 1) & 3]
            d = dist_segment_segment(ax, ay, bx, by, cx, cy, dx, dy)
            if d == 0.0:
                return 0.0
            if d < best:
                best = d
    return best


def shape_distance(s1: Shape, s2: Shape) -> float:
    """Exact non-negative Euclidean distance between two copper shapes.
    Returns 0.0 iff the two shapes touch or overlap."""
    if isinstance(s1, CapsuleShape):
        if isinstance(s2, CapsuleShape):
            sd = dist_segment_segment(s1.x1, s1.y1, s1.x2, s1.y2, s2.x1, s2.y1, s2.x2, s2.y2)
            d = sd - s1.r - s2.r
            return 0.0 if d <= 0.0 else d
        sd = dist_segment_obb(s1.x1, s1.y1, s1.x2, s1.y2, s2)
        d = sd - s1.r
        return 0.0 if d <= 0.0 else d
    if isinstance(s2, CapsuleShape):
        sd = dist_segment_obb(s2.x1, s2.y1, s2.x2, s2.y2, s1)
        d = sd - s2.r
        return 0.0 if d <= 0.0 else d
    return dist_obb_obb(s1, s2)

# ---------------------------------------------------------------------------
# Board Outline Geometry (Rounded Rectangle & General Simple Polygon)
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class RoundedRectOutline:
    xmin: float
    ymin: float
    xmax: float
    ymax: float
    corner_radius: float

    @property
    def width(self) -> float:
        return self.xmax - self.xmin

    @property
    def height(self) -> float:
        return self.ymax - self.ymin

    @property
    def area(self) -> float:
        r = self.corner_radius
        return self.width * self.height - (4.0 - math.pi) * r * r

    def point_signed_clearance(self, px: float, py: float) -> float:
        """Positive inside, 0 on boundary, negative outside (exact)."""
        r = self.corner_radius
        ixmin = self.xmin + r
        ixmax = self.xmax - r
        iymin = self.ymin + r
        iymax = self.ymax - r
        if ixmin <= px <= ixmax and iymin <= py <= iymax:
            return min(px - self.xmin, self.xmax - px, py - self.ymin, self.ymax - py)
        return r - _dist_point_aabb(px, py, ixmin, iymin, ixmax, iymax)

    def shape_signed_clearance(self, shape: Shape) -> float:
        """Exact signed clearance of convex shape to convex rounded-rect outline."""
        if isinstance(shape, CapsuleShape):
            c1 = self.point_signed_clearance(shape.x1, shape.y1)
            c2 = self.point_signed_clearance(shape.x2, shape.y2)
            return min(c1, c2) - shape.r
        return min(self.point_signed_clearance(vx, vy) for vx, vy in shape.corners)


@dataclasses.dataclass
class PolygonOutline:
    vertices: List[Point]  # Closed loop without repeating first vertex
    bbox: BBox
    area: float

    def edges(self) -> List[Tuple[Point, Point]]:
        vs = self.vertices
        n = len(vs)
        return [(vs[i], vs[(i + 1) % n]) for i in range(n)]

    def dist_point_to_boundary(self, px: float, py: float) -> float:
        best = float("inf")
        vs = self.vertices
        n = len(vs)
        for i in range(n):
            ax, ay = vs[i]
            bx, by = vs[(i + 1) % n]
            d = dist_point_segment(px, py, ax, ay, bx, by)
            if d < best:
                best = d
        return best

    def point_in_or_on(self, px: float, py: float) -> Tuple[bool, float]:
        d_edge = self.dist_point_to_boundary(px, py)
        if d_edge <= EPS:
            return True, 0.0
        inside = False
        vs = self.vertices
        n = len(vs)
        for i in range(n):
            x1, y1 = vs[i]
            x2, y2 = vs[(i + 1) % n]
            if (y1 > py) != (y2 > py):
                x_int = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
                if px < x_int:
                    inside = not inside
        return inside, d_edge

    def shape_signed_clearance(self, shape: Shape) -> float:
        """Exact signed clearance (>=0 inside, <0 protrudes outside) for simple polygon."""
        edges = self.edges()
        if isinstance(shape, CapsuleShape):
            if shape.x1 == shape.x2 and shape.y1 == shape.y2:
                inside, d_edge = self.point_in_or_on(shape.x1, shape.y1)
                return (d_edge - shape.r) if inside else (-d_edge - shape.r)
            in1, _ = self.point_in_or_on(shape.x1, shape.y1)
            in2, _ = self.point_in_or_on(shape.x2, shape.y2)
            d_seg = min(
                dist_segment_segment(
                    shape.x1, shape.y1, shape.x2, shape.y2,
                    e[0][0], e[0][1], e[1][0], e[1][1],
                )
                for e in edges
            )
            if in1 and in2 and d_seg > EPS:
                return d_seg - shape.r
            if not in1 and not in2 and d_seg > EPS:
                return -d_seg - shape.r
            out_depth = shape.r
            for px, py in ((shape.x1, shape.y1), (shape.x2, shape.y2)):
                ins, d_e = self.point_in_or_on(px, py)
                if not ins:
                    out_depth = max(out_depth, d_e + shape.r)
            return -out_depth

        corners = shape.corners
        c_status = [self.point_in_or_on(vx, vy) for vx, vy in corners]
        all_in = all(ins for ins, _ in c_status)
        obb_edges = [(corners[i], corners[(i + 1) & 3]) for i in range(4)]
        d_bdy = min(
            dist_segment_segment(
                oe[0][0], oe[0][1], oe[1][0], oe[1][1],
                pe[0][0], pe[0][1], pe[1][0], pe[1][1],
            )
            for oe in obb_edges
            for pe in edges
        )
        poly_v_in_obb = any(point_in_obb(vx, vy, shape) for vx, vy in self.vertices)
        if all_in and not poly_v_in_obb and d_bdy > EPS:
            return d_bdy
        if all_in and not poly_v_in_obb and d_bdy <= EPS:
            mids_in = all(
                self.point_in_or_on((oe[0][0] + oe[1][0]) * 0.5, (oe[0][1] + oe[1][1]) * 0.5)[0]
                for oe in obb_edges
            )
            proper_cross = False
            for oe in obb_edges:
                ax, ay = oe[0]
                bx, by = oe[1]
                abx, aby = bx - ax, by - ay
                for pe in edges:
                    cx, cy = pe[0]
                    dx, dy = pe[1]
                    cdx, cdy = dx - cx, dy - cy
                    o1 = _cross2(abx, aby, cx - ax, cy - ay)
                    o2 = _cross2(abx, aby, dx - ax, dy - ay)
                    o3 = _cross2(cdx, cdy, ax - cx, ay - cy)
                    o4 = _cross2(cdx, cdy, bx - cx, by - cy)
                    if ((o1 > EPS and o2 < -EPS) or (o1 < -EPS and o2 > EPS)) and (
                        (o3 > EPS and o4 < -EPS) or (o3 < -EPS and o4 > EPS)
                    ):
                        proper_cross = True
                        break
                if proper_cross:
                    break
            if mids_in and not proper_cross:
                return 0.0
        out_depths = [d_e for ins, d_e in c_status if not ins]
        if out_depths:
            return -max(out_depths)
        return -1e-6


BoardOutline = RoundedRectOutline | PolygonOutline


def _polygon_signed_area(vs: Sequence[Point]) -> float:
    s = 0.0
    n = len(vs)
    for i in range(n):
        x1, y1 = vs[i]
        x2, y2 = vs[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def _polygon_is_self_intersecting(vs: Sequence[Point]) -> bool:
    n = len(vs)
    if n < 3:
        return True
    for i in range(n):
        ax, ay = vs[i]
        bx, by = vs[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            cx, cy = vs[j]
            dx, dy = vs[(j + 1) % n]
            if dist_segment_segment(ax, ay, bx, by, cx, cy, dx, dy) <= 1e-6:
                return True
    return False


# ---------------------------------------------------------------------------
# Copper Primitive Model & Union-Find
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class CopperPrimitive:
    uid: str
    kind: str  # "PAD", "LINE", "VIA"
    layer: int  # 1 (TOP) or 2 (BOTTOM)
    shape: Shape
    declared_net: str  # "" if unlabeled / NC
    label: str
    pad_instance_id: Optional[str] = None
    source_id: str = ""
    meta: Dict[str, Any] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class NPTHHole:
    uid: str
    label: str
    cx: float
    cy: float
    radius: float


class UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))
        self.rank = [0] * n

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1


# ---------------------------------------------------------------------------
# Parsing JLCEDA Pro V3 .epcb2
# ---------------------------------------------------------------------------

def _parse_id_field(raw_id: Any) -> Any:
    if isinstance(raw_id, str) and raw_id.startswith("[") and raw_id.endswith("]"):
        try:
            return json.loads(raw_id)
        except json.JSONDecodeError:
            return raw_id
    return raw_id


def _as_float(val: Any, default: Optional[float] = None) -> Optional[float]:
    if isinstance(val, bool):
        return default
    if isinstance(val, (int, float)) and math.isfinite(val):
        return float(val)
    return default


def _scan_path_arc_tokens(path: Any) -> List[str]:
    tokens: List[str] = []
    if not isinstance(path, list):
        return tokens
    if len(path) >= 7 and path[0] == "R":
        rad = _as_float(path[6], 0.0)
        if rad is not None and rad > 1e-6:
            tokens.append("R_CORNER_ARC")
        return tokens
    for item in path:
        if isinstance(item, str):
            u = item.upper()
            if u in ("ARC", "CARC", "CIRCLE", "C"):
                tokens.append(u)
        elif isinstance(item, list):
            tokens.extend(_scan_path_arc_tokens(item))
    return tokens


def _extract_polyline_points(path: Any) -> Tuple[Optional[List[Point]], Optional[str]]:
    if not isinstance(path, list) or not path:
        return None, "empty path"
    if len(path) == 1 and isinstance(path[0], list):
        path = path[0]
    elif any(isinstance(x, list) for x in path):
        return None, "multi-contour nested path"
    if not path:
        return None, "empty nested path"
    if isinstance(path[0], str):
        return None, f"path starts with command '{path[0]}'"

    pts: List[Point] = []
    n = len(path)
    if n < 2:
        return None, "insufficient coordinates"
    x0 = _as_float(path[0])
    y0 = _as_float(path[1])
    if x0 is None or y0 is None:
        return None, "non-numeric start coordinate"
    pts.append((x0, y0))
    i = 2
    mode = "L"
    while i < n:
        tok = path[i]
        if isinstance(tok, str):
            u = tok.upper()
            if u == "L":
                mode = "L"
                i += 1
                continue
            return None, f"unsupported path command '{tok}'"
        if mode != "L":
            return None, f"unsupported path mode '{mode}'"
        if i + 1 >= n:
            return None, "dangling odd coordinate in path"
        x = _as_float(path[i])
        y = _as_float(path[i + 1])
        if x is None or y is None:
            return None, "non-numeric coordinate in path"
        pts.append((x, y))
        i += 2
    return pts, None


def _layer_category(layer_id: Any, layer_types: Dict[int, str]) -> Tuple[str, str]:
    if not isinstance(layer_id, int) or isinstance(layer_id, bool):
        return "UNKNOWN", str(layer_id)
    ltype = layer_types.get(layer_id)
    if ltype is None:
        if 15 <= layer_id <= 46:
            ltype = "SIGNAL"
        else:
            return "UNKNOWN", f"LAYER_{layer_id}"
    if ltype in COPPER_LAYER_TYPES:
        return "COPPER", ltype
    if ltype in SILK_LAYER_TYPES:
        return "SILKSCREEN", ltype
    if ltype in OUTLINE_LAYER_TYPES:
        return "OUTLINE", ltype
    return "NON_COPPER", ltype


def _transform_footprint_point(
    lx: float,
    ly: float,
    comp_x: float,
    comp_y: float,
    comp_angle_deg: float,
    comp_layer: int,
) -> Point:
    if comp_layer == 2:
        ly = -ly
    rad = math.radians(comp_angle_deg)
    ca = math.cos(rad)
    sa = math.sin(rad)
    wx = comp_x + (lx * ca - ly * sa)
    wy = comp_y + (lx * sa + ly * ca)
    return wx, wy


def _build_pad_shape(
    pad: Dict[str, Any],
    wx: float,
    wy: float,
    world_angle_deg: float,
    label: str,
    findings: List[Finding],
) -> Optional[Shape]:
    dp = pad.get("defaultPad")
    if not isinstance(dp, dict):
        findings.append(Finding("ERROR", "INVALID_PAD", f"{label}: 缺少有效的 defaultPad 定义"))
        return None
    pad_type = dp.get("padType")
    if pad.get("specialPad"):
        findings.append(
            Finding(
                "UNSUPPORTED",
                "UNSUPPORTED_SPECIAL_PAD",
                f"{label}: 包含分层异形 specialPad，当前独立几何校验未支持",
                {"label": label, "specialPad_count": len(pad["specialPad"])},
            )
        )
        return None

    if pad_type == "RECT":
        w = _as_float(dp.get("width"))
        h = _as_float(dp.get("height"))
        radius = _as_float(dp.get("radius"), 0.0)
        if w is None or h is None or w <= 0.0 or h <= 0.0:
            findings.append(Finding("ERROR", "INVALID_PAD_DIM", f"{label}: RECT 焊盘尺寸非法 ({w}, {h})"))
            return None
        if radius is not None and abs(radius) > 1e-6:
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_ROUNDED_RECT_PAD",
                    f"{label}: RECT 焊盘带有非零圆角 radius={radius}，未假定其单位/形状，诚实报告未支持",
                    {"label": label, "radius": radius},
                )
            )
            return None
        return OBBShape.make(wx, wy, w, h, world_angle_deg)

    if pad_type == "ELLIPSE":
        w = _as_float(dp.get("width"))
        h = _as_float(dp.get("height"))
        if w is None or h is None or w <= 0.0 or h <= 0.0:
            findings.append(Finding("ERROR", "INVALID_PAD_DIM", f"{label}: ELLIPSE 焊盘尺寸非法 ({w}, {h})"))
            return None
        if abs(w - h) > 1e-4:
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_NONCIRCULAR_ELLIPSE_PAD",
                    f"{label}: 非正圆 ELLIPSE 焊盘 ({w} x {h} mil)，当前独立几何校验未支持精确椭圆距离",
                    {"label": label, "width": w, "height": h},
                )
            )
            return None
        return CapsuleShape.circle(wx, wy, 0.25 * (w + h))

    if pad_type == "OVAL":
        w = _as_float(dp.get("width"))
        h = _as_float(dp.get("height"))
        if w is None or h is None or w <= 0.0 or h <= 0.0:
            findings.append(Finding("ERROR", "INVALID_PAD_DIM", f"{label}: OVAL 焊盘尺寸非法 ({w}, {h})"))
            return None
        if abs(w - h) <= 1e-4:
            return CapsuleShape.circle(wx, wy, 0.25 * (w + h))
        rad = math.radians(world_angle_deg)
        ca, sa = math.cos(rad), math.sin(rad)
        if w > h:
            r = h * 0.5
            half_seg = (w - h) * 0.5
            dx, dy = ca * half_seg, sa * half_seg
        else:
            r = w * 0.5
            half_seg = (h - w) * 0.5
            dx, dy = -sa * half_seg, ca * half_seg
        return CapsuleShape.make(wx - dx, wy - dy, wx + dx, wy + dy, r)

    findings.append(
        Finding(
            "UNSUPPORTED",
            "UNSUPPORTED_PAD_SHAPE",
            f"{label}: 未支持的焊盘形状 padType={pad_type!r}",
            {"label": label, "padType": pad_type},
        )
    )
    return None


def _parse_epcb2(path: Path, findings: List[Finding]) -> Dict[str, Any]:
    text = path.read_text(encoding="utf-8-sig")
    footprints: Dict[str, Dict[str, Any]] = {}
    devices: Dict[str, Dict[str, Any]] = {}
    pcb_docs: List[Dict[str, Any]] = []

    cur_doc_type: Optional[str] = None
    cur_doc_uuid: Optional[str] = None
    cur_doc_store: Optional[Dict[str, Any]] = None

    total_lines = 0
    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        total_lines += 1
        if "||" not in line:
            findings.append(
                Finding(
                    "ERROR",
                    "PARSE_ERROR",
                    f"第 {line_no} 行缺少 '||' 分隔符，无法按 .epcb2 V3 行格式解析",
                    {"line": line_no},
                )
            )
            continue
        h_str, body_str = line.split("||", 1)
        if body_str.endswith("|"):
            body_str = body_str[:-1]
        try:
            header = json.loads(h_str)
        except json.JSONDecodeError as exc:
            findings.append(
                Finding(
                    "ERROR",
                    "PARSE_ERROR",
                    f"第 {line_no} 行头部 JSON 解析失败: {exc}",
                    {"line": line_no},
                )
            )
            continue
        if not isinstance(header, dict) or "type" not in header:
            findings.append(
                Finding(
                    "ERROR",
                    "PARSE_ERROR",
                    f"第 {line_no} 行头部缺少 type 字段",
                    {"line": line_no},
                )
            )
            continue

        rec_type = header.get("type")
        rec_id = header.get("id")
        ticket = header.get("ticket", 0)
        if not body_str:
            obj = None
        else:
            try:
                obj = json.loads(body_str)
            except json.JSONDecodeError as exc:
                findings.append(
                    Finding(
                        "ERROR",
                        "PARSE_ERROR",
                        f"第 {line_no} 行主体 JSON 解析失败: {exc}",
                        {"line": line_no, "type": rec_type},
                    )
                )
                continue

        if rec_type == "DOCHEAD":
            if not isinstance(obj, dict) or "docType" not in obj:
                findings.append(
                    Finding(
                        "ERROR",
                        "PARSE_ERROR",
                        f"第 {line_no} 行 DOCHEAD 缺少 docType",
                        {"line": line_no},
                    )
                )
                cur_doc_type = None
                cur_doc_uuid = None
                cur_doc_store = None
                continue
            cur_doc_type = obj.get("docType")
            cur_doc_uuid = str(obj.get("uuid", ""))
            if cur_doc_type == "FOOTPRINT":
                store = footprints.setdefault(
                    cur_doc_uuid,
                    {"uuid": cur_doc_uuid, "head": obj, "records": {}},
                )
                cur_doc_store = store
            elif cur_doc_type == "DEVICE":
                store = devices.setdefault(
                    cur_doc_uuid,
                    {"uuid": cur_doc_uuid, "head": obj, "records": {}},
                )
                cur_doc_store = store
            elif cur_doc_type == "PCB":
                store = {"uuid": cur_doc_uuid, "head": obj, "records": {}}
                pcb_docs.append(store)
                cur_doc_store = store
            else:
                cur_doc_store = None
            continue

        if cur_doc_store is None:
            continue

        id_key = json.dumps(rec_id, sort_keys=True, ensure_ascii=False)
        key = (rec_type, id_key)
        recs = cur_doc_store["records"]
        if obj is None:
            if rec_type != "ELE_PLACEHOLDER" and key in recs:
                prev_ticket = recs[key]["ticket"]
                if not isinstance(ticket, (int, float)) or ticket >= prev_ticket:
                    del recs[key]
            continue
        prev = recs.get(key)
        if prev is None or (isinstance(ticket, (int, float)) and ticket >= prev["ticket"]):
            recs[key] = {
                "type": rec_type,
                "id": rec_id,
                "ticket": ticket if isinstance(ticket, (int, float)) else 0,
                "obj": obj,
                "line": line_no,
            }

    return {
        "total_lines": total_lines,
        "footprints": footprints,
        "devices": devices,
        "pcb_docs": pcb_docs,
    }


# ---------------------------------------------------------------------------
# Board Outline Extraction & Validation
# ---------------------------------------------------------------------------

def _stitch_outline_segments(
    polylines: List[List[Point]], tol: float = 0.05
) -> Tuple[Optional[List[Point]], Optional[str]]:
    raw_edges: List[Tuple[Point, Point]] = []
    for pts in polylines:
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-6:
                raw_edges.append((a, b))
    if len(raw_edges) < 3:
        return None, f"板框边数不足 ({len(raw_edges)} < 3)"

    used = [False] * len(raw_edges)
    loop: List[Point] = [raw_edges[0][0], raw_edges[0][1]]
    used[0] = True
    while len(loop) <= len(raw_edges) + 1:
        cur = loop[-1]
        if len(loop) >= 4 and math.hypot(cur[0] - loop[0][0], cur[1] - loop[0][1]) <= tol:
            break
        found_idx = -1
        found_next: Optional[Point] = None
        for idx, (a, b) in enumerate(raw_edges):
            if used[idx]:
                continue
            if math.hypot(cur[0] - a[0], cur[1] - a[1]) <= tol:
                found_idx = idx
                found_next = b
                break
            if math.hypot(cur[0] - b[0], cur[1] - b[1]) <= tol:
                found_idx = idx
                found_next = a
                break
        if found_idx < 0 or found_next is None:
            return None, "板框轮廓未闭合（存在断开端点）"
        used[found_idx] = True
        loop.append(found_next)

    if math.hypot(loop[-1][0] - loop[0][0], loop[-1][1] - loop[0][1]) > tol:
        return None, "板框轮廓首尾未闭合"
    if not all(used):
        return None, "板框层存在多条独立轮廓或挖槽（当前独立校验仅支持单一闭合外框）"
    verts = loop[:-1]
    if len(verts) < 3:
        return None, "板框有效顶点数不足 3"
    return verts, None


def _parse_board_outline(
    outline_polys: List[Dict[str, Any]],
    outline_lines: List[Dict[str, Any]],
    outline_arcs: List[Dict[str, Any]],
    findings: List[Finding],
) -> Optional[BoardOutline]:
    if outline_arcs:
        findings.append(
            Finding(
                "UNSUPPORTED",
                "UNSUPPORTED_OUTLINE_ARC",
                f"板框层存在 {len(outline_arcs)} 条独立 ARC 记录，当前独立校验仅支持矩形/圆角矩形(R)与纯直线闭合多边形板框",
                {"count": len(outline_arcs)},
            )
        )
        return None

    if not outline_polys and not outline_lines:
        findings.append(
            Finding(
                "ERROR",
                "MISSING_BOARD_OUTLINE",
                "未在板框层 (layerId=11) 找到任何板框 POLY/LINE 记录",
            )
        )
        return None

    if len(outline_polys) == 1 and not outline_lines:
        rec = outline_polys[0]
        path = rec["obj"].get("path")
        if isinstance(path, list) and len(path) == 1 and isinstance(path[0], list):
            path = path[0]
        if isinstance(path, list) and len(path) >= 5 and path[0] == "R":
            x = _as_float(path[1])
            y = _as_float(path[2])
            w = _as_float(path[3])
            h = _as_float(path[4])
            rot = _as_float(path[5], 0.0) if len(path) >= 6 else 0.0
            rad = _as_float(path[6], 0.0) if len(path) >= 7 else 0.0
            if x is None or y is None or w is None or h is None or w <= 0.0 or h <= 0.0:
                findings.append(
                    Finding("ERROR", "INVALID_BOARD_OUTLINE", f"板框矩形 R 参数非法: {path}")
                )
                return None
            if rot is not None and abs(rot) > 1e-6:
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_ROTATED_RECT_OUTLINE",
                        f"板框矩形 R 含有非零旋转角 rot={rot}，未假定旋转中心，诚实报告未支持",
                        {"id": rec["id"], "rot": rot},
                    )
                )
                return None
            rad = rad or 0.0
            if rad < 0.0 or rad > min(w, h) * 0.5 + 1e-6:
                findings.append(
                    Finding(
                        "ERROR",
                        "INVALID_BOARD_OUTLINE",
                        f"板框圆角半径非法: radius={rad}, size=({w} x {h})",
                    )
                )
                return None
            return RoundedRectOutline(
                xmin=x, ymin=y - h, xmax=x + w, ymax=y, corner_radius=min(rad, min(w, h) * 0.5)
            )

    polylines: List[List[Point]] = []
    for rec in outline_polys:
        path = rec["obj"].get("path")
        if isinstance(path, list) and path and path[0] == "R":
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_MULTI_OUTLINE",
                    "板框层存在多条轮廓且包含 R 矩形命令，当前独立校验仅支持单一闭合外框",
                    {"id": rec["id"]},
                )
            )
            return None
        pts, err = _extract_polyline_points(path)
        if err is not None or pts is None:
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_OUTLINE_PATH",
                    f"板框 POLY ({rec['id']}) 路径未支持: {err}",
                    {"id": rec["id"], "reason": err},
                )
            )
            return None
        polylines.append(pts)

    for rec in outline_lines:
        obj = rec["obj"]
        sx = _as_float(obj.get("startX"))
        sy = _as_float(obj.get("startY"))
        ex = _as_float(obj.get("endX"))
        ey = _as_float(obj.get("endY"))
        if sx is None or sy is None or ex is None or ey is None:
            findings.append(Finding("ERROR", "INVALID_BOARD_OUTLINE", f"板框 LINE ({rec['id']}) 坐标非法"))
            return None
        polylines.append([(sx, sy), (ex, ey)])

    verts, err = _stitch_outline_segments(polylines)
    if err is not None or verts is None:
        is_multi = "多条独立轮廓" in (err or "")
        findings.append(
            Finding(
                "UNSUPPORTED" if is_multi else "ERROR",
                "UNSUPPORTED_MULTI_OUTLINE" if is_multi else "INVALID_BOARD_OUTLINE",
                err or "板框解析失败",
            )
        )
        return None

    area = abs(_polygon_signed_area(verts))
    if area <= 1e-6:
        findings.append(Finding("ERROR", "INVALID_BOARD_OUTLINE", "板框闭合多边形面积为 0"))
        return None
    if _polygon_is_self_intersecting(verts):
        findings.append(Finding("ERROR", "INVALID_BOARD_OUTLINE", "板框多边形存在自交"))
        return None
    xs = [p[0] for p in verts]
    ys = [p[1] for p in verts]
    return PolygonOutline(
        vertices=verts,
        bbox=BBox(min(xs), min(ys), max(xs), max(ys)),
        area=area,
    )


# ---------------------------------------------------------------------------
# Main Audit Engine
# ---------------------------------------------------------------------------

def audit_epcb2(path: Path | str, config: Optional[AuditConfig] = None) -> Dict[str, Any]:
    cfg = config or AuditConfig()
    pcb_path = Path(path)
    findings: List[Finding] = []

    if not pcb_path.exists():
        raise FileNotFoundError(f"文件不存在: {pcb_path}")

    parsed = _parse_epcb2(pcb_path, findings)
    footprints = parsed["footprints"]
    devices = parsed["devices"]
    pcb_docs = parsed["pcb_docs"]

    if len(pcb_docs) == 0:
        findings.append(Finding("ERROR", "MISSING_PCB_DOC", "文件中未找到 docType='PCB' 的 DOCHEAD"))
        return _finalize_report(pcb_path, cfg, findings, {})
    if len(pcb_docs) > 1:
        findings.append(
            Finding(
                "UNSUPPORTED",
                "MULTIPLE_PCB_DOCS",
                f"文件包含 {len(pcb_docs)} 个 PCB 文档，当前仅支持单板 .epcb2",
                {"count": len(pcb_docs)},
            )
        )

    pcb_doc = pcb_docs[0]
    pcb_records = list(pcb_doc["records"].values())

    # 1. Layer catalog from PCB LAYER records (plus defaults)
    layer_types: Dict[int, str] = dict(DEFAULT_LAYER_TYPES)
    for rec in pcb_records:
        if rec["type"] == "LAYER":
            lid_parsed = _parse_id_field(rec["id"])
            if isinstance(lid_parsed, list) and len(lid_parsed) >= 2 and isinstance(lid_parsed[1], int):
                lid = lid_parsed[1]
                ltype = rec["obj"].get("layerType")
                if isinstance(ltype, str):
                    layer_types[lid] = ltype

    # 2. Index PCB ATTR, COMPONENT, PAD_NET
    comp_attrs_by_parent: Dict[str, Dict[str, Any]] = collections.defaultdict(dict)
    components: Dict[str, Dict[str, Any]] = {}
    pad_nets: Dict[Tuple[str, str], Tuple[str, str]] = {}
    pad_nets_by_num: Dict[Tuple[str, str], str] = {}
    pad_net_records: List[Dict[str, Any]] = []

    for rec in pcb_records:
        rtype = rec["type"]
        obj = rec["obj"]
        if rtype == "ATTR":
            pid = obj.get("parentId")
            key = obj.get("key")
            if pid and isinstance(key, str):
                comp_attrs_by_parent[str(pid)][key] = obj.get("value")
            ly = obj.get("layerId")
            cat, ltype = _layer_category(ly, layer_types)
            if cat == "COPPER" and (obj.get("keyVisible") or obj.get("valueVisible")):
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_COPPER_TEXT",
                        f"PCB ATTR ({rec['id']}) 在铜层 {ly}({ltype}) 上显示文字，当前未建模铜字几何",
                        {"id": rec["id"], "layerId": ly},
                    )
                )
        elif rtype == "COMPONENT":
            components[str(rec["id"])] = rec
        elif rtype == "PAD_NET":
            pad_net_records.append(rec)

    for rec in pad_net_records:
        hid = _parse_id_field(rec["id"])
        net_val = rec["obj"].get("padNet")
        net_str = "" if net_val is None else str(net_val)
        if not isinstance(hid, list) or len(hid) < 3 or hid[0] != "PAD_NET":
            findings.append(
                Finding("ERROR", "INVALID_PAD_NET", f"PAD_NET 标识格式非法: {rec['id']}", {"id": rec["id"]})
            )
            continue
        cid = str(hid[1])
        pnum = str(hid[2])
        if len(hid) >= 4:
            pid = str(hid[3])
            key = (cid, pid)
            if key in pad_nets and pad_nets[key][1] != net_str:
                findings.append(
                    Finding(
                        "ERROR",
                        "DUPLICATE_PAD_NET",
                        f"焊盘 {cid}:{pid} 存在冲突的 PAD_NET 赋值 ({pad_nets[key][1]!r} vs {net_str!r})",
                    )
                )
            pad_nets[key] = (pnum, net_str)
        else:
            key3 = (cid, pnum)
            if key3 in pad_nets_by_num and pad_nets_by_num[key3] != net_str:
                findings.append(
                    Finding(
                        "ERROR",
                        "DUPLICATE_PAD_NET",
                        f"焊盘 {cid}.{pnum} 存在冲突的 PAD_NET 赋值 ({pad_nets_by_num[key3]!r} vs {net_str!r})",
                    )
                )
            pad_nets_by_num[key3] = net_str

    # Dynamic DEVICE -> FOOTPRINT lookup (zero hardcoded UUIDs)
    device_to_fp: Dict[str, str] = {}
    for dev_uid, dev_doc in devices.items():
        for rec in dev_doc["records"].values():
            if rec["type"] == "META" and isinstance(rec["obj"], dict):
                attrs = rec["obj"].get("attributes")
                if isinstance(attrs, dict) and attrs.get("Footprint"):
                    device_to_fp[dev_uid] = str(attrs["Footprint"])

    fp_parsed: Dict[str, Dict[str, Any]] = {}
    for fp_uid, fp_doc in footprints.items():
        ox, oy = 0.0, 0.0
        title = ""
        pads: Dict[str, Dict[str, Any]] = {}
        other_recs: List[Dict[str, Any]] = []
        for rec in fp_doc["records"].values():
            rt = rec["type"]
            obj = rec["obj"]
            if rt == "CANVAS":
                ox = _as_float(obj.get("originX"), 0.0) or 0.0
                oy = _as_float(obj.get("originY"), 0.0) or 0.0
            elif rt == "META":
                title = str(obj.get("title") or "")
            elif rt == "PAD":
                pads[str(rec["id"])] = rec
            else:
                other_recs.append(rec)
        fp_parsed[fp_uid] = {
            "uuid": fp_uid,
            "title": title,
            "originX": ox,
            "originY": oy,
            "pads": pads,
            "other_recs": other_recs,
        }

    # 3. Arc Tracking (explicitly separated by layer category)
    arc_summary: Dict[str, List[Dict[str, Any]]] = {
        "copper": [],
        "silkscreen": [],
        "outline": [],
        "other_non_copper": [],
        "unknown": [],
    }

    def record_arc(category: str, entry: Dict[str, Any]) -> None:
        if category == "COPPER":
            arc_summary["copper"].append(entry)
            findings.append(
                Finding(
                    "ERROR",
                    "COPPER_ARC",
                    f"检测到铜层圆弧: {entry['source']} (layerId={entry['layerId']} {entry['layerType']}, id={entry['id']})",
                    entry,
                )
            )
        elif category == "SILKSCREEN":
            arc_summary["silkscreen"].append(entry)
        elif category == "OUTLINE":
            arc_summary["outline"].append(entry)
        elif category == "NON_COPPER":
            arc_summary["other_non_copper"].append(entry)
        else:
            arc_summary["unknown"].append(entry)
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNKNOWN_LAYER_ARC",
                    f"检测到未知图层圆弧: {entry['source']} (layerId={entry['layerId']}, id={entry['id']})",
                    entry,
                )
            )

    # 4. Instantiate Components & Footprint Pads
    copper_primitives: List[CopperPrimitive] = []
    npth_holes: List[NPTHHole] = []
    pth_pairs: List[Tuple[int, int]] = []
    via_pairs: List[Tuple[int, int]] = []
    instantiated_pad_keys: Set[Tuple[str, str]] = set()
    instantiated_pad_nums: Set[Tuple[str, str]] = set()
    pad_instances: Dict[str, Dict[str, Any]] = {}

    comp_stats = {
        "total": len(components),
        "top_layer": 0,
        "bottom_layer": 0,
        "angles_deg": collections.Counter(),
    }

    for cid, comp_rec in components.items():
        comp = comp_rec["obj"]
        cattrs = comp_attrs_by_parent.get(cid, {})
        inline_attrs = comp.get("attrs") if isinstance(comp.get("attrs"), dict) else {}
        designator = str(cattrs.get("Designator") or inline_attrs.get("Designator") or cid)
        comp_layer = comp.get("layerId")
        if comp_layer not in (1, 2):
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_COMPONENT_LAYER",
                    f"器件 {designator} ({cid}) 位于不支持的图层 layerId={comp_layer}",
                    {"componentId": cid, "designator": designator, "layerId": comp_layer},
                )
            )
            continue
        if comp_layer == 1:
            comp_stats["top_layer"] += 1
        else:
            comp_stats["bottom_layer"] += 1

        cx = _as_float(comp.get("x"))
        cy = _as_float(comp.get("y"))
        cang = _as_float(comp.get("angle"), 0.0)
        if cx is None or cy is None or cang is None:
            findings.append(
                Finding("ERROR", "INVALID_COMPONENT", f"器件 {designator} ({cid}) 坐标/角度非法")
            )
            continue
        norm_ang = round(cang % 360.0, 4)
        if abs(norm_ang - 360.0) < 1e-4:
            norm_ang = 0.0
        comp_stats["angles_deg"][str(norm_ang)] += 1

        fp_uid = (
            cattrs.get("Footprint")
            or inline_attrs.get("Footprint")
            or comp.get("footprint")
        )
        if not fp_uid:
            dev_uid = cattrs.get("Device") or inline_attrs.get("Device") or comp.get("device")
            if dev_uid and str(dev_uid) in device_to_fp:
                fp_uid = device_to_fp[str(dev_uid)]
        fp_uid_str = str(fp_uid) if fp_uid else ""
        if not fp_uid_str or fp_uid_str not in fp_parsed:
            findings.append(
                Finding(
                    "ERROR",
                    "UNRESOLVED_FOOTPRINT",
                    f"器件 {designator} ({cid}) 无法在 .epcb2 中解析对应 FOOTPRINT (uuid={fp_uid_str!r})",
                    {"componentId": cid, "designator": designator, "footprintUuid": fp_uid_str},
                )
            )
            continue

        fp = fp_parsed[fp_uid_str]
        ox, oy = fp["originX"], fp["originY"]

        for frec in fp["other_recs"]:
            ft = frec["type"]
            fobj = frec["obj"]
            if not isinstance(fobj, dict) or "layerId" not in fobj:
                continue
            flay = fobj.get("layerId")
            eff_lay = flay
            if comp_layer == 2 and isinstance(flay, int):
                flip_map = {1: 2, 2: 1, 3: 4, 4: 3, 5: 6, 6: 5, 7: 8, 8: 7, 9: 10, 10: 9}
                eff_lay = flip_map.get(flay, flay)
            fcat, fltype = _layer_category(eff_lay, layer_types)

            if ft == "ARC":
                record_arc(
                    fcat,
                    {
                        "source": f"FOOTPRINT({designator}:{fp['title'] or fp_uid_str[:8]}).ARC",
                        "id": f"{cid}:{frec['id']}",
                        "layerId": eff_lay,
                        "layerType": fltype,
                        "component": designator,
                    },
                )
            elif ft in ("POLY", "FILL"):
                for tok in _scan_path_arc_tokens(fobj.get("path")):
                    record_arc(
                        fcat,
                        {
                            "source": f"FOOTPRINT({designator}:{fp['title'] or fp_uid_str[:8]}).{ft}({tok})",
                            "id": f"{cid}:{frec['id']}",
                            "layerId": eff_lay,
                            "layerType": fltype,
                            "component": designator,
                            "token": tok,
                        },
                    )
                if fcat == "COPPER":
                    findings.append(
                        Finding(
                            "UNSUPPORTED",
                            "UNSUPPORTED_FOOTPRINT_COPPER",
                            f"器件 {designator} 封装内存在非 PAD 的铜层元素 {ft} (id={frec['id']}, layerId={eff_lay} {fltype})",
                            {"component": designator, "type": ft, "id": frec["id"], "layerId": eff_lay},
                        )
                    )
            elif fcat == "COPPER" and ft not in ("ACTIVE_LAYER", "LAYER", "ATTR"):
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_FOOTPRINT_COPPER",
                        f"器件 {designator} 封装内存在未建模铜层元素 {ft} (id={frec['id']}, layerId={eff_lay} {fltype})",
                        {"component": designator, "type": ft, "id": frec["id"], "layerId": eff_lay},
                    )
                )

        for pid, pad_rec in fp["pads"].items():
            pad = pad_rec["obj"]
            pnum = str(pad.get("num", ""))
            instantiated_pad_keys.add((cid, pid))
            instantiated_pad_nums.add((cid, pnum))

            pad_inst_id = f"{cid}:{pid}"
            label = f"{designator}.{pnum} ({pad_inst_id})"

            net_name = ""
            if (cid, pid) in pad_nets:
                pn_num, net_name = pad_nets[(cid, pid)]
                if pn_num != pnum:
                    findings.append(
                        Finding(
                            "ERROR",
                            "PAD_NET_NUM_MISMATCH",
                            f"{label}: PAD_NET 引脚号 {pn_num!r} 与封装焊盘 num={pnum!r} 不一致",
                            {"pad": label, "padNetNum": pn_num, "padNum": pnum},
                        )
                    )
            elif (cid, pnum) in pad_nets_by_num:
                net_name = pad_nets_by_num[(cid, pnum)]

            _instantiate_pad(
                pad=pad,
                pad_inst_id=pad_inst_id,
                label=label,
                net_name=net_name,
                comp_x=cx,
                comp_y=cy,
                comp_angle=cang,
                comp_layer=comp_layer,
                fp_ox=ox,
                fp_oy=oy,
                layer_types=layer_types,
                cfg=cfg,
                copper_primitives=copper_primitives,
                npth_holes=npth_holes,
                pth_pairs=pth_pairs,
                pad_instances=pad_instances,
                findings=findings,
                extra_meta={"componentId": cid, "designator": designator, "padId": pid, "padNum": pnum},
            )

    for (cid, pid), (pnum, net_str) in pad_nets.items():
        if cid not in components:
            findings.append(
                Finding(
                    "ERROR",
                    "ORPHAN_PAD_NET",
                    f"PAD_NET 引用了不存在的器件 {cid} (pad={pnum}/{pid}, net={net_str!r})",
                    {"componentId": cid, "padId": pid, "padNum": pnum, "net": net_str},
                )
            )
        elif (cid, pid) not in instantiated_pad_keys:
            findings.append(
                Finding(
                    "ERROR",
                    "ORPHAN_PAD_NET",
                    f"PAD_NET 引用了器件 {cid} 中不存在的焊盘 {pid} (num={pnum}, net={net_str!r})",
                    {"componentId": cid, "padId": pid, "padNum": pnum, "net": net_str},
                )
            )
    for (cid, pnum), net_str in pad_nets_by_num.items():
        if (cid, pnum) not in instantiated_pad_nums:
            findings.append(
                Finding(
                    "ERROR",
                    "ORPHAN_PAD_NET",
                    f"PAD_NET 引用了不存在的器件焊盘 {cid}.{pnum} (net={net_str!r})",
                    {"componentId": cid, "padNum": pnum, "net": net_str},
                )
            )
    # 5. Process PCB-level primitives (LINE, ARC, POLY, VIA, PAD, POUR, FILL, etc.)
    outline_polys: List[Dict[str, Any]] = []
    outline_lines: List[Dict[str, Any]] = []
    outline_arcs: List[Dict[str, Any]] = []

    line_stats: Dict[str, Any] = {
        "copper_total": 0,
        "layer1_count": 0,
        "layer2_count": 0,
        "horizontal": 0,
        "vertical": 0,
        "diag_45": 0,
        "diag_135": 0,
        "off_angle": 0,
        "degenerate_zero_len": 0,
        "max_angle_deviation_deg": 0.0,
        "min_width_mil": None,
    }
    via_count = 0

    for rec in pcb_records:
        rtype = rec["type"]
        rid = str(rec["id"])
        obj = rec["obj"]

        if rtype in KNOWN_PCB_NON_GEOM_TYPES:
            continue

        if rtype == "LINE":
            ly = obj.get("layerId")
            cat, ltype = _layer_category(ly, layer_types)
            if cat == "OUTLINE":
                outline_lines.append(rec)
                continue
            if cat != "COPPER":
                if cat == "UNKNOWN":
                    findings.append(
                        Finding(
                            "UNSUPPORTED",
                            "UNKNOWN_LAYER_LINE",
                            f"LINE ({rid}) 位于未知图层 layerId={ly}",
                            {"id": rid, "layerId": ly},
                        )
                    )
                continue
            if ly not in SUPPORTED_COPPER_LAYERS:
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_COPPER_LAYER",
                        f"铜层走线 LINE ({rid}) 位于 layerId={ly} ({ltype})，当前独立校验仅支持 2 层板铜层 1/2",
                        {"id": rid, "layerId": ly, "layerType": ltype},
                    )
                )
                continue

            sx = _as_float(obj.get("startX"))
            sy = _as_float(obj.get("startY"))
            ex = _as_float(obj.get("endX"))
            ey = _as_float(obj.get("endY"))
            w = _as_float(obj.get("width"))
            net = "" if obj.get("netName") is None else str(obj.get("netName"))
            if sx is None or sy is None or ex is None or ey is None or w is None or w <= 0.0:
                findings.append(
                    Finding(
                        "ERROR",
                        "INVALID_LINE",
                        f"铜层 LINE ({rid}) 坐标或线宽非法 (width={w})",
                        {"id": rid, "layerId": ly, "width": w},
                    )
                )
                continue

            line_stats["copper_total"] += 1
            if ly == 1:
                line_stats["layer1_count"] += 1
            else:
                line_stats["layer2_count"] += 1
            if line_stats["min_width_mil"] is None or w < line_stats["min_width_mil"]:
                line_stats["min_width_mil"] = w

            dx = ex - sx
            dy = ey - sy
            length = math.hypot(dx, dy)
            if length <= 1e-6:
                line_stats["degenerate_zero_len"] += 1
                findings.append(
                    Finding(
                        "ERROR",
                        "DEGENERATE_ZERO_LENGTH_LINE",
                        f"铜层 LINE ({rid}, layer={ly}, net={net!r}) 长度为 0",
                        {"id": rid, "layerId": ly, "net": net, "x": sx, "y": sy},
                    )
                )
            else:
                ang = math.degrees(math.atan2(dy, dx)) % 180.0
                rem = ang % 45.0
                dev = min(rem, 45.0 - rem)
                if dev > line_stats["max_angle_deviation_deg"]:
                    line_stats["max_angle_deviation_deg"] = dev
                if dev > cfg.angle_tol_deg:
                    line_stats["off_angle"] += 1
                    findings.append(
                        Finding(
                            "ERROR",
                            "NON_45_DEG_TRACE",
                            f"铜层走线 LINE ({rid}, layer={ly}, net={net!r}) 角度为 {ang:.3f}°（偏离 0/45/90/135° 达 {dev:.3f}° > 容差 {cfg.angle_tol_deg}°）",
                            {
                                "id": rid,
                                "layerId": ly,
                                "net": net,
                                "start": [sx, sy],
                                "end": [ex, ey],
                                "length_mil": round(length, 4),
                                "angle_deg": round(ang, 4),
                                "deviation_deg": round(dev, 4),
                            },
                        )
                    )
                else:
                    nearest = (int(round(ang / 45.0)) * 45) % 180
                    if nearest == 0:
                        line_stats["horizontal"] += 1
                    elif nearest == 45:
                        line_stats["diag_45"] += 1
                    elif nearest == 90:
                        line_stats["vertical"] += 1
                    else:
                        line_stats["diag_135"] += 1

            copper_primitives.append(
                CopperPrimitive(
                    uid=f"LINE:{rid}",
                    kind="LINE",
                    layer=ly,
                    shape=CapsuleShape.make(sx, sy, ex, ey, w * 0.5),
                    declared_net=net,
                    label=f"LINE {rid} (L{ly}, net={net or '<none>'})",
                    source_id=rid,
                    meta={"width_mil": w, "start": [sx, sy], "end": [ex, ey]},
                )
            )
            continue

        if rtype == "ARC":
            ly = obj.get("layerId")
            cat, ltype = _layer_category(ly, layer_types)
            entry = {
                "source": "PCB.ARC",
                "id": rid,
                "layerId": ly,
                "layerType": ltype,
                "net": obj.get("netName", ""),
                "angle": obj.get("angle"),
                "width": obj.get("width"),
            }
            record_arc(cat, entry)
            if cat == "OUTLINE":
                outline_arcs.append(rec)
            continue

        if rtype == "POLY":
            ly = obj.get("layerId")
            cat, ltype = _layer_category(ly, layer_types)
            for tok in _scan_path_arc_tokens(obj.get("path")):
                record_arc(
                    cat,
                    {
                        "source": f"PCB.POLY({tok})",
                        "id": rid,
                        "layerId": ly,
                        "layerType": ltype,
                        "token": tok,
                        "polyType": obj.get("polyType"),
                    },
                )
            if cat == "OUTLINE" or obj.get("polyType") == "BOARD_OUTLINE":
                if cat != "OUTLINE":
                    findings.append(
                        Finding(
                            "ERROR",
                            "INVALID_BOARD_OUTLINE_LAYER",
                            f"BOARD_OUTLINE POLY ({rid}) 不在板框层 (layerId={ly})",
                        )
                    )
                outline_polys.append(rec)
            elif cat == "COPPER":
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_COPPER_POLY",
                        f"铜层存在 POLY ({rid}, layerId={ly} {ltype})，当前独立几何校验未支持铜层多边形走线/区域",
                        {"id": rid, "layerId": ly, "layerType": ltype},
                    )
                )
            elif cat == "UNKNOWN":
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNKNOWN_LAYER_POLY",
                        f"POLY ({rid}) 位于未知图层 layerId={ly}",
                        {"id": rid, "layerId": ly},
                    )
                )
            continue

        if rtype == "VIA":
            vtype = obj.get("viaType")
            sl = obj.get("startLayerId")
            el = obj.get("endLayerId")
            if vtype not in ("NORMAL", "SUTURE", None):
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_VIA_TYPE",
                        f"VIA ({rid}) 类型 viaType={vtype!r} 未支持",
                        {"id": rid, "viaType": vtype},
                    )
                )
                continue
            if (sl is not None or el is not None) and {sl, el} != {1, 2}:
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_BLIND_BURIED_VIA",
                        f"VIA ({rid}) 为盲埋孔或非 1-2 层通孔 (startLayerId={sl}, endLayerId={el})",
                        {"id": rid, "startLayerId": sl, "endLayerId": el},
                    )
                )
                continue
            vx = _as_float(obj.get("centerX"))
            vy = _as_float(obj.get("centerY"))
            vd = _as_float(obj.get("viaDiameter"))
            hd = _as_float(obj.get("holeDiameter"))
            net = "" if obj.get("netName") is None else str(obj.get("netName"))
            if vx is None or vy is None or vd is None or hd is None or vd <= 0.0 or hd <= 0.0:
                findings.append(
                    Finding("ERROR", "INVALID_VIA", f"VIA ({rid}) 坐标或直径非法 (viaD={vd}, holeD={hd})")
                )
                continue
            if vd <= hd:
                findings.append(
                    Finding(
                        "ERROR",
                        "INVALID_VIA_ANNULAR_RING",
                        f"VIA ({rid}, net={net!r}) 焊环不足: viaDiameter={vd} <= holeDiameter={hd}",
                        {"id": rid, "viaDiameter": vd, "holeDiameter": hd},
                    )
                )
                continue
            via_count += 1
            vr = vd * 0.5
            idx1 = len(copper_primitives)
            copper_primitives.append(
                CopperPrimitive(
                    uid=f"VIA:{rid}:L1",
                    kind="VIA",
                    layer=1,
                    shape=CapsuleShape.circle(vx, vy, vr),
                    declared_net=net,
                    label=f"VIA {rid} (L1, net={net or '<none>'})",
                    source_id=rid,
                    meta={"center": [vx, vy], "viaDiameter": vd, "holeDiameter": hd},
                )
            )
            idx2 = len(copper_primitives)
            copper_primitives.append(
                CopperPrimitive(
                    uid=f"VIA:{rid}:L2",
                    kind="VIA",
                    layer=2,
                    shape=CapsuleShape.circle(vx, vy, vr),
                    declared_net=net,
                    label=f"VIA {rid} (L2, net={net or '<none>'})",
                    source_id=rid,
                    meta={"center": [vx, vy], "viaDiameter": vd, "holeDiameter": hd},
                )
            )
            via_pairs.append((idx1, idx2))
            continue

        if rtype == "PAD":
            pnum = str(obj.get("num", ""))
            net_name = "" if obj.get("netName") is None else str(obj.get("netName"))
            pad_inst_id = f"PCB:{rid}"
            label = f"FREE_PAD.{pnum or rid} ({pad_inst_id})"
            _instantiate_pad(
                pad=obj,
                pad_inst_id=pad_inst_id,
                label=label,
                net_name=net_name,
                comp_x=0.0,
                comp_y=0.0,
                comp_angle=0.0,
                comp_layer=1,
                fp_ox=0.0,
                fp_oy=0.0,
                layer_types=layer_types,
                cfg=cfg,
                copper_primitives=copper_primitives,
                npth_holes=npth_holes,
                pth_pairs=pth_pairs,
                pad_instances=pad_instances,
                findings=findings,
                extra_meta={"standalone": True, "padId": rid, "padNum": pnum},
            )
            continue

        if rtype in ("POUR", "POURED"):
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_COPPER_POUR",
                    f"检测到覆铜对象 {rtype} ({rid}, layerId={obj.get('layerId')}, net={obj.get('netName')!r})，当前独立校验面向无覆铜板，拒绝误报通过",
                    {"type": rtype, "id": rid, "layerId": obj.get("layerId"), "net": obj.get("netName")},
                )
            )
            continue

        if rtype == "TEARDROP":
            ly = obj.get("layerId")
            cat, ltype = _layer_category(ly, layer_types)
            for tok in _scan_path_arc_tokens(obj.get("path")):
                record_arc(
                    cat,
                    {"source": f"PCB.TEARDROP({tok})", "id": rid, "layerId": ly, "layerType": ltype, "token": tok},
                )
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_TEARDROP",
                    f"检测到铜层泪滴 TEARDROP ({rid}, layerId={ly})，当前独立校验未支持泪滴几何",
                    {"id": rid, "layerId": ly},
                )
            )
            continue

        if rtype == "FILL":
            ly = obj.get("layerId")
            cat, ltype = _layer_category(ly, layer_types)
            for tok in _scan_path_arc_tokens(obj.get("path")):
                record_arc(
                    cat,
                    {"source": f"PCB.FILL({tok})", "id": rid, "layerId": ly, "layerType": ltype, "token": tok},
                )
            if cat == "COPPER":
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_COPPER_FILL",
                        f"检测到铜层填充区 FILL ({rid}, layerId={ly} {ltype})，当前独立校验未支持铜填充区",
                        {"id": rid, "layerId": ly, "layerType": ltype},
                    )
                )
            elif cat == "UNKNOWN":
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNKNOWN_LAYER_FILL",
                        f"FILL ({rid}) 位于未知图层 layerId={ly}",
                        {"id": rid, "layerId": ly},
                    )
                )
            continue

        if rtype == "REGION":
            ly = obj.get("layerId")
            cat, ltype = _layer_category(ly, layer_types)
            reg_type = obj.get("regionType")
            if reg_type != "PROHIBIT" and cat == "COPPER":
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_COPPER_REGION",
                        f"检测到铜层 REGION ({rid}, regionType={reg_type!r}, layerId={ly})",
                        {"id": rid, "regionType": reg_type, "layerId": ly},
                    )
                )
            continue

        if rtype in ("STRING", "IMAGE"):
            ly = obj.get("layerId")
            cat, ltype = _layer_category(ly, layer_types)
            if cat == "COPPER":
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        f"UNSUPPORTED_COPPER_{rtype}",
                        f"检测到铜层 {rtype} ({rid}, layerId={ly} {ltype})，当前独立校验未建模铜字/铜图",
                        {"id": rid, "layerId": ly, "layerType": ltype},
                    )
                )
            continue

        if isinstance(obj, dict):
            ly = obj.get("layerId")
            if rtype == "HOLE":
                findings.append(
                    Finding(
                        "UNSUPPORTED",
                        "UNSUPPORTED_STANDALONE_HOLE",
                        f"检测到 PCB 独立 HOLE 记录 ({rid})，当前未支持独立 HOLE 记录格式",
                        {"id": rid},
                    )
                )
            elif ly is not None:
                cat, ltype = _layer_category(ly, layer_types)
                if cat in ("COPPER", "UNKNOWN"):
                    findings.append(
                        Finding(
                            "UNSUPPORTED",
                            "UNSUPPORTED_PCB_RECORD",
                            f"检测到未支持的铜层/未知层记录类型 {rtype} ({rid}, layerId={ly} {ltype})",
                            {"type": rtype, "id": rid, "layerId": ly},
                        )
                    )
    # 6. Board Outline Check & Copper Containment
    outline = _parse_board_outline(outline_polys, outline_lines, outline_arcs, findings)
    outline_report: Dict[str, Any] = {"present": outline is not None}
    if outline is not None:
        if isinstance(outline, RoundedRectOutline):
            outline_report.update(
                {
                    "kind": "ROUNDED_RECT" if outline.corner_radius > 0 else "RECT",
                    "bbox_mil": [outline.xmin, outline.ymin, outline.xmax, outline.ymax],
                    "width_mil": round(outline.width, 4),
                    "height_mil": round(outline.height, 4),
                    "width_mm": round(outline.width * MIL_TO_MM, 4),
                    "height_mm": round(outline.height * MIL_TO_MM, 4),
                    "corner_radius_mil": round(outline.corner_radius, 4),
                    "area_sq_mm": round(outline.area * MIL_TO_MM * MIL_TO_MM, 4),
                }
            )
        else:
            outline_report.update(
                {
                    "kind": "POLYGON",
                    "vertex_count": len(outline.vertices),
                    "bbox_mil": [outline.bbox.xmin, outline.bbox.ymin, outline.bbox.xmax, outline.bbox.ymax],
                    "width_mil": round(outline.bbox.xmax - outline.bbox.xmin, 4),
                    "height_mil": round(outline.bbox.ymax - outline.bbox.ymin, 4),
                    "width_mm": round((outline.bbox.xmax - outline.bbox.xmin) * MIL_TO_MM, 4),
                    "height_mm": round((outline.bbox.ymax - outline.bbox.ymin) * MIL_TO_MM, 4),
                    "area_sq_mm": round(outline.area * MIL_TO_MM * MIL_TO_MM, 4),
                }
            )
        min_edge_clr: Optional[float] = None
        min_edge_prim: Optional[str] = None
        outside_count = 0
        edge_viol_count = 0
        for prim in copper_primitives:
            sc = outline.shape_signed_clearance(prim.shape)
            if min_edge_clr is None or sc < min_edge_clr:
                min_edge_clr = sc
                min_edge_prim = prim.label
            if sc < -1e-5:
                outside_count += 1
                findings.append(
                    Finding(
                        "ERROR",
                        "OUTSIDE_BOARD_OUTLINE",
                        f"铜皮超出板框外轮廓: {prim.label} (signed_clearance={sc:.4f} mil / {sc * MIL_TO_MM:.4f} mm)",
                        {
                            "primitive": prim.label,
                            "layer": prim.layer,
                            "signed_clearance_mil": round(sc, 4),
                            "signed_clearance_mm": round(sc * MIL_TO_MM, 4),
                        },
                    )
                )
            elif cfg.min_edge_clearance_mil > 0.0 and sc < cfg.min_edge_clearance_mil - 1e-6:
                edge_viol_count += 1
                findings.append(
                    Finding(
                        "ERROR",
                        "BOARD_EDGE_CLEARANCE_VIOLATION",
                        f"铜皮距板边间距不足: {prim.label} ({sc:.4f} mil < {cfg.min_edge_clearance_mil} mil)",
                        {
                            "primitive": prim.label,
                            "layer": prim.layer,
                            "edge_clearance_mil": round(sc, 4),
                            "threshold_mil": cfg.min_edge_clearance_mil,
                        },
                    )
                )
        outline_report["min_copper_edge_clearance_mil"] = (
            round(min_edge_clr, 4) if min_edge_clr is not None else None
        )
        outline_report["min_copper_edge_clearance_mm"] = (
            round(min_edge_clr * MIL_TO_MM, 4) if min_edge_clr is not None else None
        )
        outline_report["closest_primitive_to_edge"] = min_edge_prim
        outline_report["outside_copper_count"] = outside_count
        outline_report["edge_clearance_violation_count"] = edge_viol_count

    # 7. Physical Copper Connectivity Graph (PURE GEOMETRY, net-agnostic)
    n_prim = len(copper_primitives)
    uf = UnionFind(n_prim)

    for i1, i2 in pth_pairs:
        uf.union(i1, i2)
    for i1, i2 in via_pairs:
        uf.union(i1, i2)

    by_layer: Dict[int, List[int]] = {1: [], 2: []}
    for idx, prim in enumerate(copper_primitives):
        by_layer[prim.layer].append(idx)

    ctol = cfg.connect_tol_mil
    for ly in (1, 2):
        idxs = sorted(by_layer[ly], key=lambda i: copper_primitives[i].shape.bbox.xmin)
        m = len(idxs)
        for a_pos in range(m):
            i = idxs[a_pos]
            pi = copper_primitives[i]
            bi = pi.shape.bbox
            max_x = bi.xmax + ctol
            for b_pos in range(a_pos + 1, m):
                j = idxs[b_pos]
                pj = copper_primitives[j]
                bj = pj.shape.bbox
                if bj.xmin > max_x:
                    break
                if bj.ymin > bi.ymax + ctol or bi.ymin > bj.ymax + ctol:
                    continue
                d = shape_distance(pi.shape, pj.shape)
                if d <= ctol:
                    uf.union(i, j)

    components_map: Dict[int, List[int]] = collections.defaultdict(list)
    for idx in range(n_prim):
        components_map[uf.find(idx)].append(idx)

    comp_inferred_net: Dict[int, Optional[str]] = {}
    short_components = 0
    floating_components = 0

    for root, members in components_map.items():
        pad_named_nets: Dict[str, List[str]] = collections.defaultdict(list)
        nc_pad_insts: Dict[str, str] = {}
        copper_declared_nets: Dict[str, List[str]] = collections.defaultdict(list)
        unlabeled_copper: List[str] = []

        for idx in members:
            p = copper_primitives[idx]
            if p.kind == "PAD":
                if p.declared_net:
                    if p.label not in pad_named_nets[p.declared_net]:
                        pad_named_nets[p.declared_net].append(p.label)
                else:
                    if p.pad_instance_id is not None:
                        nc_pad_insts[p.pad_instance_id] = p.label
            else:
                if p.declared_net:
                    copper_declared_nets[p.declared_net].append(p.label)
                else:
                    unlabeled_copper.append(p.label)

        all_named_pad_nets = sorted(pad_named_nets.keys())
        all_copper_nets = sorted(copper_declared_nets.keys())

        if len(all_named_pad_nets) >= 2:
            short_components += 1
            comp_inferred_net[root] = None
            findings.append(
                Finding(
                    "ERROR",
                    "PHYSICAL_SHORT",
                    f"物理铜皮短路: 不同网络焊盘 {all_named_pad_nets} 经实际铜层连通",
                    {
                        "nets": all_named_pad_nets,
                        "pads_by_net": {k: pad_named_nets[k] for k in all_named_pad_nets},
                        "member_count": len(members),
                    },
                )
            )
        elif len(all_named_pad_nets) == 1:
            sole_net = all_named_pad_nets[0]
            comp_inferred_net[root] = sole_net
            if nc_pad_insts:
                short_components += 1
                findings.append(
                    Finding(
                        "ERROR",
                        "PHYSICAL_SHORT_TO_NC_PAD",
                        f"物理铜皮短路至未连网焊盘: 网络 {sole_net!r} 与无网络焊盘 {list(nc_pad_insts.values())} 相连",
                        {"net": sole_net, "nc_pads": list(nc_pad_insts.values())},
                    )
                )
            wrong_copper_nets = [n for n in all_copper_nets if n != sole_net]
            if wrong_copper_nets:
                findings.append(
                    Finding(
                        "ERROR",
                        "NET_LABEL_MISMATCH",
                        f"铜皮网络名冲突: 与焊盘网络 {sole_net!r} 物理相连的走线/过孔标注了其他网络 {wrong_copper_nets}",
                        {
                            "pad_net": sole_net,
                            "conflicting_copper": {n: copper_declared_nets[n] for n in wrong_copper_nets},
                        },
                    )
                )
            if unlabeled_copper:
                findings.append(
                    Finding(
                        "WARNING",
                        "UNLABELED_COPPER_ON_NET",
                        f"网络 {sole_net!r} 上物理连接了 {len(unlabeled_copper)} 段无 netName 的走线/过孔",
                        {"net": sole_net, "elements": unlabeled_copper[:20]},
                    )
                )
        else:
            if len(nc_pad_insts) >= 2:
                short_components += 1
                comp_inferred_net[root] = None
                findings.append(
                    Finding(
                        "ERROR",
                        "PHYSICAL_SHORT_NC_PADS",
                        f"多个未连网焊盘物理短路: {list(nc_pad_insts.values())}",
                        {"nc_pads": list(nc_pad_insts.values())},
                    )
                )
            elif len(nc_pad_insts) == 1:
                comp_inferred_net[root] = None
                if all_copper_nets:
                    short_components += 1
                    findings.append(
                        Finding(
                            "ERROR",
                            "PHYSICAL_SHORT_TO_NC_PAD",
                            f"标注网络 {all_copper_nets} 的走线/过孔物理碰到了未连网焊盘 {list(nc_pad_insts.values())}",
                            {"copper_nets": all_copper_nets, "nc_pads": list(nc_pad_insts.values())},
                        )
                    )
                elif unlabeled_copper:
                    findings.append(
                        Finding(
                            "WARNING",
                            "UNLABELED_COPPER_ON_NC_PAD",
                            f"未连网焊盘 {list(nc_pad_insts.values())} 上挂接了无网络名铜皮: {unlabeled_copper[:10]}",
                        )
                    )
            else:
                floating_components += 1
                if len(all_copper_nets) >= 2:
                    short_components += 1
                    comp_inferred_net[root] = None
                    findings.append(
                        Finding(
                            "ERROR",
                            "PHYSICAL_SHORT",
                            f"浮空铜皮物理短路: 不同标注网络的走线/过孔 {all_copper_nets} 相碰",
                            {"nets": all_copper_nets},
                        )
                    )
                else:
                    comp_inferred_net[root] = all_copper_nets[0] if len(all_copper_nets) == 1 else None
                    findings.append(
                        Finding(
                            "WARNING",
                            "FLOATING_COPPER",
                            f"检测到未连接任何焊盘的浮空铜皮岛（共 {len(members)} 个图元，标注网络={all_copper_nets or ['<none>']}）",
                            {
                                "nets": all_copper_nets,
                                "elements": [copper_primitives[i].label for i in members[:10]],
                            },
                        )
                    )

    # 8. Same-Net Pad-to-Pad Reachability Check (physical graph!)
    pads_by_net: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
    nc_pad_count = 0
    for pinst in pad_instances.values():
        if pinst["net"]:
            pads_by_net[pinst["net"]].append(pinst)
        else:
            nc_pad_count += 1

    multi_pad_nets_total = 0
    multi_pad_nets_connected = 0
    open_nets = 0
    single_pad_nets = 0
    cross_layer_routed_nets = 0
    net_reachability_details: List[Dict[str, Any]] = []

    for net_name in sorted(pads_by_net.keys()):
        plist = pads_by_net[net_name]
        if len(plist) < 2:
            single_pad_nets += 1
            continue
        multi_pad_nets_total += 1
        islands: Dict[int, List[str]] = collections.defaultdict(list)
        for pinst in plist:
            root = uf.find(pinst["prim_indices"][0])
            islands[root].append(pinst["label"])
        if len(islands) == 1:
            multi_pad_nets_connected += 1
            sole_root = next(iter(islands.keys()))
            layers_used = sorted({copper_primitives[i].layer for i in components_map[sole_root]})
            has_via = any(copper_primitives[i].kind == "VIA" for i in components_map[sole_root])
            has_pth = any(
                copper_primitives[i].kind == "PAD"
                and pad_instances[copper_primitives[i].pad_instance_id]["is_pth"]
                for i in components_map[sole_root]
                if copper_primitives[i].pad_instance_id in pad_instances
            )
            routing_layers_used = sorted({copper_primitives[i].layer for i in components_map[sole_root] if copper_primitives[i].kind == "LINE"})
            if len(routing_layers_used) > 1:
                cross_layer_routed_nets += 1
            net_reachability_details.append(
                {
                    "net": net_name,
                    "pad_count": len(plist),
                    "connected": True,
                    "layers_used": layers_used,
                    "routing_layers_used": routing_layers_used,
                    "uses_via": has_via,
                    "uses_pth": has_pth,
                }
            )
        else:
            open_nets += 1
            island_lists = [sorted(v) for v in islands.values()]
            net_reachability_details.append(
                {
                    "net": net_name,
                    "pad_count": len(plist),
                    "connected": False,
                    "island_count": len(island_lists),
                    "islands": island_lists,
                }
            )
            findings.append(
                Finding(
                    "ERROR",
                    "OPEN_NET",
                    f"同网焊盘未连通: 网络 {net_name!r} 共 {len(plist)} 个焊盘分裂为 {len(island_lists)} 个物理孤岛",
                    {"net": net_name, "pad_count": len(plist), "islands": island_lists},
                )
            )

    # 9. Exact Different-Net Minimum Copper-to-Copper Clearance
    def prim_elec_group(idx: int) -> Tuple[str, str]:
        p = copper_primitives[idx]
        if p.declared_net:
            return ("NET", p.declared_net)
        if p.kind == "PAD":
            return ("NC_PAD", p.pad_instance_id or p.uid)
        root = uf.find(idx)
        inf_net = comp_inferred_net.get(root)
        if inf_net:
            return ("NET", inf_net)
        return ("COMP", str(root))

    elec_groups = [prim_elec_group(i) for i in range(n_prim)]

    global_min_clr: Optional[float] = None
    global_min_pair: Optional[Dict[str, Any]] = None
    per_layer_min_clr: Dict[str, Optional[float]] = {"1": None, "2": None}
    clearance_violations: List[Dict[str, Any]] = []
    short_pair_count = 0

    for ly in (1, 2):
        idxs = sorted(by_layer[ly], key=lambda i: copper_primitives[i].shape.bbox.xmin)
        m = len(idxs)
        layer_best = float("inf")
        for a_pos in range(m):
            i = idxs[a_pos]
            pi = copper_primitives[i]
            bi = pi.shape.bbox
            gi = elec_groups[i]
            for b_pos in range(a_pos + 1, m):
                j = idxs[b_pos]
                pj = copper_primitives[j]
                bj = pj.shape.bbox
                bound = layer_best if layer_best > cfg.min_clearance_mil else cfg.min_clearance_mil
                if bj.xmin - bi.xmax > bound + 1e-9:
                    break
                if gi == elec_groups[j]:
                    continue
                if bj.ymin - bi.ymax > bound + 1e-9 or bi.ymin - bj.ymax > bound + 1e-9:
                    continue
                d = shape_distance(pi.shape, pj.shape)
                if d < layer_best:
                    layer_best = d
                if global_min_clr is None or d < global_min_clr:
                    global_min_clr = d
                    global_min_pair = {
                        "layer": ly,
                        "a": pi.label,
                        "b": pj.label,
                        "net_a": pi.declared_net or gi[0],
                        "net_b": pj.declared_net or elec_groups[j][0],
                        "distance_mil": round(d, 4),
                        "distance_mm": round(d * MIL_TO_MM, 4),
                    }
                if d < cfg.min_clearance_mil - 1e-6:
                    if d <= ctol:
                        short_pair_count += 1
                    vrec = {
                        "layer": ly,
                        "a": pi.label,
                        "b": pj.label,
                        "net_a": pi.declared_net or gi[0],
                        "net_b": pj.declared_net or elec_groups[j][0],
                        "distance_mil": round(d, 4),
                        "distance_mm": round(d * MIL_TO_MM, 4),
                        "threshold_mil": cfg.min_clearance_mil,
                        "is_touch_or_short": d <= ctol,
                    }
                    clearance_violations.append(vrec)
                    findings.append(
                        Finding(
                            "ERROR",
                            "CLEARANCE_VIOLATION",
                            f"异网铜皮间距不足 (L{ly}): {pi.label} <-> {pj.label} = {d:.4f} mil ({d * MIL_TO_MM:.4f} mm) < {cfg.min_clearance_mil} mil",
                            vrec,
                        )
                    )
        per_layer_min_clr[str(ly)] = round(layer_best, 4) if math.isfinite(layer_best) else None

    # 10. NPTH Hole-to-Copper Clearance Check
    min_npth_clr: Optional[float] = None
    for hole in npth_holes:
        hshape = CapsuleShape.circle(hole.cx, hole.cy, hole.radius)
        for prim in copper_primitives:
            d = shape_distance(hshape, prim.shape)
            if min_npth_clr is None or d < min_npth_clr:
                min_npth_clr = d
            if d <= 1e-6:
                findings.append(
                    Finding(
                        "ERROR",
                        "COPPER_HITS_NPTH_HOLE",
                        f"铜皮侵入非金属化孔 (NPTH): {prim.label} 与 {hole.label} 间距为 {d:.4f} mil",
                        {"hole": hole.label, "primitive": prim.label, "distance_mil": round(d, 4)},
                    )
                )

    summary = {
        "counts": {
            "epcb2_lines": parsed["total_lines"],
            "footprints_embedded": len(footprints),
            "devices_embedded": len(devices),
            "components": comp_stats["total"],
            "components_top": comp_stats["top_layer"],
            "components_bottom": comp_stats["bottom_layer"],
            "component_angles_deg": dict(sorted(comp_stats["angles_deg"].items())),
            "pad_instances": len(pad_instances),
            "pth_pads": sum(1 for p in pad_instances.values() if p["is_pth"]),
            "smd_pads": sum(1 for p in pad_instances.values() if not p["is_pth"]),
            "npth_holes": len(npth_holes),
            "copper_lines": line_stats["copper_total"],
            "copper_lines_layer1": line_stats["layer1_count"],
            "copper_lines_layer2": line_stats["layer2_count"],
            "vias": via_count,
            "copper_primitives_total": n_prim,
        },
        "arcs": {
            "copper_arc_count": len(arc_summary["copper"]),
            "silkscreen_arc_count": len(arc_summary["silkscreen"]),
            "outline_arc_count": len(arc_summary["outline"]),
            "other_non_copper_arc_count": len(arc_summary["other_non_copper"]),
            "unknown_layer_arc_count": len(arc_summary["unknown"]),
            "copper_arcs": arc_summary["copper"][:50],
            "silkscreen_arcs_sample": arc_summary["silkscreen"][:20],
        },
        "trace_angles": {
            "horizontal": line_stats["horizontal"],
            "vertical": line_stats["vertical"],
            "diag_45": line_stats["diag_45"],
            "diag_135": line_stats["diag_135"],
            "off_angle": line_stats["off_angle"],
            "degenerate_zero_len": line_stats["degenerate_zero_len"],
            "max_angle_deviation_deg": round(line_stats["max_angle_deviation_deg"], 4),
            "angle_tolerance_deg": cfg.angle_tol_deg,
            "min_trace_width_mil": round(line_stats["min_width_mil"], 4) if line_stats["min_width_mil"] is not None else None,
            "min_trace_width_mm": round(line_stats["min_width_mil"] * MIL_TO_MM, 4) if line_stats["min_width_mil"] is not None else None,
        },
        "connectivity": {
            "physical_components": len(components_map),
            "multi_pad_nets_total": multi_pad_nets_total,
            "multi_pad_nets_connected": multi_pad_nets_connected,
            "open_nets": open_nets,
            "single_pad_nets": single_pad_nets,
            "unconnected_nc_pads": nc_pad_count,
            "cross_layer_routed_nets": cross_layer_routed_nets,
            "short_components": short_components,
            "floating_copper_components": floating_components,
            "nets": net_reachability_details,
        },
        "clearance": {
            "threshold_mil": cfg.min_clearance_mil,
            "threshold_mm": round(cfg.min_clearance_mil * MIL_TO_MM, 4),
            "global_min_different_net_mil": round(global_min_clr, 4) if global_min_clr is not None else None,
            "global_min_different_net_mm": round(global_min_clr * MIL_TO_MM, 4) if global_min_clr is not None else None,
            "per_layer_min_mil": per_layer_min_clr,
            "global_min_pair": global_min_pair,
            "violation_count": len(clearance_violations),
            "short_pair_count": short_pair_count,
            "min_npth_clearance_mil": round(min_npth_clr, 4) if min_npth_clr is not None else None,
        },
        "board_outline": outline_report,
    }
    return _finalize_report(pcb_path, cfg, findings, summary)


def _instantiate_pad(
    *,
    pad: Dict[str, Any],
    pad_inst_id: str,
    label: str,
    net_name: str,
    comp_x: float,
    comp_y: float,
    comp_angle: float,
    comp_layer: int,
    fp_ox: float,
    fp_oy: float,
    layer_types: Dict[int, str],
    cfg: AuditConfig,
    copper_primitives: List[CopperPrimitive],
    npth_holes: List[NPTHHole],
    pth_pairs: List[Tuple[int, int]],
    pad_instances: Dict[str, Dict[str, Any]],
    findings: List[Finding],
    extra_meta: Dict[str, Any],
) -> None:
    off_x = _as_float(pad.get("padOffsetX"), 0.0) or 0.0
    off_y = _as_float(pad.get("padOffsetY"), 0.0) or 0.0
    if abs(off_x) > cfg.pad_offset_tol_mil or abs(off_y) > cfg.pad_offset_tol_mil:
        findings.append(
            Finding(
                "UNSUPPORTED",
                "UNSUPPORTED_PAD_OFFSET",
                f"{label}: 焊盘偏移 (padOffsetX={off_x}, padOffsetY={off_y} mil) 超过容差 {cfg.pad_offset_tol_mil} mil，未支持偏心焊盘",
                {"label": label, "padOffsetX": off_x, "padOffsetY": off_y},
            )
        )
        return

    pcx = _as_float(pad.get("centerX"))
    pcy = _as_float(pad.get("centerY"))
    pang = _as_float(pad.get("padAngle"), 0.0)
    if pcx is None or pcy is None or pang is None:
        findings.append(Finding("ERROR", "INVALID_PAD", f"{label}: 焊盘中心坐标或角度非法"))
        return

    lx = pcx - fp_ox
    ly = pcy - fp_oy
    wx, wy = _transform_footprint_point(lx, ly, comp_x, comp_y, comp_angle, comp_layer)
    world_angle = (comp_angle - pang) if comp_layer == 2 else (comp_angle + pang)

    raw_layer = pad.get("layerId")
    plated = bool(pad.get("plated", True))
    hole = pad.get("hole")

    if raw_layer == 12:
        if hole is None:
            findings.append(
                Finding(
                    "ERROR",
                    "MULTILAYER_PAD_WITHOUT_HOLE",
                    f"{label}: 多层焊盘 (layerId=12) 缺少 hole 钻孔定义",
                    {"label": label},
                )
            )
            return
        if not isinstance(hole, dict):
            findings.append(Finding("ERROR", "INVALID_HOLE", f"{label}: hole 字段格式非法"))
            return
        htype = hole.get("holeType")
        if htype != "ROUND":
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_HOLE_TYPE",
                    f"{label}: 钻孔类型 holeType={htype!r} 未支持（当前优先覆盖 ROUND 圆形通孔）",
                    {"label": label, "holeType": htype},
                )
            )
            return
        hw = _as_float(hole.get("width"))
        hh = _as_float(hole.get("height"))
        if hw is None or hh is None or hw <= 0.0 or hh <= 0.0 or abs(hw - hh) > 1e-4:
            findings.append(
                Finding("ERROR", "INVALID_HOLE_DIM", f"{label}: ROUND 钻孔尺寸非法 ({hw} x {hh})")
            )
            return
        hole_d = 0.5 * (hw + hh)
        hole_r = hole_d * 0.5

        dp = pad.get("defaultPad")
        dp_w = _as_float(dp.get("width")) if isinstance(dp, dict) else None
        dp_h = _as_float(dp.get("height")) if isinstance(dp, dict) else None

        if not plated:
            npth_holes.append(NPTHHole(uid=f"NPTH:{pad_inst_id}", label=label, cx=wx, cy=wy, radius=hole_r))
            if dp_w is not None and dp_h is not None and (dp_w <= hole_d + 1e-4 and dp_h <= hole_d + 1e-4):
                if net_name:
                    findings.append(
                        Finding(
                            "ERROR",
                            "NPTH_WITH_NET",
                            f"{label}: 非金属化无焊环孔被分配了网络 {net_name!r}",
                            {"label": label, "net": net_name},
                        )
                    )
                return
            shape = _build_pad_shape(pad, wx, wy, world_angle, label, findings)
            if shape is None:
                return
            idx1 = len(copper_primitives)
            copper_primitives.append(
                CopperPrimitive(
                    uid=f"PAD:{pad_inst_id}:L1",
                    kind="PAD",
                    layer=1,
                    shape=shape,
                    declared_net=net_name,
                    label=f"{label} [NPTH L1]",
                    pad_instance_id=f"{pad_inst_id}:L1",
                    source_id=pad_inst_id,
                    meta={**extra_meta, "is_pth": False, "npth": True},
                )
            )
            idx2 = len(copper_primitives)
            copper_primitives.append(
                CopperPrimitive(
                    uid=f"PAD:{pad_inst_id}:L2",
                    kind="PAD",
                    layer=2,
                    shape=shape,
                    declared_net=net_name,
                    label=f"{label} [NPTH L2]",
                    pad_instance_id=f"{pad_inst_id}:L2",
                    source_id=pad_inst_id,
                    meta={**extra_meta, "is_pth": False, "npth": True},
                )
            )
            pad_instances[f"{pad_inst_id}:L1"] = {
                "id": f"{pad_inst_id}:L1",
                "label": f"{label} [NPTH L1]",
                "net": net_name,
                "is_pth": False,
                "prim_indices": [idx1],
            }
            pad_instances[f"{pad_inst_id}:L2"] = {
                "id": f"{pad_inst_id}:L2",
                "label": f"{label} [NPTH L2]",
                "net": net_name,
                "is_pth": False,
                "prim_indices": [idx2],
            }
            findings.append(
                Finding(
                    "WARNING",
                    "NPTH_UNBRIDGED_PAD",
                    f"{label}: 多层焊盘 plated=false，顶底层不跨层导通",
                    {"label": label, "net": net_name},
                )
            )
            return

        shape = _build_pad_shape(pad, wx, wy, world_angle, label, findings)
        if shape is None:
            return
        if dp_w is not None and dp_h is not None:
            annular = min(dp_w, dp_h) * 0.5 - hole_r
            if annular <= 1e-6:
                findings.append(
                    Finding(
                        "ERROR",
                        "INVALID_PAD_ANNULAR_RING",
                        f"{label}: PTH 焊盘焊环不足 (pad={dp_w}x{dp_h}, hole={hole_d})",
                        {"label": label, "pad_w": dp_w, "pad_h": dp_h, "hole_d": hole_d},
                    )
                )
                return

        idx1 = len(copper_primitives)
        copper_primitives.append(
            CopperPrimitive(
                uid=f"PAD:{pad_inst_id}:L1",
                kind="PAD",
                layer=1,
                shape=shape,
                declared_net=net_name,
                label=f"{label} [PTH L1]",
                pad_instance_id=pad_inst_id,
                source_id=pad_inst_id,
                meta={**extra_meta, "is_pth": True, "hole_d": hole_d},
            )
        )
        idx2 = len(copper_primitives)
        copper_primitives.append(
            CopperPrimitive(
                uid=f"PAD:{pad_inst_id}:L2",
                kind="PAD",
                layer=2,
                shape=shape,
                declared_net=net_name,
                label=f"{label} [PTH L2]",
                pad_instance_id=pad_inst_id,
                source_id=pad_inst_id,
                meta={**extra_meta, "is_pth": True, "hole_d": hole_d},
            )
        )
        pth_pairs.append((idx1, idx2))
        pad_instances[pad_inst_id] = {
            "id": pad_inst_id,
            "label": label,
            "net": net_name,
            "is_pth": True,
            "prim_indices": [idx1, idx2],
        }
        return

    if raw_layer in (1, 2):
        if hole is not None:
            findings.append(
                Finding(
                    "UNSUPPORTED",
                    "UNSUPPORTED_SMD_PAD_WITH_HOLE",
                    f"{label}: 单层焊盘 (layerId={raw_layer}) 带有钻孔定义，当前未支持",
                    {"label": label, "layerId": raw_layer},
                )
            )
            return
        eff_layer = (2 if raw_layer == 1 else 1) if comp_layer == 2 else raw_layer
        shape = _build_pad_shape(pad, wx, wy, world_angle, label, findings)
        if shape is None:
            return
        idx = len(copper_primitives)
        copper_primitives.append(
            CopperPrimitive(
                uid=f"PAD:{pad_inst_id}:L{eff_layer}",
                kind="PAD",
                layer=eff_layer,
                shape=shape,
                declared_net=net_name,
                label=f"{label} [SMD L{eff_layer}]",
                pad_instance_id=pad_inst_id,
                source_id=pad_inst_id,
                meta={**extra_meta, "is_pth": False},
            )
        )
        pad_instances[pad_inst_id] = {
            "id": pad_inst_id,
            "label": label,
            "net": net_name,
            "is_pth": False,
            "prim_indices": [idx],
        }
        return

    cat, ltype = _layer_category(raw_layer, layer_types)
    findings.append(
        Finding(
            "UNSUPPORTED",
            "UNSUPPORTED_PAD_LAYER",
            f"{label}: 焊盘位于未支持的图层 layerId={raw_layer} ({ltype})",
            {"label": label, "layerId": raw_layer, "layerType": ltype},
        )
    )


def _finalize_report(
    pcb_path: Path,
    cfg: AuditConfig,
    findings: List[Finding],
    summary: Dict[str, Any],
) -> Dict[str, Any]:
    errors = [f for f in findings if f.severity == "ERROR"]
    unsupported = [f for f in findings if f.severity == "UNSUPPORTED"]
    warnings = [f for f in findings if f.severity == "WARNING"]

    if errors or (cfg.strict_warnings and warnings):
        verdict = "FAIL"
        exit_code = 1
    elif unsupported:
        verdict = "INCOMPLETE_UNSUPPORTED"
        exit_code = 2
    else:
        verdict = "PASS"
        exit_code = 0

    return {
        "tool": "tracekey-independent-copper-geometry-audit",
        "disclaimer": "本工具为独立铜层几何验算脚本，并非嘉立创 EDA 原生 DRC。",
        "file": str(pcb_path),
        "verdict": verdict,
        "exit_code": exit_code,
        "config": dataclasses.asdict(cfg),
        "finding_counts": {
            "errors": len(errors),
            "unsupported": len(unsupported),
            "warnings": len(warnings),
        },
        "summary": summary,
        "findings": [
            {
                "severity": f.severity,
                "code": f.code,
                "message": f.message,
                "details": f.details,
            }
            for f in findings
        ],
    }


# ---------------------------------------------------------------------------
# Human-Readable Report Formatting & CLI Entrypoint
# ---------------------------------------------------------------------------

def format_text_report(report: Dict[str, Any], max_findings: int = 50) -> str:
    lines: List[str] = []
    lines.append("=" * 72)
    lines.append("独立铜层几何验算报告（非嘉立创 EDA 原生 DRC）")
    lines.append("=" * 72)
    lines.append(f"文件: {report['file']}")
    fc = report["finding_counts"]
    lines.append(
        f"结论: {report['verdict']} (exit={report['exit_code']}) | "
        f"错误={fc['errors']}, 未支持={fc['unsupported']}, 警告={fc['warnings']}"
    )

    sm = report.get("summary") or {}
    if sm:
        cnt = sm.get("counts", {})
        lines.append("-" * 72)
        lines.append(
            f"[统计] 器件={cnt.get('components', 0)} (顶层={cnt.get('components_top', 0)}, 底层={cnt.get('components_bottom', 0)}, 角度={cnt.get('component_angles_deg', {})})"
        )
        lines.append(
            f"       焊盘实例={cnt.get('pad_instances', 0)} (PTH={cnt.get('pth_pads', 0)}, SMD={cnt.get('smd_pads', 0)}, NPTH孔={cnt.get('npth_holes', 0)}) | "
            f"铜走线={cnt.get('copper_lines', 0)} (L1={cnt.get('copper_lines_layer1', 0)}, L2={cnt.get('copper_lines_layer2', 0)}) | 过孔={cnt.get('vias', 0)}"
        )

        arcs = sm.get("arcs", {})
        lines.append(
            f"[圆弧分类] 铜层圆弧={arcs.get('copper_arc_count', 0)} (要求=0) | "
            f"丝印圆弧={arcs.get('silkscreen_arc_count', 0)} | "
            f"板框圆弧={arcs.get('outline_arc_count', 0)} | "
            f"其他非铜层圆弧={arcs.get('other_non_copper_arc_count', 0)}"
        )

        ang = sm.get("trace_angles", {})
        lines.append(
            f"[走线角度] 水平={ang.get('horizontal', 0)}, 垂直={ang.get('vertical', 0)}, "
            f"45°={ang.get('diag_45', 0)}, 135°={ang.get('diag_135', 0)}, "
            f"非法角度={ang.get('off_angle', 0)}, 零长={ang.get('degenerate_zero_len', 0)} | "
            f"最大偏角={ang.get('max_angle_deviation_deg', 0)}° (容差={ang.get('angle_tolerance_deg')}°)"
        )
        if ang.get("min_trace_width_mil") is not None:
            lines.append(
                f"           最小铜线宽={ang['min_trace_width_mil']} mil ({ang['min_trace_width_mm']} mm)"
            )

        conn = sm.get("connectivity", {})
        lines.append(
            f"[几何连通] 多焊盘网络={conn.get('multi_pad_nets_connected', 0)}/{conn.get('multi_pad_nets_total', 0)} 已连通 | "
            f"开路网络={conn.get('open_nets', 0)} | 短路岛={conn.get('short_components', 0)} | "
            f"跨层网络={conn.get('cross_layer_routed_nets', 0)} | 单焊盘网={conn.get('single_pad_nets', 0)} | "
            f"未连网焊盘={conn.get('unconnected_nc_pads', 0)} | 浮空铜岛={conn.get('floating_copper_components', 0)}"
        )

        clr = sm.get("clearance", {})
        gmil = clr.get("global_min_different_net_mil")
        gmm = clr.get("global_min_different_net_mm")
        if gmil is not None:
            pair = clr.get("global_min_pair") or {}
            lines.append(
                f"[异网间距] 全局最小={gmil} mil ({gmm} mm) | 阈值={clr.get('threshold_mil')} mil ({clr.get('threshold_mm')} mm) | "
                f"违例对数={clr.get('violation_count', 0)} (含碰触/短路={clr.get('short_pair_count', 0)})"
            )
            lines.append(
                f"           分铜层最小(mil): L1={clr.get('per_layer_min_mil', {}).get('1')}, L2={clr.get('per_layer_min_mil', {}).get('2')} | "
                f"最近异网对: L{pair.get('layer')} {pair.get('a')} <-> {pair.get('b')}"
            )
        else:
            lines.append("[异网间距] 无异网铜皮对")

        bo = sm.get("board_outline", {})
        if bo.get("present"):
            lines.append(
                f"[板框检查] 类型={bo.get('kind')} | 尺寸={bo.get('width_mil')} x {bo.get('height_mil')} mil "
                f"({bo.get('width_mm')} x {bo.get('height_mm')} mm) | "
                f"铜皮距板边最小={bo.get('min_copper_edge_clearance_mil')} mil ({bo.get('min_copper_edge_clearance_mm')} mm) | "
                f"出界铜图元={bo.get('outside_copper_count', 0)}"
            )
        else:
            lines.append("[板框检查] 未成功解析有效闭合板框")

    findings_list = report.get("findings", [])
    if findings_list:
        lines.append("-" * 72)
        lines.append(f"[明细] 共 {len(findings_list)} 条（最多显示前 {max_findings} 条）:")
        for idx, item in enumerate(findings_list[:max_findings], 1):
            lines.append(f"  {idx:2d}. [{item['severity']}] {item['code']}: {item['message']}")
        if len(findings_list) > max_findings:
            lines.append(f"  ... 其余 {len(findings_list) - max_findings} 条省略（可用 --json 查看完整结果）")
    lines.append("=" * 72)
    return "\n".join(lines)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="audit.py",
        description="嘉立创 EDA 专业版 V3 (.epcb2) 第二套独立铜层几何验算工具（非原生 DRC）。",
    )
    p.add_argument("epcb2_path", help="待校验的 .epcb2 文件路径")
    clr_grp = p.add_mutually_exclusive_group()
    clr_grp.add_argument(
        "--min-clearance-mil",
        type=float,
        default=5.0,
        help="异网最小铜皮间距阈值（mil，默认 5.0 mil ≈ 0.127 mm）",
    )
    clr_grp.add_argument(
        "--min-clearance-mm",
        type=float,
        default=None,
        help="异网最小铜皮间距阈值（mm，与 --min-clearance-mil 互斥）",
    )
    edge_grp = p.add_mutually_exclusive_group()
    edge_grp.add_argument(
        "--min-edge-clearance-mil",
        type=float,
        default=0.0,
        help="铜皮距板框边缘最小间距阈值（mil，默认 0.0 仅强制铜皮不出板框）",
    )
    edge_grp.add_argument(
        "--min-edge-clearance-mm",
        type=float,
        default=None,
        help="铜皮距板框边缘最小间距阈值（mm，与 --min-edge-clearance-mil 互斥）",
    )
    p.add_argument(
        "--angle-tol-deg",
        type=float,
        default=0.5,
        help="走线 0°/45°/90°/135° 允许角度容差（度，默认 0.5°）",
    )
    p.add_argument(
        "--connect-tol-mil",
        type=float,
        default=0.01,
        help="同层铜皮物理接触判定容差（mil，默认 0.01 mil ≈ 0.254 um）",
    )
    p.add_argument(
        "--strict-warnings",
        action="store_true",
        help="将 WARNING（如浮空铜皮、无 netName 铜皮）视为 FAIL",
    )
    p.add_argument("--json", action="store_true", help="以 JSON 格式输出完整报告到标准输出")
    p.add_argument("--json-out", type=str, default=None, help="将完整 JSON 报告额外写入指定路径")
    p.add_argument("--max-findings", type=int, default=50, help="文本报告最多展示明细条数（默认 50）")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stdout,sys.stderr):
        if hasattr(stream,'reconfigure'): stream.reconfigure(encoding='utf-8')
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    min_clr_mil = (
        args.min_clearance_mm / MIL_TO_MM
        if args.min_clearance_mm is not None
        else args.min_clearance_mil
    )
    min_edge_mil = (
        args.min_edge_clearance_mm / MIL_TO_MM
        if args.min_edge_clearance_mm is not None
        else args.min_edge_clearance_mil
    )
    if any(v<0 or not math.isfinite(v) for v in (min_clr_mil,min_edge_mil,args.angle_tol_deg,args.connect_tol_mil)):
        print(json.dumps(dict(verdict='ERROR',exit_code=1,error='Invalid negative or nonfinite threshold')))
        return 1
    cfg = AuditConfig(
        min_clearance_mil=min_clr_mil,
        min_edge_clearance_mil=min_edge_mil,
        angle_tol_deg=args.angle_tol_deg,
        connect_tol_mil=args.connect_tol_mil,
        strict_warnings=args.strict_warnings,
        max_findings_display=args.max_findings,
    )

    try:
        report = audit_epcb2(Path(args.epcb2_path), cfg)
    except Exception as exc:
        err_payload = {
            "tool": "tracekey-independent-copper-geometry-audit",
            "verdict": "ERROR",
            "exit_code": 1,
            "error": str(exc),
        }
        if args.json:
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(f"[ERROR] 无法执行校验: {exc}", file=sys.stderr)
        return 1

    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_text_report(report, max_findings=cfg.max_findings_display))

    return int(report["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
