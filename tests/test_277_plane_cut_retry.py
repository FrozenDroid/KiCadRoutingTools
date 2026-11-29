"""route.py's plane-cut order retry (#277) and the repair's per-net vias.

When the plane finalize of a run has to join plane regions or add oracle
links, the run's own tracks cut a plane net it routes. `_retry_plane_cut`
then routes once more with the MPS rounds reversed in a child process and
keeps that output only when it needs fewer plane repairs, connects at least
as many pad pairs and exits 0 or as the first run did. The child process is
replaced by a stub here, so these tests route nothing; the V-Light USB-C
board of #277 is the measured case.
"""
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), 'py_router'))

import route  # noqa: E402
from kicad_oracle import ORACLE_WIDTH_MAPS, oracle_net_widths_by_name  # noqa: E402

#: the child process is a stub, so this is a fast unit test
RUN_ALL_FAST_OK = True


def _args(folder, **kw):
    a = dict(input_file=os.path.join(folder, 'in.kicad_pcb'),
             output_file=os.path.join(folder, 'out.kicad_pcb'),
             mps_reverse_rounds=False, ordering='mps', preview=False,
             skip_routing=False)
    a.update(kw)
    return SimpleNamespace(**a)


def _run(first, child, child_rc=0, rc=0, **kw):
    """Run _retry_plane_cut on a first-run record `first` against a stubbed
    child that writes its output and prints record `child`. Returns
    (exit code, the output file's text, the folder's file names, the calls)."""
    folder = tempfile.mkdtemp()
    args = _args(folder, **kw)
    for name in ('in.kicad_pcb', 'out.kicad_pcb', 'out.kicad_pro'):
        with open(os.path.join(folder, name), 'w') as fh:
            fh.write('first')
    calls = []

    def fake_run(cmd, **_k):
        calls.append(cmd)
        out = next(a for a in cmd if a.endswith('.plane-cut-retry.kicad_pcb'))
        for path in (out, out[:-len('.kicad_pcb')] + '.kicad_pro'):
            with open(path, 'w') as fh:
                fh.write('retry')
        line = 'JSON_PLANE_CUT: ' + route.json.dumps(child)
        return subprocess.CompletedProcess(cmd, child_rc, stdout=line + '\n')

    route._PLANE_CUT.clear()
    route._PLANE_CUT.update(first)
    old_argv, old_run = sys.argv, subprocess.run
    sys.argv = ['route.py', args.input_file, args.output_file, '--nets', 'A']
    subprocess.run = fake_run
    try:
        code = route._retry_plane_cut(args, rc)
    finally:
        sys.argv, subprocess.run = old_argv, old_run
    with open(args.output_file) as fh:
        text = fh.read()
    return code, text, sorted(os.listdir(folder)), calls


CUT = {'region_joins': 1, 'oracle_links': 2, 'pad_pairs': [21, 21]}
CLEAN = {'region_joins': 0, 'oracle_links': 0, 'pad_pairs': [21, 21]}


def test_a_run_without_plane_repairs_is_not_routed_again():
    code, text, _names, calls = _run(CLEAN, CLEAN)
    assert (code, text, calls) == (0, 'first', [])


def test_a_cut_routes_again_with_the_rounds_reversed_and_keeps_a_clean_retry():
    code, text, names, calls = _run(CUT, CLEAN, rc=3)
    assert len(calls) == 1 and calls[0][-1] == '--mps-reverse-rounds'
    assert code == 0 and text == 'retry'
    assert names == ['in.kicad_pcb', 'out.kicad_pcb', 'out.kicad_pro']


def test_a_retry_that_connects_fewer_pad_pairs_is_dropped():
    worse = dict(CLEAN, pad_pairs=[20, 21])
    code, text, names, _calls = _run(CUT, worse)
    assert (code, text) == (0, 'first')
    assert names == ['in.kicad_pcb', 'out.kicad_pcb', 'out.kicad_pro']


def test_a_retry_with_as_many_plane_repairs_is_dropped():
    code, text, _names, _calls = _run(CUT, dict(CUT))
    assert (code, text) == (0, 'first')


def test_a_retry_that_exits_with_a_new_error_is_dropped():
    code, text, _names, _calls = _run(CUT, CLEAN, child_rc=3, rc=0)
    assert (code, text) == (0, 'first')


def test_no_retry_for_another_ordering_or_with_the_knob_off():
    assert _run(CUT, CLEAN, ordering='inside_out')[3] == []
    assert _run(CUT, CLEAN, mps_reverse_rounds=True)[3] == []
    os.environ['KICAD_PLANE_CUT_RETRY'] = '0'
    try:
        assert _run(CUT, CLEAN)[3] == []
    finally:
        del os.environ['KICAD_PLANE_CUT_RETRY']


def test_the_oracle_gets_each_nets_own_via_by_name():
    assert 'net_via_sizes' in ORACLE_WIDTH_MAPS
    cfg = SimpleNamespace(net_via_sizes={1: (0.8, 0.4)})
    nets = {1: SimpleNamespace(name='+3V3'), 2: SimpleNamespace(name='GND')}
    assert oracle_net_widths_by_name(cfg, nets) == \
        {'net_via_sizes': {'+3V3': (0.8, 0.4)}}


if __name__ == '__main__':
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
