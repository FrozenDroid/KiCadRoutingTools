#!/usr/bin/env python3
"""--branch-necks: a tap edge whose cheapest way crosses a branch goes around
the branch.

A branch (test_branch_necks) carries its own pad's current only, so new
copper of the net that touches one is refused. The tap and rescue searches
did not see the branch as an obstacle: where their cheapest way crossed it,
the edge and the rescue's gap failed although a way around the branch
existed, and the final reconciliation, which starts from the written board
and knows no branches, then landed the pad on the branch.

Fixture, F.Cu only, net A at 1.2 mm: the trunk runs down from T1 (10, 22) to
T2 (10, 40). P1 (21, 22) lies in a slot of B 1 mm wide, so a branch leads to
it from T1. C1 (14, 16) lies above the branch. A wall of B from (12, 4) to
(12, 21) parts C1 from T1, so C1's cheapest way crosses the branch. The ways
around it lead over the wall's top and around the slot's far end.

Checks: P1 is reached over a branch, every pad of A is connected, no track of
A runs from C1 onto the branch, and the tap search finds C1's way.

    python3 tests/test_branch_detour.py
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ('py_router', 'rust_router', 'tests', os.path.join('tests', 'oracle')):
    sys.path.insert(0, os.path.join(ROOT, _d))

from constraint_agreement import write_board                 # noqa: E402
from kicad_parser import parse_kicad_pcb                     # noqa: E402
from run_utils import check as run_check, evidence, tool     # noqa: E402

RUN_ALL_TIMEOUT = 300
CLEARANCE = 0.2
fails = []


def check(name, ok, detail=''):
    print(('PASS' if ok else 'FAIL') + f': {name}' + (f' -- {detail}' if detail else ''))
    if not ok:
        fails.append(name)


def pad(ref, x, y, size=1.0):
    return {'ref': ref, 'x': x, 'y': y, 'net_id': 1, 'net_name': 'A', 'size': size}


tmp = tempfile.mkdtemp(prefix='tbranchdetour_')
try:
    src, out = (os.path.join(tmp, n) for n in ('in.kicad_pcb', 'out.kicad_pcb'))
    write_board(src,
                footprints=[pad('T1', 10, 22), pad('T2', 10, 40),
                            pad('P1', 21, 22, 0.4), pad('C1', 14, 16)],
                segments=[(12, 4, 12, 21, 0.25, 'F.Cu', 2),
                          (16.5, 21.4, 24, 21.4, 0.2, 'F.Cu', 2),
                          (16.5, 22.6, 24, 22.6, 0.2, 'F.Cu', 2),
                          (24, 21.4, 24, 22.6, 0.2, 'F.Cu', 2)],
                edge=(0, 0, 40, 50))
    r = run_check([sys.executable, '-X', 'utf8', tool('route.py'), src, out,
                   '--nets', 'A', '--layers', 'F.Cu',
                   '--track-width', '0.25', '--clearance', str(CLEARANCE),
                   '--via-size', '0.6', '--via-drill', '0.3',
                   '--escalation', 'off', '--branch-necks',
                   '--power-nets', 'A', '--power-nets-widths', '1.2'],
                  accept=True)
    log = r.stdout + r.stderr
    evidence(out, 'routed board')
    check("P1 is reached over a branch", 'routed as a branch to a lone pad' in log)
    r = run_check([sys.executable, '-X', 'utf8', tool('check_connected.py'), out,
                   '--nets', 'A'], accept=True)
    check("every pad of A is connected", 'ALL NETS FULLY CONNECTED' in r.stdout,
          r.stdout[-300:])
    onto = [(s.start_x, s.start_y, s.end_x, s.end_y)
            for s in parse_kicad_pcb(out).segments
            if s.net_id == 1 and min(s.start_y, s.end_y) < 21
            and max(s.start_y, s.end_y) > 21 and max(s.start_x, s.end_x) < 24]
    check("no track runs from C1 onto the branch", not onto, str(onto))
    check("the tap search finds the way", 'Rescuing A' not in log)
    r = run_check([sys.executable, '-X', 'utf8', tool('check_drc.py'), out,
                   '--clearance', str(CLEARANCE)], accept=True)
    check("DRC clean at the routed clearance", 'NO DRC VIOLATIONS' in r.stdout,
          r.stdout[-300:])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if fails:
    print(f"FAILED {len(fails)}: " + '; '.join(fails))
    sys.exit(1)
print("ALL PASS")
