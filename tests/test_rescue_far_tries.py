#!/usr/bin/env python3
"""KICAD_RESCUE_FAR_TRIES: after how many nets that its far ways leave open a rescue pass asks for no more of them.

A far way is what the rescue asks for a gap with no way in its own window: a wider window, then another net's route of
the run moved. On the boards of test_rescue_fit_window and test_exchange_lift_rule:

  * not set or -1: the far ways join a gap whose way out lies past its window, and one that another net's route walls;
  * 0: both stay open and no wider window is searched. A gap with a way in its own window is joined;
  * 1: the far ways join a net after a net they join, and not after a net they leave open.

    python3 tests/test_rescue_far_tries.py
"""
import contextlib
import io
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ('tests', 'py_router'):
    sys.path.insert(0, os.path.join(ROOT, _d))

import env_knobs                                              # noqa: E402
import net_rescue                                             # noqa: E402
import test_exchange_lift_rule as walled                      # noqa: E402
import test_rescue_fit_window as corridor                     # noqa: E402
from synth import make_net, make_pad, make_seg                # noqa: E402

failures = []
OTHER = 5


def check(label, ok, detail=''):
    print(f"  [{'ok' if ok else 'FAIL'}] {label}" + (f" ({detail})" if detail else ''))
    if not ok:
        failures.append(label)


@contextlib.contextmanager
def tries(value):
    os.environ.pop('KICAD_RESCUE_FAR_TRIES', None)
    if value is not None:
        os.environ['KICAD_RESCUE_FAR_TRIES'] = value
    env_knobs.refresh()
    try:
        yield
    finally:
        os.environ.pop('KICAD_RESCUE_FAR_TRIES', None)
        env_knobs.refresh()


def parts(pcb, net):
    return net_rescue._net_component_info(pcb, net)[0]


def after_another_net(shut):
    """-> the parts of another net and of the corridor net, which the rescue asks after it (in name order). The other
    net's pad B stands in a box on both layers: closed (`shut`), or open 9 mm east, a way only the wider window finds."""
    pcb = corridor.board(-9.0)
    pcb.board_info.board_bounds = (-13.0, -4.0, 14.0, 12.0)
    pcb.nets[OTHER] = make_net(OTHER, 'A')
    pcb.pads_by_net[OTHER] = [make_pad(OTHER, x, 8.0, ref=r, num='1', net_name='A', size_x=0.3, size_y=0.3)
                              for x, r in ((0.0, 'U8'), (1.0, 'U9'))]
    x0, x1 = 0.5, 2.0 if shut else 10.0
    for lay in ('F.Cu', 'B.Cu'):
        box = [(x0, 7.6, x1, 7.6), (x0, 8.4, x1, 8.4), (x0, 7.6, x0, 8.4)] + ([(x1, 7.6, x1, 8.4)] if shut else [])
        pcb.segments.extend(make_seg(*w, layer=lay, net_id=corridor.WALL, width=0.2) for w in box)
    state = SimpleNamespace(pcb_data=pcb, config=corridor.cfg(), routed_results={}, results=[],
                            remaining_net_ids=[OTHER, corridor.NET], routed_net_ids=[], net_history={}, route_index=0)
    with contextlib.redirect_stdout(io.StringIO()):
        net_rescue.rescue_failed_nets(state, [('A', OTHER), ('N', corridor.NET)])
    return parts(pcb, OTHER), parts(pcb, corridor.NET)


def main():
    for value, joined in ((None, True), ('-1', True), ('0', False)):
        name = 'not set' if value is None else value
        with tries(value):
            _s, _mine, _walls, asked, pcb, _log = corridor.rescue(-9.0)
            check(f"{name}: the way out past the window is {'' if joined else 'not '}found",
                  (parts(pcb, corridor.NET), True in asked) == ((1, True) if joined else (2, False)))
            _s, _mine, _walls, _asked, pcb, _log = corridor.rescue(-3.0)
            check(f'{name}: a gap with a way in its own window is joined', parts(pcb, corridor.NET) == 1)
            _s, n, _other, _result, log = walled.rescue('bus')
            check(f"{name}: the route that walls a gap is {'' if joined else 'not '}moved",
                  (n, 'by moving' in log) == ((1, True) if joined else (2, False)))
    for value, shut, want in ((None, True, (2, 1)), ('1', True, (2, 2)), ('2', True, (2, 1)), ('1', False, (1, 1))):
        with tries(value):
            got = after_another_net(shut)
        check(f"{'not set' if value is None else value}: after a net that its far ways {'leave open' if shut else 'join'}, "
              f"the next is {'joined' if want[1] == 1 else 'left open'}", got == want, f'parts {got}')
    print('PASS' if not failures else f'{len(failures)} FAILED')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
