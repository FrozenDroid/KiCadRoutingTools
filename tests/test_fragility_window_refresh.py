"""A plane-fragility refresh rebuilds only the changed window, with the same
result as the full rebuild it replaces.

`FragilityField.refresh` runs on every commit, rip and restore. It carves
copper with array operations and splices in only the grid rows of the window
it re-eroded. Neither may change what the router reads.

The reference below (`_MainField`) carves one disc per sample point in a
Python loop and rebuilds a pour's rows from its whole raster, as origin/main
6f520c13 does. Two fields registered on one board take the same random
series of commits, rips and restores, then copper that covers the whole VCC
pour, then its rip.

Rows:
  - after every step, each pour's mask, distances and rows equal the
    reference's exactly, row order included, and so does every published
    cache entry: at 0.1 and 0.05 mm grids, with coordinates anywhere or on
    half cells (where grid rounding ties), and with per-layer scales other
    than 1 (KICAD_PLANE_FRAGILITY_LAYERS);
  - after every step, each refreshed pour's rows equal rows built from
    scratch from its whole mask and distances, and its index of each grid
    row's first row is current.

    python3 tests/test_fragility_window_refresh.py
"""

import contextlib
import io
import math
import os
import random
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'py_router'))

import plane_fragility as pf  # noqa: E402
from kicad_parser import BoardInfo, Net, PCBData, Segment, Via, Zone  # noqa: E402
from routing_config import GridRouteConfig  # noqa: E402

GND, VCC, SIG0 = 1, 2, 10
SIGNALS = 6


class _MainField(pf.FragilityField):
    """FragilityField with origin/main's whole-raster carve and rows."""

    def _stamp_disc(self, m, j, i, r):
        H, W = m.shape
        j0, j1 = max(0, j - r), min(H, j + r + 1)
        i0, i1 = max(0, i - r), min(W, i + r + 1)
        if j0 >= j1 or i0 >= i1:
            return
        d = self._disc(r)
        m[j0:j1, i0:i1] &= ~d[j0 - (j - r):j1 - (j - r), i0 - (i - r):i1 - (i - r)]

    def _carve_window(self, st, pcb_data, wj0, wj1, wi0, wi1):
        step = self.coord.grid_step
        win = st.orig[wj0:wj1, wi0:wi1].copy()
        wx0, wy0 = self.coord.to_float(st.gx0 + wi0, st.gy0 + wj0)
        wx1, wy1 = self.coord.to_float(st.gx0 + wi1, st.gy0 + wj1)
        marg = self.carve_r_mm + 1.0
        for s in pcb_data.segments:
            if s.net_id == st.net_id or s.layer != st.layer:
                continue
            if max(s.start_x, s.end_x) < wx0 - marg or \
               min(s.start_x, s.end_x) > wx1 + marg or \
               max(s.start_y, s.end_y) < wy0 - marg or \
               min(s.start_y, s.end_y) > wy1 + marg:
                continue
            r = max(1, int(round((s.width / 2.0 + self.carve_r_mm) / step)))
            n = max(1, int(math.hypot(s.end_x - s.start_x,
                                      s.end_y - s.start_y) / step))
            for t in range(n + 1):
                x = s.start_x + (s.end_x - s.start_x) * t / n
                y = s.start_y + (s.end_y - s.start_y) * t / n
                gi, gj = self.coord.to_grid(x, y)
                self._stamp_disc(win, gj - st.gy0 - wj0, gi - st.gx0 - wi0, r)
        for v in pcb_data.vias:
            if v.net_id == st.net_id:
                continue
            if not (wx0 - marg <= v.x <= wx1 + marg and
                    wy0 - marg <= v.y <= wy1 + marg):
                continue
            r = max(1, int(round((v.size / 2.0 + self.carve_r_mm) / step)))
            gi, gj = self.coord.to_grid(v.x, v.y)
            self._stamp_disc(win, gj - st.gy0 - wj0, gi - st.gx0 - wi0, r)
        st.mask[wj0:wj1, wi0:wi1] = win

    def _regen_rows(self, st, *window):
        emitted = st.mask & (st.dist > 0)
        if not emitted.any():
            st.rows = None
            return
        jj, ii = np.nonzero(emitted)
        frag = 1.0 - (st.dist[jj, ii].astype(np.float64) - 1) / self.depth
        costs = np.maximum(1, (frag * self.cell_cost
                                * pf.fragility_layer_scale(
                                    st.layer, st.net_name)).astype(np.int32))
        st.rows = np.column_stack([
            np.full(len(jj), st.li, dtype=np.int32),
            (ii + st.gx0).astype(np.int32),
            (jj + st.gy0).astype(np.int32),
            costs,
        ])


def _board():
    """A GND pour with a narrow neck on F.Cu, VCC on B.Cu, and two overlapping
    GND zones on B.Cu (a net whose rows are deduplicated). No source file, so
    the field is rasterized from the outlines."""
    nets = {GND: Net(GND, 'GND'), VCC: Net(VCC, 'VCC')}
    for k in range(SIGNALS):
        nets[SIG0 + k] = Net(SIG0 + k, f'S{k}')
    neck = [(0, 0), (14, 0), (14, 6), (8, 6), (8, 8), (14, 8), (14, 14),
            (0, 14)]
    zones = [Zone(GND, 'GND', 'F.Cu', neck),
             Zone(VCC, 'VCC', 'B.Cu', [(16, 0), (30, 0), (30, 14), (16, 14)]),
             Zone(GND, 'GND', 'B.Cu', [(0, 0), (9, 0), (9, 14), (0, 14)]),
             Zone(GND, 'GND', 'B.Cu', [(6, 2), (15, 2), (15, 12), (6, 12)])]
    bi = BoardInfo(layers={0: 'F.Cu', 31: 'B.Cu'}, copper_layers=['F.Cu', 'B.Cu'])
    return PCBData(board_info=bi, nets=nets, footprints={}, vias=[], segments=[],
                   pads_by_net={}, zones=zones)


def _copper(rng, net, quantum):
    """One net's random copper: a few segments on either layer, any angle,
    some past the pours, and a via or two. With a quantum, every coordinate
    is a multiple of it."""
    def pt():
        x, y = rng.uniform(-2, 32), rng.uniform(-2, 16)
        if quantum:
            x, y = round(x / quantum) * quantum, round(y / quantum) * quantum
        return x, y
    segs, vias = [], []
    x, y = pt()
    for _ in range(rng.randint(1, 5)):
        nx, ny = (x, y) if rng.random() < 0.1 else pt()
        segs.append(Segment(x, y, nx, ny, rng.choice([0.1, 0.15, 0.25, 0.6]),
                            rng.choice(['F.Cu', 'B.Cu']), net))
        x, y = nx, ny
    for _ in range(rng.randint(0, 2)):
        vx, vy = pt()
        vias.append(Via(vx, vy, rng.choice([0.45, 0.6, 0.8]), 0.3,
                        ['F.Cu', 'B.Cu'], net))
    return segs, vias


def _register(pcb, step):
    cfg = GridRouteConfig(layers=['F.Cu', 'B.Cu'], clearance=0.13,
                          grid_step=step)
    cache = {}
    with contextlib.redirect_stdout(io.StringIO()):
        pf.register_plane_fragility(pcb, cfg, cache)
    return cfg, cache


def _scratch_rows(field, st):
    """A refreshed pour's rows built from its whole mask and distances."""
    jj, ii = np.nonzero(st.mask & (st.dist > 0))
    if not len(jj):
        return None
    return pf._cost_rows(st.li, st.gx0, st.gy0, jj, ii, st.dist[jj, ii],
                         field.depth, field.cell_cost,
                         pf.fragility_layer_scale(st.layer, st.net_name))


def _smother():
    """Vias on a 0.5 mm lattice over the whole VCC pour."""
    return [Via(16 + 0.5 * i, 0.5 * j, 0.8, 0.3, ['F.Cu', 'B.Cu'], SIG0)
            for i in range(29) for j in range(29)]


def _same(a, b):
    if a is None or b is None:
        return a is None and b is None
    return a.dtype == b.dtype and np.array_equal(a, b)


def _run(step, seed, steps, quantum=None):
    rng = random.Random(seed)
    pcb = _board()
    cfg, cache = _register(pcb, step)
    field = cfg._fragility_field
    ref_cfg, ref_cache = _register(pcb, step)
    ref = ref_cfg._fragility_field
    ref.__class__ = _MainField
    bad = []

    def change(n, what, segs, vias):
        pf.fragility_on_copper_change(cfg, pcb, segs, vias)
        pf.fragility_on_copper_change(ref_cfg, pcb, segs, vias)
        for k, st in enumerate(field.states):
            if st.row_start is not None:
                if not _same(st.rows, _scratch_rows(field, st)):
                    bad.append(f'step {n} ({what}): pour {k} rows differ '
                               f'from scratch')
                gy = (st.rows[:, 2] if st.rows is not None
                      else np.empty(0, dtype=np.int32))
                if not np.array_equal(st.row_start, np.searchsorted(
                        gy, st.gy0 + np.arange(st.H + 1))):
                    bad.append(f'step {n} ({what}): pour {k} row_start is '
                               f'stale')
            for attr in ('mask', 'dist', 'rows'):
                if not _same(getattr(st, attr), getattr(ref.states[k], attr)):
                    bad.append(f'step {n} ({what}): pour {k} {attr} differs '
                               f'from the reference')
        if set(cache) != set(ref_cache) or not all(
                _same(cache[k], ref_cache[k]) for k in cache):
            bad.append(f'step {n} ({what}): published rows differ from the '
                       f'reference')

    # copper on a pour's own net, which a refresh never carves
    own = [Segment(1.0, 1.0, 12.0, 12.0, 0.25, 'F.Cu', GND)]
    pcb.segments.extend(own)
    change(-1, 'own net', own, [])

    routed, ripped = {}, {}
    for n in range(steps):
        net = SIG0 + rng.randrange(SIGNALS)
        if net in routed and rng.random() < 0.5:
            segs, vias = routed.pop(net)
            gone = {id(c) for c in segs + vias}
            pcb.segments[:] = [s for s in pcb.segments if id(s) not in gone]
            pcb.vias[:] = [v for v in pcb.vias if id(v) not in gone]
            ripped[net] = (segs, vias)
            what = 'rip'
        elif net in ripped and rng.random() < 0.7:
            segs, vias = ripped.pop(net)
            pcb.segments.extend(segs)
            pcb.vias.extend(vias)
            routed[net] = (segs, vias)
            what = 'restore'
        elif net not in routed:
            segs, vias = _copper(rng, net, quantum)
            ripped.pop(net, None)
            pcb.segments.extend(segs)
            pcb.vias.extend(vias)
            routed[net] = (segs, vias)
            what = 'commit'
        else:
            continue
        change(n, what, segs, vias)

    lattice = _smother()
    pcb.vias.extend(lattice)
    change(steps, 'cover VCC', [], lattice)
    vcc = [st for st in field.states if st.net_id == VCC]
    if not vcc or any(st.rows is not None for st in vcc):
        bad.append('the lattice left VCC rows')
    gone = {id(v) for v in lattice}
    pcb.vias[:] = [v for v in pcb.vias if id(v) not in gone]
    change(steps + 1, 'uncover VCC', [], lattice)
    if any(st.rows is None for st in vcc):
        bad.append('ripping the lattice left VCC without rows')

    assert cfg._fragility_field is field, 'the refresh failed and froze'
    assert ref_cfg._fragility_field is ref, 'the reference refresh failed'
    return bad, field.refreshes


def main():
    fails = []

    def ok(label, cond, detail=''):
        print(f"  [{'ok' if cond else 'FAIL'}] {label}"
              f"{'' if cond else ': ' + str(detail)}")
        if not cond:
            fails.append(label)

    for step, seed, quantum in ((0.1, 1, None), (0.1, 2, None),
                                (0.05, 3, None), (0.1, 5, 0.05),
                                (0.05, 6, 0.025)):
        bad, refreshes = _run(step, seed, 60, quantum)
        ok(f'grid {step}, seed {seed}, coordinates on '
           f'{quantum or "any"} mm: {refreshes} refreshes equal the reference '
           f'and a from-scratch build', not bad and refreshes > 20,
           bad[:5] or f'{refreshes} refreshes')

    saved = pf._LAYER_SCALE_CACHE
    pf._LAYER_SCALE_CACHE = {'GND@B.Cu': 0.3, 'F.Cu': 0.7}
    try:
        bad, refreshes = _run(0.1, 4, 60)
    finally:
        pf._LAYER_SCALE_CACHE = saved
    ok(f'layer scales 0.3 and 0.7: {refreshes} refreshes equal the reference '
       f'and a from-scratch build', not bad and refreshes > 20,
       bad[:5] or f'{refreshes} refreshes')

    print('ALL PASS' if not fails else f'{len(fails)} FAILED')
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
