"""Tests for `texi git-diff`: argument parsing, git export and the command itself."""

import os
import subprocess
from pathlib import Path

import diff_fakes
import pytest
from typer.testing import CliRunner

from texi import build_cli, cli, env_setup, gitdiff, tools

runner = CliRunner()


# --- argument parsing --------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "dashdash", "old", "new", "opts"),
    [
        (["HEAD^"], False, "HEAD^", "HEAD", []),
        (["HEAD"], True, "HEAD", gitdiff.WORKTREE, []),
        (["main", "HEAD"], False, "main", "HEAD", []),
        (["--type=CHANGEBAR", "HEAD^"], False, "HEAD^", "HEAD", ["--type=CHANGEBAR"]),
        (
            ["HEAD~2", "--math-markup=0", "HEAD"],
            False,
            "HEAD~2",
            "HEAD",
            ["--math-markup=0"],
        ),
    ],
)
def test_parse_args(args, dashdash, old, new, opts) -> None:
    assert gitdiff.parse_args(args, dashdash=dashdash) == gitdiff.Revisions(
        old, new, opts
    )


@pytest.mark.parametrize(
    ("args", "dashdash"),
    [([], False), ([], True), (["a", "b", "c"], False), (["a", "b"], True)],
)
def test_parse_args_rejects(args, dashdash) -> None:
    with pytest.raises(gitdiff.GitError, match="expected OLD"):
        gitdiff.parse_args(args, dashdash=dashdash)


# --- git plumbing ------------------------------------------------------------------


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repository whose LaTeX project lives in paper/, with two commits."""
    for k, v in {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }.items():
        monkeypatch.setenv(k, v)
    root = tmp_path / "repo"
    src = root / "paper" / "src"
    src.mkdir(parents=True)
    git(root, "init", "-q", "-b", "main")
    (root / "README").write_text("outside the project\n")
    (root / "paper" / "texproject.toml").write_text('[project]\nname = "p"\n')
    (root / ".gitignore").write_text("build/\n")
    (src / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n\\input{intro}\n\\end{document}\n"
    )
    (src / "intro.tex").write_text("Old text.\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "one")
    (src / "intro.tex").write_text("New text.\n")
    git(root, "commit", "-q", "-am", "two")
    return root


def test_repo_info_in_subdir(repo: Path) -> None:
    top, prefix = gitdiff.repo_info(repo / "paper")
    assert top.resolve() == repo.resolve()
    assert prefix == "paper/"


def test_repo_info_outside_repo(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    with pytest.raises(gitdiff.GitError, match="not inside a git repository"):
        gitdiff.repo_info(tmp_path)


def test_resolve(repo: Path) -> None:
    assert gitdiff.resolve("HEAD", repo) == git(repo, "rev-parse", "HEAD").strip()
    with pytest.raises(gitdiff.GitError, match="unknown revision: nope"):
        gitdiff.resolve("nope", repo)


def test_export_rev_takes_only_the_project(repo: Path, tmp_path: Path) -> None:
    dest = tmp_path / "out"
    gitdiff.export_rev(gitdiff.resolve("HEAD^", repo), "paper/", dest, repo)
    assert (dest / "paper" / "src" / "intro.tex").read_text() == "Old text.\n"
    assert not (dest / "README").exists()


def test_export_rev_refuses_symlinks(repo: Path, tmp_path: Path) -> None:
    (repo / "paper" / "src" / "link.tex").symlink_to("/etc/passwd")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "link")
    with pytest.raises(gitdiff.GitError, match="is a link"):
        gitdiff.export_rev(
            gitdiff.resolve("HEAD", repo), "paper/", tmp_path / "o", repo
        )


def test_export_worktree(repo: Path, tmp_path: Path) -> None:
    src = repo / "paper" / "src"
    (src / "intro.tex").write_text("Edited.\n")
    (src / "fig.tex").write_text("untracked\n")
    (repo / "paper" / "build").mkdir()
    (repo / "paper" / "build" / "p.pdf").write_text("ignored")
    git(repo, "rm", "-q", "--cached", "README")
    (repo / "README").unlink()
    dest = tmp_path / "out"
    gitdiff.export_worktree("paper/", dest, repo)
    out = dest / "paper"
    assert (out / "src" / "intro.tex").read_text() == "Edited.\n"
    assert (out / "src" / "fig.tex").is_file()
    assert not (out / "build").exists()
    assert not (dest / "README").exists()


def test_export_worktree_refuses_symlinks(repo: Path, tmp_path: Path) -> None:
    (repo / "paper" / "src" / "link.tex").symlink_to("/etc/passwd")
    with pytest.raises(gitdiff.GitError, match="symlink"):
        gitdiff.export_worktree("paper/", tmp_path / "o", repo)


# --- the command -------------------------------------------------------------------


@pytest.fixture
def diff_env(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Run git-diff in paper/ with fake latexpand/latexdiff and a fake latexmk run."""
    monkeypatch.chdir(repo / "paper")
    return diff_fakes.install(tmp_path, monkeypatch)


def test_git_diff_previous_commit(diff_env: dict, repo: Path) -> None:
    r = runner.invoke(cli.app, ["git-diff", "HEAD^"])
    assert r.exit_code == 0, r.output
    assert "% OLD" in diff_env["main"] and "Old text." in diff_env["main"]
    assert "New text." in diff_env["main"]  # NEW defaults to HEAD
    assert diff_env["orig"]
    out = repo / "paper" / "build" / "p-diff.pdf"
    assert out.read_bytes() == b"%PDF-diff"
    assert diff_env["opened"] == [out]  # no -o: the viewer opens
    assert not diff_env["cwd"].exists()  # temporary tree removed


@pytest.mark.parametrize("args", [["HEAD", "--"], ["--", "HEAD"]])
def test_git_diff_working_tree(diff_env: dict, repo: Path, args: list[str]) -> None:
    (repo / "paper" / "src" / "intro.tex").write_text("Uncommitted.\n")
    r = runner.invoke(cli.app, ["git-diff", *args, "--no-view"])
    assert r.exit_code == 0, r.output
    assert "Uncommitted." in diff_env["main"]
    assert (
        "OLD \\documentclass{article} \\begin{document} New text." in diff_env["main"]
    )
    assert diff_env["opened"] == []


def test_git_diff_passes_latexdiff_options_and_output(
    diff_env: dict, repo: Path, tmp_path: Path
) -> None:
    out = tmp_path / "d.pdf"
    r = runner.invoke(
        cli.app, ["git-diff", "--type=CHANGEBAR", "main", "HEAD^", "-o", str(out)]
    )
    assert r.exit_code == 0, r.output
    assert "% latexdiff --type=CHANGEBAR" in diff_env["main"]
    assert out.is_file()
    assert diff_env["opened"] == []  # -o: no viewer unless --view


def test_git_diff_view_forced_with_output(diff_env: dict, tmp_path: Path) -> None:
    out = tmp_path / "d.pdf"
    r = runner.invoke(cli.app, ["git-diff", "HEAD^", "-o", str(out), "--view"])
    assert r.exit_code == 0, r.output
    assert diff_env["opened"] == [out]


def test_git_diff_keep_tmp(diff_env: dict) -> None:
    r = runner.invoke(cli.app, ["git-diff", "HEAD^", "--keep-tmp", "--no-view"])
    assert r.exit_code == 0, r.output
    assert diff_env["cwd"].is_dir()
    assert "Kept temporary files" in r.output


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["nope"], "unknown revision: nope"),
        ([], "expected OLD"),
        (["a", "b", "c"], "expected OLD"),
    ],
)
def test_git_diff_bad_revisions(diff_env: dict, args, message) -> None:
    r = runner.invoke(cli.app, ["git-diff", *args])
    assert r.exit_code == 1
    assert message in r.output


def test_git_diff_main_missing_in_old(diff_env: dict, repo: Path) -> None:
    r = runner.invoke(cli.app, ["git-diff", "HEAD^", "--main", "other.tex"])
    assert r.exit_code == 1
    assert "does not exist in HEAD^" in r.output


def test_git_diff_needs_main_with_several_targets(diff_env: dict, repo: Path) -> None:
    (repo / "paper" / "texproject.toml").write_text(
        '[project]\nname = "p"\ntargets = ["main.tex", "other.tex"]\n'
    )
    r = runner.invoke(cli.app, ["git-diff", "HEAD^"])
    assert r.exit_code == 1
    assert "--main" in r.output


def test_git_diff_reports_latexdiff_failure(
    diff_env: dict, tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "bin" / "latexdiff").write_text("#!/bin/sh\necho boom >&2\nexit 3\n")
    r = runner.invoke(cli.app, ["git-diff", "HEAD^"])
    assert r.exit_code == 1
    assert "latexdiff failed" in r.output and "boom" in r.output


def test_markup_packages_installed_when_missing(tmp_path: Path, monkeypatch) -> None:
    env_dir = tmp_path / ".texenv"
    env_dir.mkdir()
    new = "\\documentclass{article}\n\\usepackage{amsmath}\n\\begin{document}x\\end{document}\n"
    diff = new.replace(
        "\\begin{document}",
        "\\RequirePackage[normalem]{ulem}\n\\usepackage{changebar}\n\\begin{document}",
    )
    found = {"ulem.sty"}
    monkeypatch.setattr(tools, "kpsewhich", lambda f: [f] if f in found else [])
    monkeypatch.setattr(env_setup, "resolve_dependencies", lambda names, console: names)
    installed: list[list[str]] = []
    monkeypatch.setattr(
        env_setup, "_archive_tools", lambda p, label: installed.append(p)
    )
    build_cli._ensure_markup_packages(diff, new, env_dir)
    assert installed == [["changebar"]]  # amsmath is the document's own; ulem is there
    found.add("changebar.sty")
    build_cli._ensure_markup_packages(diff, new, env_dir)
    assert installed == [["changebar"]]
