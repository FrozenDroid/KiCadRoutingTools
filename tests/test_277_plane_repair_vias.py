"""The plane repair draws a plane net's vias at the net's own via (#277).

tests/fixtures/277_split_plane.kicad_pcb is a 20 x 10 mm two-layer board
whose B.Cu GND pour a SIG track on B.Cu cuts in two, each piece with a GND
pad on the back. The repair joins the pieces over F.Cu through two vias.
Without a per-net via they are the run via (0.6 mm); with GND's 0.8 mm class
via, as route.py forwards it, they are 0.8 mm. Under --escalation off no
smaller rung exists, so a join that cannot fit 0.8 mm leaves the plane split.
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'py_router'))

import fab_tiers  # noqa: E402
import repair_planes  # noqa: E402
from kicad_parser import parse_kicad_pcb  # noqa: E402

BOARD = os.path.join(ROOT, 'tests', 'fixtures', '277_split_plane.kicad_pcb')


def _repair_vias(net_vias_by_name):
    folder = tempfile.mkdtemp()
    prev = fab_tiers.get_escalation_policy()
    fab_tiers.set_escalation_policy('off')
    try:
        out = os.path.join(folder, 'out.kicad_pcb')
        repair_planes._repair_planes_all(
            BOARD, out, ['GND'], ['B.Cu'], track_width=0.2, clearance=0.2,
            via_size=0.6, via_drill=0.3, routing_layers=['F.Cu', 'B.Cu'],
            net_vias_by_name=net_vias_by_name)
        return sorted((v.size, v.drill) for v in parse_kicad_pcb(out).vias)
    finally:
        fab_tiers.set_escalation_policy(*prev)
        shutil.rmtree(folder, ignore_errors=True)


def test_without_a_net_via_the_join_uses_the_run_via():
    assert _repair_vias(None) == [(0.6, 0.3), (0.6, 0.3)]


def test_the_join_uses_the_plane_nets_own_via():
    assert _repair_vias({'GND': (0.8, 0.4)}) == [(0.8, 0.4), (0.8, 0.4)]


def test_another_nets_via_leaves_the_join_at_the_run_via():
    assert _repair_vias({'SIG': (0.8, 0.4)}) == [(0.6, 0.3), (0.6, 0.3)]


def test_the_reconnect_sub_runs_get_the_per_net_vias():
    # the standalone CLI passes no route_knobs; its casualty reconnects and
    # gate sub-runs take their batch_route kwargs from them (_sub_run_kwargs)
    vias = {'GND': (0.8, 0.4)}
    kw = repair_planes._sub_run_kwargs(
        repair_planes._knobs_with_net_vias(None, vias), False, 100, {})
    assert kw['net_vias_by_name'] == vias
    # the route step's own map, as the #562 finalize forwards it, stands
    run = {'net_vias_by_name': {'+3V3': (0.7, 0.35)}, 'via_cost': 5}
    assert repair_planes._knobs_with_net_vias(run, vias) is run
    assert repair_planes._knobs_with_net_vias(None, None) is None


if __name__ == '__main__':
    import traceback
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith('test_') and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS  {name}")
        except Exception:                                      # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}")
            traceback.print_exc()
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
