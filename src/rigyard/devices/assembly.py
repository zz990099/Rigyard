"""Explicit composition of device adapters; no deployment or container dependency."""

from __future__ import annotations

from ..execution.process import BoundedProcessExecutor, ProcessExecutor
from ..providers.adb.discovery import AdbDiscovery
from ..providers.adb.transport import AdbTransport
from ..providers.mdns.discovery import MdnsDiscovery
from ..providers.ssh.transport import SshTransport
from .discovery import DiscoveryService, TransportFactory
from .models import Endpoint, TargetSpec
from .ports import DiscoveryProvider


def transport_factory(executor: ProcessExecutor | None = None) -> TransportFactory:
    process = executor or BoundedProcessExecutor()

    def create(endpoint: Endpoint, target: TargetSpec) -> AdbTransport | SshTransport:
        cls = AdbTransport if endpoint.transport == "adb" else SshTransport
        return cls(endpoint, target, process)

    return create


def discovery_providers(executor: ProcessExecutor) -> dict[str, DiscoveryProvider]:
    return {"adb-usb": AdbDiscovery(executor), "mdns": MdnsDiscovery(executor)}


def discovery_service(executor: ProcessExecutor | None = None) -> DiscoveryService:
    process = executor or BoundedProcessExecutor()
    return DiscoveryService(discovery_providers(process), transport_factory(process))
