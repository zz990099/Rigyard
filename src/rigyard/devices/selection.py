"""Explicit user selection; candidate count never authorizes a choice."""

from __future__ import annotations

from collections.abc import Callable

from ..errors import ResolutionError
from .models import DiscoveryResult, ProbeResult, TargetSpec


def select(
    result: DiscoveryResult,
    target: TargetSpec,
    *,
    device_id: str | None = None,
    candidate_id: str | None = None,
    interactive: bool = False,
    input_fn: Callable[[str], str] = input,
    display: Callable[[str], None] = print,
) -> ProbeResult:
    if not result.complete:
        raise ResolutionError("cannot select from incomplete discovery")
    if device_id and candidate_id:
        raise ResolutionError("--device and --candidate are mutually exclusive")
    if device_id and target.selection.strategy != "script":
        raise ResolutionError("--device requires script selection")
    if candidate_id and target.selection.strategy != "manual":
        raise ResolutionError("--candidate requires manual selection")
    eligible = result.eligible
    if device_id or candidate_id:
        matches = [
            r
            for r in eligible
            if (r.device_id == device_id if device_id else r.candidate.candidate_id == candidate_id)
        ]
        if len(matches) != 1:
            raise ResolutionError("requested device is missing, rejected or conflicting")
        return matches[0]
    if target.discovery is None:
        if len(eligible) != 1:
            raise ResolutionError("explicit target did not pass eligibility")
        return eligible[0]
    if not eligible:
        raise ResolutionError("no eligible devices; inspect discovery diagnostics")
    if not interactive:
        raise ResolutionError("explicit --device or --candidate required; no automatic selection")
    for index, item in enumerate(eligible, 1):
        endpoint = item.candidate.endpoint
        address = endpoint.address
        if endpoint.port is not None:
            if ":" in address and not address.startswith("["):
                address = f"[{address}]"
            address = f"{address}:{endpoint.port}"
        display(
            f"{index}) {item.device_id or item.candidate.candidate_id} "
            f"{item.name or ''} {address} {dict(item.metadata)!r}"
        )
    answer = input_fn("Select device [1-" + str(len(eligible)) + "] (0 cancels): ").strip()
    if answer.isdigit() and 1 <= int(answer) <= len(eligible):
        return eligible[int(answer) - 1]
    raise ResolutionError("device selection cancelled or invalid")
