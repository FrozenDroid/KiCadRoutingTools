#!/usr/bin/env python3
"""GridRouter `diagonal_cost` and the smoother's matching pricing.

  - OFF: diagonal_cost=0 routes a (40, 40) offset as one diagonal, as before.
  - ON: diagonal_cost=100 routes it along the axes, in open board and inside a
    uniform proximity field. The field case is the one a per-step penalty
    missed: proximity is charged per step, so a diagonal crossed 1.414 cells of
    length for one cell's cost.
  - CORNERS: with diagonal_cost=100, a diagonal still beats an axis path that
    needs a corner every step.
  - SMOOTHER: _diag_weighted_len prices a 45-degree leg by the surcharge unless
    it is no longer than the chamfer, and _axis_bends offers both axis L-elbows.
    End to end, a square corner gets a chamfer (a shorter one where the full
    cut does not clear, and also where the corner touches a pad), and a
    45-degree staircase becomes axis runs.

    python3 tests/test_diagonal_cost.py        # needs the built grid_router
"""
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "rust_router"))
sys.path.insert(0, os.path.join(ROOT, "py_router"))
import grid_router  # noqa: E402


def _route(diagonal_cost, src, tgt, field=0, wall=()):
    obs = grid_router.GridObstacleMap(1)
    for gx, gy in wall:
        obs.add_blocked_cell(gx, gy, 0)
    if field:
        for gx in range(-10, 60):
            for gy in range(-10, 60):
                obs.set_stub_proximity(gx, gy, field)
    r = grid_router.GridRouter(via_cost=500, h_weight=1.0, turn_cost=1000,
                               diagonal_cost=diagonal_cost)
    path, _iters, _stats = r.route_multi(obs, [src], [tgt], 2_000_000, False, 0,
                                         None, None, 0, 0)
    assert path, f"no path for diagonal_cost={diagonal_cost}"
    return path


def _diagonal_steps(path):
    return sum(1 for a, b in zip(path, path[1:])
               if a[0] != b[0] and a[1] != b[1])


def test_off_routes_the_diagonal():
    path = _route(0, (0, 0, 0), (40, 40, 0))
    assert _diagonal_steps(path) == 40


def test_on_routes_along_the_axes():
    assert _diagonal_steps(_route(100, (0, 0, 0), (40, 40, 0))) == 0


def test_on_routes_along_the_axes_in_a_proximity_field():
    # Without per-length pricing, a field of 3000 per cell makes the diagonal
    # (40 steps) far cheaper than the L (80 steps) even under the surcharge.
    assert _diagonal_steps(_route(0, (0, 0, 0), (40, 40, 0), field=3000)) == 40
    assert _diagonal_steps(_route(100, (0, 0, 0), (40, 40, 0), field=3000)) == 0


def test_on_keeps_a_diagonal_where_axis_runs_need_many_corners():
    # Open cells only in a band |x - y| <= 1: the axis path is a staircase of
    # 79 corners, which costs more in turns than the surcharge on 40 diagonals.
    wall = [(x, y) for x in range(-100, 140) for y in range(-100, 140)
            if abs(x - y) > 1]
    path = _route(100, (0, 0, 0), (40, 40, 0), wall=wall)
    assert _diagonal_steps(path) >= 30


def test_smoother_prices_diagonals_like_the_router():
    from pcb_modification import _axis_bends, _diag_weighted_len
    d = math.sqrt(2.0)
    assert math.isclose(_diag_weighted_len((0, 0), (1, 1), 0.0, 0.0), d)
    assert math.isclose(_diag_weighted_len((0, 0), (1, 1), 1.0, 0.0), 2 * d)
    assert math.isclose(_diag_weighted_len((0, 0), (1, 1), 1.0, 1.5), d)   # a chamfer
    assert math.isclose(_diag_weighted_len((0, 0), (3, 0), 1.0, 0.0), 3.0)  # axis leg
    assert sorted(_axis_bends((0, 0), (3, 1))) == [[(0, 1)], [(3, 0)]]
    assert sorted(_axis_bends((0, 0), (2, 2))) == [[(0, 2)], [(2, 0)]]
    assert _axis_bends((0, 0), (2, 0)) == []



# --- the smoother with --diagonal-cost on, end to end -----------------------

W = 0.15


def _smooth(points, extra_pads=(), corner_pad=None, corner_pad_size=0.3,
            diagonal_cost=100, other_layer=()):
    from kicad_parser import Pad, Net, PCBData, BoardInfo, Segment
    from pcb_modification import smooth_octolinear_chains
    from routing_config import GridRouteConfig

    def pad(ref, x, y, net, sx=0.5, sy=0.5):
        return Pad(component_ref=ref, pad_number='1', global_x=x, global_y=y,
                   local_x=0.0, local_y=0.0, size_x=sx, size_y=sy, shape='rect',
                   layers=['F.Cu'], net_id=net, net_name='/SIG' if net == 1 else '/OTHER',
                   drill=0)
    pads = {1: [pad('U1', *points[0], 1), pad('U2', *points[-1], 1)], 2: []}
    if corner_pad:
        pads[1].append(pad('U3', *corner_pad, 1, corner_pad_size, corner_pad_size))
    for x, y in extra_pads:
        pads[2].append(pad('X', x, y, 2, 0.2, 0.2))
    segs = [Segment(start_x=a[0], start_y=a[1], end_x=b[0], end_y=b[1],
                    width=W, layer='F.Cu', net_id=1)
            for a, b in zip(points, points[1:])]
    segs += [Segment(start_x=a[0], start_y=a[1], end_x=b[0], end_y=b[1],
                     width=W, layer='B.Cu', net_id=1) for a, b in other_layer]
    pcb = PCBData(footprints={}, nets={1: Net(1, '/SIG'), 2: Net(2, '/OTHER')},
                  segments=segs, vias=[],
                  board_info=BoardInfo(layers={}, copper_layers=['F.Cu', 'B.Cu'],
                                       board_bounds=(0.0, 0.0, 200.0, 200.0)),
                  pads_by_net=pads)
    cfg = GridRouteConfig(diagonal_cost=diagonal_cost, diagonal_chamfer=0.5,
                          track_width=W, clearance=0.1, grid_step=0.05)
    smooth_octolinear_chains([], pcb, clearance=0.1, config=cfg)
    return [s for s in pcb.segments if s.net_id == 1 and s.layer == 'F.Cu'], pads


def _corners_le_90(segs):
    ends = {}
    for s in segs:
        for p, q in (((s.start_x, s.start_y), (s.end_x, s.end_y)),
                     ((s.end_x, s.end_y), (s.start_x, s.start_y))):
            ends.setdefault((round(p[0], 4), round(p[1], 4)), []).append(
                (q[0] - p[0], q[1] - p[1]))
    n = 0
    for d in ends.values():
        if len(d) == 2:
            (ax, ay), (bx, by) = d
            if ax * bx + ay * by >= -1e-9:
                n += 1
    return n


def _diag_len(segs):
    return sum(math.hypot(s.end_x - s.start_x, s.end_y - s.start_y) for s in segs
               if abs(s.end_x - s.start_x) > 1e-6 and abs(s.end_y - s.start_y) > 1e-6)


def test_smoother_chamfers_a_square_corner():
    segs, _ = _smooth([(10.0, 10.0), (15.0, 10.0), (15.0, 15.0)])
    assert _corners_le_90(segs) == 0
    assert math.isclose(_diag_len(segs), 0.5 * math.sqrt(2.0), abs_tol=1e-6)


def test_smoother_turns_a_45_degree_staircase_into_axis_runs():
    stair = [(10.0, 10.0)]
    for _ in range(8):
        x, y = stair[-1]
        stair += [(x + 0.5, y), (x + 0.5, y + 0.5)]
    segs, _ = _smooth(stair)
    assert _corners_le_90(segs) == 0
    assert _diag_len(segs) < 1.0          # one chamfer, not a 5.7 mm diagonal


def test_smoother_shortens_a_chamfer_that_does_not_fit():
    # A foreign pad inside the corner leaves room for a short chamfer only.
    segs, _ = _smooth([(10.0, 10.0), (15.0, 10.0), (15.0, 15.0)],
                      extra_pads=[(14.55, 10.45)])
    assert _corners_le_90(segs) == 0
    assert 0.0 < _diag_len(segs) < 0.5 * math.sqrt(2.0) - 1e-6


def test_smoother_chamfers_a_corner_on_a_pad_and_keeps_the_pad():
    from check_drc import segment_to_pad_copper_distance
    # Pads down to 0.22 mm get a chamfer that still overlaps them; a 0.2 mm
    # pad is too small for any cut down to the 2-track-width floor, so its
    # corner stays and so does the contact.
    for size in (0.20, 0.22, 0.24, 0.26, 0.27, 0.28, 0.30):
        segs, pads = _smooth([(10.0, 10.0), (15.0, 10.0), (15.0, 15.0)],
                             corner_pad=(15.0, 10.0), corner_pad_size=size)
        u3 = [p for p in pads[1] if p.component_ref == 'U3'][0]
        assert _corners_le_90(segs) == (1 if size < 0.21 else 0), size
        assert min(segment_to_pad_copper_distance(s.start_x, s.start_y, s.end_x, s.end_y, u3)
                   for s in segs) < W / 2.0, size


def test_smoother_chamfers_a_corner_where_another_layer_ends():
    segs, _ = _smooth([(10.0, 10.0), (15.0, 10.0), (15.0, 15.0)],
                      other_layer=[((15.0, 10.0), (15.0, 8.0))])
    assert _corners_le_90(segs) == 0


def test_smoother_leaves_the_corner_with_the_option_off():
    corner = [(10.0, 10.0), (15.0, 10.0), (15.0, 15.0)]
    segs, _ = _smooth(corner, corner_pad=(15.0, 10.0), diagonal_cost=0)
    assert sorted((s.start_x, s.start_y, s.end_x, s.end_y) for s in segs) == \
        sorted([(10.0, 10.0, 15.0, 10.0), (15.0, 10.0, 15.0, 15.0)])

if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"PASS {name}")
