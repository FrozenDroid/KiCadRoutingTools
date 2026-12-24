"""Child processes that stop together with everything they start.

route.py runs its retry routes (--guide-plan, #277) as children through
run_child_group. Its clock bounds the child only: past `timeout` the caller
gets timed_out=True and ships the first run.
"""
import ctypes
import os
import signal
import subprocess
import sys
import threading
import time

import env_knobs


def cancel_file_on() -> bool:
    """Whether KICAD_CANCEL_FILE exists, without a JSON_CANCEL line."""
    path = env_knobs.CANCEL_FILE
    return bool(path) and os.path.exists(path)


def _parent_death_kill():
    """A preexec_fn (Linux) that has the kernel SIGKILL the child when this
    process dies, also when no handler of ours runs (SIGKILL, a crash)."""
    libc = ctypes.CDLL(None, use_errno=True)
    parent = os.getpid()

    def preexec():
        libc.prctl(1, int(signal.SIGKILL), 0, 0, 0)     # PR_SET_PDEATHSIG
        if os.getppid() != parent:     # the parent died before the prctl
            os.kill(os.getpid(), signal.SIGKILL)
    return preexec


def popen_group(cmd, **kwargs):
    """subprocess.Popen of `cmd` in a process group of its own, so that
    kill_group stops its kicad-cli and other children with it. On Linux the
    child also dies with this process (PR_SET_PDEATHSIG)."""
    if os.name == 'nt':
        kwargs['creationflags'] = (kwargs.get('creationflags', 0)
                                   | subprocess.CREATE_NEW_PROCESS_GROUP)
    else:
        kwargs['start_new_session'] = True
        if sys.platform.startswith('linux'):
            try:
                kwargs.setdefault('preexec_fn', _parent_death_kill())
            except OSError:
                pass
    return subprocess.Popen(cmd, **kwargs)


def kill_group(proc) -> None:
    """Stop `proc` and the processes it started (popen_group): SIGKILL to
    its process group on POSIX, `taskkill /T /F` on Windows. Falls back to
    proc.kill() when that fails (a child that started a session of its own
    then keeps running)."""
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(proc.pid)],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass
    proc.wait()


def run_child_group(cmd, timeout: float, on_line, env=None):
    """Run `cmd` in a process group of its own (popen_group), handing each
    line of its output to `on_line`. Returns (exit code, timed out).

    The group is stopped (kill_group) when `timeout` (s) passes, when
    KICAD_CANCEL_FILE appears, when this process raises, and when it gets
    SIGTERM or SIGHUP: a new session does not get the signals that a harness
    timeout, timeout(1) or a closed terminal send this process or its group.
    While the child runs, those signals raise SystemExit(128 + signal), so the
    cleanup runs; the earlier handlers come back afterwards."""

    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    old = {}
    proc = None
    timed_out = False
    try:
        for name in ('SIGTERM', 'SIGHUP'):
            sig = getattr(signal, name, None)
            if sig is not None:
                try:
                    old[sig] = signal.signal(sig, stop)
                except ValueError:       # not the main thread: no handler
                    pass
        proc = popen_group(cmd, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, bufsize=1)

        def pump():
            for line in proc.stdout:
                on_line(line.rstrip('\n'))

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        deadline = time.time() + timeout
        while proc.poll() is None:
            if cancel_file_on():
                kill_group(proc)
                break
            left = deadline - time.time()
            if left <= 0:
                timed_out = True
                kill_group(proc)
                break
            try:
                proc.wait(timeout=min(1.0, left))
            except subprocess.TimeoutExpired:
                pass
        reader.join(timeout=30)
        return proc.returncode, timed_out
    finally:
        if proc is not None and proc.poll() is None:
            kill_group(proc)
        for sig, handler in old.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
