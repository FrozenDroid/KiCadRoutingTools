"""With KICAD_JSON_PROGRESS=1, the CLI prints a `JSON_PROGRESS: {...}` line each time a net's copper changes.

A copper event (`net_routed`, `net_ripped`, `net_changed`) holds the net's whole copper: `segments` as
`[x1, y1, x2, y2, layer, width]` and `vias` as `[x, y, size, drill]`, with `[first layer, last layer]` appended for a
via that isn't F.Cu to B.Cu, in mm. `pads` and `pairs` give `[joined, total]`, and `pour` marks a net with a zone
other than a teardrop, whose fill the count leaves out. `staged` marks copper on a board that the run can drop: a nested
run's staged copy, such as the pair lap's, or a retry child's board.
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter

import env_knobs

ENABLED = env_knobs.JSON_PROGRESS

_state = {}          # net name -> (sorted tuple of segment rows, sorted tuple of via rows)
_have_baseline = False
_depth = 0           # 0 outside batch_route, 1 in the outermost call, 2 and up in a nested one
_outputs = []        # the output file of each batch_route call on the stack, the outermost first ('' in memory)
_child = False       # a retry child runs, whose board this run can drop
_staged_nets = set() # the nets whose last event was staged
_pads_board = None   # the first board that batch_route parsed: its pads, nets and zones serve every count
_net_ids = {}        # net name -> net id on `_pads_board`


def _staged() -> bool:
    """Whether the copper is on a board that the run can drop: a retry child runs, or a nested run on the stack writes
    a board file other than the outermost run's."""
    return _child or any(o and o != _outputs[0] for o in _outputs[1:])


def _pad_count(name, copper) -> dict:
    """`pads`: [pads joined, pads], and `pairs`: [pad pairs joined, pad pairs], of the net `name` with the copper
    rows `copper`, graded as the router's final re-grade grades a net, without zones: `pour` marks a net with one
    other than a teardrop."""
    board = _pads_board
    if board is None:
        return {}
    try:
        if not _net_ids:
            _net_ids.update({n.name: nid for nid, n in board.nets.items() if n.name})
        nid = _net_ids.get(name)
        pads = (board.pads_by_net or {}).get(nid) or []
        if not nid or len(pads) < 2:
            return {}
        from kicad_parser import Segment, Via
        from improvement_gate import _grade_net
        segs = [Segment(r[0], r[1], r[2], r[3], r[5], r[4], nid) for r in copper[0]]
        segs += [s for s in board.segments if s.net_id == nid and getattr(s, 'graphic', False)]
        # A row with a layer pair is a via with copper on part of the stack: any partial type spans its pair alike.
        vias = [Via(r[0], r[1], r[2], r[3], list(r[4]), nid, via_type='blind') if len(r) > 4
                else Via(r[0], r[1], r[2], r[3], ['F.Cu', 'B.Cu'], nid) for r in copper[1]]
        _broken, off, pairs = _grade_net(board, nid, pads, segs, vias, [], 0.02)
        out = {'pads': [len(pads) - len(off), len(pads)], 'pairs': [pairs[1], pairs[0]]}
        from kicad_parser import pour_zones
        if any(z.net_id == nid for z in pour_zones(getattr(board, 'zones', None))):
            out['pour'] = True
        return out
    except Exception as e:                                      # noqa: BLE001
        return {'pads_error': f'{type(e).__name__}: {e}'}


def _emit(ev: dict) -> None:
    line = 'JSON_PROGRESS: ' + json.dumps(ev, separators=(',', ':'))
    sys.stdout.write(line + '\n')
    sys.stdout.flush()


def _guarded(fn):
    """Runs `fn` only with the knob set. An exception in `fn` prints a `hook_error` event, and the route goes on."""
    def wrapper(*args, **kwargs):
        if not ENABLED:
            return None
        try:
            return fn(*args, **kwargs)
        except Exception as e:                                  # noqa: BLE001
            try:
                _emit({'type': 'hook_error', 'where': fn.__name__,
                       'error': f'{type(e).__name__}: {e}'})
            except Exception:                                   # noqa: BLE001
                pass
            return None
    return wrapper


def _mm(v):
    """`v` on KiCad's 1 nm grid, as the board writer writes it: a board in memory and its written file give one row."""
    return float(f'{v:.6f}')


def _seg_row(s):
    a = (_mm(s.start_x), _mm(s.start_y))
    b = (_mm(s.end_x), _mm(s.end_y))
    if b < a:
        a, b = b, a
    return (a[0], a[1], b[0], b[1], s.layer, _mm(s.width))


def _via_row(v):
    from geometry_utils import via_end_layers
    row = (_mm(v.x), _mm(v.y), _mm(v.size), _mm(v.drill))
    ends = via_end_layers(v)
    if ends != ('F.Cu', 'B.Cu'):
        row += (tuple(ends),)
    return row


def _key(row):
    return tuple(str(x) for x in row)


def _board_copper(pcb_data, net_ids=None):
    """{net name: (segment rows, via rows)} of the board in memory, for the
    nets `net_ids` or for every net."""
    segs, vias = {}, {}
    if net_ids is not None:
        for nid in net_ids:
            segs[nid] = []
            vias[nid] = []
    for s in pcb_data.segments:
        nid = s.net_id
        if net_ids is not None and nid not in net_ids:
            continue
        if getattr(s, 'graphic', False):
            continue
        segs.setdefault(nid, []).append(_seg_row(s))
    for v in pcb_data.vias:
        nid = v.net_id
        if net_ids is not None and nid not in net_ids:
            continue
        vias.setdefault(nid, []).append(_via_row(v))
    out = {}
    nets = pcb_data.nets
    for nid in set(segs) | set(vias):
        net = nets.get(nid)
        name = net.name if net is not None else ''
        if not name:
            continue
        out[name] = (tuple(sorted(segs.get(nid, ()), key=_key)),
                     tuple(sorted(vias.get(nid, ()), key=_key)))
    return out


def _file_copper(path):
    """{net name: (segment rows, via rows)} of the board file `path`, read with the router's own parser, whose whole
    parse gives a via the net of the copper it joins and renames an old `~X~` overbar to `~{X}`."""
    from kicad_parser import parse_kicad_pcb
    return _board_copper(parse_kicad_pcb(path))


def _diff(now: dict, cause: str, reason: str, names=None) -> int:
    """Prints an event for each net whose copper in `now` differs from the
    last event's. `names` limits the check to those nets; without it, a net
    that `now` lacks has lost all its copper."""
    changed = 0
    staged = _staged()
    check = names if names is not None else (set(now) | set(_state) | _staged_nets)
    for name in sorted(check):
        new = now.get(name, ((), ()))
        old = _state.get(name, ((), ()))
        # A net whose last event was staged gets an event when its copper turns out to be the run's own, also unchanged.
        if new == old and (staged or name not in _staged_nets):
            continue
        changed += 1
        add_s = Counter(new[0]) - Counter(old[0])
        del_s = Counter(old[0]) - Counter(new[0])
        add_v = Counter(new[1]) - Counter(old[1])
        del_v = Counter(old[1]) - Counter(new[1])
        empty = not new[0] and not new[1]
        if cause == 'route' and not empty:
            typ = 'net_routed'
        elif cause == 'rip' or empty:
            typ = 'net_ripped'
        else:
            typ = 'net_changed'
        ev = {'type': typ, 'net': name, 'reason': reason, 'depth': _depth,
              'added': [sum(add_s.values()), sum(add_v.values())],
              'removed': [sum(del_s.values()), sum(del_v.values())],
              'segments': new[0], 'vias': new[1]}
        if staged:
            ev['staged'] = True
            _staged_nets.add(name)
        else:
            _staged_nets.discard(name)
        if typ == 'net_ripped':
            ev['all'] = empty
            if not empty:
                ev['removed_segments'] = sorted(del_s.elements(), key=_key)
                ev['removed_vias'] = sorted(del_v.elements(), key=_key)
        ev.update(_pad_count(name, new))
        if new[0] or new[1]:
            _state[name] = new
        else:
            _state.pop(name, None)
        _emit(ev)
    return changed


@_guarded
def run_enter(input_file, output_file, net_names):
    global _depth
    _depth += 1
    _outputs.append(os.path.abspath(output_file) if output_file else '')
    _emit({'type': 'phase', 'name': 'run_start' if _depth == 1 else 'nested_run_start',
           'depth': _depth, 'nets': list(net_names or []),
           'input': os.path.basename(str(input_file or '')),
           'output': os.path.basename(str(output_file or ''))})


@_guarded
def run_exit(output_file):
    global _depth
    name = 'run_end' if _depth == 1 else 'nested_run_end'
    depth = _depth
    _depth -= 1
    if _outputs:
        _outputs.pop()
    _emit({'type': 'phase', 'name': name, 'depth': depth})


@_guarded
def phase(name, **kw):
    ev = {'type': 'phase', 'name': name, 'depth': _depth}
    ev.update(kw)
    _emit(ev)


@_guarded
def attach(pcb_data):
    """After batch_route has its board: the first board is the baseline, and prints only a
    `board_loaded` phase. A later call's board prints its difference from the last events."""
    global _have_baseline, _pads_board
    if _pads_board is None:
        _pads_board = pcb_data
    now = _board_copper(pcb_data)
    if not _have_baseline:
        _state.clear()
        _state.update(now)
        _have_baseline = True
        _emit({'type': 'phase', 'name': 'board_loaded', 'depth': _depth,
               'nets_with_copper': len(now),
               'segments': sum(len(c[0]) for c in now.values()),
               'vias': sum(len(c[1]) for c in now.values())})
    else:
        _diff(now, 'board', 'nested_board' if _depth > 1 else 'board')


@_guarded
def sync_all(pcb_data, reason):
    """Checkpoint: compares every net of the board in memory. Prints nothing for a board that
    `file_leads` marked."""
    if not _have_baseline or getattr(pcb_data, '_pe_written', False):
        return
    _diff(_board_copper(pcb_data), 'checkpoint', reason)


@_guarded
def sync_result(pcb_data, result, segments, vias, cause):
    """After one of pcb_modification's four functions added ('route', 'restore') or removed ('rip')
    copper: compares the nets of that copper. Prints nothing for a board that `file_leads` marked."""
    if not _have_baseline or getattr(pcb_data, '_pe_written', False):
        return
    ids = {x.net_id for x in (segments or ())} | {x.net_id for x in (vias or ())}
    nid = result.get('net_id') if isinstance(result, dict) else None
    if nid:
        ids.add(nid)
    if not ids:
        return
    now = _board_copper(pcb_data, ids)
    names = {pcb_data.nets[i].name for i in ids if i in pcb_data.nets and pcb_data.nets[i].name}
    _diff(now, cause, cause, names)


@_guarded
def sync_file(path, reason):
    """Compares every net of the board file `path`."""
    if not _have_baseline or not path or not os.path.isfile(path):
        return
    now = _file_copper(path)
    n = _diff(now, 'file', reason)
    _emit({'type': 'file_read', 'reason': reason, 'depth': _depth,
           'file': os.path.basename(path), 'nets_changed': n,
           'segments': sum(len(c[0]) for c in now.values()),
           'vias': sum(len(c[1]) for c in now.values())})


@_guarded
def net_start(net_name, index, total, failed, ripped, loop):
    _emit({'type': 'net_start', 'net': net_name, 'index': index, 'total': total,
           'failed': failed, 'ripped': ripped, 'loop': loop, 'depth': _depth})


@_guarded
def net_failed(net_name, loop, **kw):
    ev = {'type': 'net_failed', 'net': net_name, 'loop': loop, 'depth': _depth}
    ev.update(kw)
    _emit(ev)


def late_step(name):
    """Wraps one of route.py's end-of-run steps, which read and rewrite the
    written board: a phase event, the step, then a read of the file."""
    def deco(fn):
        import functools

        @functools.wraps(fn)
        def wrapper(pcb_data, output_file, return_results, *args, **kwargs):
            if not ENABLED or return_results:
                return fn(pcb_data, output_file, return_results, *args, **kwargs)
            phase(name)
            try:
                return fn(pcb_data, output_file, return_results, *args, **kwargs)
            finally:
                sync_file(output_file, name)
        return wrapper
    return deco


def scoped_run(fn):
    """Wraps batch_route: counts the nesting, and reads the output board when
    the call ends."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if not ENABLED:
            return fn(*args, **kwargs)
        inp = args[0] if len(args) > 0 else kwargs.get('input_file')
        out = args[1] if len(args) > 1 else kwargs.get('output_file')
        names = args[2] if len(args) > 2 else kwargs.get('net_names')
        run_enter(inp, out, names)
        try:
            return fn(*args, **kwargs)
        finally:
            if out and not kwargs.get('return_results'):
                sync_file(out, 'run_end')
            run_exit(out)
    return wrapper


def file_leads(pcb_data, output_file):
    """From here on, the run's steps change the board file and not `pcb_data`: reads the file, and
    stops the events from `pcb_data`."""
    if not ENABLED:
        return
    sync_file(output_file, 'before_reconciliation')
    try:
        pcb_data._pe_written = True
    except Exception:                                           # noqa: BLE001
        pass


def child_start(name, input_file):
    """A retry child routes the input board again on a board of its own, which this run can drop. Its events start
    from the input board, so the reader goes back to it first, and every event until `child_end` is staged."""
    global _child
    if not ENABLED:
        return
    _child = True
    phase(name + '_start')
    sync_file(input_file, name + '_input')


def child_end(output_file, reason):
    """The retry child ended, and this run's board is `output_file`, the child's or its own."""
    global _child
    if not ENABLED:
        return
    _child = False
    sync_file(output_file, reason)


def child_line(line, name) -> bool:
    """Passes a child's event on with `child` set, and applies it to this
    process's record of the copper. False when `line` is no event."""
    if not ENABLED or not line.startswith('JSON_PROGRESS: '):
        return False
    try:
        ev = json.loads(line[len('JSON_PROGRESS: '):])
        ev['child'] = name
        if ev.get('type') in ('net_routed', 'net_changed', 'net_ripped'):
            ev['staged'] = True
            _staged_nets.add(ev['net'])
            segs = tuple(tuple(r) for r in ev.get('segments') or ())
            vias = tuple(tuple(tuple(x) if isinstance(x, list) else x for x in r)
                         for r in ev.get('vias') or ())
            if segs or vias:
                _state[ev['net']] = (segs, vias)
            else:
                _state.pop(ev['net'], None)
        _emit(ev)
    except Exception:                                           # noqa: BLE001
        return False
    return True
