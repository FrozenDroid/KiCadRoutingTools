#!/usr/bin/env python3
"""route_summary.shipped_log keeps only the log lines of the run whose board
shipped: a retry child's lines when route.py kept the child's board, and the
parent's own lines otherwise (#277's plane-cut retry, the guide-plan retry)."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'py_router'))

import route_summary  # noqa: E402
from route_summary import merge_route_summaries, shipped_log  # noqa: E402


def S(scope, it):
    return ('JSON_SUMMARY: {"routed_single": [], "failed_single": [], '
            f'"scope": "{scope}", "total_iterations": {it}}}\n')


PARENT = S('run', 1) + 'JSON_PLANE_CUT: {"split_planes": ["GND"]}\n'
CHILD = 'CMD: route.py\n' + S('run', 7) + 'EXIT=0\n'


def retry(lines, prefix='  [retry] '):
    return ''.join(prefix + l for l in lines.splitlines(keepends=True))


def test_a_log_without_a_retry_is_unchanged():
    assert shipped_log(PARENT) == PARENT


def test_the_parent_ships_when_it_keeps_the_first_order():
    log = (PARENT + 'Plane cut (#277): Routing again...\n' + retry(CHILD)
           + 'Plane cut (#277): kept the first order; the reversed order '
             'exited 0\n')
    got = shipped_log(log)
    assert '[retry]' not in got and 'total_iterations": 7' not in got
    assert merge_route_summaries(log)['total_iterations'] == 1


def test_the_child_ships_when_the_parent_keeps_the_reversed_order():
    log = (PARENT + retry(CHILD)
           + 'Plane cut (#277): kept the reversed order: 0 split\n')
    assert shipped_log(log) == CHILD
    assert merge_route_summaries(log)['total_iterations'] == 7


def test_a_kept_guide_retry_wins_and_its_own_plane_cut_retry_is_read():
    inner = (S('run', 3) + retry(CHILD)
             + 'Plane cut (#277): kept the reversed order: 0 split\n')
    log = (PARENT + retry(CHILD) + 'Plane cut (#277): kept the first order\n'
           + retry(inner, '  [guide retry] ')
           + 'Guide plan: shipped the run without the guides of USB_DP; '
             'its own report is in its --json-out.\n')
    assert shipped_log(log) == CHILD
    assert merge_route_summaries(log)['total_iterations'] == 7


def test_a_guide_retry_that_is_not_kept_stays_out():
    log = PARENT + retry(S('run', 5), '  [guide retry] ')
    assert shipped_log(log) == PARENT
    assert len(route_summary.SUMMARY_RE.findall(shipped_log(log))) == 1


def test_a_kept_plane_cut_retry_ships_when_the_guide_retry_is_not_kept():
    log = (PARENT + retry(CHILD)
           + 'Plane cut (#277): kept the reversed order: 0 split\n'
           + retry(S('run', 5), '  [guide retry] '))
    assert shipped_log(log) == CHILD


def test_route_py_prints_the_prefixes_and_lines_that_shipped_log_reads():
    src = open(os.path.join(ROOT, 'py_router', 'route.py'),
               encoding='utf-8').read()
    for prefix, kept in route_summary._RETRIES:
        assert f'"{prefix}{{line}}"' in src, prefix
        assert kept in src, kept


if __name__ == '__main__':
    for name, fn in sorted(globals().items()):
        if name.startswith('test_') and callable(fn):
            fn()
            print(f'PASS {name}')
