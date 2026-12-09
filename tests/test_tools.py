"""TeX Live programs come from .texenv/: only from there in a standalone tree."""

import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from texi import build_cli, cli, env_setup

runner = CliRunner()


def _exe(path: Path, text: str = "#!/bin/sh\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


@pytest.fixture
def system_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A 'system' latexpand on PATH, outside any .texenv/."""
    bin_dir = tmp_path / "system"
    _exe(bin_dir / "latexpand")
    monkeypatch.setenv("PATH", str(bin_dir))
    return bin_dir


@pytest.fixture
def standalone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """cwd with a standalone .texenv/ whose bin/<arch> has no programs yet."""
    proj = tmp_path / "proj"
    (proj / ".texenv" / "bin" / "x86_64-linux").mkdir(parents=True)
    monkeypatch.chdir(proj)
    return proj / ".texenv"


def _fake_install(monkeypatch: pytest.MonkeyPatch, env_bin: Path | None) -> list:
    installed: list[list[str]] = []

    def fake(packages: list[str], label: str) -> None:
        installed.append(packages)
        if env_bin is not None:
            for name in packages:
                _exe(env_bin / name)

    monkeypatch.setattr(env_setup, "_archive_tools", fake)
    return installed


def test_tool_path_standalone_ignores_system(
    system_bin: Path, standalone: Path
) -> None:
    assert build_cli._tool_path("latexpand", standalone) is None
    own = _exe(standalone / "bin" / "x86_64-linux" / "latexpand")
    assert build_cli._tool_path("latexpand", standalone) == str(own)


def test_tool_path_usertree_uses_path(system_bin: Path, tmp_path: Path) -> None:
    assert build_cli._tool_path("latexpand", tmp_path / ".texenv") == str(
        system_bin / "latexpand"
    )


def test_ensure_tools_installs_into_standalone_tree(
    system_bin: Path, standalone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_bin = standalone / "bin" / "x86_64-linux"
    installed = _fake_install(monkeypatch, env_bin)
    paths = build_cli._ensure_tools(
        {"latexdiff": ["latexdiff"], "latexpand": ["latexpand"]}, "latexdiff"
    )
    assert installed == [["latexdiff", "latexpand"]]
    assert paths == {n: str(env_bin / n) for n in ("latexdiff", "latexpand")}
    build_cli._ensure_tools(
        {"latexpand": ["latexpand"]}, "latexpand"
    )  # present: no install
    assert installed == [["latexdiff", "latexpand"]]


def test_ensure_tools_exits_when_install_fails(
    system_bin: Path, standalone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_install(monkeypatch, None)
    with pytest.raises(cli.typer.Exit):
        build_cli._ensure_tools({"latexpand": ["latexpand"]}, "latexpand")


def test_ensure_tools_without_texenv(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    installed = _fake_install(monkeypatch, None)
    with pytest.raises(cli.typer.Exit):
        build_cli._ensure_tools({"latexpand": ["latexpand"]}, "latexpand")
    assert installed == []


def test_tool_env_scrubs_system_search_paths(standalone: Path, monkeypatch) -> None:
    monkeypatch.setenv("TEXINPUTS", "/elsewhere//:")
    monkeypatch.setattr(env_setup, "_texenv_vars", lambda env_dir: {"TEXMFHOME": "x"})
    env = build_cli._tool_env(standalone)
    assert "TEXINPUTS" not in env and env["TEXMFHOME"] == "x"


def test_export_expand_runs_the_trees_latexpand(
    system_bin: Path, standalone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = standalone.parent
    (proj / "src").mkdir()
    (proj / "src" / "main.tex").write_text("\\documentclass{article}\n")
    (proj / "texproject.toml").write_text('[project]\nname = "p"\n')
    _exe(system_bin / "latexpand", "#!/bin/sh\nexit 7\n")  # must not run
    env_bin = standalone / "bin" / "x86_64-linux"
    script = f"#!{sys.executable}\nimport sys\nopen(sys.argv[3], 'w').write('own')\n"
    installed: list[list[str]] = []

    def fake(packages: list[str], label: str) -> None:
        installed.append(packages)
        _exe(env_bin / "latexpand", script)

    monkeypatch.setattr(env_setup, "_archive_tools", fake)
    monkeypatch.setattr(env_setup, "_texenv_vars", lambda env_dir: {})
    r = runner.invoke(cli.app, ["export", "expand"])
    assert r.exit_code == 0, r.output
    assert installed == [["latexpand"]]
    assert (proj / "build" / "export" / "expand" / "main.tex").read_text() == "own"
