"""Tests for `texi diff`: two versions of the document, without git."""

from pathlib import Path

import diff_fakes
import pytest
from typer.testing import CliRunner

from texi import cli

runner = CliRunner()

MAIN = "\\documentclass{article}\n\\begin{document}\n\\input{intro}\n\\end{document}\n"


def _project(root: Path, intro: str) -> Path:
    (root / "src").mkdir(parents=True)
    (root / "texproject.toml").write_text('[project]\nname = "p"\n')
    (root / "src" / "main.tex").write_text(MAIN)
    (root / "src" / "intro.tex").write_text(intro)
    return root


@pytest.fixture
def proj(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The current project, with build output and VCS data the copy must leave out."""
    root = _project(tmp_path / "proj", "New text.\n")
    (root / "build").mkdir()
    (root / "build" / "p.pdf").write_bytes(b"old build")
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (root / "src" / "fig.pdf").write_bytes(b"%PDF-fig")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def seen(proj: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    return diff_fakes.install(tmp_path, monkeypatch)


def test_diff_old_project_copy(seen: dict, proj: Path, tmp_path: Path) -> None:
    old = _project(tmp_path / "old", "Old text.\n")
    r = runner.invoke(cli.app, ["diff", str(old)])
    assert r.exit_code == 0, r.output
    assert "Old text." in seen["main"] and "New text." in seen["main"]
    assert seen["orig"]
    assert "src/fig.pdf" in seen["files"]  # the new side brings its other files
    assert not {"build", ".git", ".texenv"} & seen["files"]
    out = proj / "build" / "p-diff.pdf"
    assert out.read_bytes() == b"%PDF-diff"
    assert (proj / "build" / "p.pdf").read_bytes() == b"old build"  # untouched
    assert (proj / "src" / "main.tex").read_text() == MAIN  # untouched
    assert seen["opened"] == [out]
    assert not seen["cwd"].exists()


def test_diff_old_main_file(seen: dict, tmp_path: Path) -> None:
    old = tmp_path / "submitted"
    old.mkdir()
    (old / "paper.tex").write_text(MAIN)
    (old / "intro.tex").write_text("Submitted text.\n")
    r = runner.invoke(cli.app, ["diff", str(old / "paper.tex"), "--no-view"])
    assert r.exit_code == 0, r.output
    assert "Submitted text." in seen["main"] and "New text." in seen["main"]


def test_diff_flat_old_folder(seen: dict, tmp_path: Path) -> None:
    old = tmp_path / "flat"
    old.mkdir()
    (old / "main.tex").write_text(MAIN)
    (old / "intro.tex").write_text("Flat text.\n")
    r = runner.invoke(cli.app, ["diff", str(old), "--no-view"])
    assert r.exit_code == 0, r.output
    assert "Flat text." in seen["main"]


def test_diff_two_directories_and_options(seen: dict, tmp_path: Path) -> None:
    v1 = _project(tmp_path / "v1", "One.\n")
    v2 = _project(tmp_path / "v2", "Two.\n")
    out = tmp_path / "d.pdf"
    r = runner.invoke(
        cli.app, ["diff", "--type=CHANGEBAR", str(v1), str(v2), "-o", str(out)]
    )
    assert r.exit_code == 0, r.output
    assert "% latexdiff --type=CHANGEBAR" in seen["main"]
    assert "One." in seen["main"] and "Two." in seen["main"]
    assert out.is_file()
    assert seen["opened"] == []


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "expected OLD [NEW]"),
        (["a", "b", "c"], "expected OLD [NEW]"),
        (["missing"], "missing does not exist"),
    ],
)
def test_diff_bad_arguments(seen: dict, args: list[str], message: str) -> None:
    r = runner.invoke(cli.app, ["diff", *args])
    assert r.exit_code == 1
    assert message in r.output


def test_diff_new_must_be_a_directory(seen: dict, proj: Path, tmp_path: Path) -> None:
    old = _project(tmp_path / "old", "Old.\n")
    r = runner.invoke(cli.app, ["diff", str(old), str(proj / "src" / "main.tex")])
    assert r.exit_code == 1
    assert "NEW must be a project directory" in r.output


def test_diff_main_missing_in_old(seen: dict, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    r = runner.invoke(cli.app, ["diff", str(empty)])
    assert r.exit_code == 1
    assert "main.tex does not exist in" in r.output
