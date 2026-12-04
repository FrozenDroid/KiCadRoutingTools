#!/usr/bin/env python3
"""#530 decision 4 under --escalation off: a multipoint net is SEARCHED at
its own class via.

Outside --escalation off, route_multipoint_main and route_multipoint_taps
search at the run's via and _draw_at_own_via enlarges each via where the
class via fits; a via where it does not fit ships at the run's size as a
disclosed descent. Under --escalation off that descent is a broken promise
("via copper shipped under size"), so both phases search at the net's own
via and rung, as the two-pad path does. This checks the config each phase's
search receives, a Phase 1 retry handed the first search's config included,
under both policies, on the harness's synthetic board with net P2 in a class
whose via (0.8 / 0.4) is larger than the run's (0.6 / 0.3).

Needs grid_router 0.22.0+ (SKIPs otherwise).
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'py_router'))
sys.path.insert(0, os.path.join(ROOT, 'rust_router'))
sys.path.insert(0, os.path.join(ROOT, 'tests', 'oracle'))
from constraint_agreement import write_board  # noqa: E402

FAILS = []


def check(name, cond, detail=''):
    print(('  PASS  ' if cond else '  FAIL  ') + name + (f'  [{detail}]' if detail else ''))
    if not cond:
        FAILS.append(name)


def main():
    try:
        import grid_router
        if not hasattr(grid_router.GridObstacleMap, 'add_blocked_vias_rung_batch'):
            print('SKIP: grid_router without the via-rung API (needs 0.22.0+)')
            return 0
    except ImportError:
        print('SKIP: grid_router not importable')
        return 0
    import constraint_agreement as ca
    import fab_tiers
    import single_ended_routing as ser
    from kicad_parser import parse_kicad_pcb
    from routing_config import GridRouteConfig

    P = 2
    with tempfile.TemporaryDirectory() as td:
        board = os.path.join(td, 'v.kicad_pcb')
        fps = [{'ref': 'U5', 'x': 10, 'y': 30, 'net_id': P, 'net_name': 'P2', 'layer': 'F.Cu'},
               {'ref': 'U6', 'x': 20, 'y': 30, 'net_id': P, 'net_name': 'P2', 'layer': 'B.Cu'},
               {'ref': 'U7', 'x': 30, 'y': 30, 'net_id': P, 'net_name': 'P2', 'layer': 'F.Cu'}]
        ca.NETS[P] = 'P2'
        try:
            write_board(board, footprints=fps,
                        classes=[{'name': 'power', 'clearance': 0.2, 'track_width': 0.4,
                                  'via_diameter': 0.8, 'via_drill': 0.4, 'priority': 0}],
                        patterns=[('P*', 'power')])
        finally:
            ca.NETS[P] = 'B'
        pcb = parse_kicad_pcb(board)

    cfg = GridRouteConfig(layers=['F.Cu', 'B.Cu'], grid_step=0.1, via_size=0.6,
                          via_drill=0.3, net_via_sizes={P: (0.8, 0.4)})
    seen = {}

    def _main_impl(pcb_data, net_id, config, obstacles, *a, **k):
        seen['main'] = (config.via_size, config.via_drill, config.via_rung)
        return None

    def _taps_impl(pcb_data, net_id, config, obstacles, *a, **k):
        seen['taps'] = (config.via_size, config.via_drill, config.via_rung)
        return None

    real = ser._route_multipoint_main_impl, ser._route_multipoint_taps_impl
    ser._route_multipoint_main_impl, ser._route_multipoint_taps_impl = _main_impl, _taps_impl
    prev = fab_tiers.get_escalation_policy()
    try:
        for policy, want in (('off', (0.8, 0.4)), ('board', (0.6, 0.3))):
            fab_tiers.set_escalation_policy(policy)
            seen.clear()
            ser.route_multipoint_main(pcb, P, cfg, grid_router.GridObstacleMap(2), [])
            ser.route_multipoint_taps(pcb, P, cfg, grid_router.GridObstacleMap(2),
                                      {'new_segments': [], 'new_vias': []})
            # the Phase 1 retries call route_multipoint_main again with the
            # config the first search had
            seen['retry'] = None
            _first = seen['main']
            ser.route_multipoint_main(pcb, P, ser._multipoint_search_config(cfg, pcb, P),
                                      grid_router.GridObstacleMap(2), [])
            seen['retry'], seen['main'] = seen['main'], _first
            for phase in ('main', 'taps', 'retry'):
                got = seen.get(phase)
                check(f'--escalation {policy}: the {phase} search uses via {want}',
                      got is not None and got[:2] == want, str(got))
                if policy == 'off':
                    check(f'--escalation off: the {phase} search uses the class via rung',
                          got is not None and got[2] >= 1, str(got))
    finally:
        ser._route_multipoint_main_impl, ser._route_multipoint_taps_impl = real
        fab_tiers.set_escalation_policy(*prev)

    if FAILS:
        print(f'\nFAIL: {len(FAILS)} check(s): ' + '; '.join(FAILS))
        return 1
    print('\nALL CHECKS PASSED')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
