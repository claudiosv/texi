"""`texi doctor`: tools, the format and biber, with fake programs on PATH."""

from pathlib import Path

import pytest
from typer.testing import CliRunner

from texi import cli, maintenance_cli, texscan, tools

OK_TOOLS = {
    "kpsewhich": 'echo "kpathsea version 6.4.2"',
    "pdflatex": 'echo "pdfTeX 3.14 (TeX Live 2026)"',
    "updmap-sys": 'echo "updmap version r1"',
    "fmtutil-sys": 'echo "fmtutil version r1"',
    "latexmk": 'echo ""; echo "Latexmk, John Collins. Version 4.90"',
    "biber": 'echo "biber version: 2.24"',
}


def _bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **scripts: str) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, script in scripts.items():
        exe = bindir / name
        exe.write_text(f"#!/bin/sh\n{script}\n")
        exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    return bindir


@pytest.fixture
def biblatex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sty = tmp_path / "biblatex.sty"
    sty.write_text("\\def\\abx@date{2025/01/01}\n\\def\\abx@version{3.23}\n")
    monkeypatch.setattr(
        tools, "kpsewhich", lambda *a: [str(sty)] if a == ("biblatex.sty",) else []
    )


# --- single tools ----------------------------------------------------------------


def test_tool_that_runs(tmp_path, monkeypatch) -> None:
    _bin(tmp_path, monkeypatch, **OK_TOOLS)
    check = tools.check_tool("latexmk")
    assert check.ok
    assert check.version == "Latexmk, John Collins. Version 4.90"


def test_tool_that_fails(tmp_path, monkeypatch) -> None:
    _bin(tmp_path, monkeypatch, kpsewhich="echo 'dyld: missing lib' >&2; exit 6")
    check = tools.check_tool("kpsewhich")
    assert check.problem == "does not run (exit 6): dyld: missing lib"


def test_missing_tool_names_its_package(tmp_path, monkeypatch) -> None:
    _bin(tmp_path, monkeypatch)
    assert tools.check_tool("updmap-sys").problem == (
        "not found (TeX Live package texlive-scripts)"
    )


def test_a_tree_tool_must_come_from_the_tree(tmp_path, monkeypatch) -> None:
    bindir = _bin(tmp_path, monkeypatch, **OK_TOOLS)
    tree = tmp_path / ".texenv"
    tree.mkdir()
    check = tools.check_tool("updmap-sys", tree=tree)
    assert check.problem == (
        "missing from .texenv/ because texlive-scripts did not install; "
        f"found {bindir / 'updmap-sys'} instead, which texi does not use"
    )


# --- format ----------------------------------------------------------------------


def test_format_mismatch_is_reported(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tools, "kpsewhich", lambda *a: ["/t/expl3.sty"])
    log = (
        "! LaTeX Error: Mismatched LaTeX support files detected.\n"
        "Loading 'expl3.sty' aborted!\n"
    )
    _bin(
        tmp_path,
        monkeypatch,
        pdflatex=f"printf '%s' \"{log}\" > doctor.log; exit 1",
    )
    fmt = tools.check_format("pdflatex")
    assert fmt.problem is not None
    assert "Mismatched LaTeX support files detected." in fmt.problem
    assert "Loading 'expl3.sty' aborted!" in fmt.problem


def test_format_ok(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tools, "kpsewhich", lambda *a: ["/t/pdflatex.fmt"])
    _bin(tmp_path, monkeypatch, pdflatex="exit 0")
    assert tools.check_format("pdflatex").problem is None


# --- biber -----------------------------------------------------------------------


def test_working_biber(tmp_path, monkeypatch, biblatex) -> None:
    _bin(tmp_path, monkeypatch, biber='echo "biber version: 2.24"')
    check = tools.check_biber()
    assert check.path == str(tmp_path / "bin" / "biber")  # absolute in the API
    assert check.version == "2.24"
    assert check.biblatex == "3.23"
    assert check.problem is None


def test_biber_that_fails_to_run(tmp_path, monkeypatch, biblatex) -> None:
    _bin(tmp_path, monkeypatch, biber="echo 'usage: lipo <input_file>' >&2; exit 255")
    check = tools.check_biber()
    assert check.version is None
    assert check.problem == "biber does not run (exit 255): usage: lipo <input_file>"


def test_missing_biber(tmp_path, monkeypatch, biblatex) -> None:
    _bin(tmp_path, monkeypatch)
    check = tools.check_biber()
    assert check.path is None
    assert check.problem == "biber not found"


def test_no_biblatex(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(tools, "kpsewhich", lambda *a: [])
    _bin(tmp_path, monkeypatch, biber='echo "biber version: 2.24"')
    assert tools.check_biber().biblatex is None


# --- the command -----------------------------------------------------------------


def _doctor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        maintenance_cli, "_prefetch_grammar", lambda: None
    )  # no network
    r = CliRunner().invoke(cli.app, ["doctor", *args])
    return r, " ".join(r.output.split())


def test_doctor_passes_when_everything_works(tmp_path, monkeypatch, biblatex) -> None:
    _bin(tmp_path, monkeypatch, **OK_TOOLS)
    r, out = _doctor(tmp_path, monkeypatch)
    assert r.exit_code == 0, r.output
    assert "✔ updmap-sys" in out
    assert "test document: ok" in out
    assert "biblatex version: 3.23" in out


def test_doctor_keeps_going_and_fails_on_a_missing_tool(
    tmp_path, monkeypatch, biblatex
) -> None:
    scripts = dict(OK_TOOLS)
    del scripts["fmtutil-sys"]
    _bin(tmp_path, monkeypatch, **scripts)
    r, out = _doctor(tmp_path, monkeypatch)
    assert r.exit_code == 1
    assert "✖ fmtutil-sys: not found (TeX Live package texlive-scripts)" in out
    assert out.count("fmtutil-sys") == 1  # not repeated under the box
    assert "test document: ok" in out  # later checks still ran
    assert "biber version: 2.24" in out


def test_doctor_without_project_or_tex_live(tmp_path, monkeypatch) -> None:
    _bin(tmp_path, monkeypatch)  # PATH holds no TeX programs
    r, out = _doctor(tmp_path, monkeypatch)
    assert r.exit_code == 1
    assert "No texi project here" in out
    assert "Tools in" not in out


def test_doctor_in_project_before_sync(tmp_path, monkeypatch) -> None:
    _bin(tmp_path, monkeypatch)
    (tmp_path / "texproject.toml").write_text("[project]\nname = 'x'\n")
    r, out = _doctor(tmp_path, monkeypatch)
    assert r.exit_code == 1
    assert "Run `texi sync`" in out


def test_doctor_fails_on_a_broken_biber_only_with_biblatex(
    tmp_path, monkeypatch, biblatex
) -> None:
    _bin(tmp_path, monkeypatch, **{**OK_TOOLS, "biber": "exit 3"})
    r, out = _doctor(tmp_path, monkeypatch)
    assert r.exit_code == 1
    assert "biber does not run (exit 3)" in out


def test_doctor_rejects_an_unknown_engine(tmp_path, monkeypatch) -> None:
    r, out = _doctor(tmp_path, monkeypatch, "--engine", "tex")
    assert r.exit_code == 2
    assert "Unknown engine tex" in out


def test_doctor_shows_project_paths_relative(tmp_path, monkeypatch, biblatex) -> None:
    _bin(tmp_path, monkeypatch, **OK_TOOLS)
    _r, out = _doctor(tmp_path, monkeypatch)
    assert "✔ kpsewhich: bin/kpsewhich (kpathsea version 6.4.2)" in out
    assert "which biber: bin/biber" in out
    assert str(tmp_path) not in out


# --- maintenance wrappers ----------------------------------------------------------


def test_missing_maintenance_tool_is_a_tool_error(tmp_path, monkeypatch) -> None:
    _bin(tmp_path, monkeypatch)
    with pytest.raises(tools.ToolError, match=r"^updmap-user: command not found$"):
        tools.updmap_user()


def test_failed_maintenance_tool_shows_command_and_output(
    tmp_path, monkeypatch
) -> None:
    _bin(
        tmp_path,
        monkeypatch,
        **{"fmtutil-user": "echo 'fmtutil: no fmtutil.cnf' >&2; exit 2"},
    )
    with pytest.raises(tools.ToolError) as e:
        tools.fmtutil_user()
    assert (
        str(e.value) == "fmtutil-user --all failed (exit 2):\nfmtutil: no fmtutil.cnf"
    )


def test_kpsewhich_not_found_is_an_empty_list(tmp_path, monkeypatch) -> None:
    _bin(tmp_path, monkeypatch, kpsewhich="exit 1")
    assert tools.kpsewhich("nothing.sty") == []


def test_formats_command_reports_a_missing_tool(tmp_path, monkeypatch) -> None:
    _bin(tmp_path, monkeypatch)
    r, out = _doctor_cmd(tmp_path, monkeypatch, "formats", "--user")
    assert r.exit_code == 1
    assert "fmtutil-user: command not found" in out


def _doctor_cmd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str):
    monkeypatch.chdir(tmp_path)
    r = CliRunner().invoke(cli.app, list(args))
    return r, " ".join(r.output.split())


def test_doctor_reports_grammars(tmp_path, monkeypatch, biblatex) -> None:
    _bin(tmp_path, monkeypatch, **OK_TOOLS)
    monkeypatch.setattr(texscan, "is_cached", lambda name="latex": name == "latex")
    r, out = _doctor(tmp_path, monkeypatch)
    assert r.exit_code == 0, r.output  # a missing grammar is not a failure
    assert "LaTeX: cached" in out
    assert "BibTeX: not available" in out
