"""Run an argv in the foreground of the caller's controlling terminal."""

from __future__ import annotations

import contextlib
import os
import select
import signal
import socket
import subprocess
import sys
import termios
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from threading import current_thread, main_thread

from ..errors import DeviceExecutionError
from .process import Deadline, ProcessResult, ProcessStartError

# The launcher runs with the destination cwd/env. It creates the process group
# before signaling readiness, then waits until the parent hands over the terminal.
# Keeping this outside preexec_fn allows callers with other threads.
_LAUNCHER = """
import os
import signal
import socket
import sys

with socket.socket(fileno=int(sys.argv[1])) as control:
    os.setpgid(0, 0)
    control.sendall(b"R")
    if control.recv(1) != b"G":
        sys.exit(125)

for name in ("SIGPIPE", "SIGXFZ", "SIGXFSZ"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), signal.SIG_DFL)
try:
    os.execvpe(sys.argv[2], sys.argv[2:], os.environ)
except OSError as exc:
    print(f"cannot start {sys.argv[2]}: {exc}", file=sys.stderr)
    sys.exit(127 if isinstance(exc, FileNotFoundError) else 126)
"""


@contextlib.contextmanager
def foreground_terminal() -> Iterator[int]:
    """Open the controlling terminal only when Rigyard may read from it."""
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError as exc:
        raise DeviceExecutionError("terminal: inherit requires a controlling terminal") from exc
    try:
        try:
            if os.tcgetpgrp(fd) != os.getpgrp():
                raise DeviceExecutionError("terminal: inherit requires a foreground terminal")
        except OSError as exc:
            raise DeviceExecutionError("terminal: inherit requires a controlling terminal") from exc
        yield fd
    finally:
        os.close(fd)


@contextlib.contextmanager
def _termination_request() -> Iterator[Callable[[], bool]]:
    """Handle SIGTERM during CLI execution without doing terminal I/O in the handler."""
    terminated = False

    def request(_: int, _frame: object) -> None:
        nonlocal terminated
        terminated = True

    if current_thread() is not main_thread():
        yield lambda: False
        return
    previous = signal.signal(signal.SIGTERM, request)
    try:
        yield lambda: terminated
    finally:
        signal.signal(signal.SIGTERM, previous)


def run_in_terminal(
    command: tuple[str, ...],
    *,
    deadline: Deadline,
    cwd: Path | None,
    environment: Mapping[str, str],
) -> ProcessResult:
    """Inherit real terminal I/O without recording the session or its input."""
    if not command or any("\x00" in arg for arg in command):
        raise DeviceExecutionError("invalid subprocess argv")
    with (
        _termination_request() as terminating,
        foreground_terminal() as tty,
        contextlib.ExitStack() as stack,
    ):
        control, child = map(stack.enter_context, socket.socketpair())
        group = os.getpgrp()
        attributes = termios.tcgetattr(tty)
        try:
            process = subprocess.Popen(
                (sys.executable, "-I", "-c", _LAUNCHER, str(child.fileno()), *command),
                pass_fds=(child.fileno(),),
                stdin=tty,
                stdout=tty,
                stderr=tty,
                cwd=cwd,
                env=dict(environment),
            )
        except OSError as exc:
            raise ProcessStartError(f"cannot start {command[0]}: {exc}") from exc
        try:
            child.close()
            while deadline.remaining and not terminating():
                ready, _, _ = select.select([control], [], [], min(0.1, deadline.remaining))
                if ready:
                    break
            else:
                return _terminal_cancelled(terminating())
            if terminating():
                return _terminal_cancelled(True)
            if control.recv(1) != b"R":
                raise DeviceExecutionError("could not start the terminal process group")
            os.tcsetpgrp(tty, process.pid)
            control.sendall(b"G")
            while deadline.remaining and not terminating():
                # A suspended script cannot resume through the invoking shell
                # while Rigyard still owns the invocation. Restore the terminal.
                if os.waitid(os.P_PID, process.pid, os.WSTOPPED | os.WNOHANG | os.WNOWAIT):
                    return ProcessResult(-signal.SIGKILL, reason="terminal step suspended")
                try:
                    code = process.wait(timeout=min(0.1, deadline.remaining))
                    if terminating():
                        return _terminal_cancelled(True)
                    return ProcessResult(
                        code, reason="interrupted" if code == -signal.SIGINT else None
                    )
                except subprocess.TimeoutExpired:
                    continue
            return _terminal_cancelled(terminating())
        finally:
            # Before the ready message, the group may not exist yet. The launcher
            # cannot have started the command in that case.
            try:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.kill()
                process.wait()
            finally:
                # Rigyard is in the background until it reclaims the terminal.
                previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTTOU})
                try:
                    os.tcsetpgrp(tty, group)
                    termios.tcsetattr(tty, termios.TCSANOW, attributes)
                finally:
                    signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def _terminal_cancelled(terminated: bool) -> ProcessResult:
    if terminated:
        return ProcessResult(-signal.SIGTERM, reason="terminated")
    return ProcessResult(-signal.SIGKILL, reason="timeout")
