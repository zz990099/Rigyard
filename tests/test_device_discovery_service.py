import json
import time

import pytest

from rigyard.devices.discovery import DiscoveryService
from rigyard.devices.models import Candidate, Endpoint, ProbingSpec, ScriptSnapshot, TargetSpec
from rigyard.errors import DeviceExecutionError
from rigyard.execution.process import ProcessResult


class Provider:
    def __init__(self, candidates):
        self.candidates = candidates

    def discover(self, *args):
        return self.candidates


class Device:
    def __init__(self, address, delay=0):
        self.address = address
        self.delay = delay

    def check_connection(self, *args):
        return ProcessResult(0)

    def run_script(self, *args):
        time.sleep(self.delay)
        if self.address == "bad":
            return ProcessResult(7)
        return ProcessResult(
            0, json.dumps({"schema_version": 1, "device_id": self.address}).encode()
        )


def candidates(*names):
    return tuple(
        Candidate.create(Endpoint(transport="adb", address=n), "adb-usb", key=f"{i}-{n}")
        for i, n in enumerate(names)
    )


def test_concurrent_eligibility_and_conflicts():
    target = TargetSpec(transport="adb", discovery={"provider": "adb-usb"})
    service = DiscoveryService(
        {"adb-usb": Provider(candidates("a", "bad", "a", "b"))},
        lambda endpoint, _: Device(endpoint.address),
    )
    script = ScriptSnapshot(path="a", content="probe", sha256="test")
    found = service.discover(target, ProbingSpec(), script)
    assert [r.device_id for r in found.eligible] == ["b"]
    assert len([r for r in found.results if r.status == "conflict"]) == 2
    assert len([r for r in found.results if r.status == "rejected"]) == 1


def test_manual_discovery_offline_and_fixed_endpoint():
    one = candidates("one")[0].model_copy(update={"source": "adb-usb"})
    offline = one.model_copy(
        update={"candidate_id": "offline", "announced_metadata": {"state": "offline"}}
    )
    service = DiscoveryService({"adb-usb": Provider((one, one, offline))}, lambda *_: None)
    target = TargetSpec(transport="adb", discovery={"provider": "adb-usb"})
    result = service.discover(target, ProbingSpec(), None)
    assert len(result.eligible) == 1 and len(result.results) == 2
    result = service.discover(
        TargetSpec(transport="ssh", host="alias", port=2222), ProbingSpec(), None
    )
    assert result.eligible[0].candidate.endpoint.port == 2222


def test_probe_budget_and_candidate_limit():
    service = DiscoveryService(
        {"adb-usb": Provider(candidates("one", "two"))}, lambda e, _: Device(e.address, 0.05)
    )
    target = TargetSpec(transport="adb", discovery={"provider": "adb-usb"})
    with pytest.raises(DeviceExecutionError, match="max_candidates"):
        service.discover(target, ProbingSpec(max_candidates=1), None)
    with pytest.raises(DeviceExecutionError, match="timeout"):
        service.discover(
            target,
            ProbingSpec(total_timeout_seconds=0.01),
            ScriptSnapshot(path="probe", content="x", sha256="s"),
        )


def test_mdns_status_metadata_is_not_an_adb_state():
    endpoint = Endpoint(transport="ssh", address="192.0.2.1", port=22)
    item = Candidate.create(endpoint, "mdns", {"state": "ready"})
    service = DiscoveryService({"mdns": Provider((item,))}, lambda *_: None)
    result = service.discover(
        TargetSpec(transport="ssh", discovery={"provider": "mdns"}), ProbingSpec(), None
    )
    assert len(result.eligible) == 1
