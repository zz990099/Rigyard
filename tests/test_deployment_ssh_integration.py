"""Real OpenSSH/SFTP integration on loopback; target scripts use only /bin/sh."""

import os
import pwd
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest
from test_deployment_config import project

from rigyard.application.deployments import PrepareDeploymentUseCase
from rigyard.application.requests import ResolutionRequest
from rigyard.deployments.planner import bind
from rigyard.deployments.service import DeploymentService
from rigyard.devices.assembly import discovery_service, transport_factory
from rigyard.devices.models import TargetBinding
from rigyard.execution.process import BoundedProcessExecutor


@pytest.fixture
def ssh_server(tmp_path):
    binary = shutil.which("sshd") or ("/usr/sbin/sshd" if Path("/usr/sbin/sshd").exists() else None)
    if binary is None or shutil.which("ssh-keygen") is None:
        pytest.skip("OpenSSH server and client required for integration")
    for name in ("host", "identity"):
        subprocess.run(
            ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / name)], check=True
        )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    (tmp_path / "authorized_keys").write_text((tmp_path / "identity.pub").read_text())
    known = tmp_path / "known_hosts"
    known.write_text(f"[127.0.0.1]:{port} " + (tmp_path / "host.pub").read_text())
    user = pwd.getpwuid(os.getuid()).pw_name
    config = tmp_path / "sshd_config"
    config.write_text(f"""Port {port}
ListenAddress 0.0.0.0
HostKey {tmp_path}/host
PidFile {tmp_path}/sshd.pid
AuthorizedKeysFile {tmp_path}/authorized_keys
StrictModes no
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
PermitRootLogin yes
Subsystem sftp internal-sftp
LogLevel ERROR
""")
    client = tmp_path / "ssh_config"
    client.write_text(f"Host *\n  UserKnownHostsFile {known}\n  IdentitiesOnly yes\n")
    with (tmp_path / "sshd.log").open("wb") as log:
        process = subprocess.Popen([binary, "-D", "-e", "-f", str(config)], stdout=log, stderr=log)
        try:
            for _ in range(40):
                if process.poll() is not None:
                    pytest.fail("test sshd failed: " + (tmp_path / "sshd.log").read_text())
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        break
                except OSError:
                    time.sleep(0.025)
            yield {
                "transport": "ssh",
                "host": "127.0.0.1",
                "port": port,
                "user": user,
                "identity_file": str(tmp_path / "identity"),
                "config_file": str(client),
            }
        finally:
            process.terminate()
            process.wait(timeout=3)


def test_real_ssh_filter_transfer_deploy_and_returncode(tmp_path, ssh_server):
    # No target-side Python or rigyard is used; these are raw POSIX shell scripts.
    (tmp_path / "probe.sh").write_text(
        'printf \'{"schema_version":1,"device_id":"ssh-test","metadata":{"state":"ready"}}\''
    )
    target = {**ssh_server, "selection": {"strategy": "script", "script": {"path": "probe.sh"}}}
    (tmp_path / "artifact").write_bytes(b"payload\x00binary")
    destination = tmp_path / "remote file"
    receipt = tmp_path / "receipt"
    marker = tmp_path / "installed"
    (tmp_path / "install.sh").write_text('test -f "$1"; printf installed > "$2"')
    steps = [
        {"id": "upload", "type": "upload", "source": "artifact", "destination": str(destination)},
        {
            "id": "install",
            "type": "script",
            "path": "install.sh",
            "args": [str(destination), str(marker)],
        },
        {"id": "ready", "type": "wait_ready", "command": ["test", "-f", str(marker)]},
        {
            "id": "download",
            "type": "download",
            "source": str(destination),
            "destination": str(receipt),
        },
    ]
    config = project(
        tmp_path, {"targets": {"lan": target}, "steps": steps, "log_dir": str(tmp_path / "logs")}
    )
    prepared = PrepareDeploymentUseCase().prepare(
        "app", ResolutionRequest(config, interactive=False)
    )
    executor = BoundedProcessExecutor()
    found = discovery_service(executor).discover(prepared.target, prepared.probing, prepared.probe)
    assert len(found.eligible) == 1, found.model_dump()
    assert found.eligible[0].device_id == "ssh-test"
    plan = bind(
        prepared,
        TargetBinding(target=prepared.target, observation=found.eligible[0], probe=prepared.probe),
    )
    result = DeploymentService(transport_factory(executor), executor).execute(plan, found)
    assert result.status == "succeeded", result.model_dump()
    assert receipt.read_bytes() == b"payload\x00binary"
    assert marker.read_text() == "installed"
    from rigyard.execution.process import Deadline

    transport = transport_factory(executor)(
        plan.binding.observation.candidate.endpoint, prepared.target
    )
    assert transport.run(("/bin/sh", "-c", "exit 7"), deadline=Deadline.after(3)).returncode == 7


def test_real_ssh_host_key_alias_uses_literal_known_hosts_name(tmp_path, ssh_server):
    from rigyard.devices.models import Endpoint, TargetSpec
    from rigyard.execution.process import Deadline
    from rigyard.providers.ssh.transport import SshTransport

    alias = "robot-test.local"
    with (tmp_path / "known_hosts").open("a") as stream:
        stream.write(alias + " " + (tmp_path / "host.pub").read_text())
    endpoint = Endpoint(
        transport="ssh", address="127.0.0.1", port=ssh_server["port"], host_key_alias=alias
    )
    transport = SshTransport(endpoint, TargetSpec(**ssh_server), BoundedProcessExecutor())
    result = transport.check_connection(Deadline.after(3))
    assert result.ok, result.diagnostic()
