#!/usr/bin/env python3
"""A pour repair lays a net's vias at the net's own size, and under
--escalation off its track below the net's class width only as a pad entry.

A USB-C board (Verdigris board_route): the final reconciliation's net rescue gave
GND pads (Power class, 0.8/0.4 mm vias, 1 mm tracks) bare-ball escapes with
0.6/0.3 mm vias, and the plane cleanup bridged a via to four pads at
0.127 mm, an 8.3 mm narrow piece.

  1. close_soft_joints: a via->pad bridge narrower than its net's width is
     a pad entry also when the run's track width is the net's width (the
     plane gate's sub-run routes a net at its own width).
  2. compute_plane_copper_cleanup reads the class widths from the board's
     project under off, so its bridges are pad entries; under fab it lays
     them as before.
  3. narrow_beyond_pad_entry: new copper below the net's width is refused
     beyond a pad entry under off, the board's narrow copper counted.
  4. wiring: the rescue's bare-ball escapes take the net's via
     (config.net_via) and ask narrow_beyond_pad_entry; the re-weld after
     an escape's cap move gets each net's vias and widths.

    python3 tests/test_plane_repair_class_sizes.py
"""
import ast
import contextlib
import io
import math
import os
import sys
import tempfile

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(TESTS_DIR, '..', 'py_router'))
sys.path.insert(0, os.path.join(TESTS_DIR, 'oracle'))

import fab_tiers  # noqa: E402
from check_drc import point_to_pad_distance  # noqa: E402
from kicad_parser import BoardInfo, Net, Pad, PCBData, Segment, Via  # noqa: E402
from pcb_modification import (close_soft_joints, compute_plane_copper_cleanup,  # noqa: E402
                              narrow_beyond_pad_entry)
from routing_config import GridRouteConfig  # noqa: E402
from routing_defaults import PAD_ENTRY_NECK_MM  # noqa: E402

WIDE = 1   # net 'A', a 1 mm class


def _pad(ref, x, y, sx, sy):
    return Pad(component_ref=ref, pad_number='1', global_x=x, global_y=y,
               local_x=0, local_y=0, size_x=sx, size_y=sy, shape='rect',
               layers=['F.Cu'], net_id=WIDE, net_name='A', rotation=0.0, drill=0.0)


def _seg(x1, y1, x2, y2, w):
    return Segment(start_x=x1, start_y=y1, end_x=x2, end_y=y2, width=w,
                   layer='F.Cu', net_id=WIDE)


# Four pads 1.1 mm from a 0.6 mm via at the origin, each barrel edge 0.1 mm
# off a pad: a bridge into one is 0.6 mm wide and 0.7 mm long, so two fit
# the 2 mm pad entry and a third does not.
PADS = [_pad('C1', 1.1, 0.0, 1.4, 0.6), _pad('C2', -1.1, 0.0, 1.4, 0.6),
        _pad('C3', 0.0, -1.1, 0.6, 1.4), _pad('C4', 0.0, 1.1, 0.6, 1.4)]


def _board(segments=(), source_path=''):
    return PCBData(footprints={}, nets={WIDE: Net(WIDE, 'A')},
                   segments=list(segments),
                   vias=[Via(x=0.0, y=0.0, size=0.6, drill=0.3,
                             layers=['F.Cu', 'B.Cu'], net_id=WIDE)],
                   board_info=BoardInfo(layers={}, copper_layers=['F.Cu', 'B.Cu']),
                   pads_by_net={WIDE: list(PADS)}, source_path=source_path)


def _cfg(track_width):
    c = GridRouteConfig(track_width=track_width, clearance=0.1, via_size=0.6,
                        via_drill=0.3, grid_step=0.1, layers=['F.Cu', 'B.Cu'])
    c.net_track_widths = {WIDE: 1.0}
    return c


def _with_policy(policy, fn):
    prev = fab_tiers.get_escalation_policy()
    fab_tiers.set_escalation_policy(policy)
    try:
        return fn()
    finally:
        fab_tiers.set_escalation_policy(*prev)


def _len(s):
    return math.hypot(s.end_x - s.start_x, s.end_y - s.start_y)


def _show(segs):
    return [(round(s.width, 3), round(_len(s), 2)) for s in segs]


def _is_entry(segs):
    """Whether bridges from the via are one pad entry, each ending in a pad."""
    return (sum(_len(s) for s in segs) <= PAD_ENTRY_NECK_MM + 1e-9
            and all(min(point_to_pad_distance(s.end_x, s.end_y, p) for p in PADS) == 0.0
                    for s in segs))


def test_gate_width_bridge_is_a_pad_entry():
    pcb = _board()

    def run():
        close_soft_joints([], pcb, None, _cfg(track_width=1.0))
        return [s for s in pcb.segments]
    new = _with_policy('off', run)
    assert len(new) == 2 and _is_entry(new), _show(new)


def _project_board(td):
    from constraint_agreement import write_board
    path = os.path.join(td, 'b.kicad_pcb')
    write_board(path, classes=[{'name': 'PWR', 'clearance': 0.1, 'priority': 0,
                                'track_width': 1.0}], patterns=[('A', 'PWR')])
    return path


def _cleanup(policy):
    with tempfile.TemporaryDirectory() as td:
        pcb = _board(source_path=_project_board(td))
        # the via reaches a B.Cu pad of its net, so it is no orphan island
        far = _pad('C5', 5.0, 0.0, 1.0, 1.0)
        far.layers = ['B.Cu']
        pcb.pads_by_net[WIDE].append(far)
        pcb.segments.append(Segment(start_x=0.0, start_y=0.0, end_x=5.0, end_y=0.0,
                                    width=1.0, layer='B.Cu', net_id=WIDE))
        with contextlib.redirect_stdout(io.StringIO()):
            delta = _with_policy(policy, lambda: compute_plane_copper_cleanup(
                pcb, ['A'], 0.1, 0.1, 0.0))
    return delta.connectors


def test_plane_cleanup_bridges_are_pad_entries_under_off():
    new = _cleanup('off')
    assert new and _is_entry(new), _show(new)
    fab = _cleanup('fab')
    assert len(fab) == 4 and all(abs(s.width - 0.127) < 1e-9 for s in fab), _show(fab)


def test_class_track_widths_reads_the_project():
    from pcb_modification import class_track_widths
    with tempfile.TemporaryDirectory() as td:
        pcb = _board(source_path=_project_board(td))
        pcb.nets[2] = Net(2, 'B')
        assert class_track_widths(pcb) == {WIDE: 1.0, 2: 0.2}, class_track_widths(pcb)
    assert class_track_widths(_board()) == {}


def test_narrow_beyond_pad_entry():
    cfg = _cfg(track_width=0.2)

    def off(segs, board=()):
        return _with_policy('off', lambda: narrow_beyond_pad_entry(
            _board(board), WIDE, segs, cfg))
    entry = [_seg(1.1, 0.0, 1.1, 1.5, 0.2)]
    assert off(entry) is False
    assert off([_seg(1.1, 0.0, 1.1, 3.0, 0.2)]) is True           # too long
    assert off(entry, [_seg(1.1, 1.5, 1.1, 2.5, 0.2)]) is True   # joins the board's
    assert off([_seg(1.1, 0.0, 1.1, 3.0, 1.0)]) is False         # at the net's width
    assert _with_policy('fab', lambda: narrow_beyond_pad_entry(
        _board(), WIDE, [_seg(1.1, 0.0, 1.1, 3.0, 0.2)], cfg)) is False


def test_rescue_escapes_take_the_nets_via():
    src = open(os.path.join(TESTS_DIR, '..', 'py_router', 'net_rescue.py'),
               encoding='utf-8').read()
    fn = next(n for n in ast.walk(ast.parse(src))
              if isinstance(n, ast.FunctionDef) and n.name == 'rescue_failed_nets')
    sizes, asks = [], 0
    for call in (n for n in ast.walk(fn) if isinstance(n, ast.Call)):
        name = getattr(call.func, 'id', getattr(call.func, 'attr', ''))
        if name in ('tap_pad_with_escalation', 'generate_bga_fanout'):
            kw = {k.arg: ast.unparse(k.value) for k in call.keywords}
            sizes.append((name, kw.get('via_size'), kw.get('via_drill')))
        asks += name == 'narrow_beyond_pad_entry'
    assert len(sizes) == 4 and all(s[1:] == ('_nvs', '_nvd') for s in sizes), sizes
    assert '_nvs, _nvd = config.net_via(net_id)' in ast.unparse(fn)
    assert asks == 2, asks


def test_cap_move_reweld_takes_the_nets_sizes():
    from net_rescue import cap_move_reweld_spec
    cfg = _cfg(track_width=0.2)
    cfg.net_via_sizes = {WIDE: (0.8, 0.4)}
    with contextlib.redirect_stdout(io.StringIO()):
        spec = cap_move_reweld_spec(cfg, _board(), [])
    w = spec['net_widths_by_name']
    assert w.get('net_via_sizes') == {'A': (0.8, 0.4)}, w
    assert w.get('net_track_widths') == {'A': 1.0}, w


TESTS = [test_gate_width_bridge_is_a_pad_entry,
         test_cap_move_reweld_takes_the_nets_sizes,
         test_plane_cleanup_bridges_are_pad_entries_under_off,
         test_class_track_widths_reads_the_project,
         test_narrow_beyond_pad_entry,
         test_rescue_escapes_take_the_nets_via]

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
