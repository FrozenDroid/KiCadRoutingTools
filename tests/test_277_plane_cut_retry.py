"""route.py's plane-cut retry and exit code (#277), on a real board.

tests/fixtures/277_split_plane_walled.kicad_pcb is a 20 x 10 mm two-layer
board whose B.Cu GND pour a SIG track cuts in two, with a SIG track over it
on F.Cu, so no join can cross. Routing SIG2 and GND there leaves GND split:
the run routes once more with the MPS rounds reversed, keeps its first board
because the second is no better, and exits PLANE_SPLIT_EXIT under
--escalation off. The USB-C board of #277, where the reversed order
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

import child_group  # noqa: E402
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
        assert rec[0]['graded'] and isinstance(rec[0]['plane_copper'], int), rec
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
        # a --quick board skips the plane finalize: split by design
        assert route._split_plane_exit(split, 0, quick=1) == 0
        # no final re-grade: the oracle's verdict decides
        assert route._split_plane_exit(
            {'split_planes': None, 'oracle_remaining': 2}, 0) == route.PLANE_SPLIT_EXIT
        assert route._split_plane_exit(
            {'split_planes': None, 'oracle_remaining': 0}, 0) == 0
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


def _retry_starts_no_child(plane_cut):
    from types import SimpleNamespace
    folder = tempfile.mkdtemp()
    saved = dict(route._PLANE_CUT)
    popen = child_group.popen_group
    try:
        out = os.path.join(folder, 'out.kicad_pcb')
        shutil.copy(WALLED, out)
        args = SimpleNamespace(input_file=WALLED, output_file=out, quick=0,
                               ordering='mps', mps_reverse_rounds=False,
                               preview=False, skip_routing=False, json_out=None)
        route._PLANE_CUT.clear()
        route._PLANE_CUT.update(plane_cut)

        def no_child(*a, **k):
            raise AssertionError('the retry started a child')
        child_group.popen_group = no_child
        os.environ.pop('KICAD_PLANE_CUT_RETRY_CHILD', None)
        assert route._retry_plane_cut(args, 0) == 0
        assert os.listdir(folder) == ['out.kicad_pcb']
    finally:
        child_group.popen_group = popen
        route._PLANE_CUT.clear()
        route._PLANE_CUT.update(saved)
        shutil.rmtree(folder, ignore_errors=True)


_JOINED = dict(region_joins=1, oracle_links=0, oracle_failed=0, oracle_remaining=0)


def test_no_retry_without_a_final_regrade():
    # a checkpoint stop or a run without a summary has no 'final' grade: the
    # child could never be judged better, so it must not start
    _retry_starts_no_child(dict(_JOINED, pre_finalize=route._pour_net_items(WALLED)))


def test_no_retry_without_a_pre_finalize_board():
    # KICAD_PLANE_FINALIZE=0 stores no board from before the finalize: the
    # plane-repair items cannot be counted, so the child could never win
    _retry_starts_no_child(dict(_JOINED, final={'split_planes': ['GND'],
                                                'open_pad_pairs': 0}))


def test_plane_copper_counts_only_what_came_after_the_finalize():
    # the snapshot holds the board before the finalize, the run's own GND
    # routing included; only copper added after it counts
    folder = tempfile.mkdtemp()
    saved = dict(route._PLANE_CUT)
    try:
        before = os.path.join(folder, 'before.kicad_pcb')
        after = os.path.join(folder, 'after.kicad_pcb')
        with open(WALLED) as fh:
            text = fh.read()
        seg = ('\t(segment (start 3 1) (end 5 1) (width 0.2) (layer "B.Cu") '
               '(net "GND") (uuid "277a0000-0000-4000-8000-000000000001"))\n')
        own = seg.replace('(start 3 1) (end 5 1)', '(start 3 2) (end 5 2)'
                          ).replace('0001"', '0002"')
        cut = text.rstrip()[:-1]
        with open(before, 'w') as fh:
            fh.write(cut + own + ')\n')
        with open(after, 'w') as fh:
            fh.write(cut + own + seg + ')\n')
        route._PLANE_CUT.clear()
        assert route._plane_copper_added(after) is None
        route._PLANE_CUT['pre_finalize'] = route._pour_net_items(before)
        assert route._plane_copper_added(before) == 0
        assert route._plane_copper_added(after) == 1
    finally:
        route._PLANE_CUT.clear()
        route._PLANE_CUT.update(saved)
        shutil.rmtree(folder, ignore_errors=True)


def _gone(pid, seconds=10):
    import time
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            with open(f'/proc/{pid}/stat') as fh:
                if fh.read().split(') ')[1].startswith('Z'):
                    return True
        except FileNotFoundError:
            return True
        time.sleep(0.1)
    return False


def test_a_stopped_child_takes_its_own_children_with_it():
    # the retry child runs kicad-cli; a timeout must stop those too
    proc = child_group.popen_group(['sh', '-c', 'sleep 60 & echo $$ $!; wait'],
                              stdout=subprocess.PIPE, text=True)
    child, grandchild = map(int, proc.stdout.readline().split())
    child_group.kill_group(proc)
    assert _gone(child) and _gone(grandchild), (child, grandchild)


def _parent_with_child(timeout=600):
    """A python parent that runs `sh` (with a `sleep` of its own) through
    _run_child_group; returns (parent, sh pid, sleep pid)."""
    code = (f"import sys; sys.path.insert(0, {os.path.join(ROOT, 'py_router')!r})\n"
            "import route\n"
            "route._run_child_group(['sh', '-c', 'sleep 60 & echo $$ $!; wait'], "
            f"{timeout}, lambda l: print(l, flush=True))\n"
            "print('returned', flush=True)\n")
    parent = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE,
                              text=True, start_new_session=True)
    child, grandchild = map(int, parent.stdout.readline().split())
    return parent, child, grandchild


def test_sigterm_to_the_parent_stops_the_childs_group():
    # a harness timeout or timeout(1) sends SIGTERM to the parent only
    import signal
    parent, child, grandchild = _parent_with_child()
    try:
        os.kill(parent.pid, signal.SIGTERM)
        assert parent.wait(timeout=30) == 128 + signal.SIGTERM
        assert _gone(child) and _gone(grandchild), (child, grandchild)
    finally:
        for pid in (child, grandchild):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def test_sigkill_to_the_parent_still_stops_the_child():
    # no handler runs on SIGKILL; PR_SET_PDEATHSIG kills the direct child
    import signal
    parent, child, grandchild = _parent_with_child()
    try:
        os.kill(parent.pid, signal.SIGKILL)
        parent.wait(timeout=30)
        assert _gone(child), child
    finally:
        for pid in (child, grandchild):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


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
