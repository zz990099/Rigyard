from pathlib import Path

import pytest
from pydantic import ValidationError

from rigyard.config.loader import load_config
from rigyard.config.models import ImageDefinitions
from rigyard.images.models import ImageSpec, ImageTemplate
from rigyard.parameters.models import PromptValue


def test_external_image_source_contains_inline_prompts(tmp_path: Path):
    manifest = tmp_path / "rigyard.yaml"
    manifest.write_text(
        """version: 3
metadata: {name: test-project}
sources: {images: config/images.yaml}
"""
    )
    source = tmp_path / "config/images.yaml"
    source.parent.mkdir()
    source.write_text(
        """development:
  base:
    default: ubuntu:22.04
    prompt:
      mode: select
      message: Select base
      options: [ubuntu:22.04, ubuntu:24.04]
  tag: example/development:latest
  network: host
  build_proxy:
    enabled:
      default: true
      prompt: {mode: confirm, message: "Use host proxy?"}
    only_layers: [system]
    build_args:
      http_proxy: http://127.0.0.1:7897
      https_proxy: http://127.0.0.1:7897
  build_args:
    MODE:
      default: release
      prompt: {mode: input, message: Build mode}
  layers:
    - name: system
      dockerfile: system.Dockerfile
"""
    )
    image = load_config(manifest).images["development"]
    assert isinstance(image.base, PromptValue)
    assert image.network == "host"
    assert image.build_proxy is not None
    assert isinstance(image.build_proxy.enabled, PromptValue)
    assert image.build_proxy.only_layers == ("system",)
    assert isinstance(image.build_args["MODE"], PromptValue)


@pytest.mark.parametrize(
    "image",
    [
        {"base": "ubuntu", "tag": "test", "layers": []},
        {
            "base": "ubuntu",
            "tag": "test",
            "layers": [
                {"name": "same", "dockerfile": "one"},
                {"name": "same", "dockerfile": "two"},
            ],
        },
        {
            "base": "ubuntu",
            "tag": "test",
            "build_args": {"BAD-NAME": "x"},
            "layers": [{"name": "one", "dockerfile": "one"}],
        },
        {"base": 22, "tag": "test", "layers": [{"name": "one", "dockerfile": "one"}]},
        {
            "base": "ubuntu",
            "tag": "test",
            "network": "bridge",
            "layers": [{"name": "one", "dockerfile": "one"}],
        },
        {
            "base": "ubuntu",
            "tag": "test",
            "build_proxy": {
                "build_args": {"MODE": "debug"},
            },
            "layers": [{"name": "one", "dockerfile": "one"}],
        },
        {
            "base": "ubuntu",
            "tag": "test",
            "build_proxy": {
                "build_args": {
                    "HTTP_PROXY": "http://localhost:7897",
                    "http_proxy": "http://localhost:7897",
                },
            },
            "layers": [{"name": "one", "dockerfile": "one"}],
        },
    ],
)
def test_invalid_image_templates_are_rejected(image):
    with pytest.raises(ValidationError):
        ImageDefinitions.model_validate({"test": image})


@pytest.mark.parametrize("model", [ImageTemplate, ImageSpec])
@pytest.mark.parametrize(
    ("only_layers", "error"),
    [
        ([], "at least 1 item"),
        (["system", "system"], r"build_proxy.only_layers contains duplicate layer\(s\): system"),
        (["System"], r"build_proxy.only_layers contains unknown layer\(s\): System"),
    ],
)
def test_build_proxy_rejects_invalid_layer_selection_even_when_disabled(model, only_layers, error):
    with pytest.raises(ValidationError, match=error):
        model.model_validate(
            {
                "base": "ubuntu",
                "tag": "example:test",
                "layers": [{"name": "system", "dockerfile": "system.Dockerfile"}],
                "build_proxy": {
                    "enabled": False,
                    "only_layers": only_layers,
                    "build_args": {"http_proxy": "http://127.0.0.1:7897"},
                },
            }
        )


def test_invalid_image_name_is_rejected():
    with pytest.raises(ValidationError, match="invalid image name"):
        ImageDefinitions.model_validate(
            {
                "bad name": {
                    "base": "ubuntu",
                    "tag": "test",
                    "layers": [{"name": "one", "dockerfile": "one"}],
                }
            }
        )
