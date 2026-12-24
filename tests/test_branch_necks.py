#!/usr/bin/env python3
"""--branch-necks: under --escalation off a wide net reaches a pad that no
other pad of the net joins over a branch narrower than its width, where the
net's width does not fit, and launches no later edge from that branch.

Plain ``off`` lets a wide net narrow only within PAD_ENTRY_NECK_MM of a pad
(#1452), so a pad that only a narrow track reaches over a longer stretch --
the small pads of a supply net's low-current parts -- left the net open. A
tap edge to such a pad carries that pad's current only, so with
--branch-necks it may route at the neck width and keep the net's width
wherever it fits.

Fixture: tests/fixtures/1452 -- a QFN whose west pin is on VCC, two 0805
capacitors on VCC 6-10 mm away, F.Cu only. At a 1.2 mm net width no track of
1.2 mm lands within the allowance of the pin (test_1452, check 4).

Checks:
  1. Unit: the branch neck is allowed only under ``off`` with the flag.
  1b. Unit: new copper that crosses a branch on its layer, or ends on it,
     touches it; removing the branch's copper, or dropping the result that
     laid it, forgets the branch, and restoring its copper recalls it.
  2. Unit: the static box-in verdict gives the clearance the map was stamped
     at -- the widest class among the routed nets -- not the run's base.
  3. End to end, ``off`` with --branch-necks, net at 1.2 mm: all three pads
     connected, DRC clean at the routed clearance, the log names the branch,
     the trunk between the capacitors keeps 1.2 mm beyond their pad
     entries, nothing is below the 0.25 mm request, and narrow copper beyond
     the pad entry ends in the QFN pin.
  4. End to end, the same QFN with its next pin on VCC too: both pins
     connected, and the second pin's edge does not start on the first pin's
     branch.
  5. End to end, as 3 with the QFN pin given as --feed-pad: no branch, and
     the pin stays open as under plain ``off``.

    python3 tests/test_branch_necks.py
"""
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ('py_router', 'rust_router', 'tests'):
    sys.path.insert(0, os.path.join(ROOT, _d))

import fab_tiers                                             # noqa: E402
from kicad_parser import parse_kicad_pcb                     # noqa: E402
from routing_config import GridRouteConfig                   # noqa: E402
from routing_defaults import PAD_ENTRY_NECK_MM               # noqa: E402
from routing_diagnostics import static_boxin_hint            # noqa: E402
from run_utils import check as run_check, evidence, tool     # noqa: E402
from single_ended_routing import _branch_neck_allowed        # noqa: E402

RUN_ALL_TIMEOUT = 300
FIXTURE = os.path.join(ROOT, 'tests', 'fixtures', '1452', 'neck.kicad_pcb')
NET_W, TRACK_W, CLEARANCE = 1.2, 0.25, 0.2
fails = []


def check(name, ok, detail=''):
    print(('PASS' if ok else 'FAIL') + f': {name}' + (f' -- {detail}' if detail else ''))
    if not ok:
        fails.append(name)


# ---- 1. the gate ------------------------------------------------------------
print("1. _branch_neck_allowed")
prev = fab_tiers.get_escalation_policy()
try:
    fab_tiers.set_escalation_policy('off')
    check("off with the flag: allowed",
          _branch_neck_allowed(GridRouteConfig(branch_necks=True)))
    check("off without the flag: refused",
          not _branch_neck_allowed(GridRouteConfig()))
    check("off with the flag but no neck-down: refused",
          not _branch_neck_allowed(GridRouteConfig(branch_necks=True,
                                                   power_tap_neckdown=False)))
    for pol in ('fab', 'board'):
        fab_tiers.set_escalation_policy(pol)
        check(f"{pol}: not a branch neck (the ladder narrows already)",
              not _branch_neck_allowed(GridRouteConfig(branch_necks=True)))
finally:
    fab_tiers.set_escalation_policy(*prev)

# ---- 1b. the branch registry ------------------------------------------------
print("1b. lands_on_branch and forget_branch_copper")
import types                                                 # noqa: E402
from kicad_parser import Segment, Via                        # noqa: E402
from pcb_modification import (add_route_to_pcb_data,         # noqa: E402
                              remove_route_from_pcb_data)
from single_ended_routing import (lands_on_branch, on_branch,  # noqa: E402
                                  register_branch)
_pcb = types.SimpleNamespace(segments=[], vias=[], pads_by_net={}, nets={})
_br = Segment(0.0, 0.0, 10.0, 0.0, 0.2, 'F.Cu', 5)
_pcb.segments.append(_br)
register_branch(_pcb, 5, [_br], [], None)
_cross = Segment(5.0, -3.0, 5.0, 3.0, 0.5, 'F.Cu', 5)
_under = Segment(5.0, -3.0, 5.0, 3.0, 0.5, 'B.Cu', 5)
_via = Via(5.0, 3.0, 0.6, 0.3, ['F.Cu', 'B.Cu'], 5)
check("a track that crosses a branch mid-segment touches it",
      lands_on_branch(_pcb, 5, [_cross]))
check("the same track on another layer doesn't",
      not lands_on_branch(_pcb, 5, [_under]))
check("a track that ends on a branch touches it",
      lands_on_branch(_pcb, 5, [Segment(5.0, 3.0, 5.0, 0.05, 0.5, 'B.Cu', 5)]))
check("a via clear of the branch doesn't", not lands_on_branch(_pcb, 5, [], [_via]))
remove_route_from_pcb_data(_pcb, {'new_segments': [_br], 'new_vias': []})
check("removing the branch's copper forgets the branch",
      not on_branch(_pcb, 5, 5.0, 0.0) and not lands_on_branch(_pcb, 5, [_cross]))
add_route_to_pcb_data(_pcb, {'new_segments': [_br], 'new_vias': []})
check("restoring it recalls the branch", lands_on_branch(_pcb, 5, [_cross]))
remove_route_from_pcb_data(_pcb, {'new_segments': [_br], 'new_vias': []})
from single_ended_routing import uncommit_dropped_result    # noqa: E402
_kept_seg = Segment(0.0, 5.0, 10.0, 5.0, 0.2, 'F.Cu', 5)
_drop_seg = Segment(0.0, 9.0, 10.0, 9.0, 0.2, 'F.Cu', 5)
register_branch(_pcb, 5, [_kept_seg], [], None)
register_branch(_pcb, 5, [_drop_seg], [], None)
uncommit_dropped_result(_pcb, {'new_segments': [_kept_seg, _drop_seg]},
                        kept={'new_segments': [_kept_seg]})
check("a dropped result's branch is forgotten, the kept result's stays",
      on_branch(_pcb, 5, 5.0, 5.0) and not on_branch(_pcb, 5, 5.0, 9.0))

# ---- 1c. feed pads ----------------------------------------------------------
print("1c. _feeds")
from single_ended_routing import _feeds                     # noqa: E402
_cfg = GridRouteConfig(feed_pads=frozenset({('J1', 'A4'), ('#ab-12', '1')}))
_pad = lambda r, n: types.SimpleNamespace(component_ref=r, pad_number=n)  # noqa: E731
check("a listed pad feeds", _feeds(_cfg, _pad('J1', 'A4')))
check("a repeated reference's later footprint feeds too", _feeds(_cfg, _pad('J1~2', 'A4')))
check("a footprint without a reference is keyed by its uuid", _feeds(_cfg, _pad('#ab-12', '1')))
check("another pad doesn't", not _feeds(_cfg, _pad('J1', 'A5')))
check("without --feed-pad nothing does", not _feeds(GridRouteConfig(), _pad('J1', 'A4')))

# ---- 2. the verdict's clearance ---------------------------------------------
print("2. static_boxin_hint geometry")
cfg = GridRouteConfig(track_width=0.2, clearance=0.15)
cfg.set_net_clearances({7: 0.3}, [7])
base = {'failed': True, 'iterations_forward': 50, 'iterations_backward': 1}
hint, verdict = static_boxin_hint(base, cfg, return_verdict=True)
check("the verdict gives the routed class's 0.3 mm, not the base 0.15 mm",
      (verdict or {}).get('geometry', {}).get('clearance') == 0.3, str(verdict))
check("... and so does the hint", 'clearance 0.3,' in hint, hint)
plain = GridRouteConfig(track_width=0.2, clearance=0.15)
_, verdict0 = static_boxin_hint(base, plain, return_verdict=True)
check("control: without classes the verdict gives the base clearance",
      (verdict0 or {}).get('geometry', {}).get('clearance') == 0.15, str(verdict0))


# ---- 3./4. end to end -------------------------------------------------------
def route(tmp, board, name, extra=()):
    out = os.path.join(tmp, f'{name}.kicad_pcb')
    r = run_check([sys.executable, '-X', 'utf8', tool('route.py'), board, out,
                   '--nets', 'VCC', '--layers', 'F.Cu',
                   '--track-width', str(TRACK_W), '--clearance', str(CLEARANCE),
                   '--via-size', '0.6', '--via-drill', '0.3',
                   '--escalation', 'off', '--branch-necks',
                   '--power-nets', 'VCC', '--power-nets-widths', str(NET_W),
                   *extra],
                  accept=True)
    return evidence(out, 'routed board'), r.stdout + r.stderr


def seg_len(s):
    return math.hypot(s.end_x - s.start_x, s.end_y - s.start_y)


def pad_dist(x, y, p):
    dx = max(abs(x - p.global_x) - (p.size_x or 0) / 2, 0.0)
    dy = max(abs(y - p.global_y) - (p.size_y or 0) / 2, 0.0)
    return math.hypot(dx, dy)


def connected(out):
    r = run_check([sys.executable, '-X', 'utf8', tool('check_connected.py'), out,
                   '--nets', 'VCC'], accept=True)
    return 'ALL NETS FULLY CONNECTED' in r.stdout, r.stdout[-300:]


def narrow_pieces(segs):
    """The connected pieces of `segs` below the net's width: (length, ends)."""
    narrow = [s for s in segs if s.width < NET_W - 1e-6]
    parent = {}

    def find(q):
        parent.setdefault(q, q)
        while parent[q] != q:
            parent[q] = parent[parent[q]]
            q = parent[q]
        return q
    for s in narrow:
        a = find((round(s.start_x, 4), round(s.start_y, 4)))
        b = find((round(s.end_x, 4), round(s.end_y, 4)))
        parent[a] = b
    pieces = {}
    for s in narrow:
        r = find((round(s.start_x, 4), round(s.start_y, 4)))
        L, pts = pieces.get(r, (0.0, []))
        pieces[r] = (L + seg_len(s), pts + [(s.start_x, s.start_y), (s.end_x, s.end_y)])
    return list(pieces.values())


def trunk_path(segs, a, b):
    """The segments of a path through `segs` from pad `a` to pad `b`, or None."""
    from collections import deque

    def key(x, y):
        return (round(x, 4), round(y, 4))
    adj = {}
    for s in segs:
        u, v = key(s.start_x, s.start_y), key(s.end_x, s.end_y)
        adj.setdefault(u, []).append((v, s))
        adj.setdefault(v, []).append((u, s))
    start = [n for n in adj if pad_dist(n[0], n[1], a) < 1e-3]
    prev = {n: None for n in start}
    todo = deque(start)
    while todo:
        n = todo.popleft()
        if pad_dist(n[0], n[1], b) < 1e-3:
            out = []
            while prev[n] is not None:
                n, s = prev[n]
                out.append(s)
            return out
        for m, s in adj.get(n, ()):
            if m not in prev:
                prev[m] = (n, s)
                todo.append(m)
    return None


tmp = tempfile.mkdtemp(prefix='tbranch_')
try:
    print("3. off --branch-necks, net at 1.2 mm")
    out, log = route(tmp, FIXTURE, 'one')
    ok, why = connected(out)
    check("all VCC pads connected (check_connected)", ok, why)
    r = run_check([sys.executable, '-X', 'utf8', tool('check_drc.py'), out,
                   '--clearance', str(CLEARANCE)], accept=True)
    check("DRC clean at the routed clearance", 'NO DRC VIOLATIONS' in r.stdout,
          r.stdout[-300:])
    check("the log names the branch", 'routed as a branch to a lone pad' in log)
    pcb = parse_kicad_pcb(out)
    vcc = next(n for n, net in pcb.nets.items() if net.name == 'VCC')
    segs = [s for s in pcb.segments if s.net_id == vcc]
    pads = list(pcb.pads_by_net.get(vcc, []))
    check("the trunk keeps the net's width",
          any(abs(s.width - NET_W) < 1e-6 for s in segs))
    check("nothing narrower than --track-width",
          min(s.width for s in segs) >= TRACK_W - 1e-6,
          str(min(s.width for s in segs)))
    long_pieces = [p for p in narrow_pieces(segs) if p[0] > PAD_ENTRY_NECK_MM + 1e-6]
    check("a narrow piece runs beyond the pad entry", bool(long_pieces),
          str([round(p[0], 3) for p in narrow_pieces(segs)]))
    pin = next(p for p in pads if p.component_ref == 'U1')
    check("a narrow piece beyond the pad entry ends in the QFN pin",
          any(min(pad_dist(x, y, pin) for x, y in p[1]) < 1e-3 for p in long_pieces),
          str(long_pieces))
    caps = [p for p in pads if p.component_ref != 'U1']
    trunk = trunk_path(segs, caps[0], caps[1])
    check("the copper between the two capacitors is found", trunk is not None)
    thin = [s for s in trunk or [] if s.width < NET_W - 1e-6
            and min(pad_dist(x, y, q) for q in caps
                    for x, y in ((s.start_x, s.start_y), (s.end_x, s.end_y)))
            > PAD_ENTRY_NECK_MM + 1e-6]
    check("the trunk between the capacitors keeps the net's width beyond the "
          "pad entries", not thin,
          str([(s.start_x, s.start_y, s.end_x, s.end_y, s.width) for s in thin]))

    print("4. off --branch-necks, two QFN pins on VCC")
    with open(FIXTURE) as f:
        text = f.read()
    # Pin 5, next to pin 4 (VCC) on the QFN's west side, joins VCC.
    m = re.search(r'\(pad "5" smd roundrect.*?\(net "N5"\)', text, re.S)
    check("the fixture's pin 5 is on N5", m is not None)
    two = os.path.join(tmp, 'two.kicad_pcb')
    with open(two, 'w') as f:
        f.write(text[:m.start()] + m.group(0).replace('(net "N5")', '(net "VCC")')
                + text[m.end():])
    out, log = route(tmp, two, 'two_out')
    ok, why = connected(out)
    check("all four VCC pads connected (check_connected)", ok, why)
    r = run_check([sys.executable, '-X', 'utf8', tool('check_drc.py'), out,
                   '--clearance', str(CLEARANCE)], accept=True)
    check("DRC clean at the routed clearance", 'NO DRC VIOLATIONS' in r.stdout,
          r.stdout[-300:])
    pcb = parse_kicad_pcb(out)
    vcc = next(n for n, net in pcb.nets.items() if net.name == 'VCC')
    segs = [s for s in pcb.segments if s.net_id == vcc]
    pins = [p for p in pcb.pads_by_net.get(vcc, []) if p.component_ref == 'U1']
    check("two QFN pins on VCC", len(pins) == 2, str(len(pins)))
    # A pin's branch is the narrow copper that touches it. No piece of narrow
    # copper longer than the pad entry touches both pins: the second pin's
    # edge started on the trunk, not on the first pin's branch.
    shared = [p for p in narrow_pieces(segs)
              if p[0] > PAD_ENTRY_NECK_MM + 1e-6
              and all(min(pad_dist(x, y, q) for x, y in p[1]) < 1e-3 for q in pins)]
    check("no branch beyond the pad entry feeds both pins", not shared,
          str([round(p[0], 3) for p in shared]))

    print("5. off --branch-necks with the QFN pin as a --feed-pad")
    out, log = route(tmp, FIXTURE, 'feed', ('--feed-pad', 'U1', '4'))
    check("the log names no branch", 'routed as a branch to a lone pad' not in log)
    pcb = parse_kicad_pcb(out)
    vcc = next(n for n, net in pcb.nets.items() if net.name == 'VCC')
    segs = [s for s in pcb.segments if s.net_id == vcc]
    long_pieces = [p for p in narrow_pieces(segs) if p[0] > PAD_ENTRY_NECK_MM + 1e-6]
    check("no narrow piece runs beyond a pad entry", not long_pieces,
          str([round(p[0], 3) for p in long_pieces]))
    r = subprocess.run([sys.executable, '-X', 'utf8', tool('check_connected.py'), out,
                        '--nets', 'VCC'], capture_output=True, text=True)
    check("the feed pad stays open, as in plain off",
          r.returncode == 1 and 'ALL NETS FULLY CONNECTED' not in r.stdout,
          r.stdout[-300:])
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print()
if fails:
    print(f"FAILED {len(fails)}: " + '; '.join(fails))
    sys.exit(1)
print("ALL PASS")
