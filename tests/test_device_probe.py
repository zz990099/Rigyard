import json
from types import SimpleNamespace

import pytest

from rigyard.devices.models import (
    Candidate,
    DiscoveryResult,
    Endpoint,
    ProbeResult,
    ScriptSnapshot,
    TargetSpec,
)
from rigyard.devices.probe import parse_probe, probe, require_identity
from rigyard.devices.selection import select
from rigyard.errors import DeviceExecutionError, ResolutionError
from rigyard.execution.process import Deadline, ProcessResult


def packet(**updates):
    return json.dumps({"schema_version": 1, "device_id": "robot-001", **updates}).encode()


@pytest.mark.parametrize(
    "data",
    [
        b"{}",
        b"[]",
        b"null",
        b"\xef\xbb\xbf{}",
        b"\xff",
        b"{}\n{}",
        b"log\n{}",
        b'{"schema_version":1,"schema_version":1}',
        packet(schema_version=True),
        packet(schema_version="1"),
        packet(schema_version=2),
        packet(device_id="bad id"),
        packet(device_id=""),
        packet(device_id=1),
        packet(name="\x1b[0m"),
        packet(name=""),
        packet(name="x" * 129),
        packet(name=3),
        packet(metadata=[]),
        packet(metadata={"x": "x" * 9000}),
        packet(extra="field"),
        packet(metadata={"x": float("nan")}),
        packet(metadata={"x": float("inf")}),
        packet(metadata={"x": 1e308}).replace(b"1e+308", b"1e9999"),
        packet(metadata={"a": {"b": {"c": {"d": {"e": 0}}}}}),
        b"x" * 65537,
    ],
)
def test_invalid_probe_output_rejected(data):
    with pytest.raises((ValueError, UnicodeError)):
        parse_probe(data)


def test_valid_metadata_preserved():
    value = parse_probe(
        packet(name="机器人", metadata={"version": "22.04", "ready": True, "items": [1, None]})
    )
    assert value["metadata"]["items"] == [1, None]


class FakeTransport:
    def __init__(self, connection=None, result=None):
        self.connection = connection or ProcessResult(0)
        self.result = result or ProcessResult(0, packet())
        self.calls = []
        self.target = SimpleNamespace(connect_timeout_seconds=1)

    def check_connection(self, *args):
        self.calls.append("connect")
        return self.connection

    def run_script(self, *args, **kwargs):
        self.calls.append("script")
        return self.result


def candidate(address="device"):
    return Candidate.create(Endpoint(transport="adb", address=address), "test")


def script():
    return ScriptSnapshot(path="probe.sh", content="echo hello", sha256="test")


@pytest.mark.parametrize(
    "connection,status",
    [
        (ProcessResult(1, stderr=b"denied"), "unreachable"),
        (ProcessResult(1, stderr=b"unsupported: old adb"), "unsupported"),
    ],
)
def test_connection_before_probe(connection, status):
    transport = FakeTransport(connection=connection)
    result = probe(candidate(), transport, script(), Deadline.after(1))
    assert result.status == status and transport.calls == ["connect"]


@pytest.mark.parametrize(
    "response,status",
    [
        (ProcessResult(7, packet()), "rejected"),
        (ProcessResult(-9, reason="timeout"), "rejected"),
        (ProcessResult(0, b"bad"), "protocol_error"),
        (ProcessResult(0, packet()), "eligible"),
    ],
)
def test_probe_outcomes(response, status):
    transport = FakeTransport(result=response)
    result = probe(candidate(), transport, script(), Deadline.after(1))
    assert result.status == status and transport.calls == ["connect", "script"]


def test_identity_recheck():
    good = ProbeResult(candidate=candidate(), status="eligible", device_id="robot-001")
    require_identity(good.model_copy(update={"metadata": {"state": "changed"}}), good)
    with pytest.raises(DeviceExecutionError):
        require_identity(good.model_copy(update={"device_id": "robot-002"}), good)


def test_selection_never_picks_single_discovered_device():
    target = TargetSpec(transport="adb", discovery={"provider": "adb-usb"})
    item = ProbeResult(candidate=candidate(), status="eligible")
    found = DiscoveryResult(results=(item,))
    with pytest.raises(ResolutionError, match="explicit"):
        select(found, target)
    assert (
        select(found, target, interactive=True, input_fn=lambda _: "1", display=lambda _: None)
        == item
    )
    with pytest.raises(ResolutionError, match="cancelled"):
        select(found, target, interactive=True, input_fn=lambda _: "0", display=lambda _: None)
    assert select(found, target, candidate_id=item.candidate.candidate_id) == item
    with pytest.raises(ResolutionError):
        select(found, target, device_id="robot-001")
    with pytest.raises(ResolutionError):
        select(found, target, candidate_id="nope")
    with pytest.raises(ResolutionError):
        select(DiscoveryResult(), target)
    with pytest.raises(ResolutionError):
        select(found.model_copy(update={"complete": False}), target)


def test_script_selection_and_fixed_endpoint():
    target = TargetSpec(
        transport="adb",
        discovery={"provider": "adb-usb"},
        selection={"strategy": "script", "script": {"path": "probe.sh"}},
    )
    good = ProbeResult(candidate=candidate(), status="eligible", device_id="robot-001")
    found = DiscoveryResult(results=(good,))
    assert select(found, target, device_id="robot-001") == good
    with pytest.raises(ResolutionError):
        select(found, target, candidate_id=good.candidate.candidate_id)
    with pytest.raises(ResolutionError):
        select(found, target, device_id="x", candidate_id="x")
    with pytest.raises(ResolutionError):
        select(found, target, device_id="x")
    fixed = TargetSpec(transport="adb", serial="device")
    assert select(found, fixed) == good
    with pytest.raises(ResolutionError):
        select(DiscoveryResult(), fixed)


@pytest.mark.parametrize("address", ["evil@host", "$(command)", "bad/host", "bad;host", "\x1b[0m"])
def test_discovered_ssh_endpoint_rejects_host_syntax_injection(address):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Endpoint(transport="ssh", address=address)
