"""Enumerate USB candidates without selecting or authenticating them implicitly."""

from __future__ import annotations

from collections import Counter
from threading import Event

from ...devices.models import Candidate, DiscoverySpec, Endpoint
from ...devices.transport import require
from ...execution.process import Deadline, ProcessExecutor


class AdbDiscovery:
    def __init__(self, executor: ProcessExecutor) -> None:
        self.executor = executor

    def discover(
        self, spec: DiscoverySpec, deadline: Deadline, cancel: Event | None = None
    ) -> tuple[Candidate, ...]:
        limit = deadline.within(spec.timeout_seconds)
        result = self.executor.run(("adb", "devices", "-l"), deadline=limit, cancel=cancel)
        require(result, "ADB discovery")
        rows = []
        for line in result.stdout.decode("utf-8").splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[1] in {"device", "offline", "unauthorized"}:
                rows.append(
                    (
                        fields[0],
                        fields[1],
                        dict(item.split(":", 1) for item in fields[2:] if ":" in item),
                    )
                )
        counts = Counter(serial for serial, _, _ in rows)
        candidates = []
        for serial, state, metadata in rows:
            # Leave offline, duplicate and unauthorized endpoints visible in diagnostics.
            metadata["state"] = state
            if counts[serial] > 1:
                metadata["state"] = "duplicate_serial"
            endpoint = Endpoint(
                transport="adb", address=serial, transport_id=metadata.get("transport_id")
            )
            if state == "device" and counts[serial] == 1:
                path = self.executor.run(
                    ("adb", "-s", serial, "get-devpath"), deadline=limit, cancel=cancel
                )
                if not path.ok or not path.stdout.strip().startswith(b"usb:"):
                    continue
            candidates.append(Candidate.create(endpoint, "adb-usb", metadata))
        return tuple(candidates)
