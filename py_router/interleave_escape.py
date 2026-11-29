"""Interleaved connector rows: plan the row before the router routes it.

A connector row that alternates two nets' pads (USB-C: D- B7, D+ A6, D- A7,
D+ B6 in one column at 0.5 mm pitch) needs each net to join its own pads in
the row. Routed one net after the other, the first net joins its two pads
with a tight loop on the pad layer around the other net's middle pad. That
loop leaves the middle pad no room for a via, so the second net ships open.

The pass here runs before the base obstacle map is built. For each such
pair of nets on one footprint it
plans the row both ways round, with one net as the "via net" and the other
as the "loop net" (`_plan`):

1. an escape (a via beside the pad and its short track) at each via-net pad
   between two loop-net pads;
2. an exit via at a loop-net pad and the loop net's join from it to its
   other pad on the pad layer, around those escapes;
3. escapes at the via net's other row pads and at the row's neighbour pads
   of other nets this run routes, staggered so that each leaves the pads
   after it room for their own vias;
4. links between the via net's escapes on another layer.

It keeps the plan with the shorter copper, refusing one whose copper enters
a net keep-out or a pour barrier. The pair's copper is held (`held_by`): no
pass moves or rips it, while the nets themselves stay rippable. The
neighbours' escapes are not held. The router then
joins each net's row copper to the rest of it.
Only rows with exactly two pads of each net count, on footprints whose pads
do not form a grid, for signal nets (no pour, supply or power nets). A row
is skipped when either net already has copper on its row pads, and left to
the router when neither plan routes. A via-span step skips the pass.

KICAD_INTERLEAVE_ESCAPE=0 disables the pass.
"""
from __future__ import annotations

import math
import os
from dataclasses import replace
from typing import Dict, List, Sequence, Tuple

#: `held_by` of the copper this pass lays
HELD_INTERLEAVE = 'interleaved row: planned before routing'
#: pads whose row coordinate differs by less than this are in one row, mm
ROW_TOL_MM = 0.02
#: how far from its pad an escape via may be placed, mm
ESCAPE_RADIUS_MM = 1.5
#: how far an escape may go to leave a neighbour pad room for its via, mm
NEIGHBOUR_RADIUS_MM = 2.5
#: margin of the join's routing window beyond the two pads, mm
JOIN_WINDOW_MARGIN_MM = 2.5
JOIN_MAX_ITERATIONS = 50000


def enabled() -> bool:
    return os.environ.get('KICAD_INTERLEAVE_ESCAPE', '1') != '0'


def interleaved_rows(pads_a: Sequence, pads_b: Sequence
                     ) -> List[Tuple[list, list]]:
    """The rows in which the pads of two nets alternate both ways.

    Each pad has `component_ref`, `global_x`, `global_y` and `layer` (its one
    copper layer). A row is a set of pads of one footprint on one layer that
    share an x or a y within ROW_TOL_MM. Returns, for each row that holds
    exactly two pads of each net, with a pad of A between the pads of B and
    a pad of B between the pads of A, the row's pads of A and of B, each
    sorted along the row. A net with more pads in the row (a ground or
    supply rail along a BGA or QFP edge) does not count."""
    out = []
    groups: Dict[tuple, list] = {}
    for tag, pads in (('a', pads_a), ('b', pads_b)):
        for p in pads:
            groups.setdefault((p.component_ref, p.layer), []).append((tag, p))
    for items in groups.values():
        for axis in (0, 1):          # 0: pads share x, sorted by y
            rows: List[list] = []
            for it in sorted(items, key=lambda t: _xy(t[1])[axis]):
                c = _xy(it[1])[axis]
                if rows and abs(_xy(rows[-1][0][1])[axis] - c) < ROW_TOL_MM:
                    rows[-1].append(it)
                else:
                    rows.append([it])
            for row in rows:
                row.sort(key=lambda t: _xy(t[1])[1 - axis])
                tags = ''.join(t for t, _ in row)
                if (tags.count('a') == 2 and tags.count('b') == 2
                        and _encloses(tags, 'a', 'b')
                        and _encloses(tags, 'b', 'a')):
                    out.append(([p for t, p in row if t == 'a'],
                                [p for t, p in row if t == 'b']))
    return out


def _xy(p) -> Tuple[float, float]:
    return (p.global_x, p.global_y)


def _encloses(tags: str, outer: str, inner: str) -> bool:
    """Whether a pad tagged `inner` sits between two pads tagged `outer`."""
    first, last = tags.find(outer), tags.rfind(outer)
    return first >= 0 and inner in tags[first:last]


def joins_and_enclosed(row_loop: Sequence, row_via: Sequence
                       ) -> List[Tuple[object, object, list]]:
    """(pad, next pad, the via net's pads between them) for each pair of
    neighbouring loop-net pads in a row with via-net pads between them."""
    out = []
    axis = 1 if abs(row_loop[0].global_x - row_loop[-1].global_x) < ROW_TOL_MM else 0
    for p, q in zip(row_loop, row_loop[1:]):
        lo, hi = sorted((_xy(p)[axis], _xy(q)[axis]))
        between = [v for v in row_via if lo < _xy(v)[axis] < hi]
        if between:
            out.append((p, q, between))
    return out


class _RowPad:
    """A pad seen with its one copper layer (`layer`)."""

    def __init__(self, pad, layer, net_id):
        self.pad = pad
        self.net_id = net_id
        self.layer = layer
        self.component_ref = pad.component_ref
        self.global_x = pad.global_x
        self.global_y = pad.global_y


def _row_pads(pcb_data, nid, copper) -> List[_RowPad]:
    from check_drc import pad_copper_layers
    out = []
    for pad in (getattr(pcb_data, 'pads_by_net', None) or {}).get(nid) or ():
        if getattr(pad, 'pad_type', '') == 'np_thru_hole':
            continue
        if (getattr(pad, 'drill', 0) or 0) > 0:
            continue
        on = pad_copper_layers(pad, copper)
        if len(on) == 1:
            out.append(_RowPad(pad, next(iter(on)), nid))
    return out


def _has_copper_at(pcb_data, nid, pads) -> bool:
    """Whether the net already has a track end or via on one of `pads`."""
    for rp in pads:
        p = rp.pad
        hx, hy = p.size_x / 2, p.size_y / 2
        for s in pcb_data.segments:
            if s.net_id != nid or s.layer != rp.layer:
                continue
            for x, y in ((s.start_x, s.start_y), (s.end_x, s.end_y)):
                if abs(x - p.global_x) <= hx and abs(y - p.global_y) <= hy:
                    return True
        for v in pcb_data.vias:
            if (v.net_id == nid and abs(v.x - p.global_x) <= hx
                    and abs(v.y - p.global_y) <= hy):
                return True
    return False


def _net_config(config, nid, layer):
    """`config` with `track_width` set to the width net `nid` routes at on
    `layer` (its class or power width, within the layer's width rules)."""
    try:
        tw = config.rule_width_bounds(
            nid, layer, config.get_net_track_width(nid, layer))
    except Exception:                                          # noqa: BLE001
        tw = config.track_width
    if abs(tw - config.track_width) > 1e-9:
        config = replace(config, track_width=tw)
    return config


def _route_join(pcb_data, config, nid, start, q, layer, extra_vias, extra_segs):
    """Segment dicts from point `start` to pad q on `layer`, or None."""
    from plane_obstacle_builder import build_routing_obstacle_map
    from plane_pad_tap import make_local_window
    from route_planes import route_via_to_pad
    config = _net_config(config, nid, layer)
    cx, cy = (start[0] + q.global_x) / 2, (start[1] + q.global_y) / 2
    half = math.dist(start, _xy(q)) / 2 + JOIN_WINDOW_MARGIN_MM
    local = make_local_window(pcb_data, cx, cy, half)
    v_objs, s_objs = _objects(extra_vias, extra_segs)
    local.vias = list(local.vias) + v_objs
    local.segments = list(local.segments) + s_objs
    obs = build_routing_obstacle_map(local, config, nid, layer,
                                     skip_pad_blocking=False, verbose=False)
    segs = route_via_to_pad(start, q, layer, nid, obs, config,
                            max_iterations=JOIN_MAX_ITERATIONS)
    return merge_straight(segs) if segs else None


def merge_straight(segs: List[dict]) -> List[dict]:
    """Merge each run of a chain's segments that continue in one direction
    into one segment. The A* path comes one grid cell per segment."""
    out: List[dict] = []
    for s in segs:
        if out:
            o = out[-1]
            ax, ay = o['end'][0] - o['start'][0], o['end'][1] - o['start'][1]
            bx, by = s['end'][0] - s['start'][0], s['end'][1] - s['start'][1]
            if (o['end'] == s['start'] and o['layer'] == s['layer']
                    and o['width'] == s['width']
                    and abs(ax * by - ay * bx) < 1e-9 and ax * bx + ay * by > 0):
                out[-1] = dict(o, end=s['end'])
                continue
        out.append(dict(s))
    return out


def _escape(pcb_data, config, rp, nid, vias, segs, neighbours=()) -> bool:
    """Tap pad `rp` of net `nid` with an escape via beside it and append the
    via and its track to `vias` / `segs`. False when no site is found.

    With `neighbours` (row pads of other nets this run routes), the via
    first keeps clear of the room those pads need for their own vias
    (find_via_position's pending pads), farther out if need be; it falls
    back to the nearest site.

    The escape uses the run's via and clearance and the net's own track
    width, and is refused when it enters a net keep-out, a pour barrier or
    a hole rule. Smaller fab-tier sizes are never tried, so a plan that is
    dropped later leaves no escalation in the run's fab ledger."""
    from plane_pad_tap import (try_tap_pad, _tap_breaks_hole_rule,
                               _tap_cuts_barrier, _tap_in_net_keepout)
    tries = []
    if neighbours:
        tries.append(([{'pad': n.pad} for n in neighbours], NEIGHBOUR_RADIUS_MM))
    tries.append((None, ESCAPE_RADIUS_MM))
    for pending, radius in tries:
        res = try_tap_pad(
            rp.pad, rp.layer, nid, pcb_data, _net_config(config, nid, rp.layer),
            radius,
            config.via_size, config.via_drill,
            pending_pads=pending, extra_vias=vias, extra_segments=segs,
            disable_reuse=True)
        if (not res.success or res.via is None
                or _tap_in_net_keepout(pcb_data, nid, res)
                or _tap_cuts_barrier(config, pcb_data, nid, res, rp.pad)
                or _tap_breaks_hole_rule(config, pcb_data, nid, res)):
            continue
        vias.append(dict(res.via, net_id=nid,
                         layers=res.via.get('layers', ['F.Cu', 'B.Cu'])))
        segs.extend(dict(s, net_id=nid) for s in merge_straight(res.segments))
        return True
    return False


def _row_ends(pads) -> set:
    """ids of the first and last pad along their row."""
    axis = 1 if abs(pads[0].global_x - pads[-1].global_x) < ROW_TOL_MM else 0
    srt = sorted(pads, key=lambda p: _xy(p)[axis])
    return {id(srt[0]), id(srt[-1])}


def _neighbours(cands, row) -> List[_RowPad]:
    """The pads of the other candidate nets in `row`'s line on its
    footprint and layer, within the row's span plus one pitch."""
    axis = 1 if abs(row[0].global_x - row[-1].global_x) < ROW_TOL_MM else 0
    line = _xy(row[0])[1 - axis]
    span = sorted(_xy(p)[axis] for p in row)
    pitch = min((b - a for a, b in zip(span, span[1:]) if b - a > 1e-6),
                default=0.0)
    ids = {id(p.pad) for p in row}
    return [p for _n, _i, pads in cands for p in pads
            if id(p.pad) not in ids
            and p.component_ref == row[0].component_ref
            and p.layer == row[0].layer
            and abs(_xy(p)[1 - axis] - line) < ROW_TOL_MM
            and span[0] - pitch - 1e-6 <= _xy(p)[axis] <= span[-1] + pitch + 1e-6]


def _length(segs) -> float:
    return sum(math.dist(s['start'], s['end']) for s in segs)


def _route_link(pcb_data, config, nid, a, b, pad_layer, vias, segs):
    """Segment dicts joining via dicts a and b on one layer other than the
    pads' layer, or None. Each layer the net may use is tried; the cheapest
    link wins, its length weighted by the layer's cost."""
    from types import SimpleNamespace
    from net_keepouts import config_for_nets
    cfg = config_for_nets(pcb_data, [nid], config)
    costs = list(getattr(cfg, 'layer_costs', None) or [])
    best = None
    for layer in cfg.routable_layers():
        if layer == pad_layer:
            continue
        i = cfg.layers.index(layer)
        cost = costs[i] if i < len(costs) and costs[i] > 0 else 1.0
        tgt = SimpleNamespace(global_x=b['x'], global_y=b['y'])
        # the link's map has one layer, so no per-layer cost may apply to it
        s = _route_join(pcb_data, replace(cfg, layer_costs=[]), nid,
                        (a['x'], a['y']), tgt, layer, vias, segs)
        if s and (best is None or _length(s) * cost < best[0] - 1e-6):
            best = (_length(s) * cost, s)
    return best[1] if best else None


def _plan(pcb_data, config, loop_nid, via_nid, row_loop, row_via,
          neighbours=()):
    """The row plan of one assignment, as (via dicts, segment dicts, copper
    length), or None when a step fails.

    1. Each via-net pad between two loop-net pads gets an escape.
    2. The loop net gets an exit via at one of its pads -- one at an end of
       the row first, which leaves the middle of the row to the via net --
       and a join from that via to its other pad, around the escapes.
    3. The via net's other row pads, then the `neighbours`, get escapes.
       Each escape keeps clear of the room the row pads not yet escaped
       need for their own vias, so the vias stagger instead of taking every
       site at the pad ends.
    4. Neighbouring escapes of the via net are linked on another layer,
       which joins its row pads without the pad layer."""
    from net_keepouts import config_for_nets
    pad_layer = row_loop[0].layer
    if pad_layer not in config_for_nets(pcb_data, [loop_nid],
                                        config).routable_layers():
        return None
    vias: List[dict] = []
    segs: List[dict] = []
    enclosed = [rp for _p, _q, b in joins_and_enclosed(row_loop, row_via)
                for rp in b]
    rest = [rp for rp in row_via if rp not in enclosed]
    todo = rest + [n for n in neighbours
                   if not _has_copper_at(pcb_data, n.net_id, [n])]
    mine: Dict[int, dict] = {}         # row_via index -> its escape via
    for rp in enclosed:
        if not _escape(pcb_data, config, rp, via_nid, vias, segs):
            return None
        mine[row_via.index(rp)] = vias[-1]
    ends = _row_ends(list(row_loop) + list(row_via))
    for p, q, _b in joins_and_enclosed(row_loop, row_via):
        done = None
        for a, b in sorted(((q, p), (p, q)), key=lambda ab: id(ab[0]) not in ends):
            v2, s2 = list(vias), list(segs)
            if not _escape(pcb_data, config, a, loop_nid, v2, s2, todo):
                continue
            join = _route_join(pcb_data, config, loop_nid,
                               (v2[-1]['x'], v2[-1]['y']), b.pad, b.layer,
                               v2, s2)
            if join is not None:
                done = (v2, s2 + [dict(s, net_id=loop_nid) for s in join])
                break
        if done is None:
            return None
        vias, segs = done
    for k, rp in enumerate(todo):
        if not _escape(pcb_data, config, rp, rp.net_id, vias, segs,
                       todo[k + 1:]):
            return None
        if rp in rest:
            mine[row_via.index(rp)] = vias[-1]
    order = sorted(mine)
    for i, j in zip(order, order[1:]):
        link = _route_link(pcb_data, config, via_nid, mine[i], mine[j],
                           row_via[0].layer, vias, segs)
        if link is None:
            return None
        segs.extend(dict(s, net_id=via_nid) for s in link)
    if _refused(pcb_data, config, vias, segs,
                [rp.pad for rp in list(row_loop) + list(row_via) + todo]):
        return None
    return vias, segs, _length(segs)


def _objects(vias, segs):
    """The Via and Segment objects of via and segment dicts."""
    from kicad_parser import Segment, Via
    return ([Via(x=v['x'], y=v['y'], size=v['size'], drill=v['drill'],
                 layers=list(v['layers']), net_id=v['net_id']) for v in vias],
            [Segment(start_x=s['start'][0], start_y=s['start'][1],
                     end_x=s['end'][0], end_y=s['end'][1], width=s['width'],
                     layer=s['layer'], net_id=s['net_id']) for s in segs])


def _refused(pcb_data, config, vias, segs, pads) -> bool:
    """Whether the plan's copper enters a net keep-out or a pour barrier."""
    import net_keepouts
    from pour_guard import barrier_entered
    v_objs, s_objs = _objects(vias, segs)
    if net_keepouts.audit(pcb_data, s_objs, v_objs):
        return True
    return barrier_entered(config, pcb_data, s_objs, v_objs,
                           own_pads=pads) is not None


def _grid_footprints(pcb_data) -> set:
    """References of footprints whose pads form a grid (a BGA or PGA):
    three or more columns and three or more rows of three pads or more.
    Their rows belong to a fan-out, not to this pass."""
    out = set()
    for fp in (getattr(pcb_data, 'footprints', None) or {}).values():
        xs: Dict[float, int] = {}
        ys: Dict[float, int] = {}
        for p in getattr(fp, 'pads', None) or ():
            xs[round(p.global_x, 2)] = xs.get(round(p.global_x, 2), 0) + 1
            ys[round(p.global_y, 2)] = ys.get(round(p.global_y, 2), 0) + 1
        if (sum(1 for n in xs.values() if n >= 3) >= 3
                and sum(1 for n in ys.values() if n >= 3) >= 3):
            out.add(fp.reference)
    return out


def _candidates(pcb_data, config, net_ids, copper):
    """(name, id, row pads) of each signal net among `net_ids`: not a pour
    net, not a supply rail or power net, with single-layer pads off grid
    footprints."""
    from kicad_parser import pour_zones
    from net_queries import is_power_net_name
    from pair_exchange import is_power_leg
    zone_ids = {z.net_id for z in pour_zones(pcb_data.zones)}
    power = set(getattr(config, 'power_net_widths', None) or {})
    grid = _grid_footprints(pcb_data)
    out = []
    for name, nid in net_ids:
        if nid in zone_ids or nid in power or is_power_net_name(name or ''):
            continue
        pads = (getattr(pcb_data, 'pads_by_net', None) or {}).get(nid) or ()
        if is_power_leg(getattr(p, 'pintype', '') for p in pads):
            continue
        row = [rp for rp in _row_pads(pcb_data, nid, copper)
               if rp.component_ref not in grid]
        if row:
            out.append((name, nid, row))
    return out


def escape_interleaved_rows(pcb_data, config, net_ids, all_swap_vias,
                            all_swap_segments, verbose: bool = False) -> dict:
    """Lay the row plan of every interleaved row among ``net_ids`` (a list
    of (name, id)). The copper goes into ``pcb_data``, which every later
    obstacle map reads, and into ``all_swap_vias`` / ``all_swap_segments``,
    which the writer reads. Returns {'rows', 'kept': [(loop net, via net)],
    'declined': [(net, net)]}.

    A via-span step is skipped: its vias join only the span's layers, and
    the plan lays through vias."""
    out = {'rows': 0, 'kept': [], 'declined': []}
    if not enabled() or getattr(config, 'via_span', None):
        return out
    copper = list(pcb_data.board_info.copper_layers)
    cands = _candidates(pcb_data, config, net_ids, copper)
    names = {nid: name for name, nid, _ in cands}

    # Only nets with two or more pads on one footprint and layer can share
    # an interleaved row, so pairs are formed inside each such group.
    groups: Dict[tuple, Dict[int, list]] = {}
    for _name, nid, row in cands:
        for rp in row:
            groups.setdefault((rp.component_ref, rp.layer), {}).setdefault(
                nid, []).append(rp)
    pairs = set()
    for by_net in groups.values():
        ids = sorted(n for n, ps in by_net.items() if len(ps) >= 2)
        pairs.update((a, b) for i, a in enumerate(ids) for b in ids[i + 1:])
    by_id = {nid: row for _n, nid, row in cands}

    for ida, idb in sorted(pairs):
        na, nb = names[ida], names[idb]
        for row_a, row_b in interleaved_rows(by_id[ida], by_id[idb]):
            out['rows'] += 1
            if (_has_copper_at(pcb_data, ida, row_a)
                    or _has_copper_at(pcb_data, idb, row_b)):
                continue
            best = None
            for lid, vid, rl, rv in ((ida, idb, row_a, row_b),
                                     (idb, ida, row_b, row_a)):
                plan = _plan(pcb_data, config, lid, vid, rl, rv,
                             _neighbours(cands, rl + rv))
                if plan and (best is None or plan[2] < best[0][2] - 1e-6):
                    best = (plan, lid, vid)
            ref = row_a[0].component_ref
            if best is None:
                out['declined'].append((na, nb))
                print(f"Interleaved row: {na}/{nb} on {ref} -- no row plan "
                      f"found for either net; left to the router")
                continue

            (vias, segs, length), lid, vid = best
            v_objs, s_objs = _objects(vias, segs)
            for obj in v_objs + s_objs:
                # a neighbour's escape stays unheld, so the cleanup passes
                # can drop it when the neighbour routes without it
                if obj.net_id in (lid, vid):
                    obj.held_by = HELD_INTERLEAVE
            pcb_data.vias.extend(v_objs)
            all_swap_vias.extend(v_objs)
            pcb_data.segments.extend(s_objs)
            all_swap_segments.extend(s_objs)
            out['kept'].append((names[lid], names[vid]))

            per_net: Dict[int, int] = {}
            for v in vias:
                per_net[v['net_id']] = per_net.get(v['net_id'], 0) + 1
            others = ', '.join(f"{names.get(n, n)} {c}"
                               for n, c in per_net.items() if n not in (lid, vid))
            print(f"Interleaved row: {names[lid]}/{names[vid]} on {ref} -- "
                  f"{names[vid]} joins its row pads through "
                  f"{per_net.get(vid, 0)} via(s) on another layer, "
                  f"{names[lid]} joins its pads on {row_a[0].layer} around "
                  f"them and leaves through a via"
                  + (f"; neighbour escapes: {others}" if others else "")
                  + f" ({length:.2f} mm of copper; the pair's is held)")
    return out
