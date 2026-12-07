"""Template, resolved configuration, and immutable image execution models."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from pydantic import ConfigDict, Field, field_validator, model_validator

from ..immutable import FrozenModel
from ..parameters.models import PromptValue

BUILD_ARG_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IMAGE_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
Scalar = str | int | float | bool
RuntimeString = PromptValue | str
RuntimeScalar = PromptValue | Scalar
NetworkMode = Literal["default", "none", "host"]
ProxyNetworkMode = Literal["default", "host"]
RuntimeNetworkMode = PromptValue | NetworkMode
RuntimeProxyNetworkMode = PromptValue | ProxyNetworkMode
PROXY_BUILD_ARG_NAMES = frozenset(
    {"http_proxy", "https_proxy", "ftp_proxy", "no_proxy", "all_proxy"}
)


def _validate_build_arg_names(values: Mapping[str, Any]) -> None:
    invalid = sorted(name for name in values if not BUILD_ARG_NAME.fullmatch(name))
    if invalid:
        raise ValueError(f"invalid build argument name(s): {', '.join(invalid)}")


def _validate_proxy_build_args(values: Mapping[str, Any]) -> None:
    _validate_build_arg_names(values)
    unsupported = sorted(name for name in values if name.lower() not in PROXY_BUILD_ARG_NAMES)
    if unsupported:
        raise ValueError(f"unsupported proxy build argument name(s): {', '.join(unsupported)}")
    normalized = [name.lower() for name in values]
    duplicates = sorted({name for name in normalized if normalized.count(name) > 1})
    if duplicates:
        raise ValueError(
            f"duplicate proxy build argument name(s), ignoring case: {', '.join(duplicates)}"
        )


def _validate_proxy_layer_names(only_layers: tuple[str, ...], layer_names: set[str]) -> None:
    duplicates = sorted({name for name in only_layers if only_layers.count(name) > 1})
    if duplicates:
        raise ValueError(
            f"build_proxy.only_layers contains duplicate layer(s): {', '.join(duplicates)}"
        )
    unknown = sorted(set(only_layers) - layer_names)
    if unknown:
        raise ValueError(f"build_proxy.only_layers contains unknown layer(s): {', '.join(unknown)}")


class ImageBuildProxyTemplate(FrozenModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    enabled: PromptValue | bool = True
    network: RuntimeProxyNetworkMode = "host"
    build_args: Mapping[str, RuntimeScalar] = Field(min_length=1)
    only_layers: tuple[str, ...] | None = Field(default=None, min_length=1)

    @field_validator("build_args")
    @classmethod
    def valid_build_args(cls, value: Mapping[str, RuntimeScalar]) -> Mapping[str, RuntimeScalar]:
        _validate_proxy_build_args(value)
        return value


class ImageLayerTemplate(FrozenModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    dockerfile: Path | PromptValue
    network: RuntimeNetworkMode | None = None
    build_args: Mapping[str, RuntimeScalar] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if not IMAGE_NAME.fullmatch(value):
            raise ValueError(f"invalid layer name {value!r}")
        return value

    @field_validator("build_args")
    @classmethod
    def valid_build_args(cls, value: Mapping[str, RuntimeScalar]) -> Mapping[str, RuntimeScalar]:
        _validate_build_arg_names(value)
        return value


class ImageTemplate(FrozenModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    description: str | None = None
    base: RuntimeString
    context: Path | PromptValue = Path(".")
    tag: RuntimeString
    tag_alias: RuntimeString | None = None
    network: RuntimeNetworkMode | None = None
    build_proxy: ImageBuildProxyTemplate | None = None
    layers: tuple[ImageLayerTemplate, ...] = Field(min_length=1)
    build_args: Mapping[str, RuntimeScalar] = Field(default_factory=dict)

    @field_validator("build_args")
    @classmethod
    def valid_build_args(cls, value: Mapping[str, RuntimeScalar]) -> Mapping[str, RuntimeScalar]:
        _validate_build_arg_names(value)
        return value

    @model_validator(mode="after")
    def validate_layer_names(self) -> ImageTemplate:
        names = [layer.name for layer in self.layers]
        duplicates = sorted({name for name in names if names.count(name) > 1})
        if duplicates:
            raise ValueError(f"duplicate layer name(s): {', '.join(duplicates)}")
        if self.build_proxy is not None and self.build_proxy.only_layers is not None:
            _validate_proxy_layer_names(self.build_proxy.only_layers, set(names))
        return self


class ImageLayerSpec(FrozenModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    dockerfile: Path
    network: NetworkMode | None = None
    build_args: Mapping[str, Scalar] = Field(default_factory=dict)


class ImageBuildProxySpec(FrozenModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    enabled: bool = True
    network: ProxyNetworkMode = "host"
    build_args: Mapping[str, Scalar] = Field(min_length=1)
    only_layers: tuple[str, ...] | None = Field(default=None, min_length=1)

    @field_validator("build_args")
    @classmethod
    def valid_build_args(cls, value: Mapping[str, Scalar]) -> Mapping[str, Scalar]:
        _validate_proxy_build_args(value)
        return value


class ImageSpec(FrozenModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    description: str | None = None
    base: str
    context: Path = Path(".")
    tag: str
    tag_alias: str | None = None
    network: NetworkMode | None = None
    build_proxy: ImageBuildProxySpec | None = None
    layers: tuple[ImageLayerSpec, ...] = Field(min_length=1)
    build_args: Mapping[str, Scalar] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_proxy_layer_names(self) -> ImageSpec:
        if self.build_proxy is not None and self.build_proxy.only_layers is not None:
            _validate_proxy_layer_names(
                self.build_proxy.only_layers, {layer.name for layer in self.layers}
            )
        return self


@dataclass(frozen=True)
class ImageBuildStep:
    index: int
    layer_name: str
    base_image: str
    output_tag: str
    context: Path
    dockerfile_fragment: str
    build_args: Mapping[str, str]
    network: NetworkMode | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "build_args", MappingProxyType(dict(self.build_args)))


@dataclass(frozen=True)
class ImageBuildPlan:
    image_name: str
    final_tag: str
    steps: tuple[ImageBuildStep, ...]
    tag_alias: str | None = None


@dataclass(frozen=True)
class BuildStepResult:
    index: int
    layer_name: str
    output_tag: str
    command: tuple[str, ...]


@dataclass(frozen=True)
class ImageBuildResult:
    image_name: str
    final_tag: str
    steps: tuple[BuildStepResult, ...]
    tag_alias: str | None = None
