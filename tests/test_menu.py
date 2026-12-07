import io
from pathlib import Path

from rigyard.cli.main import run
from rigyard.cli.menu.app import MenuApp
from rigyard.cli.menu.prompt import MenuIO
from rigyard.cli.style import Style
from rigyard.errors import ImageBuildError
from rigyard.images.models import BuildStepResult


class TTYBuffer(io.StringIO):
    def isatty(self) -> bool:
        return True


class InterruptingTTY(TTYBuffer):
    def readline(self, *args, **kwargs):
        raise KeyboardInterrupt


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def project(
    tmp_path: Path,
    *,
    images: str | None = None,
    containers: str | None = None,
) -> Path:
    sources = []
    if images is not None:
        sources.append("  images: config/images.yaml")
        write(tmp_path / "config/images.yaml", images)
    if containers is not None:
        sources.append("  containers: config/containers.yaml")
        write(tmp_path / "config/containers.yaml", containers)
    return write(
        tmp_path / "rigyard.yaml",
        "version: 3\nmetadata: {name: menu-test}\nsources:\n" + "\n".join(sources) + "\n",
    )


def prompt_config(tmp_path: Path) -> Path:
    return project(
        tmp_path,
        containers="""dev:
  image: ubuntu
  network:
    default: host
    prompt:
      mode: select
      message: Select network
      options: [host, bridge]
""",
    )


def test_bare_command_enters_primary_action_menu_only_for_tty(tmp_path: Path):
    config = prompt_config(tmp_path)
    output = TTYBuffer()
    assert run(["--config", str(config)], stdin=TTYBuffer("0\n"), stdout=output) == 0
    rendered = output.getvalue()
    assert "1) Build image [no images configured]" in rendered
    assert "2) Create container" in rendered
    assert "3) Build project [no builds configured]" in rendered
    assert "4) Scene… [no configured or recorded scenarios]" in rendered
    assert "5) Test… [no tests configured]" in rendered
    assert "6) Tasks… [no menu tasks configured]" in rendered
    assert "Configure parameters" not in rendered
    assert "Show effective parameters" not in rendered
    assert "Validate configuration" not in rendered


def test_non_tty_bare_command_prints_help_without_loading_config():
    output = io.StringIO()
    assert run([], stdin=io.StringIO(), stdout=output) == 2
    assert "usage: rigyard" in output.getvalue()


def test_image_menu_executes_once_and_exits(tmp_path: Path):
    config = project(
        tmp_path,
        images="""development:
  description: Development environment
  base:
    default: ubuntu:22.04
    prompt:
      mode: select
      message: Select base
      options: [ubuntu:22.04, ubuntu:24.04]
  tag: example/development:latest
  build_proxy:
    enabled:
      default: false
      prompt: {mode: confirm, message: "Use the proxy?"}
    only_layers: [app]
    build_args: {http_proxy: "http://127.0.0.1:7897"}
  layers:
    - {name: system, dockerfile: system.Dockerfile}
    - {name: app, dockerfile: app.Dockerfile}
""",
    )
    write(tmp_path / "system.Dockerfile", "RUN echo system\n")
    write(tmp_path / "app.Dockerfile", "RUN echo app\n")

    class FakeBackend:
        def __init__(self):
            self.steps = []

        def check_available(self):
            pass

        def build_step(self, step):
            self.steps.append(step)
            return BuildStepResult(step.index, step.layer_name, step.output_tag, ("fake",))

    backend = FakeBackend()
    output = TTYBuffer()
    app = MenuApp(MenuIO(TTYBuffer("1\n1\n2\ny\ny\n"), output), backend_factory=lambda: backend)
    assert app.run(config) == 0
    system, application = backend.steps
    assert system.base_image == "ubuntu:24.04"
    assert system.network is None
    assert application.network == "host"
    assert application.build_args == {"http_proxy": "http://127.0.0.1:7897"}
    assert output.getvalue().count("Use the proxy?") == 1
    assert output.getvalue().count("Configuration:") == 1


def test_image_menu_allows_same_name_in_different_sources(tmp_path: Path):
    config = write(
        tmp_path / "rigyard.yaml",
        """version: 3
metadata: {name: menu-multi-images}
sources:
  images:
    - config/a.yaml
    - config/b.yaml
""",
    )
    write(
        tmp_path / "config/a.yaml",
        """description: A images
x86_64_dev:
  base: ubuntu:22.04
  tag: example/a:latest
  layers: [{name: system, dockerfile: system.Dockerfile}]
""",
    )
    write(
        tmp_path / "config/b.yaml",
        """description: B images
x86_64_dev:
  base: ubuntu:24.04
  tag: example/b:latest
  layers: [{name: system, dockerfile: system.Dockerfile}]
""",
    )
    write(tmp_path / "system.Dockerfile", "RUN echo system\n")

    class FakeBackend:
        def __init__(self):
            self.steps = []

        def check_available(self):
            pass

        def build_step(self, step):
            self.steps.append(step)
            return BuildStepResult(step.index, step.layer_name, step.output_tag, ("fake",))

    backend = FakeBackend()
    output = TTYBuffer()
    app = MenuApp(MenuIO(TTYBuffer("1\n2\n1\ny\n"), output), backend_factory=lambda: backend)

    assert app.run(config) == 0
    assert backend.steps[0].base_image == "ubuntu:24.04"
    rendered = output.getvalue()
    assert "1) A images (config/a.yaml)" in rendered
    assert "2) B images (config/b.yaml)" in rendered


def test_failed_menu_action_exits_with_backend_error(tmp_path: Path, monkeypatch):
    config = project(
        tmp_path,
        images="""development:
  base: ubuntu
  tag: example/development
  layers: [{name: system, dockerfile: system.Dockerfile}]
""",
    )
    write(tmp_path / "system.Dockerfile", "RUN false\n")

    class FailingBackend:
        def check_available(self):
            pass

        def build_step(self, step):
            raise ImageBuildError("failed")

    monkeypatch.setattr("rigyard.cli.menu.app.DockerImageBackend", FailingBackend)
    output = TTYBuffer()
    error = io.StringIO()
    assert (
        run(
            ["--config", str(config)],
            stdin=TTYBuffer("1\n1\ny\n"),
            stdout=output,
            stderr=error,
        )
        == 4
    )
    assert output.getvalue().count("Configuration:") == 1
    assert "Error: failed" in error.getvalue()


def test_invalid_selection_and_interrupt(tmp_path: Path):
    config = prompt_config(tmp_path)
    output = TTYBuffer()
    assert MenuApp(MenuIO(TTYBuffer("bad\n0\n"), output)).run(config) == 0
    assert "Invalid selection" in output.getvalue()
    output = TTYBuffer()
    assert MenuApp(MenuIO(InterruptingTTY(), output)).run(config) == 130


def test_confirm_uses_the_requested_default():
    output = TTYBuffer()
    io = MenuIO(TTYBuffer("\n\n"), output)

    assert io.confirm("Proceed?") is False
    assert io.confirm("Proceed?", default=True) is True

    rendered = output.getvalue()
    assert "Proceed? [y/N]: " in rendered
    assert "Proceed? [Y/n]: " in rendered


def test_menu_final_confirmation_defaults_to_yes(tmp_path: Path):
    config = project(
        tmp_path,
        images="""development:
  base: ubuntu:22.04
  tag: example/development:latest
  layers: [{name: system, dockerfile: system.Dockerfile}]
""",
    )
    write(tmp_path / "system.Dockerfile", "RUN echo system\n")

    class FakeBackend:
        def __init__(self):
            self.steps = []

        def check_available(self):
            pass

        def build_step(self, step):
            self.steps.append(step)
            return BuildStepResult(step.index, step.layer_name, step.output_tag, ("fake",))

    backend = FakeBackend()
    output = TTYBuffer()
    app = MenuApp(MenuIO(TTYBuffer("1\n1\n\n"), output), backend_factory=lambda: backend)

    assert app.run(config) == 0

    assert len(backend.steps) == 1  # Empty input accepts the default Y and executes.
    assert "Build development now? [Y/n]: " in output.getvalue()


def test_menu_container_replace_confirmation_stays_no_by_default():
    output = TTYBuffer()
    app = MenuApp(MenuIO(TTYBuffer("\n"), output))

    backend = app.container_backend_factory()

    assert backend.confirm_replace("Container 'dev' already exists. Remove it?") is False
    assert "Remove it? [y/N]: " in output.getvalue()


def test_menu_colours_titles_options_and_plan_fields(tmp_path: Path):
    config = project(
        tmp_path,
        images="""development:
  base: ubuntu:22.04
  tag: example/development:latest
  layers: [{name: system, dockerfile: system.Dockerfile}]
""",
    )
    write(tmp_path / "system.Dockerfile", "RUN echo system\n")

    class FakeBackend:
        def check_available(self):
            pass

        def build_step(self, step):
            return BuildStepResult(step.index, step.layer_name, step.output_tag, ("fake",))

    output = TTYBuffer()
    app = MenuApp(
        MenuIO(TTYBuffer("1\n1\nn\n"), output, style=Style(enabled=True)),
        backend_factory=FakeBackend,
    )

    assert app.run(config) == 0

    rendered = output.getvalue()
    # Headings, option numbers, field names, and values use distinct style roles.
    assert "\x1b[1;36m██████╗ ██╗ ██████╗" in rendered
    assert "\x1b[36m1)\x1b[0m Build image" in rendered
    assert "\x1b[2mImage\x1b[0m: \x1b[1mexample/development:latest; layers: 1\x1b[0m" in rendered
