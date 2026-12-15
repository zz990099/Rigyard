"""Protocol contracts and remote quoting use real local shells and fake CLI boundaries."""

from pathlib import Path

import pytest

from rigyard.devices.models import DiscoverySpec, Endpoint, ScriptSnapshot, ScriptSpec, TargetSpec
from rigyard.devices.transport import RemoteTransport, remote_command
from rigyard.errors import DeviceExecutionError
from rigyard.execution.process import BoundedProcessExecutor, Deadline, ProcessResult
from rigyard.providers.adb.discovery import AdbDiscovery
from rigyard.providers.adb.transport import AdbTransport
from rigyard.providers.mdns.discovery import MdnsDiscovery, parse_records, unescape
from rigyard.providers.ssh.transport import SshTransport


class QueueExecutor:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def run(self, command, **kwargs):
        self.calls.append((command, kwargs))
        return self.results.pop(0) if self.results else ProcessResult(0)


class LocalTransport(RemoteTransport):
    def prefix(self):
        return ("/bin/sh", "-c")

    def _copy(self, source, destination, deadline, *, upload):
        Path(destination).write_bytes(Path(source).read_bytes())


def local():
    return LocalTransport(
        Endpoint(transport="ssh", address="local"),
        TargetSpec(transport="ssh", host="local"),
        BoundedProcessExecutor(),
    )


def test_quoting_roundtrip_and_script(tmp_path):
    transport = local()
    arguments = ("space value", "single'quote", "${HOME}; $(touch bad)", "中文")
    result = transport.run(
        ("/usr/bin/printf", "%s\n", *arguments),
        deadline=Deadline.after(2),
        cwd=str(tmp_path),
        environment={"KEY": "value with spaces"},
    )
    assert result.stdout.decode().splitlines() == list(arguments)
    assert not (tmp_path / "bad").exists()
    path = tmp_path / "s.sh"
    path.write_text('printf "%s:%s" "$1" "$KEY"')
    script = ScriptSnapshot.capture(
        ScriptSpec(path=str(path), args=["one two"], environment={"KEY": "three four"}), tmp_path
    )
    result = transport.run_script(script, Deadline.after(2))
    assert result.ok and result.stdout == b"one two:three four"
    assert transport.check_connection(Deadline.after(1)).ok
    with pytest.raises(DeviceExecutionError):
        remote_command((), None, None)


def test_exact_file_transfer_and_replacement(tmp_path):
    transport = local()
    source = tmp_path / "source"
    source.write_bytes(b"content")
    destination = tmp_path / "upload"
    destination.write_bytes(b"old")
    transport.upload(source, str(destination), Deadline.after(2))
    assert destination.read_bytes() == b"content"
    downloaded = tmp_path / "newdir" / "download"
    transport.download(str(destination), downloaded, Deadline.after(2))
    assert downloaded.read_bytes() == b"content"
    assert not list(tmp_path.glob(".rigyard-*"))
    with pytest.raises(DeviceExecutionError):
        transport.upload(tmp_path, str(destination), Deadline.after(1))
    with pytest.raises(DeviceExecutionError):
        transport.upload(source, str(tmp_path), Deadline.after(1))
    with pytest.raises(DeviceExecutionError):
        transport.download(str(destination), tmp_path, Deadline.after(1))
    with pytest.raises(DeviceExecutionError):
        transport.download(str(tmp_path), downloaded, Deadline.after(1))
    symlink = tmp_path / "link"
    symlink.symlink_to(source)
    with pytest.raises(DeviceExecutionError):
        transport.upload(symlink, str(destination), Deadline.after(1))
    with pytest.raises(DeviceExecutionError):
        transport.download(str(symlink), downloaded, Deadline.after(1))


def test_copy_failure_keeps_original(tmp_path):
    transport = local()
    source = tmp_path / "source"
    source.write_bytes(b"new")
    destination = tmp_path / "destination"
    destination.write_bytes(b"old")

    def broken(source, destination, *args, **kwargs):
        Path(destination).write_bytes(b"partial")
        raise DeviceExecutionError("transfer interrupted")

    transport._copy = broken
    with pytest.raises(DeviceExecutionError):
        transport.upload(source, str(destination), Deadline.after(1))
    assert destination.read_bytes() == b"old"
    with pytest.raises(DeviceExecutionError):
        transport.download(str(source), destination, Deadline.after(1))
    assert destination.read_bytes() == b"old"
    assert not list(tmp_path.glob(".rigyard-*"))


def test_ssh_options_and_scp_share_identity(tmp_path):
    executor = QueueExecutor()
    target = TargetSpec(
        transport="ssh",
        host="alias",
        user="robot",
        port=2222,
        identity_file="/key",
        config_file="/config",
    )
    endpoint = Endpoint(
        transport="ssh", address="fe80::1%eth0", port=2222, host_key_alias="robot.local"
    )
    transport = SshTransport(endpoint, target, executor)
    assert transport.prefix()[-2:] == ("--", "fe80::1%eth0")
    options = transport.options()
    assert (
        "Port=2222" in options and "User=robot" in options and "HostKeyAlias=robot.local" in options
    )
    assert "/key" in options and "/config" in options and "StrictHostKeyChecking=yes" in options
    source = tmp_path / "some file"
    source.write_text("data")
    transport._copy(str(source), "/remote file", Deadline.after(1), upload=True)
    command = executor.calls[-1][0]
    assert "-s" in command
    assert command[-1] == "[fe80::1%eth0]:/remote file"
    transport._copy("/remote file", str(source), Deadline.after(1), upload=False)
    assert executor.calls[-1][0][-2] == "[fe80::1%eth0]:/remote file"
    transport.request_reboot(Deadline.after(1))
    assert "reboot" in executor.calls[-1][0][-1]


@pytest.mark.parametrize(
    "responses,ok,diagnostic",
    [
        ([ProcessResult(1, stderr=b"offline")], False, "offline"),
        ([ProcessResult(0, b"tcp:host")], False, "not a USB"),
        (
            [ProcessResult(0, b"usb:1"), ProcessResult(1, stderr=b"features failure")],
            False,
            "features failure",
        ),
        ([ProcessResult(0, b"usb:1"), ProcessResult(0, b"other")], False, "shell_v2"),
        (
            [ProcessResult(0, b"usb:1"), ProcessResult(0, b"shell_v2"), ProcessResult(0)],
            False,
            "exit codes",
        ),
        (
            [
                ProcessResult(0, b"usb:1"),
                ProcessResult(0, b"other,shell_v2"),
                ProcessResult(7),
                ProcessResult(0),
            ],
            True,
            "",
        ),
    ],
)
def test_adb_connection_contract(responses, ok, diagnostic):
    executor = QueueExecutor(*responses)
    transport = AdbTransport(
        Endpoint(transport="adb", address="serial"),
        TargetSpec(transport="adb", serial="serial"),
        executor,
    )
    result = transport.check_connection(Deadline.after(1))
    assert result.ok == ok
    assert diagnostic in result.diagnostic() if not ok else True
    assert all(call[0][:3] == ("adb", "-s", "serial") for call in executor.calls)
    transport._copy("/a", "/b", Deadline.after(1), upload=True)
    assert executor.calls[-1][0][3] == "push"
    transport._copy("/a", "/b", Deadline.after(1), upload=False)
    assert executor.calls[-1][0][3] == "pull"
    transport.request_reboot(Deadline.after(1))
    assert executor.calls[-1][0][-1] == "reboot"


def test_adb_discovery_states_duplicates_and_network_filter():
    output = b"""List of devices attached
one device product:rk model:rk transport_id:1
two offline
three unauthorized
dup device transport_id:2
dup device transport_id:3
network device
not-a-device message
"""
    executor = QueueExecutor(
        ProcessResult(0, output), ProcessResult(0, b"usb:1-2"), ProcessResult(0, b"local")
    )
    results = AdbDiscovery(executor).discover(DiscoverySpec(provider="adb-usb"), Deadline.after(2))
    assert [r.endpoint.address for r in results] == ["one", "two", "three", "dup", "dup"]
    assert results[0].endpoint.transport_id == "1"
    assert results[-1].announced_metadata["state"] == "duplicate_serial"


AVAHI = (
    "=;eth0;IPv4;Robot\\032One;_ssh._tcp;local;robot.local;192.0.2.1;2222;"
    '"project=robot" "name=a\\059b"'
)


def test_mdns_parsing_withdrawal_txt_and_families():
    result = parse_records(AVAHI, {"project": "robot"})
    assert len(result) == 1 and result[0].endpoint.port == 2222
    assert result[0].announced_metadata["name"] == "a;b"
    assert result[0].endpoint.host_key_alias == "robot.local"
    ipv6 = AVAHI.replace("IPv4", "IPv6").replace("192.0.2.1", "fe80::1")
    assert len(parse_records(AVAHI + "\n" + ipv6, {})) == 1
    assert parse_records(ipv6, {})[0].endpoint.address == "fe80::1%eth0"
    assert not parse_records(AVAHI, {"project": "other"})
    removed = "-;eth0;IPv4;Robot\\032One;_ssh._tcp;local"
    assert not parse_records(AVAHI + "\n" + removed, {})
    assert not parse_records("+;eth0;IPv4;Robot;_ssh._tcp;local\nnoise", {})
    assert not parse_records(AVAHI.replace("IPv4", "unknown"), {})
    with pytest.raises(ValueError):
        unescape("bad\\999")
    assert unescape("robot\\032x") == "robot x"


def test_mdns_window_and_failure_classification():
    executor = QueueExecutor(ProcessResult(-9, AVAHI.encode(), reason="timeout"))
    spec = DiscoverySpec(provider="mdns", timeout_seconds=0.1)
    assert MdnsDiscovery(executor).discover(spec, Deadline.after(1))
    with pytest.raises(DeviceExecutionError):
        MdnsDiscovery(executor).discover(spec, Deadline.after(0.01))
    with pytest.raises(DeviceExecutionError):
        MdnsDiscovery(QueueExecutor(ProcessResult(1, stderr=b"no daemon"))).discover(
            spec, Deadline.after(1)
        )
    with pytest.raises(DeviceExecutionError):
        MdnsDiscovery(QueueExecutor(ProcessResult(0, b"\xff"))).discover(spec, Deadline.after(1))


def test_mdns_interface_scope():
    spec = DiscoverySpec(provider="mdns", timeout_seconds=0.1, interfaces=["wlan0"])
    executor = QueueExecutor(ProcessResult(-9, AVAHI.encode(), reason="timeout"))
    assert not MdnsDiscovery(executor).discover(spec, Deadline.after(1))
