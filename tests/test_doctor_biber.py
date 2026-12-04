"""`texi doctor`'s biber check, with fake biber programs on PATH."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from texi import cli, tools


def _biber(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "biber"
    exe.write_text(f"#!/bin/sh\n{script}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))


@pytest.fixture
def biblatex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sty = tmp_path / "biblatex.sty"
    sty.write_text("\\def\\abx@date{2025/01/01}\n\\def\\abx@version{3.23}\n")
    monkeypatch.setattr(tools, "kpsewhich", lambda *a: [str(sty)])


def test_working_biber(tmp_path, monkeypatch, biblatex) -> None:
    _biber(tmp_path, monkeypatch, 'echo "biber version: 2.24"')
    check = tools.check_biber()
    assert check.path == str(tmp_path / "bin" / "biber")
    assert check.version == "2.24"
    assert check.biblatex == "3.23"
    assert check.problem is None


def test_biber_that_fails_to_run(tmp_path, monkeypatch, biblatex) -> None:
    _biber(tmp_path, monkeypatch, "echo 'usage: lipo <input_file>' >&2; exit 255")
    check = tools.check_biber()
    assert check.version is None
    assert check.problem == "biber does not run (exit 255): usage: lipo <input_file>"


def test_missing_biber(tmp_path, monkeypatch, biblatex) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    check = tools.check_biber()
    assert check.path is None
    assert check.problem == "biber not found"


def test_no_biblatex(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tools, "kpsewhich", lambda *a: [])
    _biber(tmp_path, monkeypatch, 'echo "biber version: 2.24"')
    assert tools.check_biber().biblatex is None


def test_doctor_warns_about_a_broken_biber(tmp_path, monkeypatch, biblatex) -> None:
    monkeypatch.setattr(tools, "diagnose", lambda engine: {"formats": ["x.fmt"]})
    monkeypatch.chdir(tmp_path)
    _biber(tmp_path, monkeypatch, "exit 3")
    r = CliRunner().invoke(cli.app, ["doctor"])
    assert r.exit_code == 0, r.output
    flat = " ".join(r.output.split())
    assert "biblatex version: 3.23" in flat
    assert "biber does not run (exit 3)" in flat
