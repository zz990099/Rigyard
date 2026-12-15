"""Real DNS-SD announcement -> Avahi discovery -> authenticated SSH probe."""

import os
import shutil
import subprocess
import time
import uuid

import pytest
from test_deployment_ssh_integration import ssh_server as ssh_server

from rigyard.devices.assembly import discovery_service
from rigyard.devices.models import ProbingSpec, ScriptSnapshot, ScriptSpec, TargetSpec


def test_real_mdns_and_ssh_eligibility(tmp_path, ssh_server):
    if not shutil.which("avahi-browse") or not shutil.which("avahi-publish-service"):
        if os.environ.get("RIGYARD_REQUIRE_MDNS") == "1":
            pytest.fail("Avahi integration dependencies are missing")
        pytest.skip("Avahi client and daemon required for live mDNS test")
    project = "rigyard-test-" + uuid.uuid4().hex[:12]
    process = subprocess.Popen(
        (
            "avahi-publish-service",
            project,
            "_ssh._tcp",
            str(ssh_server["port"]),
            "project=" + project,
        ),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        time.sleep(0.4)
        if process.poll() is not None:
            pytest.fail("Avahi publish failed: " + process.stderr.read().decode())
        target = TargetSpec(
            transport="ssh",
            user=ssh_server["user"],
            identity_file=ssh_server["identity_file"],
            config_file=ssh_server["config_file"],
            discovery={
                "provider": "mdns",
                "timeout_seconds": 2,
                "match": {"txt": {"project": project}},
            },
        )
        # Resolve first, then install the trusted fixture key under the announced stable alias.
        from rigyard.execution.process import BoundedProcessExecutor, Deadline
        from rigyard.providers.mdns.discovery import MdnsDiscovery

        found = MdnsDiscovery(BoundedProcessExecutor()).discover(
            target.discovery, Deadline.after(5)
        )
        assert found, "published service was not discovered"
        # Hosted runners also advertise on Docker bridges. Keep this test on one interface;
        # duplicate IDs across independently scoped endpoints remain a real product conflict.
        target = target.model_copy(
            update={
                "discovery": target.discovery.model_copy(
                    update={"interfaces": (found[0].endpoint.interface,)}
                )
            }
        )
        known = tmp_path / "known_hosts"
        public = (tmp_path / "host.pub").read_text()
        with known.open("a") as stream:
            for candidate in found:
                host = candidate.endpoint.host_key_alias or candidate.endpoint.address
                stream.write(host + " " + public)
        probe_path = tmp_path / "probe.sh"
        probe_path.write_text('printf \'{"schema_version":1,"device_id":"mdns-test"}\'')
        script = ScriptSnapshot.capture(ScriptSpec(path=str(probe_path)), tmp_path)
        result = discovery_service().discover(target, ProbingSpec(), script)
        assert result.eligible, result.model_dump()
        assert all(r.device_id == "mdns-test" for r in result.eligible)
    finally:
        process.terminate()
        process.wait(timeout=3)
        process.stderr.close()
