#!/usr/bin/env python3
"""KICAD_RESCUE_FAR_WAYS: what the net rescue asks for a gap with no way in its own window.

On the boards of test_rescue_fit_window (a way out past the gap's own window) and test_exchange_lift_rule (a gap
walled by another net's route of the run):

  * 2, the default: the wider window joins the first, moving the other net's route joins the second;
  * 1: the wider window joins the first, the second stays open and the other net's route stays where it is;
  * 0: both stay open, and the wider window isn't searched. A gap with a way in its own window is still joined.

    python3 tests/test_rescue_far_ways.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in ('tests', 'py_router'):
    sys.path.insert(0, os.path.join(ROOT, _d))

import env_knobs                                              # noqa: E402
import test_exchange_lift_rule as walled                      # noqa: E402
import test_rescue_fit_window as corridor                     # noqa: E402

failures = []


def check(label, ok, detail=''):
    print(f"  [{'ok' if ok else 'FAIL'}] {label}" + (f" ({detail})" if detail else ''))
    if not ok:
        failures.append(label)


def ask(value):
    """-> (the corridor board's parts and whether the wider window was asked, the walled board's parts and whether the
    other net's route stayed, the parts of the corridor board whose way out lies in the gap's own window)"""
    if value is None:
        os.environ.pop('KICAD_RESCUE_FAR_WAYS', None)
    else:
        os.environ['KICAD_RESCUE_FAR_WAYS'] = value
    env_knobs.refresh()
    try:
        import net_rescue
        _s, _mine, _walls, asked, pcb, _log = corridor.rescue(-9.0)
        far = net_rescue._net_component_info(pcb, corridor.NET)[0]
        _s, _mine, _walls, near_asked, pcb, _log = corridor.rescue(-3.0)
        near = net_rescue._net_component_info(pcb, corridor.NET)[0]
        _s, parts, _parts_f, f_result, log = walled.rescue('bus')
        return far, True in asked, near, parts, 'by moving' in log
    finally:
        os.environ.pop('KICAD_RESCUE_FAR_WAYS', None)
        env_knobs.refresh()


def main():
    for value, far, wide, parts, moved in ((None, 1, True, 1, True), ('2', 1, True, 1, True),
                                           ('1', 1, True, 2, False), ('0', 2, False, 2, False)):
        got = ask(value)
        name = 'not set' if value is None else value
        check(f'{name}: the corridor net has {far} part(s), the wider window is {"" if wide else "not "}asked',
              got[:2] == (far, wide), f'{got[:2]}')
        check(f"{name}: the walled net has {parts} part(s), the other net's route is {'' if moved else 'not '}moved",
              got[3:] == (parts, moved), f'{got[3:]}')
        check(f'{name}: a gap with a way in its own window is joined', got[2] == 1, f'{got[2]} part(s)')
    print('PASS' if not failures else f'{len(failures)} FAILED')
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
