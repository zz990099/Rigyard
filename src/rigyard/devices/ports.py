"""Injectable device discovery and transport boundaries."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from threading import Event
from typing import Protocol

from ..execution.process import Deadline, ProcessResult, Sink
from .models import Candidate, DiscoverySpec, ScriptSnapshot


class DiscoveryProvider(Protocol):
    def discover(
        self, spec: DiscoverySpec, deadline: Deadline, cancel: Event | None = None
    ) -> tuple[Candidate, ...]: ...


class Transport(Protocol):
    def check_connection(
        self, deadline: Deadline, cancel: Event | None = None
    ) -> ProcessResult: ...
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
    ) -> ProcessResult: ...
    def run_script(
        self,
        script: ScriptSnapshot,
        deadline: Deadline,
        cancel: Event | None = None,
        sink: Sink | None = None,
        stdout_limit: int | None = 65536,
    ) -> ProcessResult: ...
    def upload(self, source: Path, destination: str, deadline: Deadline) -> None: ...
    def download(self, source: str, destination: Path, deadline: Deadline) -> None: ...
    def request_reboot(self, deadline: Deadline) -> ProcessResult: ...
