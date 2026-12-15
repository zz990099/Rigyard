"""OpenSSH execution and SCP with one connection configuration."""

from __future__ import annotations

import math
from pathlib import Path

from ...devices.transport import RemoteTransport, require
from ...execution.process import Deadline


class SshTransport(RemoteTransport):
    def options(self) -> tuple[str, ...]:
        options = [
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"ConnectTimeout={math.ceil(self.target.connect_timeout_seconds)}",
            "-o",
            "ServerAliveInterval=5",
            "-o",
            "ServerAliveCountMax=1",
        ]
        if self.endpoint.host_key_alias:
            options.extend(("-o", f"HostKeyAlias={self.endpoint.host_key_alias}"))
        if self.target.config_file:
            options.extend(("-F", self.target.config_file))
        if self.target.identity_file:
            options.extend(("-i", self.target.identity_file))
        if self.target.user:
            options.extend(("-o", f"User={self.target.user}"))
        if self.endpoint.port:
            options.extend(("-o", f"Port={self.endpoint.port}"))
        return tuple(options)

    def prefix(self) -> tuple[str, ...]:
        return ("ssh", "-T", *self.options(), "--", self.endpoint.address)

    def _copy(self, source: str, destination: str, deadline: Deadline, *, upload: bool) -> None:
        address = self.endpoint.address
        if ":" in address and not address.startswith("["):
            address = f"[{address}]"
        # Force SFTP, including on Ubuntu 22.04/OpenSSH 8.9; paths stay literal.
        remote = f"{address}:{destination if upload else source}"
        command = (
            "scp",
            "-s",
            "-B",
            *self.options(),
            "--",
            str(Path(source).resolve()) if upload else remote,
            remote if upload else str(Path(destination).resolve()),
        )
        require(self.executor.run(command, deadline=deadline, stdout_limit=None), "SCP transfer")
