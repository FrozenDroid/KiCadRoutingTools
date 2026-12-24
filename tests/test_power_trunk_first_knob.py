#!/usr/bin/env python3
"""KICAD_POWER_TRUNK_FIRST: '0' turns the trunk-first order of a wide power net off.

A power net asked 0.6 mm wide has two pads that carry current, 10 mm apart, and between them the pull-up of an input
pin, which carries none. By default the first route joins the two current pads and the pull-up waits as a branch.
With KICAD_POWER_TRUNK_FIRST=0 no pad is judged and no edge is a branch, and the width report counts a narrow track to
the pull-up as under width.

    python3 tests/test_power_trunk_first_knob.py
"""
import contextlib
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ('tests', 'py_router'):
    sys.path.insert(0, os.path.join(ROOT, _d))

import env_knobs                                              # noqa: E402
import single_ended_routing                                   # noqa: E402
from kicad_parser import BoardInfo, Footprint                 # noqa: E402
from routing_config import GridRouteConfig                    # noqa: E402
from synth import make_net, make_pad, make_pcb, make_seg      # noqa: E402

failures = []
POWER, ENABLE, GROUND = 1, 2, 3


def check(label, ok, detail=''):
    print(f"  [{'ok' if ok else 'FAIL'}] {label}" + (f" ({detail})" if detail else ''))
    if not ok:
        failures.append(label)


def board():
    def pad(net, name, x, y, ref, num, kind=''):
        p = make_pad(net, x, y, ref=ref, num=num, net_name=name, size_x=0.8, size_y=0.8)
        p.pintype = kind
        return p
    pads = {POWER: [pad(POWER, '+5V', 0, 0, 'C1', '1', 'passive'), pad(POWER, '+5V', 5, 2, 'R1', '1', 'passive'),
                    pad(POWER, '+5V', 10, 0, 'U1', '1', 'power_in')],
            ENABLE: [pad(ENABLE, 'EN', 5, 4, 'R1', '2', 'passive'), pad(ENABLE, 'EN', 10, 4, 'U1', '2', 'input')],
            GROUND: [pad(GROUND, 'GND', 0, -3, 'C1', '2', 'passive'), pad(GROUND, 'GND', 10, -3, 'U1', '3', 'power_in')]}
    nets = {POWER: make_net(POWER, '+5V'), ENABLE: make_net(ENABLE, 'EN'), GROUND: make_net(GROUND, 'GND')}
    for i, n in nets.items():
        n.pads = pads[i]
    bi = BoardInfo(layers={0: 'F.Cu', 31: 'B.Cu'}, copper_layers=['F.Cu', 'B.Cu'], board_bounds=(-5, -8, 15, 9))
    parts = {}
    for p in (p for ps in pads.values() for p in ps):
        parts.setdefault(p.component_ref, Footprint(p.component_ref, '', p.global_x, p.global_y, 0.0, 'F.Cu')).pads.append(p)
    return make_pcb(nets=nets, segments=[], pads_by_net=pads, footprints=parts, board_info=bi)


def route(value):
    """-> (the judged pads' refs, the number of branch components, the log)"""
    if value is None:
        os.environ.pop('KICAD_POWER_TRUNK_FIRST', None)
    else:
        os.environ['KICAD_POWER_TRUNK_FIRST'] = value
    env_knobs.refresh()
    seen = []
    real = single_ended_routing._noncurrent_terminals

    def spy(pcb_data, net_id, config, pad_info):
        out = real(pcb_data, net_id, config, pad_info)
        seen.extend(pad_info[i][5].component_ref for i in out)
        return out
    single_ended_routing._noncurrent_terminals = spy
    buf = io.StringIO()
    try:
        from connectivity import get_multipoint_net_pads
        from obstacle_map import build_base_obstacle_map
        pcb = board()
        c = GridRouteConfig()
        c.layers, c.grid_step, c.clearance, c.track_width = ['F.Cu', 'B.Cu'], 0.1, 0.2, 0.2
        c.via_size, c.via_drill = 0.6, 0.3
        c.power_net_widths = {POWER: 0.6}
        with contextlib.redirect_stdout(buf):
            obstacles = build_base_obstacle_map(pcb, c, [POWER])
            result = single_ended_routing.route_multipoint_main(pcb, POWER, c, obstacles,
                                                                get_multipoint_net_pads(pcb, POWER, c))
        return seen, len((result or {}).get('branch_comps') or ()), buf.getvalue(), result
    finally:
        single_ended_routing._noncurrent_terminals = real
        os.environ.pop('KICAD_POWER_TRUNK_FIRST', None)
        env_knobs.refresh()


def branch_segments(value):
    """how many tracks the width report sets apart, on the board with a narrow track to the pull-up"""
    import route
    if value is not None:
        os.environ['KICAD_POWER_TRUNK_FIRST'] = value
    env_knobs.refresh()
    try:
        pcb = board()
        pcb.segments.append(make_seg(0, 0, 5, 2, net_id=POWER, width=0.2))
        return len(route._power_branch_ids(pcb, pcb.segments, ['+5V']))
    finally:
        os.environ.pop('KICAD_POWER_TRUNK_FIRST', None)
        env_knobs.refresh()


def main():
    for value, judged, branches in ((None, ['R1'], 1), ('1', ['R1'], 1), ('0', [], 0)):
        name = 'not set' if value is None else value
        refs, n, log, result = route(value)
        check(f'{name}: the net is routed', bool(result) and not result.get('failed'), log[-300:] if not result else '')
        check(f"{name}: the pull-up is {'' if judged else 'not '}judged to carry no current", refs == judged, str(refs))
        check(f'{name}: {branches} branch(es)', n == branches, str(n))
        check(f"{name}: the log {'says' if judged else 'does not say'} so",
              ('Power trunk first' in log) == bool(judged))
        apart = branch_segments(value)
        check(f'{name}: the width report sets {branches} track(s) apart', apart == branches, str(apart))
    print('PASS' if not failures else f'{len(failures)} FAILED')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
