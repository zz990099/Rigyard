"""Common remote argv quoting, script input and exact-path transfer semantics."""

from __future__ import annotations

import os
import shlex
import stat
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from threading import Event

from ..errors import DeviceExecutionError
from ..execution.process import Deadline, ProcessExecutor, ProcessResult, Sink
from .models import (
    Endpoint,
    ScriptSnapshot,
    TargetSpec,
    validate_environment,
    validate_remote,
    validate_strings,
)


def validate_upload_source(source: Path, *, allow_missing: bool = False) -> bool:
    """Check the named file without following its final path component."""
    try:
        mode = source.lstat().st_mode
    except FileNotFoundError:
        if allow_missing:
            return False
        raise DeviceExecutionError(f"upload source must be a regular file: {source}") from None
    if not stat.S_ISREG(mode):
        raise DeviceExecutionError(f"upload source must be a regular file: {source}")
    return True


def require(result: ProcessResult, action: str) -> None:
    if not result.ok:
        raise DeviceExecutionError(f"{action}: {result.diagnostic()}")


def remote_command(
    command: tuple[str, ...], cwd: str | None, environment: Mapping[str, str] | None
) -> str:
    if not command or not command[0]:
        raise DeviceExecutionError("remote command requires an executable")
    validate_strings(command)
    values = environment or {}
    validate_environment(values)
    validate_strings(tuple(values.values()))
    env_args = tuple(f"{name}={value}" for name, value in values.items())
    invocation = shlex.join(("env", *env_args, *command)) if values else shlex.join(command)
    if cwd is not None:
        validate_remote(cwd)
        invocation = f"cd {shlex.quote(cwd)} && exec {invocation}"
    else:
        invocation = f"exec {invocation}"
    return invocation


class RemoteTransport:
    def __init__(self, endpoint: Endpoint, target: TargetSpec, executor: ProcessExecutor) -> None:
        self.endpoint = endpoint
        self.target = target
        self.executor = executor

    def prefix(self) -> tuple[str, ...]:
        raise NotImplementedError

    def run(
        self,
        command: tuple[str, ...],
        *,
        deadline: Deadline,
        stdin: str | None = None,
        cwd: str | None = None,
        environment: Mapping[str, str] | None = None,
        stdout_limit: int | None = 65536,
        sink: Sink | None = None,
        cancel: Event | None = None,
    ) -> ProcessResult:
        return self.executor.run(
            (*self.prefix(), remote_command(command, cwd, environment)),
            deadline=deadline,
            stdin=stdin,
            stdout_limit=stdout_limit,
            sink=sink,
            cancel=cancel,
        )

    def check_connection(self, deadline: Deadline, cancel: Event | None = None) -> ProcessResult:
        return self.run(("/bin/sh", "-c", "exit 0"), deadline=deadline, cancel=cancel)

    def run_script(
        self,
        script: ScriptSnapshot,
        deadline: Deadline,
        cancel: Event | None = None,
        sink: Sink | None = None,
        stdout_limit: int | None = 65536,
    ) -> ProcessResult:
        return self.run(
            (script.interpreter, "-s", "--", *script.args),
            deadline=deadline.within(script.timeout_seconds),
            stdin=script.content,
            cwd=script.cwd,
            environment=script.environment,
            cancel=cancel,
            sink=sink,
            stdout_limit=stdout_limit,
        )

    def _copy(self, source: str, destination: str, deadline: Deadline, *, upload: bool) -> None:
        raise NotImplementedError

    def upload(self, source: Path, destination: str, deadline: Deadline) -> None:
        validate_remote(destination)
        validate_upload_source(source)
        quoted = shlex.quote(destination)
        require(
            self.run(
                (
                    "/bin/sh",
                    "-c",
                    f"test ! -L {quoted} && {{ test ! -e {quoted} || test -f {quoted}; }}",
                ),
                deadline=deadline,
            ),
            "upload destination must be a file",
        )
        temporary = str(PurePosixPath(destination).parent / f".rigyard-{uuid.uuid4().hex}")
        try:
            validate_upload_source(source)
            self._copy(str(source.absolute()), temporary, deadline, upload=True)
            require(
                self.run(("mv", "-fT", "--", temporary, destination), deadline=deadline),
                "finalize upload",
            )
        except BaseException:
            if deadline.remaining:
                self.run(("rm", "-f", "--", temporary), deadline=deadline)
            raise

    def download(self, source: str, destination: Path, deadline: Deadline) -> None:
        validate_remote(source)
        quoted = shlex.quote(source)
        require(
            self.run(
                ("/bin/sh", "-c", f"test -f {quoted} && test ! -L {quoted}"), deadline=deadline
            ),
            "download source must be a regular file",
        )
        if destination.is_dir():
            raise DeviceExecutionError("download destination must be a file")
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".rigyard-", dir=destination.parent)
        os.close(fd)
        try:
            self._copy(source, temporary, deadline, upload=False)
            os.replace(temporary, destination)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def request_reboot(self, deadline: Deadline) -> ProcessResult:
        return self.run(("/sbin/reboot",), deadline=deadline)
