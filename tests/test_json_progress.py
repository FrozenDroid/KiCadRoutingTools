#!/usr/bin/env python3
"""KICAD_JSON_PROGRESS: the CLI's copper events (progress_events.py).

What must hold:
  1. A nested run whose output file differs from the outermost run's is a
     staged copy: its copper events carry `staged`, and the events of a
     nested run on the outermost run's own file and of a run in memory don't.
  2. A net whose last event was staged gets an event without `staged` at the
     next read of the run's own board, also when its copper is the same, as
     after a kept pair lap. A retry child's copper events are staged.
  3. A read of the board file gives each net the copper that the router's
     parser gives it, arcs and vias of every form included, also a via that
     the parser gives the net of the zone fill it sits in. A via row carries
     the layers of its copper, and a row of copper in memory is the row of
     its written file. A teardrop is no pour.
  4. END TO END: route.py on a board with a 2-pad and a 3-pad net, in
     KiCad 9's form with a numbered net table and in KiCad 10's form with net
     names, prints JSON_PROGRESS lines with the knob set, and none without it. Each net's
     last copper event holds the copper of the written board, and gives its
     pads and pad pairs as all joined. The routed board is the same with and
     without the knob.

    python3 tests/test_json_progress.py
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'py_router'))
sys.path.insert(0, HERE)

from run_utils import evidence  # noqa: E402

fails = []
PREFIX = 'JSON_PROGRESS: '


def check(name, cond, detail=''):
    print(('PASS: ' if cond else 'FAIL: ') + name
          + (f'  {detail}' if detail else ''))
    if not cond:
        fails.append(name)


def events(text):
    return [json.loads(l[len(PREFIX):]) for l in text.splitlines()
            if l.startswith(PREFIX)]


# ------------------------------------------------------------ staged copies
def t_staged():
    import progress_events as pe
    was = (pe.ENABLED, dict(pe._state), pe._have_baseline, pe._depth,
           list(pe._outputs), pe._pads_board)
    pe.ENABLED = True
    pe._state.clear()
    pe._have_baseline = True
    pe._pads_board = None
    row = (1.0, 2.0, 3.0, 2.0, 'F.Cu', 0.2)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            pe.run_enter('in.kicad_pcb', 'out.kicad_pcb', ['A'])
            pe._diff({'A': ((row,), ())}, 'route', 'route')
            pe.run_enter('out.kicad_pcb', 'out.pairlap.kicad_pcb', ['A'])
            pe._diff({}, 'rip', 'rip', {'A'})
            pe.run_enter('out.pairlap.kicad_pcb', '', ['A'])
            pe._diff({'A': ((row,), ())}, 'route', 'route')
            pe.run_exit('')
            pe.run_exit('out.pairlap.kicad_pcb')
            pe.run_enter('out.kicad_pcb', 'out.kicad_pcb', ['A'])
            pe._diff({}, 'rip', 'rip', {'A'})
            pe.run_enter('out.kicad_pcb', '', ['A'])
            pe._diff({'A': ((row,), ())}, 'route', 'route')
            pe.run_exit('')
            pe.run_exit('out.kicad_pcb')
            pe.run_exit('out.kicad_pcb')
    finally:
        (pe.ENABLED, state, pe._have_baseline, pe._depth, outputs,
         pe._pads_board) = was
        pe._state.clear()
        pe._state.update(state)
        pe._outputs[:] = outputs
    copper = [(e['type'], e['depth'], e.get('staged', False))
              for e in events(out.getvalue())
              if e['type'] in ('net_routed', 'net_ripped', 'net_changed')]
    check('a nested run on another file is staged, also further in',
          copper == [('net_routed', 1, False), ('net_ripped', 2, True),
                     ('net_routed', 3, True), ('net_ripped', 2, False),
                     ('net_routed', 3, False)], copper)


@contextlib.contextmanager
def _hook():
    """progress_events on, with a baseline and no board, put back afterwards."""
    import progress_events as pe
    was = (pe.ENABLED, dict(pe._state), pe._have_baseline, pe._depth,
           list(pe._outputs), pe._pads_board, pe._child, set(pe._staged_nets), dict(pe._net_ids))
    pe.ENABLED = True
    pe._state.clear()
    pe._have_baseline = True
    pe._pads_board = None
    pe._child = False
    pe._staged_nets.clear()
    pe._net_ids.clear()
    try:
        yield pe
    finally:
        (pe.ENABLED, state, pe._have_baseline, pe._depth, outputs,
         pe._pads_board, pe._child, staged, net_ids) = was
        pe._net_ids.clear()
        pe._net_ids.update(net_ids)
        pe._state.clear()
        pe._state.update(state)
        pe._outputs[:] = outputs
        pe._staged_nets.clear()
        pe._staged_nets.update(staged)


def t_kept_staged_copper():
    row = (1.0, 2.0, 3.0, 2.0, 'F.Cu', 0.2)
    out = io.StringIO()
    with _hook() as pe, contextlib.redirect_stdout(out):
        pe.run_enter('in.kicad_pcb', 'out.kicad_pcb', ['A'])
        pe.run_enter('out.kicad_pcb', 'out.pairlap.kicad_pcb', ['A'])
        pe._diff({'A': ((row,), ())}, 'route', 'route')
        pe.run_exit('out.pairlap.kicad_pcb')
        pe._diff({'A': ((row,), ())}, 'file', 'reconciliation')
        pe._diff({'A': ((row,), ())}, 'file', 'run_end')
        pe.child_line('JSON_PROGRESS: ' + json.dumps(
            {'type': 'net_routed', 'net': 'B', 'depth': 1,
             'segments': [list(row)], 'vias': []}), 'plane_cut_retry')
        pe.run_exit('out.kicad_pcb')
    copper = [(e['net'], e['type'], e.get('staged', False))
              for e in events(out.getvalue())
              if e['type'] in ('net_routed', 'net_ripped', 'net_changed')]
    check('kept staged copper gets one unstaged event, and a child\'s is staged',
          copper == [('A', 'net_routed', True), ('A', 'net_changed', False),
                     ('B', 'net_routed', True)], copper)


_ARCS_AND_VIAS = '''(kicad_pcb
\t(version 20250114)
\t(generator "pcbnew")
\t(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
\t(segment
\t\t(start 1 1)
\t\t(end 5 1)
\t\t(width 0.2)
\t\t(layer "F.Cu")
\t\t(net "A")
\t\t(uuid "s1")
\t)
\t(arc
\t\t(start 5 1)
\t\t(mid 6.4142 1.5858)
\t\t(end 7 3)
\t\t(width 0.2)
\t\t(layer "F.Cu")
\t\t(net "A")
\t\t(uuid "a1")
\t)
\t(via
\t\t(at 7 3)
\t\t(size 0.6)
\t\t(drill 0.3)
\t\t(layers "B.Cu" "F.Cu")
\t\t(net "A")
\t\t(uuid "v1")
\t)
\t(via blind
\t\t(at 9 3)
\t\t(size 0.6)
\t\t(drill 0.3)
\t\t(layers "In1.Cu" "F.Cu")
\t\t(padstack
\t\t\t(mode front_inner_back)
\t\t\t(layer "F.Cu"
\t\t\t\t(size 0.6)
\t\t\t)
\t\t)
\t\t(net "B \\"x\\"")
\t\t(uuid "v2")
\t)
\t(zone
\t\t(net "")
\t\t(keepout
\t\t\t(vias allowed)
\t\t)
\t)
)
'''


def t_file_reader():
    from kicad_parser import parse_kicad_pcb
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'b.kicad_pcb')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(_ARCS_AND_VIAS)
        with _hook() as pe:
            read = pe._file_copper(path)
            parsed = pe._board_copper(parse_kicad_pcb(path))
    check('a file read gives the parser\'s copper, arcs and vias included',
          read == parsed and len(read.get('A', ((), ()))[0]) > 1
          and len(read.get('A', ((), ()))[1]) == 1
          and len(read.get('B "x"', ((), ()))[1]) == 1, (read, parsed))

    # Stitching vias in a GND fill, one on no net and one on a net without other copper there, are GND's.
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'b.kicad_pcb')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(_STITCHED)
        with _hook() as pe:
            read = pe._file_copper(path)
    check('a file read gives a via the net of the zone fill it sits in',
          set(read) == {'GND'} and len(read['GND'][1]) == 2, read)

    # A teardrop is a zone on the track's net, but no pour.
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'b.kicad_pcb')
        with open(path, 'w', encoding='utf-8') as f:
            f.write(_TEARDROP)
        with _hook() as pe:
            pe._pads_board = parse_kicad_pcb(path)
            count = pe._pad_count('A', pe._file_copper(path)['A'])
    check('a net with only a teardrop has no pour', count == {'pads': [2, 2], 'pairs': [1, 1]}, count)

    # A via the router builds in a run is through unless typed, whatever pair it carries.
    from kicad_parser import Via
    with _hook() as pe:
        through = pe._via_row(Via(1, 2, 0.6, 0.3, ['B.Cu', 'In2.Cu'], 1))
        blind = pe._via_row(Via(1, 2, 0.6, 0.3, ['F.Cu', 'In1.Cu'], 1, via_type='blind'))
    # The router's float mm sit up to 0.49 nm off the 1 nm grid that the writer writes.
    from kicad_parser import Segment
    with _hook() as pe:
        memory = pe._seg_row(Segment(1.2345496, 2.0, 3.0, 2.0, 0.2, 'F.Cu', 1))
        written = pe._seg_row(Segment(1.23455, 2.0, 3.0, 2.0, 0.2, 'F.Cu', 1))
    check('a row of the board in memory is the row of its written file', memory == written, (memory, written))

    check('a via row carries the layers of its copper, not its stored pair',
          through == (1, 2, 0.6, 0.3) and blind == (1, 2, 0.6, 0.3, ('F.Cu', 'In1.Cu')),
          (through, blind))


_STITCHED = '''(kicad_pcb
 (version 20241229)
 (generator "pcbnew")
 (general (thickness 1.6))
 (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
 (net 0 "")
 (net 1 "GND")
 (net 2 "SIG")
 (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
 (footprint "t:P" (layer "F.Cu") (at 4 5)
  (property "Reference" "U1" (at 0 -2) (layer "F.SilkS"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "GND")))
 (via (at 15 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 0) (uuid "v0"))
 (via (at 20 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2 "SIG") (uuid "v2"))
 (zone (net 1) (net_name "GND") (layer "F.Cu") (uuid "z1") (hatch edge 0.5)
  (connect_pads (clearance 0.2)) (min_thickness 0.2)
  (fill yes (thermal_gap 0.2) (thermal_bridge_width 0.2))
  (polygon (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19)))
  (filled_polygon (layer "F.Cu") (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19))))
)
'''

_TEARDROP = '''(kicad_pcb
 (version 20241229)
 (generator "pcbnew")
 (general (thickness 1.6))
 (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
 (net 0 "")
 (net 1 "A")
 (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
 (footprint "t:P" (layer "F.Cu") (at 4 5)
  (property "Reference" "U1" (at 0 -2) (layer "F.SilkS"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "A")))
 (footprint "t:P" (layer "F.Cu") (at 26 5)
  (property "Reference" "U2" (at 0 -2) (layer "F.SilkS"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "A")))
 (segment (start 4 5) (end 26 5) (width 0.2) (layer "F.Cu") (net 1) (uuid "s1"))
 (zone (net 1) (net_name "A") (layer "F.Cu") (uuid "td1") (name "$teardrop_padvia$")
  (hatch full 0.1) (priority 30000)
  (attr (teardrop (type padvia)))
  (connect_pads yes (clearance 0)) (min_thickness 0.0254) (filled_areas_thickness no)
  (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5) (island_removal_mode 1) (island_area_min 10))
  (polygon (pts (xy 4.5 4.9) (xy 5.5 4.9) (xy 5.5 5.1) (xy 4.5 5.1)))
 )
)
'''


# --------------------------------------------------------------- end to end
_BOARD = '''(kicad_pcb
 (version 20241229)
 (generator "test_json_progress")
 (general (thickness 1.6))
 (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
 (net 0 "")
 (net 1 "A")
 (net 2 "B")
 (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
 (footprint "t:P" (layer "F.Cu") (at 4 5)
  (property "Reference" "U1" (at 0 -2) (layer "F.SilkS"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "A"))
  (pad "2" smd rect (at 0 10) (size 1 1) (layers "F.Cu") (net 2 "B")))
 (footprint "t:P" (layer "F.Cu") (at 26 5)
  (property "Reference" "U2" (at 0 -2) (layer "F.SilkS"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "A"))
  (pad "2" smd rect (at 0 10) (size 1 1) (layers "F.Cu") (net 2 "B")))
 (footprint "t:P" (layer "F.Cu") (at 15 17)
  (property "Reference" "U3" (at 0 -2) (layer "F.SilkS"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 2 "B")))
)
'''
# The same board as KiCad 10 writes it: no net table, and each net by its name.
_BOARD_10 = (_BOARD.replace('(version 20241229)', '(version 20250114)')
             .replace(' (net 0 "")\n (net 1 "A")\n (net 2 "B")\n', '')
             .replace('(net 1 "A")', '(net "A")')
             .replace('(net 2 "B")', '(net "B")'))


def _route(tmp, board, name, progress):
    src = os.path.join(tmp, 'in.kicad_pcb')
    with open(src, 'w', encoding='utf-8') as f:
        f.write(board)
    out = os.path.join(tmp, name)
    env = dict(os.environ, MSYS2_ARG_CONV_EXCL='*')
    env.pop('KICAD_JSON_PROGRESS', None)
    if progress:
        env['KICAD_JSON_PROGRESS'] = '1'
    r = subprocess.run(
        [sys.executable, '-X', 'utf8',
         os.path.join(ROOT, 'py_router', 'route.py'), src, out,
         '--nets', 'A', 'B', '--layers', 'F.Cu', 'B.Cu',
         '--track-width', '0.2', '--clearance', '0.2', '--grid-step', '0.1'],
        capture_output=True, text=True, encoding='utf-8', errors='replace',
        env=env, timeout=900)
    return r, out


def _copper(path):
    """{net name: (sorted segment rows, sorted via rows)} of the board file
    `path`, read with the router's parser, in the events' row form."""
    from kicad_parser import parse_kicad_pcb
    pcb = parse_kicad_pcb(path)
    out = {}
    for nid, net in pcb.nets.items():
        segs = []
        for s in pcb.segments:
            if s.net_id != nid:
                continue
            a = [round(s.start_x, 4), round(s.start_y, 4)]
            b = [round(s.end_x, 4), round(s.end_y, 4)]
            a, b = sorted([a, b])
            segs.append([a[0], a[1], b[0], b[1], s.layer, round(s.width, 4)])
        vias = [[round(v.x, 4), round(v.y, 4), round(v.size, 4),
                 round(v.drill, 4)] for v in pcb.vias if v.net_id == nid]
        if segs or vias:
            out[net.name] = (sorted(segs, key=str), sorted(vias, key=str))
    return out


def t_end_to_end(form, board):
    with tempfile.TemporaryDirectory() as tmp:
        r, out = _route(tmp, board, 'on.kicad_pcb', True)
        log = (r.stdout or '') + (r.stderr or '')
        if r.returncode != 0 or 'Traceback' in log:
            check(f'end to end, {form}: route.py ran with the knob', False, log[-1500:])
            return
        evidence(out, 'routed board')
        evs = events(r.stdout)
        check(f'end to end, {form}: no hook error',
              not [e for e in evs if e['type'] == 'hook_error'],
              [e for e in evs if e['type'] == 'hook_error'][:2])
        check(f'end to end, {form}: the last event is the phase "done"',
              evs and evs[-1].get('name') == 'done', evs[-1:] if evs else None)
        last = {}
        for e in evs:
            if e['type'] in ('net_routed', 'net_ripped', 'net_changed'):
                last[e['net']] = e
        check(f'end to end, {form}: both nets have copper events',
              sorted(last) == ['A', 'B'], sorted(last))
        written = _copper(out)
        for net in ('A', 'B'):
            e = last.get(net)
            if e is None:
                continue
            got = (sorted(e['segments'], key=str),
                   sorted([v[:4] for v in e['vias']], key=str))
            check(f'end to end, {form}: {net}: the last event holds the written copper',
                  got == written.get(net), (got, written.get(net)))
            pads = 2 if net == 'A' else 3
            check(f'end to end, {form}: {net}: all pads and pairs joined',
                  e.get('pads') == [pads, pads]
                  and e.get('pairs') == [pads - 1, pads - 1]
                  and 'pour' not in e, (e.get('pads'), e.get('pairs')))

        r2, off = _route(tmp, board, 'off.kicad_pcb', False)
        log2 = (r2.stdout or '') + (r2.stderr or '')
        if r2.returncode != 0 or 'Traceback' in log2:
            check(f'end to end, {form}: route.py ran without the knob', False,
                  log2[-1500:])
            return
        check(f'end to end, {form}: no event without the knob',
              PREFIX not in r2.stdout)
        check(f'end to end, {form}: the knob leaves the routed board as it is',
              _copper(off) == written)


def main():
    t_staged()
    t_kept_staged_copper()
    t_file_reader()
    t_end_to_end('KiCad 9', _BOARD)
    t_end_to_end('KiCad 10', _BOARD_10)
    print()
    if fails:
        print(f'FAILED: {len(fails)}')
        for f in fails:
            print('  ' + f)
        return 1
    print('ALL PASS')
    return 0


def test_json_progress():
    assert main() == 0


if __name__ == '__main__':
    sys.exit(main())
