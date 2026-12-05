#!/usr/bin/env python3
"""The orphan fallback skips a tap search only when it would repeat a failed one.

When a Phase 3 tap edge fails, the orphan fallback in route_multipoint_taps
tries the pad again, usually over the same edge in the very next pass. It
skips that search when the previous pass's search failed with the same edge,
sources, targets, waypoints and proximity heuristic, and the map and copper
(_tap_search_state) were the same before and after that search and are the
same now. Otherwise it runs the search.

Fixture: net B's P2-P3 routes in Phase 1; the tap into P1, a 0.3 mm SMD pad
boxed by net A's tracks on F.Cu and B.Cu, fails. In the tight box (0.35 mm)
no via fits, so the failed search changes nothing. In the 0.5 mm box the
#189 unblock places a via in the pad (a free via and an allowed rect that
outlive the search), and the fallback then searches a different map.

Rows:
  1. tight box: the fallback is skipped. A control run with the skip
     disabled repeats the search with equal arguments and an equal outcome
     (no path, same iterations, same frontiers), and both runs return the
     same failed pads, frontier records, iteration total and copper.
  2. 0.5 mm box: the failed search registered an unblock via, so the
     fallback runs.
  3. tight box, the map or the copper changed during the failed search by
     another path than an unblock via (a free via added directly, a copper
     epoch bump): the fallback runs.
  4. tight box, the fallback's sources are the failed search's in reverse
     order, with equal state readings: the fallback runs.

    python3 tests/test_tap_fallback_repeat_skip.py
"""
import contextlib
import io
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'py_router'))
sys.path.insert(0, os.path.join(ROOT, 'rust_router'))
sys.path.insert(0, os.path.join(ROOT, 'tests', 'oracle'))

import constraint_agreement as ca                       # noqa: E402
import fab_tiers                                         # noqa: E402
import single_ended_routing as ser                       # noqa: E402
from connectivity import get_multipoint_net_pads         # noqa: E402
from kicad_parser import parse_kicad_pcb                 # noqa: E402
from obstacle_map import build_base_obstacle_map         # noqa: E402
from routing_config import GridRouteConfig               # noqa: E402

FAILS = []
SECTION = ['']
P1 = (26, 20)
PADS = [('P2', 5, 20, 0.6), ('P3', 20, 20, 0.6), ('P1', P1[0], P1[1], 0.3)]
SKIP_LINE = 'Skipped: the previous pass failed this search'
FALLBACK_LINE = 'attempting orphaned pad'


def section(title):
    SECTION[0] = title.split('.')[0]
    print(title)


def check(name, cond, detail=''):
    print(('  PASS  ' if cond else '  FAIL  ') + name + (f'  [{detail}]' if detail else ''))
    if not cond:
        FAILS.append(f'{SECTION[0]}: {name}')


def fixture(half):
    """Net B's three pads; P1 boxed by net A's tracks on both layers."""
    x, y = P1
    box = [(x - half, y - half, x + half, y - half), (x + half, y - half, x + half, y + half),
           (x + half, y + half, x - half, y + half), (x - half, y + half, x - half, y - half)]
    with tempfile.TemporaryDirectory() as td:
        board = os.path.join(td, 'boxed.kicad_pcb')
        ca.write_board(board,
                       segments=[(a, b, c, d, 0.2, layer, 1) for a, b, c, d in box
                                 for layer in ('F.Cu', 'B.Cu')],
                       footprints=[dict(ref=r, x=px, y=py, net_id=2, net_name='B', size=s)
                                   for r, px, py, s in PADS])
        pcb = parse_kicad_pcb(board)
    cfg = GridRouteConfig(layers=['F.Cu', 'B.Cu'], track_width=0.4, clearance=0.15,
                          grid_step=0.05, via_size=0.6, via_drill=0.3)
    return pcb, cfg, build_base_obstacle_map(pcb, cfg, [2], static_base=True)


@contextlib.contextmanager
def patched(name, value):
    real = getattr(ser, name)
    setattr(ser, name, value)
    try:
        yield real
    finally:
        setattr(ser, name, real)


def run_taps(half, after_search=None, no_skip=False, reverse_sources=False):
    """Phase 1, then the taps with every tap search and state reading
    recorded. after_search(obstacles, pcb) runs after the first tap search.
    no_skip makes every state reading unequal, so no search is skipped.
    reverse_sources reverses the launch rows of every pass after the first
    search."""
    pcb, cfg, obs = fixture(half)
    pad_info = get_multipoint_net_pads(pcb, 2, cfg)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        main = ser.route_multipoint_main(pcb, 2, cfg, obs, pad_info)
    searches = []
    real_search = ser._route_with_via_unblock

    def spy(router, obstacles, config, sources, targets, *a, **k):
        res = real_search(router, obstacles, config, sources, targets, *a, **k)
        searches.append(dict(sources=list(sources), targets=list(targets),
                             waypoints=list(k.get('waypoints') or []),
                             outcome=(res[0], res[1], list(res[2]), list(res[3]))))
        if after_search and len(searches) == 1:
            after_search(obstacles, pcb)
        return res

    real_launch_rows = ser._clear_launch_rows

    def launch_rows(*a, **k):
        rows = real_launch_rows(*a, **k)
        return list(reversed(rows)) if searches else rows

    states = []
    real_state = ser._tap_search_state

    def state(obstacles, pcb_data):
        states.append(real_state(obstacles, pcb_data))
        return object() if no_skip else states[-1]

    regs0 = ser._UNBLOCK_VIA_REGISTRATIONS
    with contextlib.ExitStack() as st:
        st.enter_context(patched('_route_with_via_unblock', spy))
        st.enter_context(patched('_tap_search_state', state))
        if reverse_sources:
            st.enter_context(patched('_clear_launch_rows', launch_rows))
        with contextlib.redirect_stdout(out):
            taps = ser.route_multipoint_taps(pcb, 2, cfg, obs, main)
    return dict(taps=taps or {}, log=out.getvalue(), searches=searches, states=states,
                registrations=ser._UNBLOCK_VIA_REGISTRATIONS - regs0)


def summary(taps):
    blocking = {k: (sorted(v[0]), v[1], {d: sorted(c) for d, c in v[2].items()})
                for k, v in (taps.get('failed_edge_blocking') or {}).items()}
    return dict(failed_pads=taps.get('failed_pads_info'), blocking=blocking,
                edges_failed=taps.get('tap_edges_failed'),
                iterations=taps.get('iterations'),
                segments=sorted((s.start_x, s.start_y, s.end_x, s.end_y, s.width, s.layer)
                                for s in taps.get('new_segments') or []),
                vias=sorted((v.x, v.y, v.size, v.drill) for v in taps.get('new_vias') or []))


def main():
    fab_tiers.set_escalation_policy('fab')

    section('1. tight box: the fallback repeats a search that changed nothing')
    skip = run_taps(0.35)
    check('fixture: the tap into P1 failed without an unblock via',
          'Failed to route MST edge' in skip['log'] and skip['registrations'] == 0,
          f"{skip['registrations']} registration(s)")
    check('fixture: the orphan fallback retried P1', FALLBACK_LINE in skip['log'])
    check('the fallback is skipped', SKIP_LINE in skip['log'])
    check('one tap search ran', len(skip['searches']) == 1, str(len(skip['searches'])))
    control = run_taps(0.35, no_skip=True)
    check('control: the fallback runs', SKIP_LINE not in control['log']
          and len(control['searches']) == 2, str(len(control['searches'])))
    if len(control['searches']) == 2:
        first, again = control['searches']
        check('control: the repeat had the same sources, targets and waypoints',
              (first['sources'], first['targets'], first['waypoints'])
              == (again['sources'], again['targets'], again['waypoints']))
        check('control: the repeat failed with the same iterations and frontiers',
              first['outcome'][0] is None and first['outcome'] == again['outcome'],
              f"iterations {first['outcome'][1]} vs {again['outcome'][1]}")
    check('the skip and the control return the same failures, frontiers, iterations and copper',
          summary(skip['taps']) == summary(control['taps']))

    section('2. 0.5 mm box: the failed search registered an unblock via')
    run = run_taps(0.5)
    check('fixture: the tap into P1 failed after an unblock via',
          'Failed to route MST edge' in run['log'] and run['registrations'] > 0,
          f"{run['registrations']} registration(s)")
    check('the fallback runs', FALLBACK_LINE in run['log'] and SKIP_LINE not in run['log']
          and len(run['searches']) == 2, str(len(run['searches'])))

    section('3. tight box, the state changed during the failed search')

    def add_free_via(obstacles, pcb):
        obstacles.add_free_via(10, 10)

    def bump_epoch(obstacles, pcb):
        pcb._copper_epoch = getattr(pcb, '_copper_epoch', 0) + 1

    for label, change in (('a free via added directly', add_free_via),
                          ('a copper epoch bump', bump_epoch)):
        run = run_taps(0.35, after_search=change)
        check(f'{label}: the fallback runs',
              FALLBACK_LINE in run['log'] and SKIP_LINE not in run['log']
              and len(run['searches']) == 2 and run['registrations'] == 0,
              f"{len(run['searches'])} search(es), {run['registrations']} registration(s)")

    section('4. tight box, the fallback reads the same sources in reverse order')
    run = run_taps(0.35, reverse_sources=True)
    check('the fallback runs', FALLBACK_LINE in run['log'] and SKIP_LINE not in run['log']
          and len(run['searches']) == 2 and run['registrations'] == 0,
          f"{len(run['searches'])} search(es), {run['registrations']} registration(s)")
    # Readings: before the failed search, after it, before the fallback.
    check('fixture: the three state readings are equal',
          len(run['states']) >= 3 and run['states'][0] == run['states'][1] == run['states'][2],
          f"{len(run['states'])} reading(s)")
    if len(run['searches']) == 2:
        first, again = run['searches']
        check('fixture: only the order of the sources differs',
              first['sources'] != again['sources']
              and sorted(first['sources']) == sorted(again['sources'])
              and (first['targets'], first['waypoints'])
              == (again['targets'], again['waypoints']))

    if FAILS:
        print(f'\nFAIL: {len(FAILS)} check(s): ' + '; '.join(FAILS))
        return 1
    print('\nALL CHECKS PASSED')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
