#!/usr/bin/env python3
"""Under --escalation off a wide net's copper keeps its width except a pad
entry: a narrow piece at most PAD_ENTRY_NECK_MM long with every end within
PAD_ENTRY_NECK_MM of a pad of the net.

  1. close_soft_joints: a via->pad graze bridge on a wide net is no wider
     than the pad or the via and ends just inside the pad; a bridge joins
     the net's narrow piece (board copper included) only while the piece
     stays a pad entry; a soft-joint bridge is laid at the net's width
     where that clears. Other policies and default-width nets: unchanged.
  2. the plane step's cleanup (route_planes._finalize_plane_copper) gets
     the nets' widths, and a plane tap whose via joins narrow copper of its
     net, a via the step merges onto included, is charged against it.
  3. _route_main_connection's neck-down: no neck for an edge with no end
     near a pad, and no narrowed short edge whose path ends far from one.
  4. route.preserve_reconcile_widths keeps a narrower dominant width out of
     the reconciliation's power-width channel.

    python3 tests/test_escalation_off_bridge_width.py
"""
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'py_router'))

import fab_tiers  # noqa: E402
from check_drc import point_to_pad_distance  # noqa: E402
from kicad_parser import BoardInfo, Net, Pad, PCBData, Segment, Via  # noqa: E402
from pcb_modification import close_soft_joints  # noqa: E402
from routing_config import GridRouteConfig  # noqa: E402
from routing_defaults import PAD_ENTRY_NECK_MM  # noqa: E402

WIDE = 1  # a 1 mm class net
SIG = 2   # a foreign signal net


def _cfg(class_width=1.0):
    c = GridRouteConfig(track_width=0.2, clearance=0.1, via_size=0.6, via_drill=0.3,
                        grid_step=0.1, layers=['F.Cu', 'B.Cu'])
    c.net_track_widths = {WIDE: class_width} if class_width else {}
    return c


def _pad(ref, x, y, sx, sy, net=WIDE, layers=('F.Cu',), drill=0.0):
    return Pad(component_ref=ref, pad_number='1', global_x=x, global_y=y,
               local_x=0, local_y=0, size_x=sx, size_y=sy, shape='rect',
               layers=list(layers), net_id=net, net_name='GND', rotation=0.0,
               drill=drill)


def _seg(x1, y1, x2, y2, w, net=WIDE):
    return Segment(start_x=x1, start_y=y1, end_x=x2, end_y=y2, width=w,
                   layer='F.Cu', net_id=net)


def _fence():
    """Two foreign 0.1 mm tracks at y = +-0.45: room for 0.2 mm copper along
    y = 0, none for 1 mm."""
    return [_seg(-3.0, s * 0.45, 3.0, s * 0.45, 0.1, net=SIG) for s in (1, -1)]


def _board(pads, segments=(), via=True):
    return PCBData(footprints={}, nets={WIDE: Net(WIDE, 'GND'), SIG: Net(SIG, 'SIG')},
                   segments=list(segments),
                   vias=[Via(x=0.0, y=0.0, size=0.6, drill=0.3,
                             layers=['F.Cu', 'B.Cu'], net_id=WIDE)] if via else [],
                   board_info=BoardInfo(layers={}, copper_layers=['F.Cu', 'B.Cu']),
                   pads_by_net={WIDE: list(pads)})


def _with_policy(policy, fn):
    prev = fab_tiers.get_escalation_policy()
    fab_tiers.set_escalation_policy(policy)
    try:
        return fn()
    finally:
        fab_tiers.set_escalation_policy(*prev)


def _bridges(pcb, policy, cfg=None):
    def run():
        before = list(pcb.segments)
        close_soft_joints([], pcb, None, cfg or _cfg())
        return [s for s in pcb.segments if s not in before]
    return _with_policy(policy, run)


def _len(s):
    return math.hypot(s.end_x - s.start_x, s.end_y - s.start_y)


def _show(segs):
    return [(round(s.width, 3), round(_len(s), 2)) for s in segs]


# Pads 1.15 mm from the via at the origin, the barrel edge 0.15 mm off each:
# the #470 graze class. A bridge into one is 0.6 mm wide (pad and via) and
# 0.75 mm long, so two fit the 2 mm entry and a third does not.
EAST, WEST = _pad('C1', 1.15, 0.0, 1.4, 0.6), _pad('C2', -1.15, 0.0, 1.4, 0.6)
NORTH, SOUTH = _pad('C3', 0.0, -1.15, 0.6, 1.4), _pad('C4', 0.0, 1.15, 0.6, 1.4)
# A pad whose centre is 2.1 mm from the via, its edge 0.35 mm.
BIG_PAD = _pad('U1', 2.1, 0.0, 3.5, 0.6)


def test_via_pad_bridge_is_a_short_pad_entry():
    new = _bridges(_board([WEST, BIG_PAD]), 'off')
    assert len(new) == 2, _show(new)
    for s in new:
        pad = BIG_PAD if s.end_x > 0 else WEST
        assert abs(s.width - 0.6) < 1e-9, _show(new)
        assert point_to_pad_distance(s.end_x, s.end_y, pad) == 0.0, _show(new)
        assert _len(s) < 0.8, _show(new)          # not to the pad's centre
    assert sum(_len(s) for s in new) <= PAD_ENTRY_NECK_MM + 1e-9, _show(new)


def test_bridges_at_one_via_share_the_pad_entry():
    new = _bridges(_board([EAST, WEST, NORTH, SOUTH]), 'off')
    assert len(new) == 2, _show(new)
    assert sum(_len(s) for s in new) <= PAD_ENTRY_NECK_MM + 1e-9, _show(new)


def test_board_narrow_copper_counts():
    # a 1.5 mm, 0.2 mm neck of the net already ends at the via
    new = _bridges(_board([EAST, WEST], [_seg(0.0, 0.0, 0.0, -1.5, 0.2)]), 'off')
    assert new == [], _show(new)


def _necks(fence):
    """Two 1.5 mm, 0.2 mm necks from pad centres, their free ends 0.1 mm apart: a
    bridge would make a 3.1 mm narrow piece."""
    pads = [_pad('R1', -1.55, 0.0, 0.6, 0.6), _pad('R2', 1.55, 0.0, 0.6, 0.6)]
    segs = [_seg(-1.55, 0.0, -0.05, 0.0, 0.2), _seg(0.05, 0.0, 1.55, 0.0, 0.2)]
    return _board(pads, segs + (_fence() if fence else []), via=False)


def test_joint_bridge_refused_when_the_piece_would_exceed_the_entry():
    new = _bridges(_necks(fence=True), 'off')
    assert new == [], _show(new)


def test_joint_bridge_at_class_width_where_it_fits():
    new = _bridges(_necks(fence=False), 'off')
    assert len(new) == 1 and abs(new[0].width - 1.0) < 1e-9, _show(new)


def test_other_policies_unchanged():
    new = _bridges(_board([WEST, BIG_PAD]), 'fab')
    assert len(new) == 2 and all(abs(s.width - 0.2) < 1e-9 for s in new), _show(new)
    assert {(s.end_x, s.end_y) for s in new} == {(-1.15, 0.0), (2.1, 0.0)}
    new = _bridges(_necks(fence=True), 'fab')
    assert len(new) == 1 and abs(new[0].width - 0.2) < 1e-9, _show(new)


def test_default_width_net_unchanged_under_off():
    new = _bridges(_board([WEST, BIG_PAD]), 'off', _cfg(class_width=None))
    assert len(new) == 2 and all(abs(s.width - 0.2) < 1e-9 for s in new), _show(new)


class _Rules:
    """config.rules with a 1 mm class on WIDE."""
    def track_draw_widths(self, nid, layers):
        return (1.0 if nid == WIDE else 0.2), {}


def test_plane_step_cleanup_reads_the_class_widths():
    import route_planes
    pcb = _board([EAST, WEST, NORTH, SOUTH])
    cfg = _cfg(class_width=None)
    cfg.rules = _Rules()
    kw = {}
    derive = getattr(route_planes, '_exact_net_widths', None)
    if derive is not None:
        widths = _with_policy('off', lambda: derive(cfg, pcb, cfg.layers, 0.2,
                                                    ['GND'], [0.8]))
        assert widths == ({WIDE: 1.0}, {WIDE: 0.8}), widths
        assert _with_policy('fab', lambda: derive(cfg, pcb, cfg.layers, 0.2)) is None
        kw['net_widths'] = ({WIDE: 1.0}, {})
    out = _with_policy('off', lambda: route_planes._finalize_plane_copper(
        [], [], pcb, 0.1, ['F.Cu', 'B.Cu'], 0.2, 0.1, 0.6, 0.3, 0.25, **kw))
    total = sum(math.hypot(s['end'][0] - s['start'][0], s['end'][1] - s['start'][1])
                for s in out if s['width'] < 1.0 - 1e-9)
    assert out and total <= PAD_ENTRY_NECK_MM + 1e-9, \
        [(s['width'], s['end']) for s in out]



def test_create_plane_passes_the_class_widths_on():
    """create_plane on a board whose class gives net A 1 mm: the cleanup gets
    the width under off and none under fab."""
    import contextlib
    import io
    import tempfile
    import route_planes
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'oracle'))
    from constraint_agreement import write_board
    seen = []
    real = route_planes._finalize_plane_copper

    def spy(*a, **k):
        seen.append(k.get('net_widths'))
        return real(*a, **k)

    def run():
        with tempfile.TemporaryDirectory() as td:
            b = os.path.join(td, 'b.kicad_pcb')
            write_board(b, segments=[(5, 10, 15, 10, 0.2, 'F.Cu', 1)],
                        classes=[{'name': 'PWR', 'clearance': 0.2, 'priority': 0,
                                  'track_width': 1.0}],
                        patterns=[('A', 'PWR')])
            with contextlib.redirect_stdout(io.StringIO()):
                route_planes.create_plane(b, os.path.join(td, 'o.kicad_pcb'), ['A'],
                                          ['B.Cu'], dry_run=True,
                                          all_layers=['F.Cu', 'B.Cu'])
    route_planes._finalize_plane_copper = spy
    try:
        _with_policy('off', run)
        _with_policy('fab', run)
    finally:
        route_planes._finalize_plane_copper = real
    assert seen == [({1: 1.0}, {}), None], seen


# --- plane taps that end up on one via ----------------------------------------

def _tap(x0, x1, net=WIDE):
    return [{'start': (x0, 0.0), 'end': (x1, 0.0), 'width': 0.2, 'layer': 'F.Cu',
             'net_id': net}]


# Two 1.2 mm taps from vias 0.3 mm apart, inside hole-to-hole reach, to pads
# on either side: the plane step merges the vias and the taps meet.
TAP_PADS = [_pad('C5', -1.2, 0.0, 0.6, 0.6), _pad('C6', 1.5, 0.0, 0.6, 0.6)]


def _tap_board(taps=()):
    pcb = _board(TAP_PADS, via=False)
    pcb.vias = [Via(x=0.0, y=0.0, size=0.6, drill=0.3, layers=['F.Cu', 'B.Cu'],
                    net_id=WIDE)]
    pcb.segments = [Segment(start_x=s['start'][0], start_y=s['start'][1],
                            end_x=s['end'][0], end_y=s['end'][1], width=s['width'],
                            layer=s['layer'], net_id=s['net_id']) for s in taps]
    return pcb


def test_tap_onto_a_merged_via_refused():
    from route_planes import _bound_tap_neck
    cfg = _cfg()
    cfg.hole_to_hole_clearance = 0.25
    first = _tap(0.0, -1.2)
    alone = _with_policy('off', lambda: _bound_tap_neck(
        _tap(0.3, 1.5), WIDE, 'F.Cu', cfg, _tap_board()))
    joined = _with_policy('off', lambda: _bound_tap_neck(
        _tap(0.3, 1.5), WIDE, 'F.Cu', cfg, _tap_board(first)))
    fab = _with_policy('fab', lambda: _bound_tap_neck(
        _tap(0.3, 1.5), WIDE, 'F.Cu', cfg, _tap_board(first)))
    assert alone is not None and joined is None and fab is not None, (alone, joined, fab)
    # the same copper 0.3 mm away with no via to merge: not joined
    no_via = _tap_board(first)
    no_via.vias = []
    kept = _with_policy('off', lambda: _bound_tap_neck(
        _tap(0.3, 1.5), WIDE, 'F.Cu', cfg, no_via))
    assert kept is not None


# --- 3. the neck-down in _route_main_connection, its searches stubbed ------

def _route(sources, targets, path):
    """_route_main_connection on a 1 mm power net with a 1.0 x 0.6 mm F.Cu
    pad at the origin (grid 0.1 mm: cell (gx, gy) is at (gx/10, gy/10) mm).
    The full-width search fails and every narrower one returns ``path``."""
    import single_ended_routing as ser
    cfg = GridRouteConfig(track_width=0.2, clearance=0.1, grid_step=0.1,
                          layers=['F.Cu', 'B.Cu'])
    cfg.power_net_widths = {WIDE: 1.0}
    pcb = _board([_pad('D1', 0.0, 0.0, 1.0, 0.6)], via=False)
    calls = []

    def search(router, obstacles, config, srcs, tgts, margin, *a, **k):
        calls.append(margin)
        return ((None if len(calls) == 1 else list(path)), 1, [], [], False, 1, 0)

    saved = ser._route_connection_at_margin, ser._pad_entry_neck_route
    ser._route_connection_at_margin = search
    ser._pad_entry_neck_route = lambda *a, **k: (None, 0)
    try:
        return _with_policy('off', lambda: ser._route_main_connection(
            None, None, cfg, sources, targets, 0.0, pcb, WIDE)), calls
    finally:
        ser._route_connection_at_margin, ser._pad_entry_neck_route = saved


def _line(x0, x1, layer=0):
    return [(x, 0, layer) for x in range(x0, x1 + 1)]


def test_no_neck_for_an_edge_far_from_every_pad():
    # 3.5 to 5 mm out: a link between two pieces of pour, no pad entry
    res, calls = _route([(40, 0, 0)], [(55, 0, 0)], _line(40, 55))
    assert res[0] is None and len(calls) == 1, (res[0] is not None, len(calls))
    # on B.Cu, over an F.Cu-only pad
    res, calls = _route([(0, 0, 1)], [(15, 0, 1)], _line(0, 15, 1))
    assert res[0] is None and len(calls) == 1, (res[0] is not None, len(calls))


def test_short_edge_rejected_when_a_path_end_is_far_from_a_pad():
    # sources on the pad and 1.8 mm out; the target 3.5 mm out
    res, _ = _route([(0, 0, 0), (23, 0, 0)], [(40, 0, 0)], _line(23, 40))
    assert res[0] is None, 'narrowed path accepted with an end 3.5 mm from the pad'


def test_short_edge_near_the_pad_still_necks():
    res, _ = _route([(0, 0, 0)], [(15, 0, 0)], _line(0, 15))
    assert res[0] is not None and res[-1] is not None and res[-1] < 1.0, res[-2:]


# --- 4. the reconciliation's width channel -----------------------------------

def test_reconcile_keeps_a_narrower_dominant_width_out():
    import route
    fn = getattr(route, 'preserve_reconcile_widths', None)
    assert fn is not None, 'the reconciliation width channel has no class-width guard'
    pcb, cfg = _board([]), _cfg()

    def run(orig):
        rk = {'track_width': 0.2}
        fn(rk, {WIDE}, {WIDE: orig}, pcb, cfg)
        return rk.get('power_nets_widths')
    assert _with_policy('off', lambda: run(0.3)) is None
    assert _with_policy('off', lambda: run(1.5)) == [1.5]
    assert _with_policy('fab', lambda: run(0.3)) == [0.3]


TESTS = [test_via_pad_bridge_is_a_short_pad_entry,
         test_bridges_at_one_via_share_the_pad_entry, test_board_narrow_copper_counts,
         test_joint_bridge_refused_when_the_piece_would_exceed_the_entry,
         test_joint_bridge_at_class_width_where_it_fits, test_other_policies_unchanged,
         test_default_width_net_unchanged_under_off,
         test_plane_step_cleanup_reads_the_class_widths,
         test_create_plane_passes_the_class_widths_on,
         test_tap_onto_a_merged_via_refused,
         test_no_neck_for_an_edge_far_from_every_pad,
         test_short_edge_rejected_when_a_path_end_is_far_from_a_pad,
         test_short_edge_near_the_pad_still_necks,
         test_reconcile_keeps_a_narrower_dominant_width_out]

if __name__ == '__main__':
    failed = 0
    for t in TESTS:
        try:
            t()
            print('ok', t.__name__)
        except Exception as e:                                 # noqa: BLE001
            failed += 1
            print('FAIL', t.__name__, type(e).__name__, e)
    if failed:
        sys.exit(1)
    print('ALL PASS')
