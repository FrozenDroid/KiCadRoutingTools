"""Guide plans (--guide-plan): a coarse routing plan that an agent writes,
laid as copper before the router runs.

A plan is a JSON file::

    {"guides": [
      {"name": "usb-cc",
       "nets": ["USB_CC2", "USB_CC1"],
       "pitch": 0.4,
       "stretches": [
         {"layer": "B.Cu", "points": [[7.05, 39.6], [7.05, 44.9], [5.05, 46.9], [3.5, 46.9]]},
         {"layer": "F.Cu", "points": [[1.0, 46.9]]}
       ]}
    ]}

Coordinates are board millimetres in KiCad's frame (y points down). The first
stretch lists at least two points. Each later stretch starts where the one
before it ends, so it lists only the points after that junction; repeating the
junction point is allowed. Where two stretches meet on different layers, each
net changes layer through one via.

The nets of a guide run side by side in the listed order, from left to right
as seen walking the guide from its first point to its last, on a board viewed
from the top. Adjacent nets sit at the guide's "pitch" (mm, centre to
centre), or by default at the smallest legal pitch: half of each track width
plus the larger of their two net-class clearances. A pitch below that makes
the guide invalid. A corner that
turns by more than 45 degrees gets a chamfer on every net. At a layer change
the vias stand in a row across the guide at via pitch, and the tracks fan out
to them at 45 degrees or less. A layer change must sit on a straight piece of
the guide, with room for the fan-out on both sides. A guide of one net may
also change layer at a corner: its via then sits on the corner, and that layer
change does not move.

route.py writes each net's guide copper into a staged copy of the input board,
as input copper of that net, holds it in place for the run, and routes the
staged copy. The router then connects each net's pads to its guide copper by
normal routing. When a net's guide copper would come within clearance of
another net's copper, a pad, a drill, a keep-out or the board edge, that net's
guide is not laid: the net routes normally and the report gives the place of
the clash. Copper at exactly the minimum spacing is laid. A guide via also
keeps --same-net-pad-clearance from the net's own SMD pads, as routed vias do.
When the copper clashes near a layer change, the layer change first moves
along its straight piece, up to 1 mm either way, to the spot where the fewest
of the guide's nets and of their tracks and vias clash, the nearest one on a
tie. The guide keeps these moves only when more of its nets can then be laid,
and the report gives them. After the route, guide copper the route leaves unused
at an end is cut back (trim_loose_ends) and each net is graded
(check_followed).
"""

import json
import math
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

Point = Tuple[float, float]

# Added to every pitch so that coordinates rounded by the writer (6 decimals)
# and float error never put two nets a few nanometres inside their clearance.
PITCH_MARGIN = 0.001
# A corner that turns by more than this many degrees is chamfered.
CHAMFER_TURN_DEG = 46.0
_EPS = 1e-6
# How far short of a clearance a gap of guide copper may fall and still pass:
# one KiCad internal unit (1 nm). Copper at exactly the minimum, which
# KiCad's DRC accepts (it allows 500 nm), then passes despite float error.
CLEARANCE_TOL = 1e-6
# A layer change whose vias or fan-out would clash moves along its straight
# piece in steps of SLIDE_STEP mm, at most SLIDE_MAX mm either way.
SLIDE_STEP = 0.025
SLIDE_MAX = 1.0


class GuidePlanError(ValueError):
    """The plan file cannot be read or does not have the documented shape."""


class GuideGeometryError(ValueError):
    """A guide's centreline cannot carry its nets (too short a run before a
    layer change, a reversal). The guide's nets route normally."""


@dataclass
class Stretch:
    layer: str
    points: List[Point]


@dataclass
class Guide:
    name: str
    nets: List[str]
    stretches: List[Stretch]
    pitch: Optional[float] = None    # mm between adjacent tracks' centres


@dataclass
class NetRule:
    """The sizes a guide lays one net at."""
    width: float
    clearance: float
    via_size: float
    via_drill: float


@dataclass
class NetCopper:
    """One net's guide copper: segments as (x1, y1, x2, y2, layer), vias as
    (x, y). Width and via size come from the net's NetRule."""
    segments: List[Tuple[float, float, float, float, str]] = field(default_factory=list)
    vias: List[Point] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Plan file
# ---------------------------------------------------------------------------

def _point(v, where):
    if (not isinstance(v, (list, tuple)) or len(v) != 2
            or not all(isinstance(c, (int, float)) and not isinstance(c, bool)
                       and math.isfinite(c) for c in v)):
        raise GuidePlanError(f"{where}: a point is [x, y] in mm, got {v!r}")
    return (float(v[0]), float(v[1]))


def parse_guide_plan(doc) -> List[Guide]:
    """The guides of a plan document (the parsed JSON). Raises GuidePlanError
    with the place of the first problem."""
    if not isinstance(doc, dict) or not isinstance(doc.get('guides'), list) \
            or not doc['guides']:
        raise GuidePlanError('a plan is an object with a non-empty "guides" list')
    guides, seen_nets, seen_names = [], {}, set()
    for gi, g in enumerate(doc['guides']):
        where = f"guide {gi + 1}"
        if not isinstance(g, dict):
            raise GuidePlanError(f"{where}: a guide is an object")
        name = g.get('name', f"guide{gi + 1}")
        if not isinstance(name, str) or not name:
            raise GuidePlanError(f"{where}: \"name\" is a non-empty string")
        if name in seen_names:
            raise GuidePlanError(f"{where}: the name {name!r} is used twice")
        seen_names.add(name)
        where = f"guide {name!r}"
        nets = g.get('nets')
        if not isinstance(nets, list) or not nets \
                or not all(isinstance(n, str) and n for n in nets):
            raise GuidePlanError(f"{where}: \"nets\" is a non-empty list of net names")
        if len(set(nets)) != len(nets):
            raise GuidePlanError(f"{where}: a net is listed twice")
        for n in nets:
            if n in seen_nets:
                raise GuidePlanError(f"{where}: net {n!r} is already in guide "
                                     f"{seen_nets[n]!r}; a net follows one guide")
            seen_nets[n] = name
        sts = g.get('stretches')
        if not isinstance(sts, list) or not sts:
            raise GuidePlanError(f"{where}: \"stretches\" is a non-empty list")
        stretches = []
        for si, s in enumerate(sts):
            sw = f"{where} stretch {si + 1}"
            if not isinstance(s, dict):
                raise GuidePlanError(f"{sw}: a stretch is an object")
            layer = s.get('layer')
            if not isinstance(layer, str) or not layer.endswith('.Cu'):
                raise GuidePlanError(f"{sw}: \"layer\" is a copper layer such as \"F.Cu\"")
            pts = s.get('points')
            if not isinstance(pts, list) or not pts:
                raise GuidePlanError(f"{sw}: \"points\" is a non-empty list of [x, y]")
            pts = [_point(p, sw) for p in pts]
            if si == 0 and len(pts) < 2:
                raise GuidePlanError(f"{sw}: the first stretch needs at least two points")
            stretches.append(Stretch(layer, pts))
        pitch = g.get('pitch')
        if pitch is not None and (isinstance(pitch, bool) or not isinstance(pitch, (int, float))
                                  or not math.isfinite(pitch) or pitch <= 0):
            raise GuidePlanError(f"{where}: \"pitch\" is a positive number of mm")
        guides.append(Guide(name, list(nets), stretches,
                            float(pitch) if pitch is not None else None))
    return guides


def load_guide_plan(path: str) -> List[Guide]:
    try:
        with open(path, encoding='utf-8') as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as e:
        raise GuidePlanError(f"cannot read the guide plan {path}: {e}") from e
    return parse_guide_plan(doc)


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------

def _same(a: Point, b: Point) -> bool:
    return abs(a[0] - b[0]) < _EPS and abs(a[1] - b[1]) < _EPS


def _unit(a: Point, b: Point) -> Point:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    return (dx / L, dy / L)


def _left(d: Point) -> Point:
    """The left-hand normal of direction d on a board viewed from the top
    (y down): walking east, left is north (-y)."""
    return (d[1], -d[0])


def _miter(n1: Point, n2: Point, at: Point) -> Point:
    """The vector that moves a vertex onto both offset lines at unit offset."""
    dot = n1[0] * n2[0] + n1[1] * n2[1]
    if dot < -0.999:
        raise GuideGeometryError(
            f"the guide turns back on itself at ({at[0]:g}, {at[1]:g})")
    k = 1.0 / (1.0 + dot)
    return ((n1[0] + n2[0]) * k, (n1[1] + n2[1]) * k)


@dataclass
class _Vertex:
    p: Point
    layer_in: Optional[str]      # layer of the segment that ends here
    junction: bool = False       # layer change here
    src: Optional[Point] = None  # the plan's waypoint a chamfer point came from


def centerline(guide: Guide) -> List[_Vertex]:
    """The guide's centreline as vertices; consecutive duplicates dropped."""
    verts: List[_Vertex] = []
    for si, st in enumerate(guide.stretches):
        pts = list(st.points)
        if si > 0:
            if pts and _same(pts[0], verts[-1].p):
                pts = pts[1:]
            if not pts:
                raise GuideGeometryError(
                    f"stretch {si + 1} has no point after the junction")
            if st.layer != verts[-1].layer_in:
                if len(verts) < 2:
                    raise GuideGeometryError("a layer change at the guide's first point")
                verts[-1].junction = True
        for p in pts:
            if verts and _same(p, verts[-1].p):
                continue
            verts.append(_Vertex(p, st.layer if verts else None))
    if len(verts) < 2:
        raise GuideGeometryError("the guide has fewer than two distinct points")
    verts[0].layer_in = None
    return verts


def chamfer(verts: List[_Vertex], size: float, corner_changes: bool = False
            ) -> List[_Vertex]:
    """Replace each corner that turns by more than CHAMFER_TURN_DEG (and is no
    layer change) with two corners `size` mm from it, at most 0.45 of either
    leg. Offsetting a chamfered centreline gives each net a parallel chamfer.
    A layer change on a corner raises GuideGeometryError unless
    `corner_changes`; it then stays a corner, with the via on it."""
    out = [verts[0]]
    for i in range(1, len(verts) - 1):
        a, v, b = verts[i - 1].p, verts[i], verts[i + 1].p
        d1, d2 = _unit(a, v.p), _unit(v.p, b)
        turn = math.degrees(math.acos(max(-1.0, min(1.0, d1[0] * d2[0] + d1[1] * d2[1]))))
        if turn > 179.0:
            raise GuideGeometryError(
                f"the guide turns back on itself at ({v.p[0]:g}, {v.p[1]:g})")
        if v.junction and turn > 1.0 and not corner_changes:
            raise GuideGeometryError(
                f"the layer change at ({v.p[0]:g}, {v.p[1]:g}) sits on a corner; "
                f"put it on a straight piece of the guide")
        if v.junction or turn <= CHAMFER_TURN_DEG:
            out.append(v)
            continue
        c = min(size, 0.45 * math.dist(a, v.p), 0.45 * math.dist(v.p, b))
        out.append(_Vertex((v.p[0] - d1[0] * c, v.p[1] - d1[1] * c), v.layer_in, src=v.p))
        out.append(_Vertex((v.p[0] + d2[0] * c, v.p[1] + d2[1] * c), v.layer_in, src=v.p))
    out.append(verts[-1])
    return out


def lateral_offsets(rules: List[NetRule], pitch: Optional[float] = None
                    ) -> Tuple[List[float], List[float]]:
    """(track offsets, via offsets) of the nets, left (+) to right (-), centred
    on the guide. Adjacent tracks are `pitch` mm apart, centre to centre, or
    by default the smallest legal pitch: max(clearance) between their edges.
    A pitch below that raises GuideGeometryError. Adjacent vias keep
    max(clearance) between their pads, and are at least a track pitch apart.
    With three nets or more the via pitch is also at least sqrt(2) times the
    track pitch: two neighbours that fan out side by side at 45 degrees are
    then a track pitch apart across their diagonals."""
    def spread(step):
        pos = [0.0]
        for i in range(1, len(rules)):
            pos.append(pos[-1] + step(rules[i - 1], rules[i]))
        half = pos[-1] / 2
        return [half - p for p in pos]

    def legal(a, b):
        return a.width / 2 + b.width / 2 + max(a.clearance, b.clearance)

    def track(a, b):
        if pitch is None:
            return legal(a, b) + PITCH_MARGIN
        if pitch < legal(a, b) - 1e-9:
            raise GuideGeometryError(
                f"pitch {pitch:g} mm is below the smallest legal pitch, "
                f"{legal(a, b):.3f} mm (half of each track width plus the clearance)")
        return max(pitch, legal(a, b) + PITCH_MARGIN)

    def via(a, b):
        k = math.sqrt(2) if len(rules) > 2 else 1.0
        return max(a.via_size / 2 + b.via_size / 2 + max(a.clearance, b.clearance)
                   + PITCH_MARGIN, k * track(a, b))
    return spread(track), spread(via)


def fanout_length(rules: List[NetRule], pitch: Optional[float] = None) -> float:
    """Length of the 45-degree fan-out from track pitch to via pitch."""
    t, v = lateral_offsets(rules, pitch)
    return max(abs(a - b) for a, b in zip(t, v))


def fanout_straight(rules: List[NetRule], pitch: Optional[float] = None) -> float:
    """Length of the straight run at via pitch before each via of a layer
    change: a neighbour's via then never comes within clearance of a track
    that is still fanning out. Two nets fan out away from each other; they
    need none when each one's track, before it bends, clears the other's via."""
    if len(rules) == 1:
        return 0.0
    if len(rules) == 2:
        (ta, tb), (va, vb) = lateral_offsets(rules, pitch)
        a, b = rules
        clr = max(a.clearance, b.clearance)
        if ta - vb >= a.width / 2 + b.via_size / 2 + clr and \
                va - tb >= a.via_size / 2 + b.width / 2 + clr:
            return 0.0
    return max(r.via_size / 2 + r.clearance for r in rules) + max(
        r.width / 2 for r in rules) + PITCH_MARGIN


def chamfer_size(rules: List[NetRule], pitch: Optional[float] = None) -> float:
    t, _v = lateral_offsets(rules, pitch)
    return max(abs(o) for o in t) + max(r.width for r in rules) + 0.25


def net_paths(verts: List[_Vertex], offset: float, via_offset: float,
              taper: float, straight: float = 0.0
              ) -> Tuple[List[Tuple[str, List[Point]]], List[Point]]:
    """One net's copper along the centreline at `offset`: runs of points per
    layer, and the via between consecutive runs. Before and after each layer
    change (on a straight piece) the track bends at 45 degrees from `offset`
    to `via_offset`, then runs `straight` mm to the via. `taper` is the
    longest bend of the bundle (fanout_length), which the room check uses."""
    runs: List[Tuple[str, List[Point]]] = []
    vias: List[Point] = []
    n = len(verts)
    cur: List[Point] = []
    cur_layer = verts[1].layer_in
    for i, v in enumerate(verts):
        p = v.p
        d_in = _unit(verts[i - 1].p, p) if i > 0 else None
        d_out = _unit(p, verts[i + 1].p) if i < n - 1 else None
        if i == 0:
            nl = _left(d_out)
            cur.append((p[0] + offset * nl[0], p[1] + offset * nl[1]))
        elif i == n - 1:
            nl = _left(d_in)
            cur.append((p[0] + offset * nl[0], p[1] + offset * nl[1]))
        elif v.junction:
            n_in, n_out = _left(d_in), _left(d_out)
            m = _miter(n_in, n_out, p)
            via = (p[0] + via_offset * m[0], p[1] + via_offset * m[1])
            a, s = abs(via_offset - offset) + straight, straight
            cur.append((p[0] - a * d_in[0] + offset * n_in[0],
                        p[1] - a * d_in[1] + offset * n_in[1]))
            cur.append((p[0] - s * d_in[0] + via_offset * n_in[0],
                        p[1] - s * d_in[1] + via_offset * n_in[1]))
            cur.append(via)
            runs.append((cur_layer, cur))
            vias.append(via)
            cur_layer = verts[i + 1].layer_in
            cur = [via, (p[0] + s * d_out[0] + via_offset * n_out[0],
                         p[1] + s * d_out[1] + via_offset * n_out[1]),
                   (p[0] + a * d_out[0] + offset * n_out[0],
                    p[1] + a * d_out[1] + offset * n_out[1])]
        else:
            m = _miter(_left(d_in), _left(d_out), p)
            cur.append((p[0] + offset * m[0], p[1] + offset * m[1]))
    runs.append((cur_layer, cur))
    return runs, vias


def _check_fanout_room(verts: List[_Vertex], taper: float, reach: float) -> None:
    """A layer change needs `taper` mm (the fan-out and its straight run) on
    both sides, past the offset reach of the neighbouring corners."""
    for i, v in enumerate(verts):
        if not v.junction:
            continue
        for j in (i - 1, i + 1):
            seg = math.dist(verts[j].p, v.p)
            need = taper + (0.0 if j in (0, len(verts) - 1) else reach) + 0.05
            if verts[j].junction:
                need += taper
            if seg < need - _EPS:
                raise GuideGeometryError(
                    f"the layer change at ({v.p[0]:g}, {v.p[1]:g}) needs "
                    f"{need:.2f} mm of straight run on each side for the via "
                    f"fan-out; one side has {seg:.2f} mm")


def _check_folds(verts: List[_Vertex], reach: float, cut: float) -> None:
    """Every net's path keeps the direction of the centreline: an outer net's
    offset of a short leg between two corners must not turn around. `cut` is
    the chamfer size, for the length the message asks for."""
    def at(i, o):
        p = verts[i].p
        if i == 0:
            n = _left(_unit(p, verts[1].p))
        elif i == len(verts) - 1:
            n = _left(_unit(verts[i - 1].p, p))
        else:
            n = _miter(_left(_unit(verts[i - 1].p, p)), _left(_unit(p, verts[i + 1].p)), p)
        return (p[0] + o * n[0], p[1] + o * n[1])
    for i in range(len(verts) - 1):
        a, b = verts[i].p, verts[i + 1].p
        for o in (reach, -reach):
            a2, b2 = at(i, o), at(i + 1, o)
            if (b2[0] - a2[0]) * (b[0] - a[0]) + (b2[1] - a2[1]) * (b[1] - a[1]) <= 0:
                pa, pb = verts[i].src or a, verts[i + 1].src or b
                if _same(pa, pb):
                    raise GuideGeometryError(
                        f"the corner at ({pa[0]:g}, {pa[1]:g}) is too tight for this "
                        f"bundle: make the pieces on both sides of it "
                        f"{2 * cut + 2 * reach + 0.1:.2f} mm or longer")
                raise GuideGeometryError(
                    f"the guide's piece from ({pa[0]:g}, {pa[1]:g}) to ({pb[0]:g}, {pb[1]:g}) "
                    f"is too short for its corners at this bundle width; lengthen it "
                    f"to {2 * cut + 2 * reach + 0.1:.2f} mm or more")


def _slide(verts: List[_Vertex], shifts: Dict[int, float]) -> List[_Vertex]:
    """The centreline with its k-th layer change (counted from the guide's
    first point, from 0) moved shifts[k] mm along the guide's direction
    there."""
    if not shifts:
        return verts
    out, k = [], 0
    for i, v in enumerate(verts):
        if v.junction:
            s = shifts.get(k, 0.0)
            k += 1
            if s:
                d = _unit(verts[i - 1].p, verts[i + 1].p)
                v = _Vertex((v.p[0] + s * d[0], v.p[1] + s * d[1]), v.layer_in,
                            junction=True, src=v.p)
        out.append(v)
    return out


def layer_changes(guide: Guide) -> List[Point]:
    """The guide's layer-change points, in order from its first point."""
    return [v.p for v in centerline(guide) if v.junction]


def _on_straight_piece(guide: Guide) -> List[bool]:
    """For each layer change of the guide: whether it sits on a straight
    piece, where it can move along the guide (a single-net guide may change
    layer on a corner)."""
    verts = centerline(guide)
    out = []
    for i, v in enumerate(verts):
        if v.junction:
            d1, d2 = _unit(verts[i - 1].p, v.p), _unit(v.p, verts[i + 1].p)
            out.append(d1[0] * d2[0] + d1[1] * d2[1] >= math.cos(math.radians(1.0)))
    return out


def guide_copper(guide: Guide, rules: Dict[str, NetRule],
                 shifts: Optional[Dict[int, float]] = None) -> Dict[str, NetCopper]:
    """The copper of every net of `guide`, before any clearance check, with
    each layer change moved along the guide as `shifts` gives (_slide).
    Raises GuideGeometryError when the centreline cannot carry the nets."""
    rl = [rules[n] for n in guide.nets]
    pitch = guide.pitch
    offs, voffs = lateral_offsets(rl, pitch)
    taper, straight = fanout_length(rl, pitch), fanout_straight(rl, pitch)
    verts = chamfer(_slide(centerline(guide), shifts or {}), chamfer_size(rl, pitch),
                    corner_changes=len(rl) == 1)
    reach = max(abs(o) for o in offs) * 1.5
    _check_fanout_room(verts, taper + straight, reach)
    _check_folds(verts, max(abs(o) for o in offs), chamfer_size(rl, pitch))
    out = {}
    for net, o, vo in zip(guide.nets, offs, voffs):
        runs, vias = net_paths(verts, o, vo, taper, straight)
        nc = NetCopper(vias=list(vias))
        for layer, pts in runs:
            for a, b in zip(pts, pts[1:]):
                if math.dist(a, b) > _EPS:
                    nc.segments.append((a[0], a[1], b[0], b[1], layer))
        out[net] = nc
    return out


# ---------------------------------------------------------------------------
# Clearance against the board
# ---------------------------------------------------------------------------

class _BoardView:
    """pcb_data with the guide copper laid so far added, and without zones:
    a pour is refilled around the routed copper, so it blocks nothing."""

    def __init__(self, base):
        self._base = base
        self.segments = list(base.segments)
        self.vias = list(base.vias)
        self.zones = []

    def __getattr__(self, name):
        return getattr(self._base, name)


def _edge_contours(pcb_data) -> Tuple[List[List[Point]], List[List[Point]]]:
    """(outer outlines, every Edge.Cuts ring copper keeps clear of)."""
    bi = pcb_data.board_info
    rings = [list(r) for r in (getattr(bi, 'board_outlines', None) or []) if len(r) >= 3]
    if not rings and len(getattr(bi, 'board_outline', None) or []) >= 3:
        rings = [list(bi.board_outline)]
    if not rings and getattr(bi, 'board_bounds', None):
        x0, y0, x1, y1 = bi.board_bounds
        rings = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]]
    inner = [list(r) for r in (getattr(bi, 'board_edge_contours', None) or []) if len(r) >= 3]
    return rings, rings + inner


def _edge_distance(x1, y1, x2, y2, rings) -> float:
    from geometry_utils import segment_to_segment_distance
    best = float('inf')
    for ring in rings:
        for a, b in zip(ring, ring[1:] + ring[:1]):
            best = min(best, segment_to_segment_distance(x1, y1, x2, y2, a[0], a[1], b[0], b[1]))
    return best


def _inside_board(x, y, outer) -> bool:
    if not outer:
        return True
    from obstacle_map import point_in_polygon
    return any(point_in_polygon(x, y, ring) for ring in outer)


def _nearest_foreign(view, net_id, x1, y1, x2, y2, layers, net_names, guide_owner):
    """A short description of the foreign item nearest to the piece, for the
    report: what the guide ran into."""
    from geometry_utils import segment_to_segment_distance, point_to_segment_distance
    from check_drc import segment_to_pad_copper_distance
    best, what = float('inf'), None
    for s in view.segments:
        if s.net_id == net_id or s.layer not in layers:
            continue
        d = segment_to_segment_distance(x1, y1, x2, y2, s.start_x, s.start_y,
                                        s.end_x, s.end_y) - s.width / 2
        if d < best:
            owner = guide_owner.get(id(s))
            nm = net_names.get(s.net_id, '?')
            best, what = d, (f"guide copper of {nm} ({owner})" if owner
                             else f"a track of {nm} on {s.layer}")
    for v in view.vias:
        if v.net_id == net_id:
            continue
        d = point_to_segment_distance(v.x, v.y, x1, y1, x2, y2) - v.size / 2
        if d < best:
            owner = guide_owner.get(id(v))
            nm = net_names.get(v.net_id, '?')
            best, what = d, (f"a guide via of {nm} ({owner})" if owner
                             else f"a via of {nm}")
    for fp in view.footprints.values():
        for p in fp.pads:
            if p.net_id == net_id:
                continue
            if not (set(layers) & set(p.layers) or any('*' in L for L in p.layers)):
                continue
            d = segment_to_pad_copper_distance(x1, y1, x2, y2, p)
            if d < best:
                best, what = d, (f"pad {p.component_ref}.{p.pad_number}"
                                 f" ({net_names.get(p.net_id) or 'no net'})")
    return what


@dataclass
class LayResult:
    """What lay_guides did with each net: one report row per net, and the
    copper of the nets it laid."""
    rows: List[dict]
    copper: Dict[str, NetCopper]
    rules: Dict[str, NetRule]


class _Clearance:
    """The checks guide copper must pass before it is laid, against `view`
    (the board plus the guide copper laid so far). A gap may fall short of
    its clearance by CLEARANCE_TOL. Each check returns None when the piece is
    clear, else (x1, y1, x2, y2, layers, what), `what` None when the nearest
    foreign item is the thing to report."""

    def __init__(self, view, *, copper_layers, rings, outer, keepout_gate,
                 net_clearances, edge_clearance, hole_to_hole, same_net_pad_clearance):
        self.view = view
        self.copper_layers = copper_layers
        self.rings, self.outer = rings, outer
        self.keepout_gate = keepout_gate
        self.net_clearances = net_clearances
        self.edge_clearance = edge_clearance
        self.hole_to_hole = hole_to_hole
        self.snpc = same_net_pad_clearance or 0.0
        self._own = {}

    def segment(self, x1, y1, x2, y2, layer, nid, r: NetRule, clr):
        from pcb_modification import _connector_clear
        from kicad_parser import Segment
        if not _connector_clear(x1, y1, x2, y2, r.width, layer, nid, self.view,
                                clr, self.net_clearances, tol=CLEARANCE_TOL):
            return (x1, y1, x2, y2, [layer], None)
        if _edge_distance(x1, y1, x2, y2, self.rings) \
                < self.edge_clearance + r.width / 2 - CLEARANCE_TOL \
                or not _inside_board(x1, y1, self.outer):
            return (x1, y1, x2, y2, [layer], 'the board edge')
        if self.keepout_gate is not None:
            why = self.keepout_gate(segments=[Segment(
                start_x=x1, start_y=y1, end_x=x2, end_y=y2, width=r.width,
                layer=layer, net_id=nid)])
            if why:
                return (x1, y1, x2, y2, [layer], f"a keep-out ({why})")
        return None

    def via(self, x, y, nid, r: NetRule, clr):
        from pcb_modification import _connector_clear
        from kicad_parser import Via
        cl = self.copper_layers
        for layer in cl:
            if not _connector_clear(x, y, x, y, r.via_size, layer, nid, self.view,
                                    clr, self.net_clearances, tol=CLEARANCE_TOL):
                return (x, y, x, y, cl, None)
        if _edge_distance(x, y, x, y, self.rings) \
                < self.edge_clearance + r.via_size / 2 - CLEARANCE_TOL:
            return (x, y, x, y, cl, 'the board edge')
        hole = _drill_too_close(self.view, x, y, r.via_drill, self.hole_to_hole)
        if hole:
            return (x, y, x, y, cl, hole)
        own = self._own_pad(x, y, nid, r)
        if own:
            return (x, y, x, y, cl, own)
        if self.keepout_gate is not None:
            why = self.keepout_gate(vias=[Via(x=x, y=y, size=r.via_size, drill=r.via_drill,
                                              layers=[cl[0], cl[-1]], net_id=nid)])
            if why:
                return (x, y, x, y, cl, f"a keep-out ({why})")
        return None

    def _own_pad(self, x, y, nid, r: NetRule) -> Optional[str]:
        """With a same-net pad clearance above 0 (route.py
        --same-net-pad-clearance, #581), a via keeps that distance from the
        net's own SMD pads and solder paste openings. Through-hole pads are
        exempt."""
        if self.snpc <= 0:
            return None
        from check_drc import segment_to_pad_copper_distance
        if nid not in self._own:
            pads = [p for p in self.view.pads_by_net.get(nid, [])
                    if not getattr(p, 'drill', 0)
                    and getattr(p, 'pad_type', '') != 'np_thru_hole']
            try:
                from obstacle_map import paste_keepout_apertures
                apertures = paste_keepout_apertures(self.view, nid)
            except ImportError:
                apertures = []
            self._own[nid] = (pads, apertures)
        pads, apertures = self._own[nid]
        need = r.via_size / 2 + self.snpc - CLEARANCE_TOL
        for p in pads:
            if segment_to_pad_copper_distance(x, y, x, y, p) < need:
                return (f"pad {p.component_ref}.{p.pad_number} of its own net "
                        f"(vias stay {self.snpc:g} mm off the net's SMD pads)")
        from paste_apertures import aperture_distance
        for ap in apertures:
            if aperture_distance(x, y, ap) < need:
                return (f"the solder paste opening {ap.label()} of its own net "
                        f"(vias stay {self.snpc:g} mm off it)")
        return None

    def net(self, nc: NetCopper, nid, r: NetRule, clr):
        """The first clash of a net's guide copper, else None."""
        for (x1, y1, x2, y2, layer) in nc.segments:
            c = self.segment(x1, y1, x2, y2, layer, nid, r, clr)
            if c:
                return c
        for (x, y) in nc.vias:
            c = self.via(x, y, nid, r, clr)
            if c:
                return c
        return None


def _slide_layer_changes(g: Guide, g_rules, nets, check: _Clearance, ids, clrs):
    """Move each layer change of `g` along its straight piece, by up to
    SLIDE_MAX mm either way, to the spot where the fewest of `nets` clash,
    then the fewest of their tracks and vias, the nearest one on a tie; one
    layer change at a time, in order.
    Returns ({layer change index: mm}, the copper there). Called only when the
    guide's copper as planned clashes."""
    memo = {}

    def clashes(copper):
        """(nets that clash, tracks and vias that clash)."""
        failing = pieces = 0
        for net in nets:
            nc, r, n = copper[net], g_rules[net], 0
            for sg in nc.segments:
                key = (net, 's', sg)
                if key not in memo:
                    memo[key] = check.segment(*sg, ids[net], r, clrs[net]) is not None
                n += memo[key]
            for p in nc.vias:
                key = (net, 'v', p)
                if key not in memo:
                    memo[key] = check.via(p[0], p[1], ids[net], r, clrs[net]) is not None
                n += memo[key]
            failing += n > 0
            pieces += n
        return failing, pieces

    shifts, copper = {}, guide_copper(g, g_rules)
    best = clashes(copper)
    steps = int(round(SLIDE_MAX / SLIDE_STEP))
    for k, straight in enumerate(_on_straight_piece(g)):
        if best == (0, 0):
            break
        if not straight:
            continue
        found = None
        room = {1: True, -1: True}
        for i in range(1, steps + 1):
            for sign in (1, -1):
                if not room[sign]:
                    continue
                trial = dict(shifts)
                trial[k] = round(sign * i * SLIDE_STEP, 6)
                try:
                    c = guide_copper(g, g_rules, trial)
                except (ValueError, ArithmeticError):
                    room[sign] = False      # past the room of the straight piece
                    continue
                n = clashes(c)
                if n < (found[0] if found else best):
                    found = (n, trial, c)
            if (found and found[0] == (0, 0)) or not any(room.values()):
                break
        if found:
            best, shifts, copper = found
    return shifts, copper


def _savable_nets(g: Guide, g_rules, copper, nets, check: _Clearance, ids, clrs):
    """The nets of `nets` whose guide copper clashes, but only near a layer
    change, where a move of SLIDE_MAX mm can take the clash away: within
    SLIDE_MAX plus the fan-out, the bundle's half width and a via size of a
    layer change. The parts of a track farther away are checked on their
    own."""
    pts = [p for p, straight in zip(layer_changes(g), _on_straight_piece(g)) if straight]
    if not pts:
        return []
    rl = [g_rules[n] for n in g.nets]
    offs, _v = lateral_offsets(rl, g.pitch)
    reach = (SLIDE_MAX + fanout_length(rl, g.pitch) + fanout_straight(rl, g.pitch)
             + max(abs(o) for o in offs) + max(r.via_size for r in rl))
    out = []
    for net in nets:
        nc, r, near, clash = copper[net], g_rules[net], True, False
        for sg in nc.segments:
            if not check.segment(*sg, ids[net], r, clrs[net]):
                continue
            clash = True
            if any(check.segment(*piece, sg[4], ids[net], r, clrs[net])
                   for piece in _outside(sg[:4], pts, reach)):
                near = False
                break
        for p in nc.vias if near else ():
            if check.via(p[0], p[1], ids[net], r, clrs[net]):
                clash = True
                near = any(math.dist(p, q) <= reach for q in pts)
                if not near:
                    break
        if clash and near:
            out.append(net)
    return out


def _outside(seg, pts, reach) -> List[Tuple[float, float, float, float]]:
    """The parts of the segment (x1, y1, x2, y2) farther than `reach` from
    every point of `pts`."""
    x1, y1, x2, y2 = seg
    dx, dy = x2 - x1, y2 - y1
    L2 = dx * dx + dy * dy
    if L2 < _EPS * _EPS:
        return [] if any(math.dist((x1, y1), q) <= reach for q in pts) else [seg]
    cut = []
    for qx, qy in pts:
        # t where |(x1, y1) + t (dx, dy) - q| = reach
        b = ((x1 - qx) * dx + (y1 - qy) * dy) / L2
        c = ((x1 - qx) ** 2 + (y1 - qy) ** 2 - reach * reach) / L2
        disc = b * b - c
        if disc > 0:
            r = math.sqrt(disc)
            cut.append((max(0.0, -b - r), min(1.0, -b + r)))
    keep, t = [], 0.0
    for a, z in sorted(i for i in cut if i[0] < i[1]):
        if a > t:
            keep.append((t, a))
        t = max(t, z)
    if t < 1.0:
        keep.append((t, 1.0))
    return [(x1 + a * dx, y1 + a * dy, x1 + z * dx, y1 + z * dy)
            for a, z in keep if (z - a) * math.sqrt(L2) > _EPS]


def lay_guides(guides: List[Guide], pcb_data, *, run_nets, routing_layers,
               rule_of, net_clearances=None, edge_clearance=0.0,
               hole_to_hole=0.0, skip_nets=(), net_keepouts=None,
               same_net_pad_clearance=0.0) -> LayResult:
    """Decide which nets' guide copper can be laid, in plan order.

    `rule_of(net_name)` gives a net's NetRule. A net is laid only when every
    piece of its guide copper keeps its clearance to every other net's copper
    on the board and to the guide copper laid before it, keeps the board-edge
    clearance, stays out of every rule area or net-filtered keep-out
    (`net_keepouts`, net_keepouts.derive_area_keepouts' shape) that forbids
    it, and its vias keep `hole_to_hole` from every drill and, when
    `same_net_pad_clearance` is above 0, that much from the net's own SMD pads
    and paste openings. A gap may fall short of its clearance by
    CLEARANCE_TOL. When the copper as planned clashes near a layer change,
    each layer change of the guide moves along its straight piece, at most
    SLIDE_MAX mm, to the spot where the fewest of the guide's nets clash, then
    the fewest of their tracks and vias, the nearest one on a tie
    (_slide_layer_changes). The guide keeps these moves only when more of its
    nets can then be laid. Each net's row reports the moves."""
    from check_drc import copper_keepout_gate
    from kicad_parser import Segment, Via

    name_to_id = {n.name: nid for nid, n in pcb_data.nets.items()}
    net_names = {nid: n.name for nid, n in pcb_data.nets.items()}
    copper_layers = list(getattr(pcb_data.board_info, 'copper_layers', None) or routing_layers)
    outer, rings = _edge_contours(pcb_data)
    view = _BoardView(pcb_data)
    net_clearances = net_clearances or {}
    check = _Clearance(view, copper_layers=copper_layers, rings=rings, outer=outer,
                       keepout_gate=copper_keepout_gate(view, net_keepouts),
                       net_clearances=net_clearances, edge_clearance=edge_clearance,
                       hole_to_hole=hole_to_hole,
                       same_net_pad_clearance=same_net_pad_clearance)
    guide_owner = {}
    rows, laid, rules = [], {}, {}

    for g in guides:
        def row(net, status, detail, **kw):
            r = {'guide': g.name, 'net': net, 'status': status, 'detail': detail}
            r.update(kw)
            rows.append(r)

        missing = [n for n in g.nets if n not in name_to_id]
        bad_layers = sorted({s.layer for s in g.stretches} - set(routing_layers))
        if missing or bad_layers:
            for n in g.nets:
                row(n, 'invalid',
                    (f"no net {', '.join(missing)} on the board" if missing else
                     f"layer {', '.join(bad_layers)} is not a routing layer of this run"))
            continue
        try:
            g_rules = {n: rule_of(n) for n in g.nets}
            copper = guide_copper(g, g_rules)
        except (ValueError, ArithmeticError) as e:   # GuideGeometryError, mostly
            for n in g.nets:
                row(n, 'invalid', str(e))
            continue
        ids = {n: name_to_id[n] for n in g.nets}
        clrs = {n: net_clearances.get(ids[n], g_rules[n].clearance) for n in g.nets}
        todo = [n for n in g.nets if n not in skip_nets and n in run_nets]
        moved = ''

        def passing(cu):
            return sum(not check.net(cu[n], ids[n], g_rules[n], clrs[n]) for n in todo)

        savable = _savable_nets(g, g_rules, copper, todo, check, ids, clrs)
        if savable:
            shifts, slid = _slide_layer_changes(g, g_rules, savable, check, ids, clrs)
            if passing(slid) <= passing(copper):
                shifts = {}         # no net more is laid: the plan's places stay
            else:
                copper = slid
            pts = layer_changes(g)
            moved = '; '.join(
                f"the layer change at ({pts[k][0]:g}, {pts[k][1]:g}) moved "
                f"{abs(s):g} mm along the guide to "
                f"({pts[k][0] + s * d[0]:.3f}, {pts[k][1] + s * d[1]:.3f})"
                for k, s in sorted(shifts.items())
                for d in [_change_direction(g, k)])
        extra = {'moved': moved} if moved else {}
        tail = f"; {moved}" if moved else ''
        for net in g.nets:
            nid = ids[net]
            if net in skip_nets:
                row(net, 'dropped', "the run with this guide left the net "
                    "open, so this run routes it without the guide")
                continue
            if net not in run_nets:
                row(net, 'not_routed', "the net is not in this run's --nets")
                continue
            r, nc = g_rules[net], copper[net]
            clash = check.net(nc, nid, r, clrs[net])
            if clash:
                x1, y1, x2, y2, layers, what = clash
                if what is None:
                    what = _nearest_foreign(view, nid, x1, y1, x2, y2, layers,
                                            net_names, guide_owner) or 'a hole or keep-out'
                row(net, 'blocked', f"the guide copper would come within clearance "
                    f"of {what}; the net routes without its guide" + tail,
                    at=[round((x1 + x2) / 2, 3), round((y1 + y2) / 2, 3)], **extra)
                continue
            for (x1, y1, x2, y2, layer) in nc.segments:
                s = Segment(start_x=x1, start_y=y1, end_x=x2, end_y=y2,
                            width=r.width, layer=layer, net_id=nid)
                view.segments.append(s)
                guide_owner[id(s)] = g.name
            for (x, y) in nc.vias:
                v = Via(x=x, y=y, size=r.via_size, drill=r.via_drill,
                        layers=[copper_layers[0], copper_layers[-1]], net_id=nid)
                view.vias.append(v)
                guide_owner[id(v)] = g.name
            laid[net] = nc
            rules[net] = r
            row(net, 'laid', f"{len(nc.segments)} segment(s), {len(nc.vias)} via(s)"
                + tail, **extra)
    return LayResult(rows, laid, rules)


def _change_direction(g: Guide, k: int) -> Point:
    """The guide's direction at its k-th layer change."""
    verts = centerline(g)
    i = [j for j, v in enumerate(verts) if v.junction][k]
    return _unit(verts[i - 1].p, verts[i + 1].p)


def _drill_too_close(view, x, y, drill, h2h) -> Optional[str]:
    if h2h <= 0:
        return None
    for v in view.vias:
        if math.hypot(v.x - x, v.y - y) < drill / 2 + (v.drill or 0) / 2 + h2h - CLEARANCE_TOL:
            return f"the drill of a via at ({v.x:g}, {v.y:g})"
    for fp in view.footprints.values():
        for p in fp.pads:
            if p.drill and p.drill > 0:
                hx = p.hole_x if getattr(p, 'hole_x', None) is not None else p.global_x
                hy = p.hole_y if getattr(p, 'hole_y', None) is not None else p.global_y
                if math.hypot(hx - x, hy - y) < drill / 2 + p.drill / 2 + h2h - CLEARANCE_TOL:
                    return f"the drill of pad {p.component_ref}.{p.pad_number}"
    return None


def write_staged_board(input_file: str, staged_file: str, lay: LayResult,
                       pcb_data) -> None:
    """Write `input_file` plus the laid guide copper to `staged_file`, with
    the input's sibling project files beside it."""
    from copy_board import copy_siblings
    from kicad_writer import add_tracks_and_vias_to_pcb
    name_to_id = {n.name: nid for nid, n in pcb_data.nets.items()}
    copper_layers = list(pcb_data.board_info.copper_layers or ['F.Cu', 'B.Cu'])
    tracks, vias = [], []
    for net, nc in lay.copper.items():
        r, nid = lay.rules[net], name_to_id[net]
        for (x1, y1, x2, y2, layer) in nc.segments:
            tracks.append({'start': (x1, y1), 'end': (x2, y2), 'width': r.width,
                           'layer': layer, 'net_id': nid})
        for (x, y) in nc.vias:
            vias.append({'x': x, 'y': y, 'size': r.via_size, 'drill': r.via_drill,
                         'layers': [copper_layers[0], copper_layers[-1]], 'net_id': nid})
    copy_siblings(input_file, staged_file)
    if not add_tracks_and_vias_to_pcb(input_file, staged_file, tracks, vias,
                                      net_id_to_name={nid: n.name for nid, n
                                                      in pcb_data.nets.items()}):
        raise RuntimeError(f"could not write the staged board {staged_file}")


def hold_guide_copper(lay: LayResult) -> int:
    """Hold the guide copper in place for the rest of the process
    (kicad_parser.hold_copper), on every parse of the staged and the routed
    board: no pass moves it to another layer, rips it, splits it or prunes
    it. The nets stay routable, rippable and smoothed like any other.
    Returns how many tracks and vias are held."""
    from types import SimpleNamespace
    from kicad_parser import hold_copper
    items = []
    for nc in lay.copper.values():
        for (x1, y1, x2, y2, layer) in nc.segments:
            items.append(SimpleNamespace(start_x=x1, start_y=y1, end_x=x2, end_y=y2,
                                         layer=layer))
        for (x, y) in nc.vias:
            items.append(SimpleNamespace(x=x, y=y))
    return hold_copper(items)


# ---------------------------------------------------------------------------
# After the route: did each laid net follow its guide?
# ---------------------------------------------------------------------------

def net_components(pcb, net_id):
    """Union-find over the net's tracks, vias and pads. Two items join where
    their copper overlaps on a shared layer: an end of a track on another
    track (a T-junction counts), a track on a via, either on a pad. Returns
    (components as lists of indices into the item list, item list)."""
    from geometry_utils import point_to_segment_distance
    from check_drc import segment_to_pad_copper_distance
    segs = [s for s in pcb.segments if s.net_id == net_id]
    vias = [v for v in pcb.vias if v.net_id == net_id]
    pads = [p for fp in pcb.footprints.values() for p in fp.pads if p.net_id == net_id]
    items = [('seg', s) for s in segs] + [('via', v) for v in vias] + [('pad', p) for p in pads]
    parent = list(range(len(items)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        parent[find(a)] = find(b)

    tol = 1e-3
    ns, nv = len(segs), len(vias)
    for i, s in enumerate(segs):
        ends = ((s.start_x, s.start_y), (s.end_x, s.end_y))
        for j in range(i + 1, ns):
            t = segs[j]
            if t.layer != s.layer:
                continue
            r = (s.width + t.width) / 2 + tol
            if any(point_to_segment_distance(x, y, t.start_x, t.start_y, t.end_x, t.end_y) <= r
                   for (x, y) in ends) or \
               any(point_to_segment_distance(x, y, s.start_x, s.start_y, s.end_x, s.end_y) <= r
                   for (x, y) in ((t.start_x, t.start_y), (t.end_x, t.end_y))):
                union(i, j)
        for k, v in enumerate(vias):
            if point_to_segment_distance(v.x, v.y, s.start_x, s.start_y, s.end_x, s.end_y) \
                    <= v.size / 2 + s.width / 2 + tol:
                union(i, ns + k)
        for k, p in enumerate(pads):
            if s.layer in p.layers or any('*' in L for L in p.layers):
                if segment_to_pad_copper_distance(s.start_x, s.start_y, s.end_x, s.end_y, p) \
                        <= s.width / 2 + tol:
                    union(i, ns + nv + k)
    for k, v in enumerate(vias):
        for k2 in range(k + 1, nv):
            if math.hypot(v.x - vias[k2].x, v.y - vias[k2].y) <= tol:
                union(ns + k, ns + k2)
        for m, p in enumerate(pads):
            if segment_to_pad_copper_distance(v.x, v.y, v.x, v.y, p) <= v.size / 2 + tol:
                union(ns + k, ns + nv + m)
    comps = {}
    for i in range(len(items)):
        comps.setdefault(find(i), []).append(i)
    return list(comps.values()), items


def _covering(segs, x1, y1, x2, y2, layer, tol=0.002):
    """The same-net segments that carry the guide segment (x1, y1)-(x2, y2):
    every sample point along it lies on one of them, on `layer`, and each of
    them runs along the guide segment (a route that only crosses or touches
    it does not carry it). A cleanup pass may split a guide segment where a
    route taps it, so an exact match is not required. None when some sample
    point lies on no segment."""
    from geometry_utils import point_to_segment_distance
    L = math.dist((x1, y1), (x2, y2))
    ux, uy = ((x2 - x1) / L, (y2 - y1) / L) if L > _EPS else (0.0, 0.0)

    def along(s):
        # collinear with the guide piece: a route that only touches it is not it
        dx, dy = s.end_x - s.start_x, s.end_y - s.start_y
        return abs(dx * uy - dy * ux) <= 1e-3 * max(math.hypot(dx, dy), _EPS) \
            and point_to_segment_distance(s.start_x, s.start_y, x1 - ux * 1e3, y1 - uy * 1e3,
                                          x2 + ux * 1e3, y2 + uy * 1e3) <= tol
    on_layer = [s for s in segs if s.layer == layer and along(s)]
    n = max(2, int(L / 0.1) + 1)
    used = []
    for i in range(n + 1):
        t = i / n
        px, py = x1 + t * (x2 - x1), y1 + t * (y2 - y1)
        hit = next((s for s in on_layer if point_to_segment_distance(
            px, py, s.start_x, s.start_y, s.end_x, s.end_y) <= tol), None)
        if hit is None:
            return None
        used.append(hit)
    return used


def check_followed(pcb, lay: LayResult, trimmed=None,
                   keep=lambda item: False) -> List[dict]:
    """Grade each laid net on the routed board `pcb`: 'followed' when all its
    guide copper is still there, joins the pads of a fully connected net and
    carries the route from end to end; 'dangling' when an end of it leads
    nowhere; 'removed' when guide copper is gone; 'open' when the net's pads
    are not all connected; 'unconnected' when the guide copper is an island
    apart from the pads; 'unused' when trim_loose_ends took all of it out
    (`trimmed`: {net: mm} that trim_loose_ends cut back, with `lay` holding
    the copper left). Copper that `keep` accepts (input copper) is never
    guide copper. Returns the report rows, updated."""
    name_to_id = {n.name: nid for nid, n in pcb.nets.items()}
    rows = []
    for r in lay.rows:
        r = dict(r)
        if r['status'] != 'laid':
            rows.append(r)
            continue
        net, nc = r['net'], lay.copper[r['net']]
        nid = name_to_id.get(net)
        has_zone = any(z.net_id == nid for z in getattr(pcb, 'zones', ()))

        def pad_pieces():
            if has_zone:
                return 1    # joined through its pour, as far as is known here
            comps, items = net_components(pcb, nid)
            return len({ci for ci, comp in enumerate(comps)
                        for i in comp if items[i][0] == 'pad'})
        if trimmed and net in trimmed:
            r['trimmed_mm'] = trimmed[net]
            if not nc.segments:
                n = pad_pieces()
                if n > 1:
                    r['status'] = 'open'
                    r['detail'] = (f"the net's pads are in {n} separate pieces after "
                                   f"routing; its guide copper led nowhere and was "
                                   f"taken out")
                else:
                    r['status'] = 'unused'
                    r['detail'] = ("the route connects the net without its guide "
                                   "copper, so the guide copper was taken out")
                rows.append(r)
                continue
        segs = [s for s in pcb.segments if s.net_id == nid]
        vias = [v for v in pcb.vias if v.net_id == nid]
        # input copper is not guide copper, but a guide piece that lies exactly
        # on it (the two copies share a position key) is still on the board
        carried = [_covering([s for s in segs if not keep(s)], *sg) for sg in nc.segments]
        present = [c or _covering(segs, *sg) for c, sg in zip(carried, nc.segments)]
        carried = [c or [] for c in carried]
        lost_vias = [p for p in nc.vias
                     if not any(math.hypot(v.x - p[0], v.y - p[1]) < 0.002 for v in vias)]
        if not all(present) or lost_vias:
            r['status'] = 'removed'
            r['detail'] = (f"{sum(1 for c in present if not c)} of {len(present)} guide "
                           f"segment(s) and {len(lost_vias)} of {len(nc.vias)} guide "
                           f"via(s) are not on the routed board")
            rows.append(r)
            continue
        comps, items = net_components(pcb, nid)
        comp_of = {}
        for ci, comp in enumerate(comps):
            for i in comp:
                comp_of[id(items[i][1])] = ci
        pad_comps = {comp_of[id(o)] for k, o in items if k == 'pad'}
        guide_comps = {comp_of[id(s)] for c in present for s in c}
        if has_zone:
            pad_comps = guide_comps = set()   # the pour may join them: not graded
        if len(pad_comps) > 1:
            r['status'] = 'open'
            r['detail'] = (f"the net's pads are in {len(pad_comps)} separate "
                           f"pieces after routing")
        elif not guide_comps <= pad_comps:
            r['status'] = 'unconnected'
            r['detail'] = "the guide copper is not connected to the net's pads"
        else:
            loose = _loose_ends(pcb, nid, nc, lay.rules[net], carried)
            if loose:
                r['status'] = 'dangling'
                r['detail'] = ("the route leaves the guide copper unused past "
                               + ", ".join(f"({x:g}, {y:g})" for x, y in loose)
                               + "; KiCad reports that end as a dangling track")
            else:
                r['status'] = 'followed'
                r['detail'] = (f"{len(nc.segments)} guide segment(s), "
                               f"{len(nc.vias)} via(s) in use")
        rows.append(r)
    for r in rows:      # a moved layer change stays in the report
        m = r.get('moved')
        if m and m not in r['detail']:
            r['detail'] += f"; {m}"
    return rows


def _loose_ends(pcb, nid, nc: NetCopper, rule: NetRule, carried) -> List[Point]:
    """The ends of the net's guide copper that no other copper of the net
    and no pad touches: the route did not use the guide up to there."""
    from geometry_utils import point_to_segment_distance
    from check_drc import segment_to_pad_copper_distance
    if not nc.segments:
        return []
    guide_ids = {id(s) for c in carried for s in c}
    ends = [nc.segments[0][:2] + (nc.segments[0][4],),
            nc.segments[-1][2:4] + (nc.segments[-1][4],)]
    half, tol = rule.width / 2, 1e-3
    out = []
    for (x, y, layer) in ends:
        touched = any(
            s.layer == layer and id(s) not in guide_ids
            and point_to_segment_distance(x, y, s.start_x, s.start_y, s.end_x, s.end_y)
            <= half + s.width / 2 + tol
            for s in pcb.segments if s.net_id == nid)
        touched = touched or any(
            math.hypot(v.x - x, v.y - y) <= half + v.size / 2 + tol
            for v in pcb.vias if v.net_id == nid)
        touched = touched or any(
            (layer in p.layers or any('*' in L for L in p.layers))
            and segment_to_pad_copper_distance(x, y, x, y, p) <= half + tol
            for fp in pcb.footprints.values() for p in fp.pads if p.net_id == nid)
        if not touched:
            out.append((round(x, 3), round(y, 3)))
    return out


def trim_loose_ends(pcb, lay: LayResult, keep=lambda item: False):
    """Cut back guide copper that the route leaves unused at either end of a
    net's guide: from a loose end, up to the first place where other copper
    of the net, a via or a pad meets it. Returns (segments to remove, vias to
    remove, tracks to add as kicad_writer dicts, {net: mm trimmed},
    {net: the NetCopper left}), all against the routed board `pcb`. Guide
    copper that nothing meets is taken out whole. A net whose guide copper is
    not all on the board is left alone. Copper that `keep` accepts (input
    copper) is never guide copper: it can meet the guide like route copper,
    and it is never removed."""
    from geometry_utils import point_to_segment_distance
    from check_drc import segment_to_pad_copper_distance
    name_to_id = {n.name: nid for nid, n in pcb.nets.items()}
    rm_segs, rm_vias, add, trimmed, left = [], [], [], {}, {}
    tol = 1e-3
    for net, nc in lay.copper.items():
        nid, rule = name_to_id.get(net), lay.rules[net]
        segs = [s for s in pcb.segments if s.net_id == nid]
        vias = [v for v in pcb.vias if v.net_id == nid]
        pads = [p for fp in pcb.footprints.values() for p in fp.pads if p.net_id == nid]
        carried = [_covering([s for s in segs if not keep(s)], *sg) for sg in nc.segments]
        if not nc.segments or not all(carried):
            continue
        guide_seg_ids = {id(s) for c in carried for s in c}
        gvia = [next((v for v in vias if not keep(v)
                      and math.hypot(v.x - x, v.y - y) < 0.002), None)
                for (x, y) in nc.vias]
        if not all(gvia):
            continue
        gvia_ids = {id(v) for v in gvia}
        others = [s for s in segs if id(s) not in guide_seg_ids]
        o_vias = [v for v in vias if id(v) not in gvia_ids]
        half = rule.width / 2

        def contacts(x1, y1, x2, y2, layer):
            """Params t in [0, 1] along the piece where other copper meets it."""
            dx, dy = x2 - x1, y2 - y1
            L2 = dx * dx + dy * dy or 1e-12

            def par(px, py):
                return max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / L2))
            ts = []
            for s in others:
                if s.layer != layer:
                    continue
                r = half + s.width / 2 + tol
                for (px, py) in ((s.start_x, s.start_y), (s.end_x, s.end_y)):
                    if point_to_segment_distance(px, py, x1, y1, x2, y2) <= r:
                        ts.append(par(px, py))
                # a track laid along the guide past its end overlaps it there
                for (px, py), tt in (((x1, y1), 0.0), ((x2, y2), 1.0)):
                    if point_to_segment_distance(px, py, s.start_x, s.start_y,
                                                 s.end_x, s.end_y) <= r:
                        ts.append(tt)
            for v in o_vias:
                if point_to_segment_distance(v.x, v.y, x1, y1, x2, y2) <= half + v.size / 2 + tol:
                    ts.append(par(v.x, v.y))
            for p in pads:
                if (layer in p.layers or any('*' in L for L in p.layers)) and \
                        segment_to_pad_copper_distance(x1, y1, x2, y2, p) <= half + tol:
                    ts.append(par(p.global_x, p.global_y))
            return ts

        def via_met(v):
            return any(math.hypot(px - v.x, py - v.y) <= v.size / 2 + s.width / 2 + tol
                       for s in others for (px, py) in ((s.start_x, s.start_y), (s.end_x, s.end_y))) \
                or any(segment_to_pad_copper_distance(v.x, v.y, v.x, v.y, p) <= v.size / 2 + tol
                       for p in pads)

        # the guide as pieces in order, each with the via that follows it
        order = list(range(len(nc.segments)))
        via_after = {}
        for k, (x, y) in enumerate(nc.vias):
            for i in order[:-1]:
                if math.hypot(nc.segments[i][2] - x, nc.segments[i][3] - y) < 1e-6:
                    via_after[i] = gvia[k]
        removed_i, cuts, cut_len, net_vias = set(), {}, 0.0, []
        for direction in (1, -1):
            seq = order if direction == 1 else order[::-1]
            for pos, i in enumerate(seq):
                x1, y1, x2, y2, layer = nc.segments[i]
                if direction == -1:
                    x1, y1, x2, y2 = x2, y2, x1, y1
                ts = contacts(x1, y1, x2, y2, layer)
                if ts:
                    tm = min(ts)
                    if tm > 1e-6:
                        cuts.setdefault(i, []).append((direction, tm))
                        cut_len += tm * math.dist((x1, y1), (x2, y2))
                    break
                removed_i.add(i)
                cut_len += math.dist((x1, y1), (x2, y2))
                v = via_after.get(i if direction == 1 else (seq[pos + 1] if pos + 1 < len(seq) else None))
                if v is not None:
                    if via_met(v):
                        break
                    net_vias.append(v)
            else:
                # nothing meets the guide: the walk took it all, vias included
                cuts = {}
                break
        if not removed_i and not cuts:
            continue
        rm_vias.extend(net_vias)
        kept = NetCopper(vias=[p for p, v in zip(nc.vias, gvia) if v not in net_vias])
        pieces = {i: sg for i, sg in enumerate(nc.segments) if i not in removed_i}
        seen = {id(s) for s in rm_segs}
        for i in sorted(removed_i | set(cuts)):
            for s in carried[i]:
                if id(s) not in seen:
                    seen.add(id(s))
                    rm_segs.append(s)
            if i in removed_i:
                continue
            x1, y1, x2, y2, layer = nc.segments[i]
            a, b = (x1, y1), (x2, y2)
            for direction, tm in cuts[i]:
                if direction == 1:
                    a = (x1 + tm * (x2 - x1), y1 + tm * (y2 - y1))
                else:
                    b = (x2 + tm * (x1 - x2), y2 + tm * (y1 - y2))
            if math.dist(a, b) > _EPS:
                add.append({'start': a, 'end': b, 'width': rule.width,
                            'layer': layer, 'net_id': nid})
                pieces[i] = (a[0], a[1], b[0], b[1], layer)
            else:
                del pieces[i]
        kept.segments = [pieces[i] for i in sorted(pieces)]
        if not kept.segments:
            cut_len = sum(math.dist(s[:2], s[2:4]) for s in nc.segments)
            # a guide via the route passes through is the route's now
            rm_vias.extend(v for v in gvia if v not in rm_vias and not via_met(v))
            kept.vias = []
        trimmed[net] = round(cut_len, 3)
        left[net] = kept
    return rm_segs, rm_vias, add, trimmed, left


def dead_route_ends(pcb, nets, rm_segs, rm_vias, add, keep=lambda item: False):
    """The route copper of `nets` that leads nowhere once trim_loose_ends'
    cuts are made, repeatedly: a track end that touches no other copper of
    the net and no pad is cut back to the nearest place where other copper
    meets or crosses the track (the whole track when that is its other end),
    and a via that joins fewer than two layers and sits on no pad goes. The
    pieces in `add` are judged the same way. Items `keep` accepts (input
    copper) stay. Returns (segments and vias of `pcb` to remove, shortened
    tracks to add, pieces of `add` that go after all), the tracks as
    kicad_writer dicts. A net with a zone is left alone: its copper may end
    in the pour."""
    from geometry_utils import point_to_segment_distance
    from check_drc import segment_to_pad_copper_distance
    from types import SimpleNamespace
    tol = 1e-3
    gone_s = {id(s) for s in rm_segs}
    gone_v = {id(v) for v in rm_vias}
    zone_nets = {z.net_id for z in getattr(pcb, 'zones', ())}
    name_to_id = {n.name: nid for nid, n in pcb.nets.items()}
    out_s, out_v, out_add, drop_add = [], [], [], []
    for net in nets:
        nid = name_to_id.get(net)
        if nid is None or nid in zone_nets:
            continue
        segs = [s for s in pcb.segments if s.net_id == nid and id(s) not in gone_s]
        segs += [SimpleNamespace(start_x=a['start'][0], start_y=a['start'][1],
                                 end_x=a['end'][0], end_y=a['end'][1], width=a['width'],
                                 layer=a['layer'], net_id=nid, piece=a)
                 for a in add if a['net_id'] == nid]
        vias = [v for v in pcb.vias if v.net_id == nid and id(v) not in gone_v]
        pads = [p for fp in pcb.footprints.values() for p in fp.pads if p.net_id == nid]

        def on_pad(x, y, layer, r):
            return any((layer is None or layer in p.layers or any('*' in L for L in p.layers))
                       and segment_to_pad_copper_distance(x, y, x, y, p) <= r + tol
                       for p in pads)
        def meets(s, x, y):
            return any(o is not s and o.layer == s.layer and point_to_segment_distance(
                x, y, o.start_x, o.start_y, o.end_x, o.end_y)
                <= (s.width + o.width) / 2 + tol for o in segs) \
                or any(math.hypot(v.x - x, v.y - y) <= v.size / 2 + s.width / 2 + tol
                       for v in vias) \
                or on_pad(x, y, s.layer, s.width / 2)

        def first_contact(s, x, y, L):
            """Distance from the dead end (x, y) along s to the nearest
            other copper that meets s."""
            ux, uy = (s.end_x - s.start_x) / L, (s.end_y - s.start_y) / L
            if (x, y) != (s.start_x, s.start_y):
                ux, uy = -ux, -uy
            best = L
            pts = [(o.start_x, o.start_y, o.width) for o in segs
                   if o is not s and o.layer == s.layer]
            pts += [(o.end_x, o.end_y, o.width) for o in segs
                    if o is not s and o.layer == s.layer]
            pts += [(v.x, v.y, v.size) for v in vias]
            pts += [(p.global_x, p.global_y, 0.0) for p in pads
                    if s.layer in p.layers or any('*' in L2 for L2 in p.layers)]
            for (px, py, w) in pts:
                d = (px - x) * ux + (py - y) * uy
                if tol < d < best and point_to_segment_distance(
                        px, py, s.start_x, s.start_y, s.end_x, s.end_y) <= (s.width + w) / 2 + tol:
                    best = d
            for o in segs:      # a track that crosses s with no shared point
                if o is s or o.layer != s.layer:
                    continue
                ox, oy = o.end_x - o.start_x, o.end_y - o.start_y
                den = ux * oy - uy * ox
                if abs(den) < 1e-9:
                    continue
                wx, wy = o.start_x - x, o.start_y - y
                d = (wx * oy - wy * ox) / den
                k = (wx * uy - wy * ux) / den
                if -tol <= k <= 1 + tol and tol < d < best:
                    best = d
            return best, (x + ux * best, y + uy * best)

        changed = True
        while changed:
            changed = False
            for s in list(segs):
                if keep(s):
                    continue
                for (x, y), far in (((s.start_x, s.start_y), (s.end_x, s.end_y)),
                                    ((s.end_x, s.end_y), (s.start_x, s.start_y))):
                    if meets(s, x, y):
                        continue
                    segs.remove(s)
                    own = getattr(s, 'piece', None)
                    if own is None:
                        out_s.append(s)
                    elif any(own is a for a in out_add):
                        out_add[:] = [a for a in out_add if a is not own]
                    else:
                        drop_add.append(own)
                    L = math.hypot(s.end_x - s.start_x, s.end_y - s.start_y)
                    d, cut = first_contact(s, x, y, L) if L > _EPS else (L, (x, y))
                    if d < L - tol:
                        piece = {'start': cut, 'end': far, 'width': s.width,
                                 'layer': s.layer, 'net_id': nid}
                        out_add.append(piece)
                        segs.append(SimpleNamespace(
                            start_x=cut[0], start_y=cut[1], end_x=far[0], end_y=far[1],
                            width=s.width, layer=s.layer, net_id=nid, piece=piece))
                    changed = True
                    break
            for v in list(vias):
                if keep(v) or on_pad(v.x, v.y, None, v.size / 2):
                    continue
                layers = {s.layer for s in segs if point_to_segment_distance(
                    v.x, v.y, s.start_x, s.start_y, s.end_x, s.end_y)
                    <= v.size / 2 + s.width / 2 + tol}
                if len(layers) < 2:
                    vias.remove(v)
                    out_v.append(v)
                    changed = True
    return out_s, out_v, out_add, drop_add


def tidy_guide_ends(pcb, lay: LayResult, net_clearances=None, keep=lambda item: False):
    """Join the route to each end of the guide copper as one track. The
    router reaches a guide end from a grid point; where that point lies
    within the guide's last segment's copper, at most 0.15 mm before the
    end, it adds a short step to the end. Where the route's
    next track runs through the point level with it on the guide, the step
    goes, the guide ends there instead, and the route starts there. A
    turn of 46 to 90 degrees that the route then makes at the guide end gets
    a chamfer, cut back the same length on both sides, as long as it keeps
    its clearance. Route copper that `keep` accepts (input copper) or that is
    immutable (kicad_parser.is_immutable_copper) is left alone. Returns
    (segments of `pcb` to remove, tracks to add as kicad_writer dicts, {net:
    NetCopper with the ends moved}, how many steps went, how many corners
    were chamfered)."""
    from geometry_utils import point_to_segment_distance
    from check_drc import segment_to_pad_copper_distance
    from pcb_modification import _connector_clear
    from kicad_parser import is_immutable_copper
    from types import SimpleNamespace
    net_clearances = net_clearances or {}
    name_to_id = {n.name: nid for nid, n in pcb.nets.items()}
    rm, add, moved = [], [], {}
    n_back = n_cham = 0
    tol = 2e-3
    view = _BoardView(pcb)      # a pour is refilled around the chamfer

    def at(s, p):
        return (math.hypot(s.start_x - p[0], s.start_y - p[1]) < tol,
                math.hypot(s.end_x - p[0], s.end_y - p[1]) < tol)

    def far_end(s, p):
        a, _b = at(s, p)
        return (s.end_x, s.end_y) if a else (s.start_x, s.start_y)

    for net, nc in lay.copper.items():
        nid, rule = name_to_id.get(net), lay.rules[net]
        if nid is None or not nc.segments:
            continue
        segs = [s for s in pcb.segments if s.net_id == nid]
        vias = [v for v in pcb.vias if v.net_id == nid]
        pads = [p for fp in pcb.footprints.values() for p in fp.pads if p.net_id == nid]
        clr = net_clearances.get(nid, rule.clearance)
        new = list(nc.segments)

        def take(s):
            """Take s off the board: a piece added here leaves `add`."""
            if getattr(s, 'pending', None) is not None:
                add[:] = [a for a in add if a is not s.pending]
            else:
                rm.append(s)
            segs[:] = [o for o in segs if o is not s]

        def put(a, b, width, layer):
            d = {'start': a, 'end': b, 'width': width, 'layer': layer, 'net_id': nid}
            add.append(d)
            segs.append(SimpleNamespace(start_x=a[0], start_y=a[1], end_x=b[0], end_y=b[1],
                                        width=width, layer=layer, net_id=nid, pending=d))

        for which in ('start', 'end'):
            idx = 0 if which == 'start' else len(new) - 1
            x1, y1, x2, y2, layer = new[idx]
            if which == 'start':   # walk the end segment from inside to its end
                x1, y1, x2, y2 = x2, y2, x1, y1
            inner, end = (x1, y1), (x2, y2)
            L = math.dist(inner, end)
            if L < 4 * tol:
                continue
            u = ((x2 - x1) / L, (y2 - y1) / L)
            g = next((s for s in segs if s.layer == layer and not keep(s) and (
                (at(s, inner)[0] and at(s, end)[1]) or (at(s, inner)[1] and at(s, end)[0]))),
                None)
            if g is None:
                continue
            others = [s for s in segs if s is not g and s.layer == layer]

            def plain(p):
                """No via or pad at p: the corner there is the track's own."""
                return not any(math.hypot(v.x - p[0], v.y - p[1]) < v.size / 2 + tol
                               for v in vias) and not any(
                    (layer in pd.layers or any('*' in l for l in pd.layers))
                    and segment_to_pad_copper_distance(p[0], p[1], p[0], p[1], pd)
                    <= rule.width / 2 + tol for pd in pads)

            vtx, r2, gone = end, None, []
            at_end = [s for s in others if any(at(s, end))]
            if len(at_end) == 1 and plain(end):
                q = far_end(at_end[0], end)
                d = (q[0] - x1) * u[0] + (q[1] - y1) * u[1]
                side = abs((q[0] - x1) * u[1] - (q[1] - y1) * u[0])
                # q level with the guide copper: the new copper stays inside the old
                if side <= g.width / 2 and math.dist(q, end) <= 0.15 and 2 * tol < d <= L:
                    at_q = [s for s in others if s is not at_end[0] and any(at(s, q))]
                    p = (x1 + u[0] * d, y1 + u[1] * d)        # level with q, on the guide
                    if len(at_q) == 1 and plain(q):
                        o = far_end(at_q[0], q)
                        Lo = math.dist(q, o)
                        # the route may start at p only along its own line
                        if Lo > 4 * tol and abs((p[0] - q[0]) * (o[1] - q[1])
                                                - (p[1] - q[1]) * (o[0] - q[0])) / Lo < tol:
                            gone = [at_end[0]]
                            vtx = p
                            r2 = (at_q[0], q)
                if r2 is None:
                    r2 = (at_end[0], end)
            if r2 is None:
                continue
            rs, rfrom = r2
            if any(keep(s) or is_immutable_copper(s) for s in [rs] + gone):
                continue
            rto = far_end(rs, rfrom)
            Lr = math.dist(vtx, rto)
            Lg = math.dist(inner, vtx)
            if Lr < 4 * tol:
                continue
            v = ((rto[0] - vtx[0]) / Lr, (rto[1] - vtx[1]) / Lr)
            turn = math.degrees(math.acos(max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1]))))
            a_pt, b_pt, did = vtx, vtx, False
            if CHAMFER_TURN_DEG < turn <= 91.0:
                c = min(0.5, 0.45 * Lg, 0.45 * Lr)
                while c >= 0.05:
                    a_pt = (vtx[0] - u[0] * c, vtx[1] - u[1] * c)
                    b_pt = (vtx[0] + v[0] * c, vtx[1] + v[1] * c)
                    if _connector_clear(a_pt[0], a_pt[1], b_pt[0], b_pt[1], rule.width,
                                        layer, nid, view, clr, net_clearances):
                        did = True
                        break
                    c -= 0.05
                if not did:
                    a_pt = b_pt = vtx
            if not gone and not did:
                continue
            n_back += bool(gone)
            n_cham += did
            for s in [g, rs] + gone:
                take(s)
            piece = (inner + a_pt) if which == 'end' else (a_pt + inner)
            put(piece[:2], piece[2:], g.width, layer)
            if did:
                put(a_pt, b_pt, rule.width, layer)
            put(b_pt, rto, rs.width, layer)
            new[idx] = piece + (layer,)
        if new != list(nc.segments):
            moved[net] = NetCopper(new, list(nc.vias))
    return rm, add, moved, n_back, n_cham


def staged_path_for(output_file: str, input_file: str) -> str:
    """Where the staged board goes: beside the output, else beside the input."""
    base = output_file if output_file else input_file
    stem = base[:-len('.kicad_pcb')] if base.endswith('.kicad_pcb') else os.path.splitext(base)[0]
    return stem + '.guide-plan-in.kicad_pcb'
