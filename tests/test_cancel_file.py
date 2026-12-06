#!/usr/bin/env python3
"""KICAD_CANCEL_FILE: the CLI's cooperative cancel (route.py's _cli_cancel).

batch_route gets _cli_cancel as its cancel_check and _cli_progress as its
progress_callback when the knob is set. This checks their contract without a
route:

1. _cli_cancel is False while the file is missing, and with the knob unset.
2. The first check that finds the file prints one JSON_CANCEL line with the
   progress label that was current then, and every later check is True, also
   after the file is gone.
3. _cli_progress prints a JSON_STEP line for each new label only.
4. _cancel_file_on gives whether the file exists and prints nothing.
5. _run_child_group stops a retry child once the file exists.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, 'py_router'))
sys.path.insert(0, os.path.join(ROOT, 'py_tools'))

import env_knobs
import route


def _ok(name, cond):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}")
    return bool(cond)


def _lines(out, prefix):
    return [json.loads(l[len(prefix):]) for l in out.splitlines() if l.startswith(prefix)]


def main():
    r = []
    prev = os.environ.get('KICAD_CANCEL_FILE')
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'routed.cancel')
        try:
            os.environ.pop('KICAD_CANCEL_FILE', None)
            env_knobs.refresh()
            open(path, 'w').close()
            r.append(_ok("no cancel without the knob", route._cli_cancel() is False))
            os.remove(path)

            os.environ['KICAD_CANCEL_FILE'] = path
            env_knobs.refresh()
            route._CANCEL.update(seen=False, step=None)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                r.append(_ok("no cancel while the file is missing", route._cli_cancel() is False))
                route._cli_progress(1, 3, 'VBUS')
                route._cli_progress(1, 3, 'VBUS')
                route._cli_progress(0, 0, 'Rescue: VBUS')
                open(path, 'w').close()
                r.append(_ok("cancel once the file exists", route._cli_cancel() is True))
                os.remove(path)
                r.append(_ok("cancel stays after the file is gone", route._cli_cancel() is True))
            text = out.getvalue()
            r.append(_ok("one JSON_STEP line per new label",
                         _lines(text, 'JSON_STEP: ') == [{'step': 'VBUS'}, {'step': 'Rescue: VBUS'}]))
            r.append(_ok("one JSON_CANCEL line with the current label",
                         _lines(text, 'JSON_CANCEL: ') == [{'step': 'Rescue: VBUS'}]))

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                missing = route._cancel_file_on()
                open(path, 'w').close()
                found = route._cancel_file_on()
            r.append(_ok("a retry's parent sees the file without a line",
                         missing is False and found is True and out.getvalue() == ''))

            t0 = time.time()
            code, timed_out = route._run_child_group(
                [sys.executable, '-c', 'import time; time.sleep(60)'], 120, lambda _l: None)
            r.append(_ok("a retry child stops once the file exists",
                         time.time() - t0 < 10 and not timed_out and code != 0))
        finally:
            if prev is None:
                os.environ.pop('KICAD_CANCEL_FILE', None)
            else:
                os.environ['KICAD_CANCEL_FILE'] = prev
            env_knobs.refresh()
            route._CANCEL.update(seen=False, step=None)
    print(f"\n{sum(r)}/{len(r)} passed")
    return 0 if all(r) else 1


if __name__ == '__main__':
    sys.exit(main())
