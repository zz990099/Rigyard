"""User-defined eligibility: real exit status plus a bounded JSON result."""

from __future__ import annotations

import json
import math
import re
import time
import unicodedata
from collections.abc import Mapping
from threading import Event
from typing import Any, Literal

from ..errors import DeviceExecutionError
from ..execution.process import Deadline
from .models import Candidate, ProbeResult, ScriptSnapshot
from .ports import Transport

DEVICE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise ValueError(f"non-finite JSON value: {value}")


def _depth(value: Any, level: int = 0) -> None:
    if level > 4:
        raise ValueError("metadata nesting exceeds 4")
    if isinstance(value, Mapping):
        for item in value.values():
            _depth(item, level + 1)
    elif isinstance(value, list):
        for item in value:
            _depth(item, level + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("metadata contains non-finite numbers")


def parse_probe(stdout: bytes) -> dict[str, Any]:
    if len(stdout) > 65536:
        raise ValueError("stdout exceeds 64 KiB")
    value = json.loads(stdout.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    if not isinstance(value, dict) or set(value) - {
        "schema_version",
        "device_id",
        "name",
        "metadata",
    }:
        raise ValueError("expected probe result object with documented fields")
    if type(value.get("schema_version")) is not int or value["schema_version"] != 1:
        raise ValueError("schema_version must be integer 1")
    if not isinstance(value.get("device_id"), str) or not DEVICE_ID.fullmatch(value["device_id"]):
        raise ValueError("invalid or missing device_id")
    name = value.get("name")
    if name is not None and (
        not isinstance(name, str)
        or not name.strip()
        or len(name) > 128
        or any(unicodedata.category(c).startswith("C") for c in name)
    ):
        raise ValueError("invalid display name")
    metadata = value.get("metadata", {})
    if (
        not isinstance(metadata, dict)
        or len(json.dumps(metadata, ensure_ascii=False).encode()) > 8192
    ):
        raise ValueError("metadata must be an object of at most 8 KiB")
    _depth(metadata)
    return value


def probe(
    candidate: Candidate,
    transport: Transport,
    script: ScriptSnapshot,
    deadline: Deadline,
    cancel: Event | None = None,
) -> ProbeResult:
    start = time.monotonic()
    connection = transport.check_connection(deadline.within(transport_timeout(transport)), cancel)
    if not connection.ok:
        message = connection.diagnostic()
        status: Literal["unsupported", "unreachable"] = (
            "unsupported" if "unsupported" in message else "unreachable"
        )
        return ProbeResult(
            candidate=candidate,
            status=status,
            reason=message,
            returncode=connection.returncode,
            duration_seconds=time.monotonic() - start,
        )
    result = transport.run_script(script, deadline, cancel)
    common: dict[str, Any] = {
        "candidate": candidate,
        "returncode": result.returncode,
        "stderr_tail": result.stderr.decode("utf-8", errors="replace"),
        "duration_seconds": time.monotonic() - start,
    }
    if not result.ok:
        return ProbeResult(**common, status="rejected", reason=result.diagnostic())
    try:
        parsed = parse_probe(result.stdout)
    except (ValueError, UnicodeError, RecursionError) as exc:
        return ProbeResult(**common, status="protocol_error", reason=str(exc))
    return ProbeResult(
        **common,
        status="eligible",
        device_id=parsed["device_id"],
        name=parsed.get("name"),
        metadata=parsed.get("metadata", {}),
    )


def transport_timeout(transport: Transport) -> float:
    # Concrete transports expose their bound config; fakes can use the shared default.
    target = getattr(transport, "target", None)
    return float(target.connect_timeout_seconds) if target is not None else 5.0


def require_identity(result: ProbeResult, previous: ProbeResult) -> None:
    if result.status != "eligible" or result.device_id != previous.device_id:
        raise DeviceExecutionError(
            f"selected device failed recheck: {result.reason or 'identity changed'}"
        )
