"""Exercise external deployment through the CLI and a real controlling terminal."""

import contextlib
import errno
import io
import json
import os
import pty
import select
import signal
import subprocess
import sys
import time

import pytest
from test_deployment_cli import call
from test_deployment_config import project

from rigyard.cli.commands import deployments
from rigyard.deployments.models import DeploymentTemplate

TARGET = {
    "transport": "ssh",
    "user": "robot",
    "connection_check": "external",
    "discovery": {"provider": "mdns"},
}
RUN = ("deploy", "run", "app")
ADDRESS = "${DEPLOY_TARGET_ADDRESS}"
PORT = "${DEPLOY_TARGET_PORT}"
USER = "${DEPLOY_TARGET_USER}"


@pytest.mark.parametrize(
    "target,step",
    [
        ({**TARGET, "transport": "adb", "discovery": {"provider": "adb-usb"}}, {}),
        ({**TARGET, "selection": {"strategy": "script", "script": {"path": "probe.sh"}}}, {}),
        ({**TARGET, "identity_file": "identity"}, {}),
        (TARGET, {"type": "run", "command": ["true"]}),
        (TARGET, {"type": "wait_ready"}),
        (TARGET, {"type": "reboot"}),
        (
            {**TARGET, "connection_check": "rigyard"},
            {"type": "run", "terminal": "inherit", "command": ["true"]},
        ),
    ],
)
def test_invalid_external_configuration(target, step):
    with pytest.raises(ValueError, match="external|terminal"):
        DeploymentTemplate(
            targets={"lan": target},
            steps=[{"id": "test", **(step or {"type": "local", "command": ["true"]})}],
        )


def external_config(tmp_path, command, *, terminal="inherit", timeout=10):
    return project(
        tmp_path,
        {
            "targets": {"lan": TARGET},
            "log_dir": str(tmp_path / "rigyard_logs"),
            "steps": [
                {
                    "id": "script",
                    "type": "local",
                    "terminal": terminal,
                    "timeout_seconds": timeout,
                    "command": command,
                }
            ],
        },
    )


def forbidden(*args, **kwargs):
    raise AssertionError("unexpected discovery or transport")


def test_terminal_precheck_is_only_for_execution(tmp_path, monkeypatch):
    manifest = external_config(tmp_path, ["true"])
    monkeypatch.setattr(deployments, "discovery_service", forbidden)
    assert call(manifest, "validate")[0] == 0
    code, output, error = call(manifest, *RUN, "--non-interactive", "--dry-run")
    assert code == 0, error
    assert "terminal: inherit" in output
    assert call(manifest, *RUN, "--non-interactive")[0] == 4
    # Even if pytest is launched from a terminal, this subprocess has none.
    result = subprocess.run(
        [sys.executable, "-m", "rigyard", "--config", str(manifest), *RUN],
        start_new_session=True,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 4
    assert "requires a controlling terminal" in result.stderr
    assert not (tmp_path / "rigyard_logs").exists()


# Run the actual device services and parser. The fake Avahi command is the only
# discovery substitute. Factories would fail even if no SSH command ran.
_CLI = """
import os, signal, sys, termios
from rigyard.cli.main import run
from rigyard.cli.commands import deployments
from rigyard.devices import assembly

def no_transport(*args, **kwargs):
    def fail(*args, **kwargs):
        raise AssertionError("external deployment instantiated a transport")
    return fail

assembly.transport_factory = deployments.transport_factory = no_transport
with open("/dev/tty", "rb", buffering=0) as tty:
    flags = termios.tcgetattr(tty)
    handler = signal.getsignal(signal.SIGTERM)
    code = run(sys.argv[1:])
    assert signal.getsignal(signal.SIGTERM) == handler
    assert os.tcgetpgrp(tty.fileno()) == os.getpgrp()
    assert termios.tcgetattr(tty) == flags
    print("terminal restored", flush=True)
sys.exit(code)
"""


class Terminal:
    def __init__(self, argv):
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            try:
                os.execv(sys.executable, [sys.executable, "-c", _CLI, *argv])
            finally:
                os._exit(127)
        self.output = bytearray()

    def expect(self, marker):
        deadline = time.monotonic() + 15
        while marker not in self.output:
            ready, _, _ = select.select([self.fd], [], [], max(0, deadline - time.monotonic()))
            assert ready, bytes(self.output)
            try:
                chunk = os.read(self.fd, 16384)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                chunk = b""
            assert chunk, bytes(self.output)
            self.output.extend(chunk)

    def send(self, value):
        os.write(self.fd, value)

    def wait(self):
        self.expect(b"terminal restored")
        # The marker is emitted immediately before interpreter exit, but bound
        # the wait so a stuck cleanup cannot hang CI.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            pid, status = os.waitpid(self.pid, os.WNOHANG)
            if pid:
                self.pid = 0
                return os.waitstatus_to_exitcode(status)
            time.sleep(0.01)
        pytest.fail("CLI did not exit after restoring the terminal")

    def close(self):
        os.close(self.fd)
        if self.pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)


@pytest.fixture
def run_terminal(tmp_path, monkeypatch):
    avahi = tmp_path / "avahi-browse"
    avahi.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' "
        "'=;eth0;IPv4;robot-a;_ssh._tcp;local;a.local;192.0.2.10;22;' "
        "'=;eth0;IPv4;robot-b;_ssh._tcp;local;b.local;192.0.2.11;2222;'\n"
    )
    avahi.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    @contextlib.contextmanager
    def launch(command, *, timeout=10):
        config = external_config(tmp_path, command, timeout=timeout)
        console = Terminal(["--config", str(config), *RUN])
        try:
            console.expect(b"(0 cancels):")
            listing = bytes(console.output).splitlines()
            line = next(row for row in listing if b"192.0.2.11:2222" in row and b") " in row)
            console.send(line.split(b")", 1)[0] + b"\n")
            yield console
        finally:
            console.close()

    return launch


def test_external_deployment_passes_endpoint_and_reads_password(tmp_path, run_terminal):
    script = """
import getpass, sys
assert sys.argv[1:] == ["192.0.2.11", "2222", "robot"]
assert getpass.getpass("Password: ") == "fixture-password"
print("script completed")
"""
    with run_terminal([sys.executable, "-c", script, ADDRESS, PORT, USER]) as console:
        console.expect(b"Password:")
        console.send(b"fixture-password\n")
        console.expect(b"script completed")
        assert console.wait() == 0
        assert b"fixture-password\r\n" not in console.output

    plan = next(tmp_path.rglob("plan.json"))
    record = json.loads(plan.read_text())
    assert record["verification"] == "external"
    assert record["target_status"] == "bound"
    events = (plan.parent / "events.jsonl").read_text()
    assert "preflight_skipped" in events
    assert "preflight_succeeded" not in events
    assert not (plan.parent / "steps").exists()


@pytest.mark.parametrize(
    "exit_case, reason",
    [
        ("exit", "exit 255"),
        ("interrupt", "interrupted"),
        ("terminate", "terminated"),
        ("timeout", "timeout"),
        ("suspend", "terminal step suspended"),
    ],
)
def test_external_step_failure_restores_terminal(tmp_path, run_terminal, exit_case, reason):
    script = """
import os, signal, sys, termios, time
# Leave echo disabled to simulate interruption during a password prompt.
flags = termios.tcgetattr(0)
flags[3] &= ~termios.ECHO
termios.tcsetattr(0, termios.TCSANOW, flags)
print(f"waiting:{os.getpid()}", flush=True)
if sys.argv[1] == "exit":
    sys.exit(255)
if sys.argv[1] == "suspend":
    signal.raise_signal(signal.SIGSTOP)
time.sleep(30)
"""
    timeout = 1.5 if exit_case == "timeout" else 10
    with run_terminal([sys.executable, "-c", script, exit_case], timeout=timeout) as console:
        console.expect(b"waiting:")
        if exit_case == "interrupt":
            console.send(b"\x03")
        elif exit_case == "terminate":
            os.kill(console.pid, signal.SIGTERM)
        assert console.wait() == 4
        step_pid = int(bytes(console.output).split(b"waiting:", 1)[1].splitlines()[0])
        with pytest.raises(ProcessLookupError):
            os.kill(step_pid, 0)
    result = json.loads(next(tmp_path.rglob("result.json")).read_text())
    assert result["phase"] == "script"
    assert reason in result["error"]
    assert result["status"] == ("failed" if exit_case == "exit" else "unknown")


@pytest.mark.parametrize("prompt", [False, True])
def test_external_explicit_endpoint(tmp_path, monkeypatch, prompt):
    from rigyard.devices import assembly

    host = "192.0.2.55"
    target = {**TARGET, "port": 2202}
    del target["discovery"]
    target["host"] = {"prompt": {"mode": "input", "message": "Host?"}} if prompt else host
    observed = tmp_path / "endpoint"
    config = project(
        tmp_path,
        {
            "targets": {"lan": target},
            "log_dir": str(tmp_path / "logs"),
            "steps": [
                {
                    "id": "report",
                    "type": "local",
                    "command": [
                        sys.executable,
                        "-c",
                        "import sys; from pathlib import Path; "
                        "Path(sys.argv[1]).write_text(' '.join(sys.argv[2:]))",
                        str(observed),
                        ADDRESS,
                        PORT,
                        USER,
                    ],
                }
            ],
        },
    )
    monkeypatch.setattr(assembly, "transport_factory", lambda *_: forbidden)
    monkeypatch.setattr(deployments, "transport_factory", lambda *_: forbidden)
    if prompt:
        from rigyard.cli.main import run

        code = run(["--config", str(config), *RUN], stdin=io.StringIO(f"{host}\n"))
    else:
        code, _, _ = call(config, *RUN, "--non-interactive")
    assert code == 0
    assert observed.read_text() == f"{host} 2202 robot"
