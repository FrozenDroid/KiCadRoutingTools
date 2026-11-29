"""interleave_escape.py: finding interleaved connector rows.

A USB-C receptacle's D+/D- pads alternate in one column (B7 D-, A6 D+,
A7 D-, B6 D+ at 0.5 mm pitch). The pass finds such rows, picks the pads of
the via net that sit between two pads of the loop net, and the row's
neighbour pads of other nets; these tests cover that geometry. The routing
half runs on a board in tests/test_interleave_escape_tigard.py.
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'py_router'))

import interleave_escape as ie  # noqa: E402


def _pad(x, y, ref='J3', layer='F.Cu', name=''):
    return SimpleNamespace(component_ref=ref, layer=layer, global_x=x,
                           global_y=y, name=name, pad=SimpleNamespace(name=name))


def _usb_c(x=6.55, ref='J3', vertical=True):
    def at(c):
        return _pad(x, c, ref) if vertical else _pad(c, x, ref)
    dm = [at(39.25), at(40.25)]          # B7, A7
    dp = [at(39.75), at(40.75)]          # A6, B6
    return dp, dm


def test_usb_c_row_is_interleaved():
    dp, dm = _usb_c()
    rows = ie.interleaved_rows(dp, dm)
    assert len(rows) == 1
    row_dp, row_dm = rows[0]
    assert [p.global_y for p in row_dp] == [39.75, 40.75]
    assert [p.global_y for p in row_dm] == [39.25, 40.25]


def test_horizontal_row_is_interleaved():
    dp, dm = _usb_c(vertical=False)
    assert len(ie.interleaved_rows(dp, dm)) == 1


def test_nested_pads_are_not_interleaved():
    # GND A1, VBUS A4, VBUS A9, GND A12: VBUS sits between GND pads, but no
    # GND pad sits between VBUS pads -- each net joins its pads around the
    # other's from outside.
    gnd = [_pad(6.55, 37.0), _pad(6.55, 43.0)]
    vbus = [_pad(6.55, 37.8), _pad(6.55, 42.2)]
    assert ie.interleaved_rows(gnd, vbus) == []


def test_three_pads_of_a_net_is_not_a_pair_row():
    # A rail along a QFP or BGA edge: GND, SIG, GND, SIG, GND.
    gnd = [_pad(6.55, 39.25), _pad(6.55, 40.25), _pad(6.55, 41.25)]
    sig = [_pad(6.55, 39.75), _pad(6.55, 40.75)]
    assert ie.interleaved_rows(gnd, sig) == []


def test_grid_footprint_is_found():
    def fp(ref, pts):
        return SimpleNamespace(reference=ref, pads=[
            SimpleNamespace(global_x=x, global_y=y) for x, y in pts])
    bga = fp('U1', [(x * 0.8, y * 0.8) for x in range(4) for y in range(4)])
    usb = fp('J3', [(6.55, 38 + 0.5 * i) for i in range(12)]
             + [(2.0, 37.0), (2.0, 44.0), (5.0, 37.0), (5.0, 44.0)])
    pcb = SimpleNamespace(footprints={'a': bga, 'b': usb})
    assert ie._grid_footprints(pcb) == {'U1'}


def test_other_footprint_or_layer_is_another_row():
    dp, dm = _usb_c()
    dm_other = [_pad(p.global_x, p.global_y, ref='J4') for p in dm]
    assert ie.interleaved_rows(dp, dm_other) == []
    dm_back = [_pad(p.global_x, p.global_y, layer='B.Cu') for p in dm]
    assert ie.interleaved_rows(dp, dm_back) == []


def test_joins_and_enclosed_pick_the_middle_pad():
    dp, dm = _usb_c()
    row_dp, row_dm = ie.interleaved_rows(dp, dm)[0]
    joins = ie.joins_and_enclosed(row_dp, row_dm)
    assert len(joins) == 1
    p, q, between = joins[0]
    assert (p.global_y, q.global_y) == (39.75, 40.75)
    assert [v.global_y for v in between] == [40.25]       # A7
    # the other assignment: DM's join encloses DP's A6
    p, q, between = ie.joins_and_enclosed(row_dm, row_dp)[0]
    assert [v.global_y for v in between] == [39.75]


def test_neighbours_are_the_row_pads_one_pitch_out():
    dp, dm = _usb_c()
    cc1 = _pad(6.55, 38.75)        # A5, next to B7
    cc2 = _pad(6.55, 41.75)        # B5, two pitches past B6 (A8 between)
    far = _pad(9.0, 38.75)         # same footprint, another column
    cands = [('CC1', 1, [cc1, far]), ('CC2', 2, [cc2]),
             ('DP', 3, dp), ('DM', 4, dm)]
    row_dp, row_dm = ie.interleaved_rows(dp, dm)[0]
    assert ie._neighbours(cands, row_dp + row_dm) == [cc1]


def test_merge_straight_joins_collinear_cells():
    def seg(a, b):
        return {'start': a, 'end': b, 'width': 0.15, 'layer': 'F.Cu',
                'net_id': 1}
    path = [seg((0.0, 0.0), (0.05, 0.0)), seg((0.05, 0.0), (0.1, 0.0)),
            seg((0.1, 0.0), (0.15, 0.05)), seg((0.15, 0.05), (0.2, 0.1)),
            seg((0.2, 0.1), (0.2, 0.15))]
    out = ie.merge_straight(path)
    assert [(s['start'], s['end']) for s in out] == [
        ((0.0, 0.0), (0.1, 0.0)), ((0.1, 0.0), (0.2, 0.1)),
        ((0.2, 0.1), (0.2, 0.15))]


def test_merge_straight_keeps_a_reversal():
    def seg(a, b):
        return {'start': a, 'end': b, 'width': 0.15, 'layer': 'F.Cu',
                'net_id': 1}
    out = ie.merge_straight([seg((0.0, 0.0), (0.1, 0.0)),
                             seg((0.1, 0.0), (0.05, 0.0))])
    assert len(out) == 2



def test_planned_copper_holds_the_copper_not_the_net():
    # The pair's copper is held so no pass rips it, but the nets stay
    # rippable and routes may be bridged onto that copper.
    from kicad_parser import Segment, is_immutable_copper
    from pcb_modification import _sense_copper
    from protected_nets import held_net_reasons
    seg = Segment(start_x=0, start_y=0, end_x=1, end_y=0, width=0.15,
                  layer='F.Cu', net_id=7)
    seg.held_by = ie.HELD_INTERLEAVE
    pcb = SimpleNamespace(segments=[seg], vias=[],
                          nets={7: SimpleNamespace(name='USB_DP')})
    assert is_immutable_copper(seg)
    assert held_net_reasons(pcb) == {}
    assert not _sense_copper(seg)
    seg.held_by = 'sense:R1.1'
    assert held_net_reasons(pcb) == {'USB_DP': 'sense:R1.1'}


def test_net_config_uses_the_net_width():
    from dataclasses import dataclass, field

    @dataclass
    class Cfg:
        track_width: float = 0.1
        widths: dict = field(default_factory=dict)

        def get_net_track_width(self, nid, layer):
            return self.widths.get(nid, self.track_width)

        def rule_width_bounds(self, nid, layer, w):
            return w

    cfg = Cfg(widths={5: 0.2})
    assert ie._net_config(cfg, 5, 'F.Cu').track_width == 0.2
    assert ie._net_config(cfg, 6, 'F.Cu') is cfg


if __name__ == '__main__':
    # run_all.py runs each test file as a script, so the tests run here too.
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
