#!/usr/bin/env python3
"""interleave_escape.py on a real board: Tigard's USB-C row.

Tigard's J1 (`kicad_files/tigard.kicad_pcb`) carries the USB 2.0 pair in one
column at 0.5 mm pitch: D- B7, D+ A6, D- A7, D+ B6. Routed single-ended with
0.3 mm vias and 0.1 mm tracks, route.py plans that row before routing (the
log line "Interleaved row: ... held"). The test checks that:

  1. the plan is laid;
  2. both nets connect every pad and the board has no DRC violation;
  3. every D+/D- track is 0.1 mm wide, the planned copper included;
  4. with KICAD_INTERLEAVE_ESCAPE=0 route.py still runs and lays no plan.

Run:
    python3 tests/test_interleave_escape_tigard.py
"""
import os
import re
import subprocess
import sys
import tempfile

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(TESTS_DIR)
BOARD = os.path.join(ROOT_DIR, 'kicad_files', 'tigard.kicad_pcb')
NETS = ['/USB_DP', '/USB_DN']
ARGS = ['--via-size', '0.3', '--via-drill', '0.15', '--track-width', '0.1',
        '--clearance', '0.1']


def _run(args, env=None):
    r = subprocess.run([sys.executable, *args], cwd=ROOT_DIR,
                       capture_output=True, text=True,
                       env=dict(os.environ, **(env or {})))
    return r.returncode, r.stdout + r.stderr


def _route(out, env=None):
    return _run(['py_router/route.py', BOARD, out, '--nets', *NETS, *ARGS],
                env)


def main():
    failed = 0

    def check(ok, what):
        nonlocal failed
        print(f"  [{'PASS' if ok else 'FAIL'}] {what}")
        failed += 0 if ok else 1

    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'routed.kicad_pcb')
        code, log = _route(out)
        check(code == 0 and os.path.isfile(out), "route.py ran and wrote the board")
        check(re.search(r'Interleaved row: \S+ on J1 -- .* held', log) is not None,
              "the J1 row is planned")
        if os.path.isfile(out):
            _c, txt = _run(['py_router/check_connected.py', out, '--nets', *NETS])
            check('ALL NETS FULLY CONNECTED' in txt, "D+ and D- connect every pad")
            _c, txt = _run(['py_router/check_drc.py', out, '--nets', *NETS,
                            '--clearance', '0.1', '--clearance-margin', '0.1'])
            check('NO DRC VIOLATIONS' in txt, "no DRC violation")
            board = open(out).read()
            widths = set()
            for m in re.finditer(r'\(segment\b(.*?)\n\t\)', board, re.S):
                net = re.search(r'\(net "([^"]*)"\)', m.group(1))
                if net and net.group(1) in NETS:
                    widths.add(float(re.search(r'\(width ([\d.]+)\)',
                                               m.group(1)).group(1)))
            check(widths == {0.1}, f"every D+/D- track is 0.1 mm (got {sorted(widths)})")

        out0 = os.path.join(tmp, 'off.kicad_pcb')
        code0, log0 = _route(out0, {'KICAD_INTERLEAVE_ESCAPE': '0'})
        check(code0 == 0 and os.path.isfile(out0),
              "route.py ran with KICAD_INTERLEAVE_ESCAPE=0")
        check('Interleaved row' not in log0,
              "KICAD_INTERLEAVE_ESCAPE=0 lays no plan")

    print(f"{'ALL PASS' if not failed else f'{failed} FAILED'}")
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
