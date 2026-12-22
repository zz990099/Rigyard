"""Bounded, cancellable subprocess I/O without an implicit host shell."""

from __future__ import annotations

import contextlib
import os
import selectors
import signal
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Protocol

from ..errors import DeviceExecutionError

Sink = Callable[[str, bytes], None]


@dataclass(frozen=True)
class Deadline:
    end: float

    @classmethod
    def after(cls, seconds: float) -> Deadline:
        return cls(time.monotonic() + seconds)

    @property
    def remaining(self) -> float:
        return max(0.0, self.end - time.monotonic())

    def within(self, seconds: float) -> Deadline:
        return Deadline(min(self.end, time.monotonic() + seconds))


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""
    reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and self.reason is None

    def diagnostic(self) -> str:
        return (
            self.reason
            or self.stderr.decode("utf-8", errors="replace").strip()
            or (f"exit {self.returncode}")
        )


class ProcessStartError(DeviceExecutionError):
    """The command did not start, so it could not make changes."""


class ProcessExecutor(Protocol):
    def run(
        self,
        command: tuple[str, ...],
        *,
        deadline: Deadline,
        stdin: str | None = None,
        cwd: Path | None = None,
        environment: Mapping[str, str] | None = None,
        stdout_limit: int | None = 65536,
        sink: Sink | None = None,
        cancel: Event | None = None,
    ) -> ProcessResult: ...


class BoundedProcessExecutor:
    def __init__(self, environment: Mapping[str, str] | None = None) -> None:
        self.environment = dict(environment) if environment is not None else None

    def run(
        self,
        command: tuple[str, ...],
        *,
        deadline: Deadline,
        stdin: str | None = None,
        cwd: Path | None = None,
        environment: Mapping[str, str] | None = None,
        stdout_limit: int | None = 65536,
        sink: Sink | None = None,
        cancel: Event | None = None,
    ) -> ProcessResult:
        if not command or any("\x00" in arg for arg in command):
            raise DeviceExecutionError("invalid subprocess argv")
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=cwd,
                env=dict(environment) if environment is not None else self.environment,
                start_new_session=True,
            )
        except OSError as exc:
            raise ProcessStartError(f"cannot start {command[0]}: {exc}") from exc
        assert (
            process.stdin is not None and process.stdout is not None and process.stderr is not None
        )
        out, err = bytearray(), bytearray()
        pending = memoryview((stdin or "").encode("utf-8"))
        reason: str | None = None
        try:
            with selectors.DefaultSelector() as selector:
                for stream, name in ((process.stdout, "stdout"), (process.stderr, "stderr")):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, name)
                if pending:
                    os.set_blocking(process.stdin.fileno(), False)
                    selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
                else:
                    process.stdin.close()
                while selector.get_map():
                    if not deadline.remaining or (cancel is not None and cancel.is_set()):
                        reason = (
                            "cancelled" if cancel is not None and cancel.is_set() else "timeout"
                        )
                        break
                    for key, _ in selector.select(min(0.1, deadline.remaining)):
                        selected_stream = key.fileobj
                        fd = key.fd
                        if key.data == "stdin":
                            try:
                                count = os.write(fd, pending[:16384])
                                pending = pending[count:]
                            except BrokenPipeError:
                                pending = memoryview(b"")
                            if not pending:
                                selector.unregister(selected_stream)
                                process.stdin.close()
                            continue
                        chunk = os.read(fd, 16384)
                        if not chunk:
                            selector.unregister(selected_stream)
                            continue
                        if sink is not None:
                            sink(key.data, chunk)
                        if key.data == "stdout":
                            out.extend(chunk)
                            if stdout_limit is not None and len(out) > stdout_limit:
                                reason = "stdout_limit"
                                break
                            if stdout_limit is None:
                                del out[:-65536]
                        else:
                            err.extend(chunk)
                            del err[:-16384]
                    if reason:
                        break
            # Pipe EOF does not imply process exit. Keep cancellation responsive while reaping.
            while process.poll() is None and reason is None:
                if cancel is not None and cancel.is_set():
                    reason = "cancelled"
                    break
                if not deadline.remaining:
                    reason = "timeout"
                    break
                try:
                    process.wait(timeout=min(0.1, deadline.remaining))
                except subprocess.TimeoutExpired:
                    continue
            if reason:
                self._kill(process)
            code = process.wait()
            return ProcessResult(
                code, bytes(out[:stdout_limit] if stdout_limit else out), bytes(err), reason
            )
        finally:
            # Also reap on KeyboardInterrupt, sink failure or decoding/pipe exceptions.
            self._kill(process)
            process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()

    @staticmethod
    def _kill(process: subprocess.Popen[bytes]) -> None:
        # The group may still contain inherited pipe writers after its leader exited.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
