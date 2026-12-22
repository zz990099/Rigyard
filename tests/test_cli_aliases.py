import importlib
import subprocess

import pytest

from rigyard import aliases
from rigyard.cli.commands import aliases as cli_aliases

cli = importlib.import_module("rigyard.cli.main")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    scripts = tmp_path / "bin"
    scripts.mkdir()
    working = tmp_path / "work"
    working.mkdir()
    monkeypatch.setattr(aliases, "_command_scripts_dir", lambda: scripts)
    monkeypatch.chdir(working)
    return working, scripts


@pytest.mark.parametrize("context", ["empty", "broken-marker", "broken-manifest"])
def test_standalone_commands_never_resolve_project(workspace, context, monkeypatch, capsys):
    working, scripts = workspace
    if context == "broken-marker":
        (working / ".rigyard").mkdir()
        (working / ".rigyard/context.yaml").write_text("version: [")
    if context == "broken-manifest":
        (working / "rigyard.yaml").write_text("[invalid")
    before = sorted(working.rglob("*"))

    def unexpected(*args, **kwargs):
        pytest.fail("standalone alias management must not load or resolve project configuration")

    monkeypatch.setattr(cli, "resolve_config", unexpected)
    monkeypatch.setattr(cli_aliases, "load_config", unexpected)
    assert cli.run(["alias", "list"]) == 0
    assert "No Rigyard command aliases found." in capsys.readouterr().out
    assert cli.run(["alias", "add", "robot"]) == 0
    assert f"Created command alias: {scripts / 'robot'}" in capsys.readouterr().out
    assert cli.run(["alias", "add", "robot"]) == 0
    assert "Already available command alias" in capsys.readouterr().out
    assert cli.run(["alias", "list"]) == 0
    assert str(scripts / "robot") in capsys.readouterr().out
    assert cli.run(["alias", "remove", "robot"]) == 0
    assert cli.run(["alias", "remove", "robot"]) == 0
    assert "already absent" in capsys.readouterr().out
    assert sorted(working.rglob("*")) == before


@pytest.mark.parametrize("args", [["alias", "robot"], ["alias", "add"], ["alias"], ["init"]])
def test_invalid_cli_syntax(args):
    with pytest.raises(SystemExit) as error:
        cli.run(args)
    assert error.value.code == 2


def test_alias_help(capsys):
    with pytest.raises(SystemExit) as error:
        cli.run(["alias", "--help"])
    assert error.value.code == 0
    assert "{add,list,remove}" in capsys.readouterr().out


def test_no_name_requires_valid_project(workspace, capsys):
    assert cli.run(["alias", "remove"]) == 2
    assert "alias remove NAME" in capsys.readouterr().err


def test_force_and_list_output(workspace, capsys):
    _, scripts = workspace
    (scripts / "zbot").write_bytes(b"\xff")
    assert cli.run(["alias", "add", "zbot"]) == 2
    assert "use --force" in capsys.readouterr().err
    assert cli.run(["alias", "add", "zbot", "--force"]) == 0
    assert cli.run(["alias", "add", "abot"]) == 0
    capsys.readouterr()
    assert cli.run(["alias", "list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2].startswith("abot")
    assert lines[-1].startswith("zbot")


def test_independent_alias_can_initialize_and_use_multiple_projects(workspace):
    working, scripts = workspace
    assert cli.run(["alias", "add", "robot"]) == 0
    alias = scripts / "robot"

    def execute(*args, cwd=working):
        return subprocess.run(
            [str(alias), *args], cwd=cwd, capture_output=True, text=True, check=True
        ).stdout

    assert "usage:" in execute("--help")
    assert "rigyard" in execute("--version")
    for name in ("first", "second"):
        project = working / name
        project.mkdir()
        manifest = project / "rigyard.yaml"
        manifest.write_text(
            f"version: 3\nmetadata: {{name: {name}}}\nsources: {{images: images.yaml}}\n"
        )
        (project / "images.yaml").write_text("{}\n")
        execute("init", "-f", str(manifest), cwd=project)
        child = project / "sub"
        child.mkdir()
        assert str(manifest) in execute("context", cwd=child)
        assert f"OK: {manifest}" in execute("-f", str(manifest), "validate")
    assert not (working / ".rigyard").exists()
    assert cli.run(["alias", "remove", "robot"]) == 0
    assert not alias.exists()
