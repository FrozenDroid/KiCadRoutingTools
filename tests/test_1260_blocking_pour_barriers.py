#!/usr/bin/env python3
"""Where a pour barrier (#1260) blocks instead of costing extra.

A run prices the pour islands that it could only cut, and a route may cross
one. These block them (pour_guard.blocking):

  * the cut-pour repair (pour_cut_exchange) holds the joined piece while it
    moves the route that cut it. With a price, SIG's straight way across the
    2 mm neck of the pour is cheaper than the way round it, so the route goes
    back where it was and the repair is undone (needs KiCad's Python);
  * the base map of a KICAD_PLAN_TOGETHER plan, which reads no prices: the
    plan takes both nets round the pour;
  * a run with KICAD_POUR_BARRIER_BLOCK=1: SIG2, whose only way is across the
    pour, stays open, and no pour_cuts row is written. The bus step sets it
    for its route.py calls (awx_settings.ROUTER_ENV), because its router step
    throws away a run with such a row;
  * a pad tap, which keeps a via inside a priced island as its last resort.
    With a blocked one the pad stays untapped.

    python3 tests/test_1260_blocking_pour_barriers.py
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ('py_router', 'tests'):
    sys.path.insert(0, os.path.join(ROOT, _d))

import run_utils                                              # noqa: E402
import test_1260_pour_guard as guard_board                    # noqa: E402
import test_pour_cut_exchange as cut_board                    # noqa: E402
from test_1260_pour_cut_audit import write_crosscut           # noqa: E402

RUN_ALL_TIMEOUT = 900
failures = []


def check(label, ok, detail=''):
    print(f"  [{'ok' if ok else 'FAIL'}] {label}"
          + (f" ({detail})" if detail else ''))
    if not ok:
        failures.append(label)


def write_neck(path):
    """test_pour_cut_exchange's board with a 2 mm neck in the GND pour between
    a row of GND pins (J2) and U1, and SIG's SMD pads on B.Cu at the ends of
    its track across that neck."""
    cut_board.build(path)
    s = open(path, encoding='utf-8').read()
    for y in ('-8.8', '8.8'):
        a = ('thru_hole circle\n\t\t\t(at 0 %s)\n\t\t\t(size 1 1)\n\t\t\t'
             '(drill 0.5)\n\t\t\t(layers "*.Cu" "*.Mask")' % y)
        assert a in s, 'BROKEN TEST: SIG has no such pad'
        s = s.replace(a, 'smd circle\n\t\t\t(at 0 %s)\n\t\t\t(size 1 1)\n\t\t\t'
                         '(layers "B.Cu" "B.Mask")' % y)
    i = s.index('(zone')
    zone = s[i:]
    k = zone.index('(pts', zone.index('(polygon'))
    depth = 0
    for e in range(k, len(zone)):
        depth += (zone[e] == '(') - (zone[e] == ')')
        if depth == 0:
            break
    pts = [(7.4, 1), (9.4, 1), (9.4, 9), (11.2, 9), (11.2, 7), (19, 7), (19, 13),
           (11.2, 13), (11.2, 11), (9.4, 11), (9.4, 19), (7.4, 19)]
    s = s[:i] + zone[:k] + '(pts ' + ' '.join('(xy %g %g)' % p for p in pts) + ')' + zone[e + 1:]
    pads = ''.join(
        '\n(pad "%d" thru_hole circle (at 0 %g) (size 1.6 1.6) (drill 0.8) '
        '(layers "*.Cu" "*.Mask") (net "GND") (uuid "%s"))'
        % (n + 1, 1.8 * n - 9, cut_board._u()) for n in range(11))
    fp = ('\n(footprint "" (layer "F.Cu") (uuid "%s") (at 8.4 10) (property "Reference" "J2" '
          '(at 0 0 0) (layer "F.SilkS") (uuid "%s") (effects (font (size 1.27 1.27))))%s '
          '(embedded_fonts no))\n' % (cut_board._u(), cut_board._u(), pads))
    j = s.rfind(')')
    with open(path, 'w', encoding='utf-8') as fh:
        fh.write(s[:j] + fp + s[j:])


def test_repair_goes_round_the_joined_piece(tmp):
    from kicad_exact_fill import find_kicad_python
    if find_kicad_python() is None:
        print('  SKIP: pcbnew python unavailable')
        return
    from pour_cut_exchange import _seg_key
    board = os.path.join(tmp, 'neck.kicad_pcb')
    write_neck(board)
    before, pcb, _ = cut_board.pieces(board, 'GND')
    sig = next(s for s in pcb.segments if pcb.nets[s.net_id].name == 'SIG')
    movable = {'SIG': ({_seg_key(sig)}, set())}
    out, _ids, log = cut_board.run(board, ['F.Cu', 'B.Cu'], movable)
    after = cut_board.pieces(board, 'GND')[0]
    check("the repair moves SIG round the neck and joins GND's piece",
          out['repaired'] == ['GND'] and after == before - 1, f'{before} -> {after}: {log}')
    write_neck(board)
    from kicad_oracle import oracle_net_ids_by_name
    from pour_cut_exchange import repair_cut_pieces
    text = open(board, encoding='utf-8').read()
    out = repair_cut_pieces(board, [('GND', (5.0, 10.0, 'B.Cu'), (15.0, 10.0, 'B.Cu'))], movable,
                            cut_board.config(['F.Cu', 'B.Cu']), project_from=board,
                            net_ids_by_name=oracle_net_ids_by_name(pcb.nets), log=lambda _l: None,
                            cancel_check=lambda: True)
    check("a cancelled run tries no repair",
          out['tried'] == 0 and open(board, encoding='utf-8').read() == text, str(out['tried']))


def test_plan_goes_round_the_pour(tmp):
    import env_knobs
    from kicad_parser import parse_kicad_pcb
    from plan_together import plan_run
    from pour_guard import barrier_entered, install_pour_barriers
    from routing_config import GridRouteConfig
    t = guard_board
    parts = [t._HEAD, t._pad_fp('J1', 5, 15, 'SIG'), t._pad_fp('J2', 35, 15, 'SIG'),
             t._pad_fp('J5', 5, 18, 'SIG2'), t._pad_fp('J6', 35, 18, 'SIG2'),
             t._pad_fp('J3', 20, 3, 'ZONE_NET'), t._pad_fp('J4', 20, 19.2, 'ZONE_NET')]
    corners = [(0, 0), (40, 0), (40, 30), (0, 30)]
    parts += [t._edge(*corners[i], *corners[(i + 1) % 4]) for i in range(4)]
    parts += [t._zone('ZONE_NET', [(14, 1), (26, 1), (26, 21), (14, 21)]), ')\n']
    board = os.path.join(tmp, 'plan.kicad_pcb')
    with open(board, 'w', encoding='utf-8', newline='\n') as fh:
        fh.write(''.join(parts))
    saved = os.environ.get('KICAD_PLAN_TOGETHER')
    os.environ['KICAD_PLAN_TOGETHER'] = '1'
    env_knobs.refresh()
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            pcb = parse_kicad_pcb(board)
            cfg = GridRouteConfig(layers=['F.Cu'], grid_step=0.1, clearance=0.2, track_width=0.25,
                                  via_size=0.6, via_drill=0.3)
            nets = [(n.name, i) for i, n in pcb.nets.items() if n.name in ('SIG', 'SIG2')]
            install_pour_barriers(cfg, pcb, [i for _n, i in nets], ['SIG', 'SIG2'])
            priced = [b for b in cfg.pour_barriers if not b.get('block')]
            plan_run(pcb, cfg, nets)
        routes = getattr(cfg, '_planned_routes', None) or {}
        entered = {pcb.nets[n].name: barrier_entered(cfg, pcb, r['new_segments'], r.get('new_vias') or [])
                   for n, r in routes.items()}
        check("the plan takes both nets round the pour",
              entered == {'SIG': None, 'SIG2': None}, str(entered))
        check("the run's own barriers stay priced", len(priced) == 1 and cfg.pour_barriers == priced)
    finally:
        if saved is None:
            os.environ.pop('KICAD_PLAN_TOGETHER', None)
        else:
            os.environ['KICAD_PLAN_TOGETHER'] = saved
        env_knobs.refresh()


def test_knob_leaves_the_net_open(tmp):
    src = write_crosscut(os.path.join(tmp, 'alone.kicad_pcb'), with_j1=False)
    out = os.path.join(tmp, 'alone_out.kicad_pcb')
    r = run_utils.check([sys.executable, '-X', 'utf8', run_utils.tool('route.py'), src, out,
                         '--nets', 'SIG2', '--layers', 'F.Cu', '--escalation', 'off'],
                        accept=True, env=dict(os.environ, KICAD_POUR_BARRIER_BLOCK='1'))
    log = r.stdout + r.stderr
    mins = json.loads(re.findall(r'JSON_SUMMARY_MIN: (\{.*\})', log)[-1])
    check("KICAD_POUR_BARRIER_BLOCK=1: SIG2 stays open and no pour is cut",
          mins.get('failed_single') == ['SIG2'] and 'pour_cuts' not in mins and 'Pour cut' not in log,
          str(mins))


def test_knob_values():
    import env_knobs
    saved = os.environ.pop('KICAD_POUR_BARRIER_BLOCK', None)
    try:
        for value, blocks in (('1', True), ('0', False)):
            os.environ['KICAD_POUR_BARRIER_BLOCK'] = value
            env_knobs.refresh()
            check(f"KICAD_POUR_BARRIER_BLOCK={value} {'blocks' if blocks else 'does not block'}",
                  env_knobs.POUR_BARRIER_BLOCK is blocks)
    finally:
        os.environ.pop('KICAD_POUR_BARRIER_BLOCK', None)
        if saved is not None:
            os.environ['KICAD_POUR_BARRIER_BLOCK'] = saved
        env_knobs.refresh()


def test_tap_stays_out_of_a_blocked_island(tmp):
    import pour_guard
    import single_ended_routing as ser
    from routing_config import GridCoord, GridRouteConfig
    t = guard_board
    # every site the escape of J1's pad reaches lies in this island
    poly = [(1, 11), (9, 11), (9, 19), (1, 19)]
    barrier = {'net': 'ZONE_NET', 'layer': 'F.Cu', 'polygons': [poly], 'clearance': None}

    def escape(barriers):
        pcb = t._parsed(tmp, 'full')
        cfg = GridRouteConfig(track_width=0.2, clearance=0.2, via_size=0.6, via_drill=0.3,
                              grid_step=0.05, layers=['F.Cu', 'B.Cu'])
        cfg.same_net_pad_clearance = 0.1        # no in-pad via: the escape runs
        cfg.pour_barriers = barriers
        with contextlib.redirect_stdout(io.StringIO()):
            return ser._place_shrunk_via_in_pad_impl(
                pcb.footprints['J1'].pads[0], None, cfg, pcb, t._ids(pcb)['SIG'],
                GridCoord(0.05), cfg.layers)

    real = pour_guard.barrier_via_site_filter
    pour_guard.barrier_via_site_filter = lambda *a, **k: None
    try:
        priced, blocked = escape([barrier]), escape(pour_guard.blocking([barrier]))
    finally:
        pour_guard.barrier_via_site_filter = real
    check("control: a tap cuts a priced island as its last resort", priced is not None)
    check("...and not a blocked one", blocked is None, str(blocked and blocked[0]))


def test_bus_step_blocks():
    """Every route.py run of the bus step that lays routes has the knob: the
    calls of awx/route_bus.py and the tie pass of awx/field_ties.py."""
    awx = os.path.join(ROOT, 'awx')
    sys.path.insert(0, awx)
    import awx_settings
    check("the bus step's setting is the knob",
          awx_settings.ROUTER_ENV == {'KICAD_POUR_BARRIER_BLOCK': '1'})
    src = open(os.path.join(awx, 'route_bus.py'), encoding='utf-8').read()
    calls = [m.start() for m in re.finditer(r"\[checker\('route\.py'\)", src)]
    check("...and each route.py call of route_bus.py that lays routes has it",
          len(calls) >= 2 and all('awx_settings.ROUTER_ENV' in src[i:i + 900] for i in calls),
          str(len(calls)))
    src = open(os.path.join(awx, 'field_ties.py'), encoding='utf-8').read()
    i = src.index("os.path.join(PYR, 'route.py'), src")
    check("...and field_ties._pass", 'awx_settings.ROUTER_ENV' in src[i:src.index('subprocess.run(argv', i)])


def main():
    with tempfile.TemporaryDirectory() as tmp:
        test_repair_goes_round_the_joined_piece(tmp)
        test_plan_goes_round_the_pour(tmp)
        test_knob_leaves_the_net_open(tmp)
        test_tap_stays_out_of_a_blocked_island(tmp)
    test_knob_values()
    test_bus_step_blocks()
    print(f"FAILED: {failures}" if failures else "ALL OK")
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
