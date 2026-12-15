"""Bounded Avahi DNS-SD browsing with escaped machine-readable records."""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from threading import Event

from ...devices.models import Candidate, DiscoverySpec, Endpoint
from ...devices.transport import require
from ...errors import DeviceExecutionError
from ...execution.process import Deadline, ProcessExecutor


def unescape(value: str) -> str:
    data = bytearray()
    cursor = 0
    while cursor < len(value):
        if value[cursor] == "\\" and re.match(r"[0-9]{3}", value[cursor + 1 : cursor + 4]):
            number = int(value[cursor + 1 : cursor + 4])
            if number > 255:
                raise ValueError("invalid Avahi byte escape")
            data.append(number)
            cursor += 4
        else:
            data.extend(value[cursor].encode("utf-8"))
            cursor += 1
    return data.decode("utf-8")


def parse_records(output: str, match: Mapping[str, str]) -> tuple[Candidate, ...]:
    records: dict[tuple[str, ...], Candidate] = {}
    for line in output.splitlines():
        fields = line.split(";")
        if len(fields) < 6 or fields[0] not in {"=", "-", "+"}:
            continue
        interface, family, name, service, domain = map(unescape, fields[1:6])
        key = (interface, family, name, service, domain)
        if fields[0] == "-":
            records.pop(key, None)
            continue
        if fields[0] != "=" or len(fields) != 10:
            continue
        host, address, port_text = map(unescape, fields[6:9])
        txt = {}
        # shlex removes Avahi's quoted TXT string framing; decimal byte escapes remain.
        for item in shlex.split(fields[9], posix=False):
            item = unescape(item.strip('"'))
            if "=" in item:
                label, value = item.split("=", 1)
                txt[label] = value
        if any(txt.get(k) != v for k, v in match.items()):
            continue
        if family not in {"IPv4", "IPv6"}:
            continue
        if family == "IPv6" and address.lower().startswith("fe80:") and "%" not in address:
            address = f"{address}%{interface}"
        endpoint = Endpoint(
            transport="ssh",
            address=address,
            port=int(port_text),
            interface=interface,
            host_key_alias=host,
        )
        records[key] = Candidate.create(
            endpoint, "mdns", txt, key=f"mdns:{interface}:{name}:{service}:{domain}"
        )
    # One service on one interface may have both address families. Prefer IPv4 deterministically.
    grouped = {}
    for record_key, candidate in sorted(records.items(), key=lambda item: item[0]):
        group = (record_key[0], *record_key[2:])
        if group not in grouped:
            grouped[group] = candidate
    return tuple(grouped[key] for key in sorted(grouped))


class MdnsDiscovery:
    def __init__(self, executor: ProcessExecutor) -> None:
        self.executor = executor

    def discover(
        self, spec: DiscoverySpec, deadline: Deadline, cancel: Event | None = None
    ) -> tuple[Candidate, ...]:
        if deadline.remaining < spec.timeout_seconds:
            raise DeviceExecutionError("discovery deadline too short for mDNS collection window")
        result = self.executor.run(
            ("avahi-browse", "--resolve", "--parsable", "--no-db-lookup", spec.service_type),
            deadline=deadline.within(spec.timeout_seconds),
            cancel=cancel,
        )
        # A running browser is intentionally stopped at the end of its collection window.
        if result.reason != "timeout":
            require(result, "Avahi discovery")
        try:
            candidates = parse_records(result.stdout.decode("utf-8"), spec.match.txt)
            return tuple(
                c
                for c in candidates
                if not spec.interfaces or c.endpoint.interface in spec.interfaces
            )
        except (ValueError, UnicodeError) as exc:
            raise DeviceExecutionError(f"invalid Avahi discovery output: {exc}") from exc
