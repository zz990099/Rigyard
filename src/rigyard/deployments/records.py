"""Per-run deployment records and streamed output."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..devices.models import DiscoveryResult
from ..errors import DeviceExecutionError
from .models import DeploymentPlan, DeploymentResult
from .planner import preview


@contextmanager
def record_io() -> Iterator[None]:
    try:
        yield
    except OSError as exc:
        raise DeviceExecutionError(f"cannot write deployment records: {exc}") from exc


class RunRecords:
    def __init__(self, plan: DeploymentPlan, discovery: DiscoveryResult | None = None) -> None:
        prepared = plan.prepared
        self.path = Path(prepared.log_dir) / prepared.name / prepared.run_id
        self.path.mkdir(parents=True, exist_ok=False)
        self.lock = threading.Lock()
        self.write(
            "plan.json",
            {
                **preview(prepared),
                "executable": True,
                "binding": plan.binding.observation.model_dump(),
            },
        )
        if discovery is not None:
            self.write("discovery.json", discovery.model_dump())
        self.event("run_started", deployment=prepared.name, run_id=prepared.run_id)

    def write(self, name: str, value: Any) -> None:
        with record_io():
            destination = self.path / name
            temporary = destination.with_suffix(destination.suffix + ".tmp")
            temporary.write_text(json.dumps(value, ensure_ascii=True, indent=2), encoding="utf-8")
            temporary.replace(destination)

    def event(self, event: str, **values: Any) -> None:
        with (
            record_io(),
            self.lock,
            (self.path / "events.jsonl").open("a", encoding="utf-8") as stream,
        ):
            stream.write(json.dumps({"event": event, **values}, ensure_ascii=True) + "\n")
            stream.flush()

    def output(self, step_id: str, channel: str, chunk: bytes) -> None:
        with record_io():
            directory = self.path / "steps"
            directory.mkdir(exist_ok=True)
            with (directory / f"{step_id}.{channel}.log").open("ab") as stream:
                stream.write(chunk)
                stream.flush()

    def finish(self, result: DeploymentResult) -> None:
        self.write("result.json", result.model_dump())
        self.event("run_finished", status=result.status, phase=result.phase, error=result.error)
