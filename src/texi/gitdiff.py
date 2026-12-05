"""Git plumbing for `texi git-diff`: locate the repository and export revisions."""

import io
import os
import shutil
import subprocess
import tarfile
from dataclasses import dataclass
from pathlib import Path

WORKTREE = "--"
"""Revision name for the working tree, as in `git latexdiff OLD --`."""


class GitError(Exception):
    """A git command failed or its input was unusable."""


@dataclass(frozen=True)
class Revisions:
    old: str
    new: str  # a revision, or WORKTREE
    latexdiff_args: list[str]


def parse_args(args: list[str], *, dashdash: bool) -> Revisions:
    """Split the command's free arguments into revisions and latexdiff options.

    `args` are the arguments the CLI didn't recognise, in order (the parser has
    already removed a `--`); `dashdash` says whether one was given. Following
    git-latexdiff: `OLD` diffs against HEAD, `OLD --` or `-- OLD` against the
    working tree, `OLD NEW` against NEW. Arguments starting with `-` go to
    latexdiff.
    """
    options = [a for a in args if a.startswith("-")]
    revs = [a for a in args if not a.startswith("-")]
    match revs, dashdash:
        case [old], False:
            return Revisions(old, "HEAD", options)
        case [old], True:
            return Revisions(old, WORKTREE, options)
        case [old, new], False:
            return Revisions(old, new, options)
    raise GitError(
        "expected OLD [NEW], OLD -- or -- OLD; got "
        + (" ".join(revs) if revs else "no revision")
        + (" with --" if dashdash else "")
    )


def _git(
    args: list[str], cwd: Path, *, text: bool = True
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    # set by git aliases and hooks; they would point git at another tree
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(name, None)
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=text,
            check=False,
        )
    except FileNotFoundError as e:
        raise GitError("git not found") from e
    if result.returncode != 0:
        stderr = result.stderr if text else result.stderr.decode(errors="replace")
        raise GitError(stderr.strip() or f"git {args[0]} failed")
    return result


def repo_info(cwd: Path) -> tuple[Path, str]:
    """(repository root, path of `cwd` inside it with a trailing `/`, or "")."""
    try:
        out = _git(["rev-parse", "--show-toplevel", "--show-prefix"], cwd).stdout
    except GitError as e:
        raise GitError(f"not inside a git repository ({e})") from e
    top, prefix = [*out.splitlines(), "", ""][:2]
    return Path(top), prefix


def resolve(rev: str, cwd: Path) -> str:
    """Commit id of `rev`."""
    try:
        return _git(
            [
                "rev-parse",
                "--verify",
                "--quiet",
                "--end-of-options",
                f"{rev}^{{commit}}",
            ],
            cwd,
        ).stdout.strip()
    except GitError as e:
        raise GitError(f"unknown revision: {rev}") from e


def export_rev(sha: str, prefix: str, dest: Path, top: Path) -> None:
    """Write the files of commit `sha` under `prefix` to `dest`, keeping their repository paths.

    Uses `git archive`, so neither the index nor the working tree is touched.
    Symlinks and paths that would leave `dest` are rejected. `top` is the
    repository root: run from a subdirectory, git archive would drop the prefix.
    """
    spec = f":/{prefix}" if prefix else ":/"
    tar = _git(["archive", "--format=tar", sha, "--", spec], top, text=False).stdout
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
        try:
            archive.extractall(dest, filter=_no_links)  # noqa: S202 (filtered)
        except tarfile.FilterError as e:
            raise GitError(f"refusing to export {sha[:12]}: {e}") from e


def _no_links(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo:
    """tarfile's `data` filter, also refusing symlinks and hard links."""
    if member.issym() or member.islnk():
        raise tarfile.FilterError(f"{member.name} is a link")
    return tarfile.data_filter(member, path)


def export_worktree(prefix: str, dest: Path, top: Path) -> None:
    """Copy the tracked and untracked, non-ignored files under `prefix` to `dest`.

    Files deleted from the working tree are skipped; symlinks are refused.
    """
    out = _git(
        [
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            f":/{prefix}",
        ],
        top,
    ).stdout
    for name in dict.fromkeys(out.split("\0")):
        if not name:
            continue
        src = top / name
        if src.is_symlink():
            raise GitError(f"refusing to export {name}: it is a symlink")
        if not src.is_file():  # deleted, or a submodule
            continue
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
