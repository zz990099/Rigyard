"""Bounded discovery, user-script eligibility and conflict detection."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeoutError
from threading import Event

from ..errors import DeviceExecutionError
from ..execution.process import Deadline
from .models import (
    Candidate,
    DiscoveryResult,
    Endpoint,
    ProbeResult,
    ProbingSpec,
    ScriptSnapshot,
    TargetSpec,
)
from .ports import DiscoveryProvider, Transport
from .probe import probe

TransportFactory = Callable[[Endpoint, TargetSpec], Transport]


class DiscoveryService:
    def __init__(self, providers: dict[str, DiscoveryProvider], factory: TransportFactory) -> None:
        self.providers = providers
        self.factory = factory

    def discover(
        self, target: TargetSpec, settings: ProbingSpec, script: ScriptSnapshot | None
    ) -> DiscoveryResult:
        if target.connection_check == "external" and script is not None:
            raise DeviceExecutionError("external connection checks cannot run a remote probe")
        deadline = Deadline.after(settings.total_timeout_seconds)
        cancel = Event()
        if target.discovery:
            provider = self.providers[target.discovery.provider]
            candidates = provider.discover(target.discovery, deadline, cancel)
        else:
            endpoint = Endpoint(
                transport=target.transport,
                address=target.serial or target.host or "",
                port=target.port,
            )
            candidates = (Candidate.create(endpoint, "explicit"),)
        if len(candidates) > settings.max_candidates:
            raise DeviceExecutionError("discovery incomplete: max_candidates exceeded")
        results = []
        pending = []
        seen = set()
        for candidate in candidates:
            if candidate.candidate_id in seen:
                # Duplicate serials must remain a conflict, not disappear during deduplication.
                continue
            seen.add(candidate.candidate_id)
            state = (
                candidate.announced_metadata.get("state", "device")
                if candidate.source == "adb-usb"
                else "device"
            )
            if state != "device":
                results.append(ProbeResult(candidate=candidate, status="unreachable", reason=state))
            elif script is None:
                results.append(ProbeResult(candidate=candidate, status="eligible"))
            else:
                pending.append(candidate)
        if pending:
            assert script is not None
            pool = ThreadPoolExecutor(max_workers=settings.concurrency)
            futures = [
                pool.submit(probe, c, self.factory(c.endpoint, target), script, deadline, cancel)
                for c in pending
            ]
            try:
                for future in as_completed(futures, timeout=deadline.remaining):
                    results.append(future.result())
            except FuturesTimeoutError as exc:
                cancel.set()
                for future in futures:
                    future.cancel()
                raise DeviceExecutionError("discovery incomplete: total timeout") from exc
            except BaseException:
                cancel.set()
                for future in futures:
                    future.cancel()
                raise
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
        if not deadline.remaining:
            raise DeviceExecutionError("discovery incomplete: total timeout")
        counts = Counter(r.device_id for r in results if r.status == "eligible" and r.device_id)
        normalized = tuple(
            r.model_copy(update={"status": "conflict", "reason": "duplicate device_id"})
            if r.device_id and counts[r.device_id] > 1
            else r
            for r in sorted(results, key=lambda item: item.candidate.candidate_id)
        )
        return DiscoveryResult(results=normalized)
