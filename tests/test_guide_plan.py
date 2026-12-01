#!/usr/bin/env python3
"""--guide-plan: a JSON routing plan laid as guide copper before routing.

  - PLAN FILE: the documented shape loads; a malformed plan names its problem.
  - GEOMETRY: the nets of a guide run side by side in the listed order at
    the guide's pitch, by default track width plus clearance (a smaller
    pitch is refused), chamfer each corner sharper than 45 degrees
    together, and at a layer change fan out at 45 degrees or less to a row of
    vias at via pitch. No two nets come within clearance of each other, for
    bundles of two to four nets. A layer change on a corner, a reversal and
    a corner too tight for the bundle are refused; a guide of one net may
    change layer on a corner, with its via there.
  - HOLD: guide copper stays held after the writer's 6-decimal round trip.
  - CLEARANCE: guide copper over another net's pad, or past the board edge,
    is not laid; the report gives the place.
  - AFTER THE ROUTE: guide copper the route leaves unused at an end is cut
    back to where the route meets it; route copper that led only to the
    part cut away is cut back too. A route that reaches a guide end from a
    grid point is joined to it as one track, its right angle chamfered.
  - END TO END (integration): route.py lays a two-net guide with a layer
    change on kicad_files/flat_hierarchy, both nets follow it and connect,
    and the --json-out document reports it; a guide over another net's pad
    is reported blocked and its net routes without it; a guide off the route
    is taken out; a guide that leaves its nets open on a small board is
    dropped by a second route, which ships; a guide along its net's own
    input track is followed, and the track ships as it was.

    python3 tests/test_guide_plan.py          # needs the built grid_router
"""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

try:
    import pytest
except ImportError:       # run_all.py runs this file as a script
    print("SKIP: pytest is not installed")
    sys.exit(77)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "rust_router"))
sys.path.insert(0, os.path.join(ROOT, "py_router"))
from geometry_utils import segment_to_segment_distance  # noqa: E402
from guide_plan import (GuideGeometryError, GuidePlanError, NetRule,  # noqa: E402
                        check_followed, dead_route_ends, guide_copper, lay_guides,
                        parse_guide_plan, tidy_guide_ends, trim_loose_ends,
                        LayResult, NetCopper)
from kicad_parser import (Segment, hold_copper, is_immutable_copper,  # noqa: E402
                          parse_kicad_pcb)

BOARD = os.path.join(ROOT, "kicad_files", "flat_hierarchy.kicad_pcb")
RULE = NetRule(width=0.25, clearance=0.2, via_size=0.6, via_drill=0.3)


def _guide(nets, stretches, name="g"):
    return parse_guide_plan({"guides": [{"name": name, "nets": nets,
                                         "stretches": stretches}]})[0]


# --- plan file ---------------------------------------------------------------

def test_plan_loads():
    g = _guide(["A", "B"], [{"layer": "B.Cu", "points": [[0, 0], [5, 0]]},
                            {"layer": "F.Cu", "points": [[5, 0], [9, 0]]}])
    assert g.nets == ["A", "B"]
    assert [s.layer for s in g.stretches] == ["B.Cu", "F.Cu"]


@pytest.mark.parametrize("doc, why", [
    ({}, '"guides" list'),
    ({"guides": [{"nets": ["A"], "stretches": [{"layer": "F.Cu", "points": [[0, 0]]}]}]},
     "at least two points"),
    ({"guides": [{"nets": ["A"], "stretches": [{"layer": "User.1",
                                                "points": [[0, 0], [1, 0]]}]}]},
     "copper layer"),
    ({"guides": [{"nets": ["A"], "stretches": [{"layer": "F.Cu",
                                                "points": [[0, 0], [1, "x"]]}]}]},
     "[x, y]"),
    ({"guides": [{"name": "a", "nets": ["A"],
                  "stretches": [{"layer": "F.Cu", "points": [[0, 0], [1, 0]]}]},
                 {"name": "b", "nets": ["A"],
                  "stretches": [{"layer": "F.Cu", "points": [[0, 2], [1, 2]]}]}]},
     "already in guide"),
    ({"guides": [{"nets": ["A", "B"], "pitch": -0.4,
                  "stretches": [{"layer": "F.Cu", "points": [[0, 0], [1, 0]]}]}]},
     '"pitch"'),
])
def test_malformed_plan_says_why(doc, why):
    with pytest.raises(GuidePlanError) as e:
        parse_guide_plan(doc)
    assert why in str(e.value)


# --- geometry ----------------------------------------------------------------

def _min_gap(a, b, ra=RULE, rb=RULE):
    """Edge-to-edge distance between two nets' copper (tracks and vias)."""
    pieces = []
    for nc, r in ((a, ra), (b, rb)):
        p = [(s[0], s[1], s[2], s[3], s[4], r.width / 2) for s in nc.segments]
        p += [(x, y, x, y, '*', r.via_size / 2) for (x, y) in nc.vias]
        pieces.append(p)
    best = float('inf')
    for (x1, y1, x2, y2, l1, r1) in pieces[0]:
        for (u1, v1, u2, v2, l2, r2) in pieces[1]:
            if l1 != l2 and '*' not in (l1, l2):
                continue
            best = min(best, segment_to_segment_distance(x1, y1, x2, y2, u1, v1, u2, v2) - r1 - r2)
    return best


def test_nets_run_side_by_side_in_order():
    # walking east, the left side is north (-y): A north of B
    g = _guide(["A", "B"], [{"layer": "F.Cu", "points": [[0, 0], [10, 0]]}])
    c = guide_copper(g, {"A": RULE, "B": RULE})
    (ax1, ay1, ax2, ay2, _), = c["A"].segments
    (bx1, by1, bx2, by2, _), = c["B"].segments
    assert ay1 == ay2 < 0 < by1 == by2
    assert by1 - ay1 == pytest.approx(0.45, abs=0.002)   # 0.25 + 0.2
    assert _min_gap(c["A"], c["B"]) >= RULE.clearance


def test_pitch_sets_the_spacing_and_a_pitch_below_the_minimum_is_refused():
    stretch = [{"layer": "F.Cu", "points": [[0, 0], [10, 0]]}]
    g = parse_guide_plan({"guides": [{"nets": ["A", "B"], "pitch": 0.7,
                                      "stretches": stretch}]})[0]
    c = guide_copper(g, {"A": RULE, "B": RULE})
    assert c["B"].segments[0][1] - c["A"].segments[0][1] == pytest.approx(0.7)
    g = parse_guide_plan({"guides": [{"nets": ["A", "B"], "pitch": 0.4,
                                      "stretches": stretch}]})[0]
    with pytest.raises(GuideGeometryError, match="below the smallest legal pitch"):
        guide_copper(g, {"A": RULE, "B": RULE})      # 0.25 + 0.2 = 0.45


def test_square_corner_is_chamfered_on_every_net():
    g = _guide(["A", "B", "C"], [{"layer": "F.Cu", "points": [[0, 0], [10, 0], [10, 10]]}])
    c = guide_copper(g, {n: RULE for n in "ABC"})
    for nc in c.values():
        for s, t in zip(nc.segments, nc.segments[1:]):
            d1 = (s[2] - s[0], s[3] - s[1])
            d2 = (t[2] - t[0], t[3] - t[1])
            cos = (d1[0] * d2[0] + d1[1] * d2[1]) / (math.hypot(*d1) * math.hypot(*d2))
            assert cos > math.cos(math.radians(46))      # no turn sharper than 45
    assert _min_gap(c["A"], c["B"]) >= RULE.clearance
    assert _min_gap(c["B"], c["C"]) >= RULE.clearance


def test_layer_change_fans_out_to_a_via_row():
    g = _guide(["A", "B"], [{"layer": "B.Cu", "points": [[0, 0], [5, 0]]},
                            {"layer": "F.Cu", "points": [[10, 0]]}])
    c = guide_copper(g, {"A": RULE, "B": RULE})
    (va,), (vb,) = c["A"].vias, c["B"].vias
    assert va[0] == pytest.approx(5) and vb[0] == pytest.approx(5)
    assert math.dist(va, vb) >= RULE.via_size + RULE.clearance
    for nc in c.values():
        layers = [s[4] for s in nc.segments]
        assert layers == sorted(layers, key=["B.Cu", "F.Cu"].index)   # B.Cu, then F.Cu
        for s in nc.segments:
            dx, dy = abs(s[2] - s[0]), abs(s[3] - s[1])
            assert dy <= dx + 1e-9                                 # fan-out at <= 45
    assert _min_gap(c["A"], c["B"]) >= RULE.clearance


@pytest.mark.parametrize("n", [3, 4])
def test_layer_change_keeps_every_net_clear_in_a_wide_bundle(n):
    nets = "ABCD"[:n]
    g = _guide(list(nets), [{"layer": "B.Cu", "points": [[0, 0], [6, 0]]},
                            {"layer": "F.Cu", "points": [[12, 0]]}])
    c = guide_copper(g, {k: RULE for k in nets})
    for i, a in enumerate(nets):
        for b in nets[i + 1:]:
            assert _min_gap(c[a], c[b]) >= RULE.clearance, (a, b)


def test_layer_change_keeps_two_nets_of_different_sizes_clear():
    wide = NetRule(width=0.3, clearance=0.15, via_size=0.4, via_drill=0.2)
    big_via = NetRule(width=0.1, clearance=0.15, via_size=0.8, via_drill=0.4)
    g = _guide(["A", "B"], [{"layer": "B.Cu", "points": [[0, 0], [6, 0]]},
                            {"layer": "F.Cu", "points": [[12, 0]]}])
    c = guide_copper(g, {"A": wide, "B": big_via})
    assert _min_gap(c["A"], c["B"], wide, big_via) >= 0.15


@pytest.mark.parametrize("stretches, why", [
    ([{"layer": "B.Cu", "points": [[0, 0], [6, 0]]},
      {"layer": "F.Cu", "points": [[6, 6]]}], "sits on a corner"),
    ([{"layer": "F.Cu", "points": [[0, 0], [5, 0], [2, 0]]}], "turns back"),
    ([{"layer": "F.Cu", "points": [[0, 0], [5, 0], [5, 0.3], [10, 0.3]]}], "too tight"),
])
def test_guide_that_cannot_carry_its_nets_is_refused(stretches, why):
    g = _guide(list("ABCD"), stretches)
    with pytest.raises(GuideGeometryError, match=why):
        guide_copper(g, {k: RULE for k in "ABCD"})


@pytest.fixture
def no_holds_left_behind():
    import kicad_parser
    saved = set(kicad_parser._HELD_COPPER_KEYS)
    yield
    kicad_parser._HELD_COPPER_KEYS.clear()
    kicad_parser._HELD_COPPER_KEYS.update(saved)


def test_held_copper_stays_held_after_the_writers_round_trip(no_holds_left_behind):
    s = Segment(start_x=1.00005, start_y=2.0000149999, end_x=3.0, end_y=4.0,
                width=0.25, layer="F.Cu", net_id=1)
    hold_copper([s])
    again = Segment(start_x=float(f"{s.start_x:.6f}"), start_y=float(f"{s.start_y:.6f}"),
                    end_x=3.0, end_y=4.0, width=0.25, layer="F.Cu", net_id=1)
    assert is_immutable_copper(again)
    assert not is_immutable_copper(Segment(start_x=1.0, start_y=2.0, end_x=3.0, end_y=4.0,
                                           width=0.25, layer="F.Cu", net_id=1))


def test_single_net_guide_changes_layer_on_a_corner():
    g = _guide(["A"], [{"layer": "B.Cu", "points": [[0, 0], [5, 0]]},
                       {"layer": "F.Cu", "points": [[5, 5]]}])
    nc = guide_copper(g, {"A": RULE})["A"]
    assert nc.vias == [(5.0, 0.0)]
    assert nc.segments == [(0.0, 0.0, 5.0, 0.0, "B.Cu"), (5.0, 0.0, 5.0, 5.0, "F.Cu")]


def test_layer_change_without_room_is_refused():
    g = _guide(["A", "B"], [{"layer": "B.Cu", "points": [[0, 0], [0.2, 0]]},
                            {"layer": "F.Cu", "points": [[5, 0]]}])
    with pytest.raises(GuideGeometryError, match="straight run"):
        guide_copper(g, {"A": RULE, "B": RULE})


# --- clearance against the board ---------------------------------------------

def _lay(stretches, nets, run_nets=None):
    pcb = parse_kicad_pcb(BOARD)
    g = _guide(nets, stretches)
    return lay_guides([g], pcb, run_nets=set(run_nets or nets),
                      routing_layers=["F.Cu", "B.Cu"], rule_of=lambda n: RULE,
                      edge_clearance=0.5, hole_to_hole=0.25)


def test_guide_over_a_foreign_pad_is_blocked():
    # (149.22, 83.82) is R19.1, a through-hole pad of Net-(D11-A)
    lay = _lay([{"layer": "B.Cu", "points": [[147.0, 83.82], [151.0, 83.82]]}],
               ["Net-(D8-A)"])
    (row,) = lay.rows
    assert row["status"] == "blocked" and "R19" in row["detail"] and "at" in row
    assert not lay.copper


def test_guide_past_the_board_edge_is_blocked():
    lay = _lay([{"layer": "B.Cu", "points": [[60.0, 50.0], [80.0, 50.0]]}], ["Net-(D8-A)"])
    assert lay.rows[0]["status"] == "blocked"
    assert "board edge" in lay.rows[0]["detail"]


def test_net_outside_the_run_is_not_laid():
    lay = _lay([{"layer": "B.Cu", "points": [[153.0, 82.5], [151.0, 82.5]]}],
               ["Net-(D8-A)"], run_nets=["Net-(D9-A)"])
    assert lay.rows[0]["status"] == "not_routed"


def _wall_lay(tmp, plans, extra="", snpc=0.0):
    """lay_guides on _wall_board at 0.15 mm track and clearance and a 0.6 mm
    via; `plans` are guides as the plan file has them."""
    board = os.path.join(tmp, "b.kicad_pcb")
    _wall_board(board, extra=extra)
    pcb = parse_kicad_pcb(board)
    guides = parse_guide_plan({"guides": [dict(name=str(i), **g) for i, g in enumerate(plans)]})
    rule = NetRule(width=0.15, clearance=0.15, via_size=0.6, via_drill=0.3)
    return lay_guides(guides, pcb, run_nets={"A", "B"}, routing_layers=["F.Cu", "B.Cu"],
                      rule_of=lambda n: rule, edge_clearance=0.5, hole_to_hole=0.25,
                      same_net_pad_clearance=snpc)


def _b_track(x1, y1, x2, y2, layer="F.Cu"):
    return (f' (segment (start {x1} {y1}) (end {x2} {y2}) (width 0.15) (layer "{layer}") '
            f'(net 2) (uuid "00000000-0000-0000-0000-00000000b{int(x1 * 100):03d}"))\n')


@pytest.mark.parametrize("x, status", [(8.35, "laid"), (8.349, "blocked")])
def test_guide_at_exactly_the_minimum_spacing_is_laid(x, status):
    # B's track at x = 8.05 and A's guide 0.30 mm away, centre to centre:
    # 0.075 + 0.15 + 0.075, which KiCad's DRC accepts; 1 um closer it is not
    with tempfile.TemporaryDirectory() as tmp:
        lay = _wall_lay(tmp, [{"nets": ["A"], "stretches": [
            {"layer": "F.Cu", "points": [[x, 3.5], [x, 8.5]]}]}],
            extra=_b_track(8.05, 3.0, 8.05, 9.0))
    assert lay.rows[0]["status"] == status, lay.rows


# A's guide comes up from y = 6 on B.Cu and changes to F.Cu at (5, 2.3),
# inside A's own 1 x 1 mm SMD pad at (5, 2)
_VIA_IN_PAD = {"nets": ["A"], "stretches": [{"layer": "B.Cu", "points": [[5, 6], [5, 2.3]]},
                                            {"layer": "F.Cu", "points": [[5, 1.0]]}]}


def test_guide_via_keeps_the_same_net_pad_clearance():
    with tempfile.TemporaryDirectory() as tmp:
        lay = _wall_lay(tmp, [_VIA_IN_PAD], snpc=0.001)
    (row,) = lay.rows
    assert row["status"] == "laid", row
    ((x, y),) = lay.copper["A"].vias
    assert x == pytest.approx(5.0) and y == pytest.approx(2.825)   # pad edge 2.5 + 0.3 + 0.001
    assert "the layer change at (5, 2.3) moved 0.525 mm" in row["detail"]
    # the move stays in the report when the grade after the route rewrites it
    graded = check_followed(SimpleNamespace(nets={}), LayResult(
        [dict(row, status="dropped", detail="routed without it")], {}, {}))
    assert graded[0]["detail"] == "routed without it; " + row["moved"]


def test_guide_via_in_its_own_pad_stays_without_a_same_net_pad_clearance():
    with tempfile.TemporaryDirectory() as tmp:
        lay = _wall_lay(tmp, [_VIA_IN_PAD])
    assert lay.rows[0]["status"] == "laid" and "moved" not in lay.rows[0]["detail"]
    assert lay.copper["A"].vias == [(5.0, 2.3)]


def test_guide_via_with_no_room_to_leave_its_own_pad_is_blocked():
    # the straight piece ends 0.4 mm from the layer change on both sides
    with tempfile.TemporaryDirectory() as tmp:
        lay = _wall_lay(tmp, [{"nets": ["A"], "stretches": [
            {"layer": "B.Cu", "points": [[5, 2.6], [5, 2.2]]},
            {"layer": "F.Cu", "points": [[5, 1.8]]}]}], snpc=0.001)
    (row,) = lay.rows
    assert row["status"] == "blocked" and "pad PA1.1 of its own net" in row["detail"], row
    assert "moved" not in row["detail"]


def test_layer_change_on_a_corner_does_not_move():
    # the corner at (5, 2.3) is inside A's pad: the via cannot leave it
    with tempfile.TemporaryDirectory() as tmp:
        lay = _wall_lay(tmp, [{"nets": ["A"], "stretches": [
            {"layer": "B.Cu", "points": [[8, 2.3], [5, 2.3]]},
            {"layer": "F.Cu", "points": [[5, 4.0]]}]}], snpc=0.001)
    (row,) = lay.rows
    assert row["status"] == "blocked" and "pad PA1.1 of its own net" in row["detail"], row
    assert "moved" not in row["detail"]


def test_layer_change_on_a_corner_stays_while_a_straight_one_nearby_may_move():
    # the corner at (5, 2.3) is inside A's pad; the layer change 1 mm on,
    # at (5, 3.3), sits on a straight piece and may move, the corner may not
    with tempfile.TemporaryDirectory() as tmp:
        lay = _wall_lay(tmp, [{"nets": ["A"], "stretches": [
            {"layer": "B.Cu", "points": [[8, 2.3], [5, 2.3]]},
            {"layer": "F.Cu", "points": [[5, 3.3]]},
            {"layer": "B.Cu", "points": [[5, 4.5]]}]}], snpc=0.001)
    (row,) = lay.rows
    assert row["status"] == "blocked" and row["at"] == [5.0, 2.3], row
    assert "pad PA1.1 of its own net" in row["detail"]


def test_layer_change_moves_along_its_straight_piece_off_a_foreign_track():
    # B's B.Cu track ends at (10, 6.3), 0.3 mm below the guide: the via at
    # (10, 6) would sit on it; 0.45 mm on, its pad clears the track's end
    with tempfile.TemporaryDirectory() as tmp:
        lay = _wall_lay(tmp, [{"nets": ["A"], "stretches": [
            {"layer": "F.Cu", "points": [[6, 6], [10, 6]]},
            {"layer": "B.Cu", "points": [[13, 6]]}]}],
            extra=_b_track(10.0, 6.3, 10.0, 9.0, layer="B.Cu"))
    (row,) = lay.rows
    assert row["status"] == "laid", row
    assert lay.copper["A"].vias == [pytest.approx((10.45, 6.0))]
    assert "moved 0.45 mm along the guide to (10.450, 6.000)" in row["detail"]


def test_layer_change_stays_when_the_guide_also_clashes_far_from_it(monkeypatch):
    # as above, and B's F.Cu track also crosses the guide at x = 5, 5 mm
    # before the layer change: no move can lay the guide, so none is tried
    import guide_plan

    def no_slide(*a, **k):
        raise AssertionError("the slide ran")
    monkeypatch.setattr(guide_plan, "_slide_layer_changes", no_slide)
    with tempfile.TemporaryDirectory() as tmp:
        lay = _wall_lay(tmp, [{"nets": ["A"], "stretches": [
            {"layer": "F.Cu", "points": [[3, 6], [10, 6]]},
            {"layer": "B.Cu", "points": [[13, 6]]}]}],
            extra=_b_track(10.0, 6.3, 10.0, 9.0, layer="B.Cu") + _b_track(5.0, 5.0, 5.0, 7.0))
    (row,) = lay.rows
    assert row["status"] == "blocked" and "moved" not in row["detail"], row


# --- after the route ---------------------------------------------------------

def test_unused_guide_end_is_cut_back():
    seg = lambda x1, y1, x2, y2: Segment(start_x=x1, start_y=y1, end_x=x2, end_y=y2,
                                         width=0.25, layer="F.Cu", net_id=1)
    nc = NetCopper(segments=[(0.0, 0.0, 10.0, 0.0, "F.Cu")])
    lay = LayResult(rows=[{"guide": "g", "net": "N", "status": "laid", "detail": ""}],
                    copper={"N": nc}, rules={"N": RULE})
    pcb = SimpleNamespace(nets={1: SimpleNamespace(name="N")}, vias=[], footprints={},
                          segments=[seg(0, 0, 10, 0),          # the guide
                                    seg(4, 5, 4, 0),           # a route meets it at x=4
                                    seg(10, 0, 12, 0)])        # the far end is used
    rm_segs, rm_vias, add, trimmed, left = trim_loose_ends(pcb, lay)
    assert trimmed == {"N": 4.0}
    assert len(rm_segs) == 1 and not rm_vias
    (piece,) = add
    assert piece["start"] == pytest.approx((4.0, 0.0)) and piece["end"] == pytest.approx((10.0, 0.0))
    (kept,) = left["N"].segments
    assert kept[:4] == pytest.approx((4.0, 0.0, 10.0, 0.0)) and kept[4] == "F.Cu"


def test_guide_on_an_input_track_of_its_net_is_graded_followed():
    # the guide copy and the input track share a position key, so `keep`
    # accepts both: the guide piece is still on the board
    seg = lambda: Segment(start_x=0, start_y=0, end_x=10, end_y=0, width=0.25,
                          layer="F.Cu", net_id=1)
    pcb = SimpleNamespace(nets={1: SimpleNamespace(name="N")}, vias=[], footprints={},
                          zones=[SimpleNamespace(net_id=1)], segments=[seg(), seg()])
    lay = LayResult(rows=[{"guide": "g", "net": "N", "status": "laid", "detail": ""}],
                    copper={"N": NetCopper([(0.0, 0.0, 10.0, 0.0, "F.Cu")])}, rules={"N": RULE})
    (row,) = check_followed(pcb, lay, keep=lambda c: True)
    assert row["status"] == "followed", row


def test_route_meets_a_guide_end_as_one_chamfered_track():
    # the guide ends at (2.8, 47.0505), off the 0.05 mm grid; the route comes
    # from the grid point (2.85, 47.05) with a 0.05 mm back-step and turns south
    seg = lambda x1, y1, x2, y2: Segment(start_x=x1, start_y=y1, end_x=x2, end_y=y2,
                                         width=0.15, layer="B.Cu", net_id=1)
    guide, back, down = seg(6, 47.0505, 2.8, 47.0505), seg(2.8, 47.0505, 2.85, 47.05), \
        seg(2.85, 47.05, 2.85, 48.15)
    pcb = SimpleNamespace(nets={1: SimpleNamespace(name="N")}, vias=[], footprints={},
                          pads_by_net={}, zones=[], segments=[guide, back, down])
    lay = LayResult(rows=[], copper={"N": NetCopper([(6, 47.0505, 2.8, 47.0505, "B.Cu")])},
                    rules={"N": NetRule(0.15, 0.15, 0.6, 0.3)})
    rm, add, moved, n_back, n_chamfer = tidy_guide_ends(pcb, lay)
    assert (n_back, n_chamfer) == (1, 1) and {id(s) for s in rm} == {id(guide), id(back), id(down)}
    (g, diag, rest) = add
    assert g["end"] == diag["start"] and diag["end"] == rest["start"]
    dx, dy = diag["end"][0] - diag["start"][0], diag["end"][1] - diag["start"][1]
    assert abs(abs(dx) - abs(dy)) < 1e-6                     # 45 degrees
    assert rest["start"][0] == pytest.approx(2.85) and rest["end"] == (2.85, 48.15)
    assert moved["N"].segments == [(6, 47.0505) + g["end"] + ("B.Cu",)]


def _side_step_board(locked=False):
    # the guide runs north to its end at (7.176, 41.438); the route comes east
    # along the grid line y = 41.45 to (7.2, 41.45) and steps to the end
    seg = lambda x1, y1, x2, y2, **kw: Segment(start_x=x1, start_y=y1, end_x=x2, end_y=y2,
                                               width=0.15, layer="B.Cu", net_id=1, **kw)
    guide = seg(7.176, 44.9, 7.176, 41.438)
    step, east = seg(7.176, 41.438, 7.2, 41.45), seg(9.0, 41.45, 7.2, 41.45, locked=locked)
    pcb = SimpleNamespace(nets={1: SimpleNamespace(name="N")}, vias=[], footprints={},
                          pads_by_net={}, zones=[], segments=[guide, step, east])
    lay = LayResult(rows=[], copper={"N": NetCopper([(7.176, 44.9, 7.176, 41.438, "B.Cu")])},
                    rules={"N": NetRule(0.15, 0.15, 0.6, 0.3)})
    return pcb, lay


def test_route_beside_a_guide_end_is_joined_without_a_jog():
    pcb, lay = _side_step_board()
    rm, add, moved, n_step, n_chamfer = tidy_guide_ends(pcb, lay)
    assert (n_step, n_chamfer) == (1, 1) and len(rm) == 3
    (g, diag, rest) = add
    assert g["start"] == (7.176, 44.9) and g["end"][0] == pytest.approx(7.176)
    assert diag["start"] == g["end"] and diag["end"] == rest["start"]
    assert rest["start"][1] == pytest.approx(41.45) and rest["end"] == (9.0, 41.45)


def test_end_join_leaves_locked_route_copper_alone():
    pcb, lay = _side_step_board(locked=True)
    assert tidy_guide_ends(pcb, lay)[:2] == ([], [])


def test_dead_route_end_is_cut_back_to_a_crossing_track():
    seg = lambda x1, y1, x2, y2: Segment(start_x=x1, start_y=y1, end_x=x2, end_y=y2,
                                         width=0.25, layer="F.Cu", net_id=1)
    across, dead, onward = seg(0, 0, 10, 0), seg(5, 5, 5, -5), seg(5, -5, 9, -5)
    pcb = SimpleNamespace(nets={1: SimpleNamespace(name="N")}, vias=[], footprints={},
                          zones=[], segments=[across, dead, onward])
    rm, rm_vias, short, drop = dead_route_ends(pcb, ["N"], [], [], [],
                                               keep=lambda c: c is not dead)
    assert rm == [dead] and not rm_vias and not drop
    (piece,) = short          # (5, 5) leads nowhere; the track crosses `across` at y=0
    assert piece["start"] == pytest.approx((5.0, 0.0)) and piece["end"] == pytest.approx((5.0, -5.0))


# --- end to end --------------------------------------------------------------

def _route(tmp, plan, nets):
    board = os.path.join(tmp, "b.kicad_pcb")
    shutil.copyfile(BOARD, board)
    pro = BOARD[:-len(".kicad_pcb")] + ".kicad_pro"
    if os.path.isfile(pro):
        shutil.copyfile(pro, os.path.join(tmp, "b.kicad_pro"))
    plan_file = os.path.join(tmp, "plan.json")
    with open(plan_file, "w") as fh:
        json.dump(plan, fh)
    out = os.path.join(tmp, "out.kicad_pcb")
    js = os.path.join(tmp, "out.json")
    cmd = [sys.executable, "py_router/route.py", board, out, "--nets"] + nets + [
        "--track-width", "0.25", "--clearance", "0.2", "--via-size", "0.6",
        "--via-drill", "0.3", "--layers", "F.Cu", "B.Cu",
        "--guide-plan", plan_file, "--json-out", js]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    with open(js) as fh:
        doc = json.load(fh)
    return out, doc, r.stdout


def _wall_board(path, extra=""):
    """20 x 12 mm, nets A and B each with a pad near the top and one near the
    bottom edge, on F.Cu."""
    def fp(ref, x, y, nid, net):
        return (' (footprint "L:P" (layer "F.Cu") (at %s %s)\n'
                '  (property "Reference" "%s" (at 0 -2 0) (layer "F.SilkS") '
                '(effects (font (size 1 1) (thickness 0.15))))\n'
                '  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") '
                '(net %d "%s")))\n' % (x, y, ref, nid, net))
    body = (fp("PA1", 5, 2, 1, "A") + fp("PA2", 5, 10, 1, "A")
            + fp("PB1", 15, 2, 2, "B") + fp("PB2", 15, 10, 2, "B")
            + ' (gr_rect (start 0 0) (end 20 12) (stroke (width 0.1) (type solid)) '
              '(fill none) (layer "Edge.Cuts"))\n' + extra)
    with open(path, "w") as fh:
        fh.write('(kicad_pcb (version 20240108) (generator "pcbnew") '
                 '(general (thickness 1.6))\n (paper "A4")\n'
                 ' (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))\n'
                 ' (setup)\n (net 0 "")\n (net 1 "A")\n (net 2 "B")\n' + body + ')\n')


@pytest.mark.integration
def test_guide_that_leaves_its_nets_open_is_dropped_by_a_second_route():
    # the bundle runs across the whole board on the only routing layer: A's
    # track walls B's top pad off, and B's track A's bottom pad
    with tempfile.TemporaryDirectory() as tmp:
        board, out, js = (os.path.join(tmp, f) for f in ("b.kicad_pcb", "out.kicad_pcb",
                                                         "out.json"))
        _wall_board(board)
        plan = os.path.join(tmp, "plan.json")
        with open(plan, "w") as fh:
            json.dump({"guides": [{"name": "wall", "nets": ["A", "B"], "stretches": [
                {"layer": "F.Cu", "points": [[0.7, 6], [19.3, 6]]}]}]}, fh)
        r = subprocess.run([sys.executable, "py_router/route.py", board, out, "--nets", "A", "B",
                            "--track-width", "0.25", "--clearance", "0.2", "--via-size", "0.6",
                            "--via-drill", "0.3", "--layers", "F.Cu",
                            "--board-edge-clearance", "0.5", "--guide-plan", plan,
                            "--json-out", js], cwd=ROOT, capture_output=True, text=True,
                           timeout=900)
        assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
        with open(js) as fh:
            gp = json.load(fh)["guide_plan"]
        assert {row["status"] for row in gp["first_run"]["nets"]} == {"open"}
        assert gp["first_run"]["retry"]["kept"] and gp["first_run"]["retry"]["open_after"] == []
        assert {row["status"] for row in gp["nets"]} == {"dropped"}
        line = next(l for l in r.stdout.splitlines() if l.startswith("JSON_GUIDE_PLAN: "))
        assert json.loads(line[len("JSON_GUIDE_PLAN: "):]) == gp     # console = --json-out
        assert _connected(out, ["A", "B"])
        assert not [f for f in os.listdir(tmp) if "guide-plan" in f]


@pytest.mark.integration
def test_guide_along_the_nets_own_track_leaves_that_track_as_it_was():
    # A already has a track from its top pad to (5, 4); the guide starts on
    # it and runs on to near the bottom pad, so the route only adds the last
    # step and the guide copper is in use from end to end
    with tempfile.TemporaryDirectory() as tmp:
        board, out, js = (os.path.join(tmp, f) for f in ("b.kicad_pcb", "out.kicad_pcb",
                                                         "out.json"))
        track = ('(segment (start 5 2) (end 5 4) (width 0.25) (layer "F.Cu") (net 1) '
                 '(uuid "00000000-0000-0000-0000-00000000a001"))')
        _wall_board(board, extra=" " + track + "\n")
        plan = os.path.join(tmp, "plan.json")
        with open(plan, "w") as fh:
            json.dump({"guides": [{"name": "on-track", "nets": ["A"], "stretches": [
                {"layer": "F.Cu", "points": [[5, 3], [5, 9]]}]}]}, fh)
        r = subprocess.run([sys.executable, "py_router/route.py", board, out, "--nets", "A",
                            "--track-width", "0.25", "--clearance", "0.2", "--via-size", "0.6",
                            "--via-drill", "0.3", "--layers", "F.Cu", "--keep-input-copper",
                            "--board-edge-clearance", "0.5", "--guide-plan", plan,
                            "--json-out", js], cwd=ROOT, capture_output=True, text=True,
                           timeout=900)
        assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
        with open(js) as fh:
            gp = json.load(fh)["guide_plan"]
        (row,) = gp["nets"]
        assert row["status"] == "followed" and "first_run" not in gp, gp   # no second route
        with open(out) as fh:
            assert track in fh.read()                   # the input track, byte for byte
        assert _connected(out, ["A"])


@pytest.mark.integration
def test_route_keeps_guide_vias_off_the_nets_own_pads():
    # --same-net-pad-clearance reaches the guide: its via leaves A's pad
    with tempfile.TemporaryDirectory() as tmp:
        board, out, js = (os.path.join(tmp, f) for f in ("b.kicad_pcb", "out.kicad_pcb",
                                                         "out.json"))
        _wall_board(board)
        plan = os.path.join(tmp, "plan.json")
        with open(plan, "w") as fh:
            json.dump({"guides": [dict(name="in-pad", **_VIA_IN_PAD)]}, fh)
        r = subprocess.run([sys.executable, "py_router/route.py", board, out, "--nets", "A",
                            "--track-width", "0.15", "--clearance", "0.15", "--via-size", "0.6",
                            "--via-drill", "0.3", "--layers", "F.Cu", "B.Cu",
                            "--board-edge-clearance", "0.5", "--same-net-pad-clearance",
                            "0.001", "--guide-plan", plan, "--json-out", js],
                           cwd=ROOT, capture_output=True, text=True, timeout=900)
        assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
        with open(js) as fh:
            (row,) = json.load(fh)["guide_plan"]["nets"]
        assert "the layer change at (5, 2.3) moved 0.525 mm" in row["detail"], row


def _connected(board, nets):
    r = subprocess.run([sys.executable, "py_router/check_connected.py", board, "--nets"] + nets,
                       cwd=ROOT, capture_output=True, text=True, timeout=300)
    return "ALL NETS FULLY CONNECTED" in (r.stdout + r.stderr)


@pytest.mark.integration
def test_route_follows_a_guide_with_a_layer_change():
    # on the straight run between D8.2 (153.67, 77.47) and R9.2 (149.22, 77.47)
    nets = ["Net-(D8-A)"]
    plan = {"guides": [{"name": "d8", "nets": nets, "stretches": [
        {"layer": "B.Cu", "points": [[152.3, 77.47], [151.3, 77.47]]},
        {"layer": "F.Cu", "points": [[150.3, 77.47]]}]}]}
    with tempfile.TemporaryDirectory() as tmp:
        out, doc, _log = _route(tmp, plan, nets)
        (row,) = doc["guide_plan"]["nets"]
        assert row["status"] == "followed", row
        pcb = parse_kicad_pcb(out)
        nid = next(i for i, n in pcb.nets.items() if n.name == nets[0])
        on_guide = {s.layer for s in pcb.segments if s.net_id == nid
                    and abs(s.start_y - 77.47) < 0.002 and abs(s.end_y - 77.47) < 0.002
                    and min(s.start_x, s.end_x) >= 150.29 and max(s.start_x, s.end_x) <= 152.31}
        assert on_guide == {"B.Cu", "F.Cu"}
        assert any(abs(v.x - 151.3) < 0.002 and abs(v.y - 77.47) < 0.002
                   for v in pcb.vias if v.net_id == nid)
        assert _connected(out, nets)
        assert not [f for f in os.listdir(tmp) if "guide-plan" in f]   # staged files gone


@pytest.mark.integration
def test_guide_off_the_route_is_reported_unused_and_taken_out():
    # a bundle 5 mm south of both nets' straight pad-to-pad runs: the route
    # connects the pads directly, and the guide copper does not ship
    nets = ["Net-(D9-A)", "Net-(D8-A)"]
    plan = {"guides": [{"name": "pair", "nets": nets, "stretches": [
        {"layer": "B.Cu", "points": [[153.0, 82.5], [151.5, 82.5]]},
        {"layer": "F.Cu", "points": [[150.0, 82.5]]}]}]}
    with tempfile.TemporaryDirectory() as tmp:
        out, doc, _log = _route(tmp, plan, nets)
        rows = doc["guide_plan"]["nets"]
        assert {r["status"] for r in rows} == {"unused"}, rows
        pcb = parse_kicad_pcb(out)
        assert not [s for s in pcb.segments if abs(s.start_y - 82.5) < 0.3
                    and abs(s.end_y - 82.5) < 0.3]
        assert dead_route_ends(pcb, nets, [], [], []) == ([], [], [], [])   # nothing dangles
        assert _connected(out, nets)


@pytest.mark.integration
def test_blocked_guide_is_reported_and_its_net_routes_without_it():
    nets = ["Net-(D8-A)"]
    plan = {"guides": [{"name": "over-pad", "nets": nets, "stretches": [
        {"layer": "B.Cu", "points": [[147.0, 83.82], [151.0, 83.82]]}]}]}
    with tempfile.TemporaryDirectory() as tmp:
        out, doc, _log = _route(tmp, plan, nets)
        (row,) = doc["guide_plan"]["nets"]
        assert row["status"] == "blocked" and "R19" in row["detail"]
        assert _connected(out, nets)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
