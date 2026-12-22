"""Configuration and immutable observations for explicit device selection."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from ..immutable import FrozenModel
from ..parameters.models import PromptValue

Text = str | PromptValue
Strings = tuple[str, ...] | PromptValue
Number = float | PromptValue
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
HOST = re.compile(r"^[A-Za-z0-9_.:%\[\]-]+$")
ENV = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ScriptTemplate(FrozenModel):
    path: Text
    interpreter: Text = "/bin/sh"
    args: Strings = ()
    environment: Mapping[str, Text] = Field(default_factory=dict)
    cwd: Text | None = None
    timeout_seconds: Number = 10


class ScriptSpec(FrozenModel):
    path: str = Field(min_length=1)
    interpreter: str = "/bin/sh"
    args: tuple[str, ...] = ()
    environment: Mapping[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    timeout_seconds: float = Field(default=10, gt=0, le=86400)

    @model_validator(mode="after")
    def valid_execution(self) -> ScriptSpec:
        validate_remote(self.interpreter)
        if self.cwd is not None:
            validate_remote(self.cwd)
        validate_environment(self.environment)
        validate_strings((*self.args, *self.environment.values()))
        return self


class ScriptSnapshot(ScriptSpec):
    content: str = Field(repr=False)
    sha256: str

    @classmethod
    def capture(cls, spec: ScriptSpec, source_dir: Path) -> ScriptSnapshot:
        path = Path(spec.path).expanduser()
        if not path.is_absolute():
            path = source_dir / path
        path = path.resolve()
        content = path.read_text(encoding="utf-8")
        validate_strings((content,))
        return cls(
            **{**spec.model_dump(), "path": str(path)},
            content=content,
            sha256=hashlib.sha256(content.encode()).hexdigest(),
        )


class SelectionTemplate(FrozenModel):
    strategy: Literal["manual", "script"] = "manual"
    script: ScriptTemplate | None = None

    @model_validator(mode="after")
    def script_required(self) -> SelectionTemplate:
        if (self.strategy == "script") != (self.script is not None):
            raise ValueError("script strategy requires script; manual forbids script")
        return self


class SelectionSpec(FrozenModel):
    strategy: Literal["manual", "script"] = "manual"
    script: ScriptSpec | None = None

    @model_validator(mode="after")
    def script_required(self) -> SelectionSpec:
        if (self.strategy == "script") != (self.script is not None):
            raise ValueError("script strategy requires script; manual forbids script")
        return self


class TxtMatch(FrozenModel):
    txt: Mapping[str, str] = Field(default_factory=dict)


class DiscoverySpec(FrozenModel):
    provider: Literal["adb-usb", "mdns"]
    timeout_seconds: float = Field(default=5, gt=0, le=300)
    service_type: str = "_ssh._tcp"
    interfaces: tuple[str, ...] = ()
    match: TxtMatch = Field(default_factory=TxtMatch)

    @model_validator(mode="after")
    def valid_discovery(self) -> DiscoverySpec:
        if not re.fullmatch(r"_[A-Za-z0-9-]+\._(?:tcp|udp)", self.service_type):
            raise ValueError("invalid DNS-SD service type")
        if self.provider == "adb-usb" and (
            self.match.txt or self.interfaces or self.service_type != "_ssh._tcp"
        ):
            raise ValueError("service_type and TXT matching are mDNS-only")
        return self


class TargetTemplate(FrozenModel):
    transport: Literal["adb", "ssh"]
    connection_check: Literal["rigyard", "external"] = "rigyard"
    serial: Text | None = None
    host: Text | None = None
    port: int | PromptValue | None = None
    user: Text | None = None
    identity_file: Text | None = None
    config_file: Text | None = None
    connect_timeout_seconds: Number = 5
    discovery: DiscoverySpec | None = None
    selection: SelectionTemplate = Field(default_factory=SelectionTemplate)

    @model_validator(mode="after")
    def valid_target(self) -> TargetTemplate:
        validate_target(self)
        return self


class TargetSpec(FrozenModel):
    transport: Literal["adb", "ssh"]
    connection_check: Literal["rigyard", "external"] = "rigyard"
    serial: str | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    user: str | None = None
    identity_file: str | None = None
    config_file: str | None = None
    connect_timeout_seconds: float = Field(default=5, gt=0, le=300)
    discovery: DiscoverySpec | None = None
    selection: SelectionSpec = Field(default_factory=SelectionSpec)

    @model_validator(mode="after")
    def valid_target(self) -> TargetSpec:
        validate_target(self)
        for value in (self.serial, self.host, self.user):
            if value is not None and (
                not value or value.startswith("-") or any(c.isspace() or ord(c) < 32 for c in value)
            ):
                raise ValueError("invalid serial, host or user")
        if self.host and not HOST.fullmatch(self.host):
            raise ValueError("host must be a hostname, address or SSH alias")
        return self


def validate_target(target: TargetTemplate | TargetSpec) -> None:
    if target.connection_check == "external":
        if (
            target.transport != "ssh"
            or target.discovery is None
            or target.discovery.provider != "mdns"
            or target.selection.strategy != "manual"
        ):
            raise ValueError("connection_check: external requires SSH, mDNS and manual selection")
        if target.identity_file is not None or target.config_file is not None:
            raise ValueError("connection_check: external leaves SSH files to the local script")
    endpoint = target.serial if target.transport == "adb" else target.host
    if (endpoint is not None) == (target.discovery is not None):
        raise ValueError("configure an explicit endpoint or discovery, exclusively")
    if target.transport == "adb":
        if any(
            v is not None
            for v in (
                target.host,
                target.port,
                target.user,
                target.identity_file,
                target.config_file,
            )
        ):
            raise ValueError("ADB target cannot contain SSH fields")
    elif target.serial is not None:
        raise ValueError("SSH target cannot contain serial")
    if target.discovery:
        expected = "adb-usb" if target.transport == "adb" else "mdns"
        if target.discovery.provider != expected:
            raise ValueError(f"{target.transport} requires discovery provider {expected}")
        if target.port is not None:
            raise ValueError("discovered SSH port comes from SRV; omit port")


class ProbingSpec(FrozenModel):
    concurrency: int = Field(default=4, ge=1, le=16)
    total_timeout_seconds: float = Field(default=120, gt=0, le=86400)
    max_candidates: int = Field(default=64, ge=1, le=1024)


class Endpoint(FrozenModel):
    transport: Literal["adb", "ssh"]
    address: str = Field(min_length=1)
    port: int | None = Field(default=None, ge=1, le=65535)
    transport_id: str | None = None
    interface: str | None = None
    host_key_alias: str | None = None

    @field_validator("address", "transport_id", "interface", "host_key_alias")
    @classmethod
    def safe_address(cls, value: str | None) -> str | None:
        if value is not None:
            validate_strings((value,))
            if (
                not value
                or value.startswith("-")
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
            ):
                raise ValueError("invalid device endpoint")
        return value

    @model_validator(mode="after")
    def valid_host(self) -> Endpoint:
        if self.transport == "ssh" and not HOST.fullmatch(self.address):
            raise ValueError("invalid SSH endpoint host")
        if self.host_key_alias and not re.fullmatch(r"[A-Za-z0-9_.:-]+", self.host_key_alias):
            raise ValueError("invalid SSH host key alias")
        return self


class Candidate(FrozenModel):
    candidate_id: str
    endpoint: Endpoint
    source: str
    announced_metadata: Mapping[str, str] = Field(default_factory=dict)

    @classmethod
    def create(
        cls,
        endpoint: Endpoint,
        source: str,
        metadata: Mapping[str, str] | None = None,
        key: str | None = None,
    ) -> Candidate:
        identity = key or f"{endpoint.transport}:{endpoint.address}:{endpoint.port}"
        cid = hashlib.sha256(identity.encode()).hexdigest()[:20]
        return cls(
            candidate_id=cid, endpoint=endpoint, source=source, announced_metadata=metadata or {}
        )


class ProbeResult(FrozenModel):
    candidate: Candidate
    status: Literal[
        "eligible", "rejected", "unreachable", "protocol_error", "conflict", "unsupported"
    ]
    device_id: str | None = None
    name: str | None = None
    metadata: Mapping[str, Any] = Field(default_factory=dict)
    returncode: int | None = None
    reason: str | None = None
    stderr_tail: str = ""
    duration_seconds: float = 0


class DiscoveryResult(FrozenModel):
    complete: bool = True
    results: tuple[ProbeResult, ...] = ()
    diagnostics: tuple[str, ...] = ()

    @property
    def eligible(self) -> tuple[ProbeResult, ...]:
        return tuple(r for r in self.results if r.status == "eligible")


class TargetBinding(FrozenModel):
    target: TargetSpec
    observation: ProbeResult
    probe: ScriptSnapshot | None = None


def validate_strings(values: tuple[str, ...]) -> None:
    if any("\x00" in value for value in values):
        raise ValueError("NUL bytes are forbidden")


def validate_remote(path: str) -> None:
    validate_strings((path,))
    if not path.startswith("/") or "\n" in path or "\r" in path:
        raise ValueError("remote paths must be absolute and contain no line breaks")


def validate_environment(environment: Mapping[str, str]) -> None:
    if any(not ENV.fullmatch(name) for name in environment):
        raise ValueError("invalid environment variable name")
