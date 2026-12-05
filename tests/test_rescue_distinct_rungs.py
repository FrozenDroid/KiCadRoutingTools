"""The rescue searches each rung geometry once.

Under --escalation off the clearance ladder holds the run's own clearance and
width, so its one rung equalled rung 0 field for field, and _attempt_edge
searched every gap twice on the same cached map. The route is deterministic,
so the second search could only fail where the first failed. On the ColdFire
board (0.1 mm grid) the repeat cost 0.1-1.5 s per gap in each of the three
rescue passes.

  * a plain net under off: no two rungs are equal (FAILS on 1ea7b5ca: two
    equal rungs), and the one left is rung 0, at the fine grid;
  * a 2.5 mm power net under off: rung 1 is stamped at the net's own width,
    so it differs from rung 0 and both stay;
  * under fab: no two rungs are equal, so the dedupe drops none.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, 'py_router'))

from kicad_parser import BoardInfo  # noqa: E402
from routing_config import GridRouteConfig  # noqa: E402
from synth import make_net, make_pad, make_pcb  # noqa: E402

import fab_tiers  # noqa: E402
from net_rescue import _rescue_rungs  # noqa: E402

NET = 1
FINE = 0.025
RUN_GRID = 0.1


def _pcb():
    bi = BoardInfo(layers={0: 'F.Cu', 31: 'B.Cu'},
                   copper_layers=['F.Cu', 'B.Cu'],
                   board_bounds=(-5.0, -5.0, 15.0, 5.0))
    pads = [make_pad(NET, 0.0, 0.0, ref='U1', num='1', net_name='P',
                     size_x=0.6, size_y=0.6),
            make_pad(NET, 10.0, 0.0, ref='U2', num='1', net_name='P',
                     size_x=0.6, size_y=0.6)]
    return make_pcb(nets={NET: make_net(NET, 'P')}, segments=[],
                    pads_by_net={NET: pads}, board_info=bi)


def _cfg(power_w=None):
    c = GridRouteConfig()
    c.layers = ['F.Cu', 'B.Cu']
    c.grid_step = RUN_GRID
    c.clearance = 0.25
    c.track_width = 0.3
    if power_w is not None:
        c.power_net_widths = {NET: power_w}
    return c


def _rungs(power_w, policy):
    prev = fab_tiers.get_escalation_policy()
    fab_tiers.set_escalation_policy(policy)
    try:
        return _rescue_rungs(_cfg(power_w), FINE, _pcb(), NET)
    finally:
        fab_tiers.set_escalation_policy(*prev)


def _equal_pairs(rungs):
    return [(i, j) for i in range(len(rungs)) for j in range(i)
            if rungs[i] == rungs[j]]


def test_off_plain_net_searches_once():
    rungs = _rungs(None, 'off')
    assert rungs, "no rungs built"
    assert not _equal_pairs(rungs), (
        f"--escalation off: equal rungs {_equal_pairs(rungs)} search the "
        f"same gap on the same map again")
    assert abs(rungs[0].grid_step - FINE) < 1e-12, rungs[0].grid_step
    assert abs(rungs[0].clearance - 0.25) < 1e-12, rungs[0].clearance


def test_off_power_net_keeps_its_width_rung():
    rungs = _rungs(2.5, 'off')
    assert len(rungs) >= 2, [(r.grid_step, r.track_width) for r in rungs]
    assert not _equal_pairs(rungs)


def test_fab_ladder_has_no_equal_rungs():
    for power_w in (None, 1.0):
        rungs = _rungs(power_w, 'fab')
        assert len(rungs) > 2, len(rungs)
        assert not _equal_pairs(rungs)


def test_distinct_rungs_keeps_order_and_first():
    from net_rescue import _distinct_rungs
    a, b = _cfg(), _cfg()
    b.clearance = 0.2
    a2 = _cfg()
    kept = _distinct_rungs([a, b, a2, b])
    assert len(kept) == 2 and kept[0] is a and kept[1] is b, kept


TESTS = [test_off_plain_net_searches_once,
         test_off_power_net_keeps_its_width_rung,
         test_fab_ladder_has_no_equal_rungs,
         test_distinct_rungs_keeps_order_and_first]

if __name__ == '__main__':
    for t in TESTS:
        t()
        print(f'ok {t.__name__}')
    print('ALL PASS')
