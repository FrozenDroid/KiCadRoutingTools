"""route.py's plane-cut retry and exit code (#277), on a real board.

tests/fixtures/277_split_plane_walled.kicad_pcb is a 20 x 10 mm two-layer
board whose B.Cu GND pour a SIG track cuts in two, with a SIG track over it
on F.Cu, so no join can cross. Routing SIG2 and GND there leaves GND split:
the run routes once more with the MPS rounds reversed, keeps its first board
because the second is no better, and exits PLANE_SPLIT_EXIT under
--escalation off. The V-Light USB-C board of #277, where the reversed order
ships the better board, is the measured case for keeping the child's.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'py_router'))

import route  # noqa: E402
from kicad_oracle import ORACLE_WIDTH_MAPS, oracle_net_widths_by_name  # noqa: E402

WALLED = os.path.join(ROOT, 'tests', 'fixtures', '277_split_plane_walled.kicad_pcb')


def _route(folder, *extra, env=None):
    out = os.path.join(folder, 'out.kicad_pcb')
    cmd = [sys.executable, os.path.join(ROOT, 'py_router', 'route.py'), WALLED, out,
           '--nets', 'SIG2', 'GND', '--layers', 'F.Cu', 'B.Cu', *extra]
    e = dict(os.environ, KICAD_RIP_PREEXISTING='0', **(env or {}))
    e.pop('KICAD_PLANE_CUT_RETRY_CHILD', None)
    p = subprocess.run(cmd, cwd=ROOT, env=e, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, text=True, timeout=900)
    return p.returncode, p.stdout, out


def _record(log, prefix='JSON_PLANE_CUT: '):
    return [json.loads(line[len(prefix):]) for line in log.splitlines()
            if line.startswith(prefix)]


def test_a_split_plane_under_off_exits_non_zero_after_a_retry():
    folder = tempfile.mkdtemp()
    try:
        # leftovers of an earlier run with the retry's temporary names
        for ext in ('.kicad_pcb', '.kicad_pro', '.json-out.json'):
            with open(os.path.join(folder, 'out.plane-cut-retry' + ext), 'w') as fh:
                fh.write('stale')
        json_out = os.path.join(folder, 'summary.json')
        rc, log, _out = _route(folder, '--escalation', 'off', '--json-out', json_out)
        assert rc == route.PLANE_SPLIT_EXIT, (rc, log[-3000:])
        rec = _record(log)
        assert rec and rec[0]['split_planes'] == ['GND'], rec
        # the child ran, wrote its summary to the temporary name, and lost
        assert '  [retry] JSON_PLANE_CUT: ' in log
        assert 'out.plane-cut-retry.json-out.json' in log
        assert 'kept the first order' in log
        names = sorted(os.listdir(folder))
        assert names == ['out.kicad_pcb', 'out.kicad_pro', 'summary.json'], names
        with open(json_out) as fh:
            assert 'GND' in json.load(fh)['failed_single']
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_only_escalation_off_turns_a_split_plane_into_an_exit_code():
    # (under fab the walled board's run escalates until GND connects, so
    # the policy is set here rather than on a routed board)
    import fab_tiers
    split = {'split_planes': ['GND']}
    prev = fab_tiers.get_escalation_policy()
    try:
        fab_tiers.set_escalation_policy('off')
        assert route._split_plane_exit(split, 0) == route.PLANE_SPLIT_EXIT
        assert route._split_plane_exit(split, 3) == route.PLANE_SPLIT_EXIT
        assert route._split_plane_exit(split, 2) == 2
        assert route._split_plane_exit({'split_planes': []}, 0) == 0
        for policy in ('fab', 'board'):
            fab_tiers.set_escalation_policy(policy)
            assert route._split_plane_exit(split, 0) == 0
    finally:
        fab_tiers.set_escalation_policy(*prev)


def test_the_retry_ships_only_a_better_board():
    base = {'split_planes': ['GND'], 'open_pad_pairs': 1, 'plane_copper': 10}
    better = route._plane_cut_better
    assert better({'split_planes': [], 'open_pad_pairs': 1, 'plane_copper': 50}, base)
    assert better({'split_planes': ['GND'], 'open_pad_pairs': 1, 'plane_copper': 9}, base)
    # a child whose joins failed ships more split planes or open pairs
    assert not better({'split_planes': ['GND', 'VCC'], 'open_pad_pairs': 0,
                       'plane_copper': 0}, base)
    assert not better({'split_planes': [], 'open_pad_pairs': 2, 'plane_copper': 0}, base)
    assert not better(dict(base), base)
    assert not better({'split_planes': [], 'open_pad_pairs': 0, 'plane_copper': None}, base)


def test_a_cut_is_any_join_link_or_split_plane():
    assert not route._plane_cut_needed({'region_joins': 0, 'oracle_links': 0,
                                        'split_planes': []})
    for key, val in (('region_joins', 1), ('oracle_links', 2), ('oracle_failed', 1),
                     ('oracle_remaining', 1), ('split_planes', ['GND'])):
        assert route._plane_cut_needed({key: val})


def test_the_oracle_gets_each_nets_own_via_by_name():
    from types import SimpleNamespace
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
