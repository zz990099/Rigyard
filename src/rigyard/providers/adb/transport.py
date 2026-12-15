"""ADB USB execution preserving remote return codes."""

from __future__ import annotations

from threading import Event

from ...devices.transport import RemoteTransport, require
from ...execution.process import Deadline, ProcessResult


class AdbTransport(RemoteTransport):
    def adb(self) -> tuple[str, ...]:
        return ("adb", "-s", self.endpoint.address)

    def prefix(self) -> tuple[str, ...]:
        return (*self.adb(), "shell", "-T")

    def check_connection(self, deadline: Deadline, cancel: Event | None = None) -> ProcessResult:
        path = self.executor.run((*self.adb(), "get-devpath"), deadline=deadline, cancel=cancel)
        if not path.ok:
            return path
        # get-devpath queries ADB's USB transport, including the libusb backend.
        if not path.stdout.strip().startswith(b"usb:"):
            return ProcessResult(1, stderr=b"target is not a USB ADB device")
        features = self.executor.run((*self.adb(), "features"), deadline=deadline, cancel=cancel)
        if not features.ok:
            return features
        if b"shell_v2" not in features.stdout.replace(b"\n", b",").split(b","):
            return ProcessResult(1, stderr=b"unsupported: ADB shell_v2 is required")
        result = self.run(("/bin/sh", "-c", "exit 7"), deadline=deadline, cancel=cancel)
        if result.reason or result.returncode != 7:
            return ProcessResult(1, stderr=b"unsupported: ADB remote exit codes unavailable")
        return super().check_connection(deadline, cancel)

    def _copy(self, source: str, destination: str, deadline: Deadline, *, upload: bool) -> None:
        command = (*self.adb(), "push" if upload else "pull", source, destination)
        require(self.executor.run(command, deadline=deadline, stdout_limit=None), "ADB transfer")

    def request_reboot(self, deadline: Deadline) -> ProcessResult:
        return self.executor.run((*self.adb(), "reboot"), deadline=deadline)
