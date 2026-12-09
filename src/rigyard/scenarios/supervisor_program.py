"""Supervisor's host-side program and Docker signal bridge."""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

_CONTAINER_WORKER = Path(__file__).with_name("supervisor_container.sh")


def container_worker_argv(*arguments: str) -> tuple[str, ...]:
    return ("/bin/sh", "-c", _CONTAINER_WORKER.read_text(), "rigyard-supervisor", *arguments)


@dataclass(frozen=True)
class ProgramCommand:
    docker: tuple[str, ...]
    key: str
    argv: tuple[str, ...]
    stop_signal: str
    stop_grace: int

    @classmethod
    def read(cls, path: Path) -> ProgramCommand:
        data = json.loads(path.read_text())
        return cls(
            tuple(data["docker"]),
            data["key"],
            tuple(data["argv"]),
            data["stop_signal"],
            data["stop_grace"],
        )

    def command(self, operation: str, attempt: str, arguments: Sequence[str]) -> tuple[str, ...]:
        return (*self.docker, *container_worker_argv(operation, self.key, attempt, *arguments))

    def stop(self, attempt: str = "", signum: str | None = None) -> int:
        result = subprocess.run(
            self.command("stop", attempt, (signum or self.stop_signal, str(self.stop_grace))),
            check=False,
            timeout=self.stop_grace + 4,
        )
        return result.returncode


def main() -> int:
    program = ProgramCommand.read(Path(sys.argv[1]))
    attempt = uuid.uuid4().hex
    requested: list[int] = []

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        if not requested:
            requested.append(signum)

    signal.signal(signal.SIGTERM, request_stop)

    with subprocess.Popen(
        program.command("run", attempt, program.argv),
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    ) as process:
        while not requested:
            try:
                code = process.wait(timeout=0.1)
                return 128 - code if code < 0 else code
            except subprocess.TimeoutExpired:
                pass
        try:
            return program.stop(attempt)
        finally:
            # docker exec is the transport, so stop it after signaling the workload.
            if process.poll() is None:
                process.kill()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"Rigyard Supervisor: {error}", file=sys.stderr)
        sys.exit(125)
