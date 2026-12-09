"""Access the private Supervisor Unix socket without a Python dependency on Supervisor."""

from __future__ import annotations

import http.client
import socket
import xmlrpc.client
from pathlib import Path
from typing import Any

from ..errors import ScenarioExecutionError

SHUTDOWN_STATE = 6
SPAWN_ERROR = 50


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("localhost", timeout=5)
        self.path = path

    def connect(self) -> None:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout)
        try:
            connection.connect(str(self.path))
        except BaseException:
            connection.close()
            raise
        self.sock = connection


class _UnixTransport(xmlrpc.client.Transport):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path

    def make_connection(self, host: str | tuple[str, dict[str, str]]) -> http.client.HTTPConnection:
        cached_host, connection = self._connection
        if cached_host == host and connection is not None:
            return connection
        connection = _UnixConnection(self.path)
        self._connection = (host, connection)
        return connection


class SupervisorRPC:
    def __init__(self, path: Path, identity: str) -> None:
        self.path = path
        self.identity = identity

    def _request(self, method: str, *arguments: object) -> Any:
        with xmlrpc.client.ServerProxy(
            "http://localhost/RPC2", transport=_UnixTransport(self.path)
        ) as server:
            return getattr(server.supervisor, method)(*arguments)

    def available(self) -> bool:
        try:
            identity = self._request("getIdentification")
        except (FileNotFoundError, ConnectionRefusedError):
            return False
        except (OSError, http.client.HTTPException, xmlrpc.client.Error) as exc:
            raise ScenarioExecutionError(
                f"cannot inspect Supervisor socket {self.path}: {exc}"
            ) from exc
        if identity != self.identity:
            raise ScenarioExecutionError(f"unexpected Supervisor identity at {self.path}")
        return True

    def listening(self) -> bool:
        connection = _UnixConnection(self.path)
        try:
            connection.connect()
        except (FileNotFoundError, ConnectionRefusedError):
            return False
        except OSError as exc:
            raise ScenarioExecutionError(
                f"cannot connect to Supervisor socket {self.path}: {exc}"
            ) from exc
        finally:
            connection.close()
        return True

    def call(self, method: str, *arguments: object, ignore_fault: int | None = None) -> Any:
        try:
            return self._request(method, *arguments)
        except xmlrpc.client.Fault as exc:
            if exc.faultCode == ignore_fault:
                return None
            raise ScenarioExecutionError(f"Supervisor {method} failed: {exc}") from exc
        except (OSError, http.client.HTTPException, xmlrpc.client.Error) as exc:
            raise ScenarioExecutionError(f"Supervisor {method} failed: {exc}") from exc
