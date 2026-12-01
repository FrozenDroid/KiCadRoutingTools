#!/usr/bin/env python3
"""--centre-ends: a track this run lays that ends on a pad or via off its
centre gets a connector on to the centre (pcb_modification.centre_track_ends).

The router ends tracks on its grid, so an end on a pad or via lies off its
centre. KiCad counts the end as connected, but a designer expects the track to
end at the centre, and KiCad's track_not_centered_on_via reports it at a via.

Board: net 1 with a 1.6 mm square pad at (0, 0) and a 0.6 mm via at (5, 0);
a 0.25 mm F.Cu track from (0.1, 0.04) to (4.8, 0.1), clearance 0.15.

  1. The pad and the via each get a connector from the track's end to their
     centre, at the track's width and on its layer.
  2. A pad or via that a track of the net already ends on at its centre gets
     none, and neither does input copper's end.
  3. A track end that only its round end joins to the pad (the end 0.05 mm
     outside the pad's edge) gets a connector too.
  4. An end narrower than the net's track width, a necked pad entry, keeps
     its place.
  5. A via at the pad's centre and the pad get one connector between them.
  6. A connector that would pass a foreign pad within clearance stops at the
     farthest point toward the centre that keeps clear.

    python3 tests/test_centre_ends.py
"""
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ('py_router', 'rust_router', 'tests'):
    sys.path.insert(0, os.path.join(ROOT, _d))

from kicad_parser import BoardInfo, Net                            # noqa: E402
from routing_config import GridRouteConfig                         # noqa: E402
from check_drc import segment_pad_gap                              # noqa: E402
from pcb_modification import centre_track_ends                     # noqa: E402
from synth import make_pad, make_pcb, make_seg, make_via           # noqa: E402

RUN_ALL_TIMEOUT = 60

CLR = 0.15
W = 0.25
fails = []


def check(name, ok, detail=''):
    print(('PASS' if ok else 'FAIL') + f': {name}' + (f' -- {detail}' if detail else ''))
    if not ok:
        fails.append(name)


def board(segments, extra_pads=()):
    pads = {1: [make_pad(1, 0.0, 0.0, ref='R1', num='1', net_name='/S', size_x=1.6, size_y=1.6)]}
    for p in extra_pads:
        pads.setdefault(p.net_id, []).append(p)
    return make_pcb(
        segments=segments, vias=[make_via(5.0, 0.0, size=0.6, drill=0.3)], pads_by_net=pads,
        nets={1: Net(1, '/S'), 2: Net(2, '/T')},
        board_info=BoardInfo(layers={0: 'F.Cu', 31: 'B.Cu'}, board_bounds=(-10.0, -10.0, 20.0, 10.0),
                             copper_layers=['F.Cu', 'B.Cu']))


cfg = GridRouteConfig(layers=['F.Cu', 'B.Cu'], track_width=W, clearance=CLR, grid_step=0.1)


def ends(c):
    return ((round(c.start_x, 4), round(c.start_y, 4)), (round(c.end_x, 4), round(c.end_y, 4)))


print("1. the pad and the via get a connector to their centre")
t = make_seg(0.1, 0.04, 4.8, 0.1, width=W)
pcb = board([t])
got = centre_track_ends(pcb, {1}, {id(t)}, cfg)
check("two connectors", sorted(ends(c) for c in got)
      == [((0.1, 0.04), (0.0, 0.0)), ((4.8, 0.1), (5.0, 0.0))], [ends(c) for c in got])
check("at the track's width and layer", all(c.width == W and c.layer == 'F.Cu' for c in got))
check("on the board", all(c in pcb.segments for c in got))

print("2. a centre that copper already reaches, and input copper, get none")
t = make_seg(0.1, 0.04, 4.8, 0.1, width=W)
at_centre = make_seg(0.0, 0.0, 0.0, -2.0, width=W)
pcb = board([t, at_centre])
got = centre_track_ends(pcb, {1}, {id(t), id(at_centre)}, cfg)
check("only the via's", [ends(c) for c in got] == [((4.8, 0.1), (5.0, 0.0))], [ends(c) for c in got])
t = make_seg(0.1, 0.04, 4.8, 0.1, width=W)
check("input copper: none", centre_track_ends(board([t]), {1}, set(), cfg) == [])

print("3. an end just outside the pad that its round end joins")
t = make_seg(0.85, 0.0, 0.85, -3.0, width=W)
got = centre_track_ends(board([t]), {1}, {id(t)}, cfg)
check("a connector to the centre", [ends(c) for c in got] == [((0.85, 0.0), (0.0, 0.0))],
      [ends(c) for c in got])

print("4. an end narrower than the net's track width keeps its place")
t = make_seg(0.1, 0.04, 4.8, 0.1, width=0.2)
check("no connector", centre_track_ends(board([t]), {1}, {id(t)}, cfg) == [])

print("5. a via in the pad's centre: one connector serves both")
t = make_seg(0.3, 0.0, 0.3, -3.0, width=W)
pcb = board([t])
pcb.vias = [make_via(0.0, 0.0, size=0.6, drill=0.3)]
got = centre_track_ends(pcb, {1}, {id(t)}, cfg)
check("one connector", [ends(c) for c in got] == [((0.3, 0.0), (0.0, 0.0))], [ends(c) for c in got])

print("6. a foreign pad within clearance of the straight connector")
# A wide track ends 0.2 mm past a narrow pad's end, along its axis, and the
# foreign pad sits beside the pad's left half: the connector is wider than the
# pad, so its edge comes within clearance of the foreign pad there.
W4 = 0.5
cfg.power_net_widths = {1: W4}
own = make_pad(1, 0.0, 0.0, ref='R1', num='1', net_name='/S', size_x=2.0, size_y=0.3)
foreign = make_pad(2, -0.25, 0.5, ref='R2', num='1', net_name='/T', size_x=0.5, size_y=0.3)
t = make_seg(1.2, 0.0, 4.0, 0.0, width=W4)
pcb = board([t])
pcb.pads_by_net = {1: [own], 2: [foreign]}
got = centre_track_ends(pcb, {1}, {id(t)}, cfg)
c = got[0] if got else None
check("one connector from the end", c is not None and (c.start_x, c.start_y) == (1.2, 0.0),
      [ends(x) for x in got])
if c is not None:
    gap = segment_pad_gap(c.start_x, c.start_y, c.end_x, c.end_y, foreign) - W4 / 2.0
    check("it keeps clearance", gap >= CLR - 1e-4, f"{gap:.4f}")
    # The connector's centre line clears the foreign pad's corner (0, 0.35) by
    # the clearance plus its half width from x = 0.1936 on.
    farthest = math.sqrt((CLR + W4 / 2.0) ** 2 - 0.35 ** 2)
    check("it stops at the farthest clear point toward the centre",
          c.end_y == 0.0 and abs(c.end_x - farthest) < 0.005, f"{c.end_x:.4f} vs {farthest:.4f}")

# The track ends on a pad with a via at its centre, and a foreign pad stops the
# connector short of it.
t = make_seg(0.5, 0.0, 4.0, 0.0, width=W4)
pcb = board([t])
pcb.pads_by_net = {1: [own], 2: [make_pad(2, 0.0, 0.45, ref='R2', num='1', net_name='/T',
                                          size_x=0.2, size_y=0.2)]}
pcb.vias = [make_via(0.0, 0.0, size=0.6, drill=0.3)]
got = centre_track_ends(pcb, {1}, {id(t)}, cfg)
check("a via at the pad's centre and a connector stopped short: still one connector",
      len(got) == 1 and got[0].end_x > 0.0, [ends(x) for x in got])

if fails:
    print(f"\n{len(fails)} FAILED")
    sys.exit(1)
print("\nall passed")
