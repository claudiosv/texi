"""Helpers shared by texi's command modules: prompts, notes, --debug, project files."""

import functools
import getpass
import os
import shutil
import subprocess
import textwrap
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import inflect
import typer
from pydantic import ValidationError
from rich.markup import escape

from texi import (
    texenv,
    texscan,
)
from texi.config import (
    ProjectConfig,
    TexProjectConfig,
)
from texi.pyclack.core import Option, is_cancel
from texi.pyclack.prompts import confirm, note, select
from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    from rich.console import Console


@dataclass
class State:
    """Settings that commands change while they run, shared by every command module."""

    #: latexmk on PATH; updated when .texenv/ is activated.
    latexmk_path: str | None = field(default_factory=lambda: shutil.which("latexmk"))
    #: tex-fmt on PATH.
    texfmt_path: str | None = field(default_factory=lambda: shutil.which("tex-fmt"))
    #: ``[project] repository`` from texproject.toml, recorded in texi.lock.
    project_repository: str | None = None
    #: ``--debug``: echo every external command and its output.
    debug: bool = False


state = State()


def _set_debug(value: bool) -> None:
    # Only ever switches debug on: --debug may come before and after the command.
    state.debug = state.debug or value


# Accepted both before the command (`texi --debug sync`) and after it.
DebugOpt = Annotated[
    bool,
    typer.Option(
        "--debug",
        callback=_set_debug,
        is_eager=True,
        help="Show every external command texi runs, along with its output.",
    ),
]


def _debug_cmd(cmd: list[str], out: Console | None = None) -> None:
    if state.debug:
        (out or console).print(f"[dim]$ {escape(' '.join(map(str, cmd)))}[/dim]")


def _note(title: str, content: list[str]) -> None:
    """Pyclack note, with lines wrapped so the box fits the terminal."""
    width = max(20, console.width - 8)
    lines = [w for line in content for w in textwrap.wrap(line, width) or [""]]
    note(lines, title)


def _confirm(message: str, *, default: bool = False) -> bool:
    answer = confirm(message, initial_value=default)
    return not is_cancel(answer) and bool(answer)


def _select(
    message: str, choices: list[str], descriptions: dict[str, str] | None = None
) -> str | None:
    """Pick one of `choices`; `descriptions` are shown next to the names."""
    descriptions = descriptions or {}
    options = [
        Option(c, f"{c} - {descriptions[c]}" if descriptions.get(c) else c)
        for c in choices
    ]
    answer = select(message, options)
    return None if is_cancel(answer) else answer


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    """Run a command, echoing it and its stdout/stderr under --debug."""
    _debug_cmd(cmd)
    result = subprocess.run(
        cmd, capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL
    )
    if state.debug:
        console.print(
            "[dim]"
            + escape(
                f"exit {result.returncode}\n--- stdout ---\n{result.stdout}"
                f"--- stderr ---\n{result.stderr}"
            )
            + "[/dim]"
        )
    return result


def _peek_project() -> ProjectConfig | None:
    """The cwd's [project] table if texproject.toml is readable; None otherwise (no errors)."""
    path = Path.cwd() / "texproject.toml"
    try:
        return TexProjectConfig(
            **tomllib.loads(path.read_text(encoding="utf-8"))
        ).project
    except OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, ValidationError:
        return None


@functools.cache
def _inflect_engine() -> inflect.engine:
    return inflect.engine()


def load_project_config(config_path: Path) -> TexProjectConfig:
    """Loads, parses, and validates the texproject.toml file."""
    if not config_path.exists():
        console.print(
            f"[red]Error:[/red] Configuration file '{config_path.name}' not found."
        )
        raise typer.Exit(code=1)

    try:
        raw_data = tomllib.loads(config_path.read_text(encoding="utf-8"))
        return TexProjectConfig(**raw_data)
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        console.print(f"[red]TOML Parsing Error:[/red] {escape(str(e))}")
        raise typer.Exit(code=1) from e
    except ValidationError as e:
        console.print("[red]Configuration Validation Error:[/red]")
        console.print(e)
        raise typer.Exit(code=1) from e


_SKIP_DIR_NAMES = {"build", ".texenv"}


_SCAN_SUFFIXES = {".tex", ".cls", ".sty", ".bbx", ".cbx", ".def", ".ltx"}


_GRAMMAR_LABELS = {"latex": "LaTeX", "bibtex": "BibTeX"}


def _prefetch_grammar() -> None:
    """Fetch the LaTeX and BibTeX grammars once, from a command that needs the network anyway.

    Later scans (``texi build``'s hints, ``texi unused``) then work offline. Once
    all grammars are on disk, the downloaded archive and caches left by other
    pack versions are deleted.
    """
    failed: set[str] = set()
    if missing := texscan.missing_grammars():
        with console.status("") as status:
            for name in missing:
                status.update(f"Fetching the {_GRAMMAR_LABELS[name]} grammar (once)…")
                if not texscan.prefetch(name):
                    failed.add(name)
    if not failed:
        texscan.prune_old_versions()
        texscan.prune_bundles()
    if "bibtex" in failed:
        console.print(
            "[yellow]Could not fetch the BibTeX grammar; build errors from bibtex "
            "and biber get no .bib hints until it downloads.[/yellow]"
        )
    if "latex" in failed:
        console.print(
            "[yellow]Could not fetch the LaTeX grammar; falling back to a plainer "
            "source scan that also counts commented-out \\usepackage lines.[/yellow]"
        )


def _source_files(cwd: Path) -> list[Path]:
    """TeX source files under cwd, skipping build output, .texenv and dot-dirs."""
    return [
        f
        for f in cwd.rglob("*")
        if f.suffix in _SCAN_SUFFIXES
        and f.is_file()
        and not any(
            part in _SKIP_DIR_NAMES or part.startswith(".")
            for part in f.relative_to(cwd).parts[:-1]
        )
    ]


def _standalone(env_dir: Path) -> bool:
    """True if .texenv/ is a full TeX Live tree (copy/install) rather than a usertree.

    A usertree can have a bin/<arch> too (cloned binaries); it is marked
    `setting_usertree` in its tlpdb.
    """
    if texenv.is_usertree(env_dir):
        return False
    # a clone tree has texmf-local even before any binary package is in it
    return texenv.env_bin(env_dir) is not None or (env_dir / "texmf-local").is_dir()


def _tl_target() -> Path | None:
    """The TeX Live install root (e.g. /usr/local/texlive), or None if unwritable-check isn't needed.

    Returns None when the tree is already writable (or can't be found).
    """
    root = _run(["kpsewhich", "-var-value=TEXMFROOT"]).stdout.strip()
    if not root or os.access(Path(root) / "tlpkg", os.W_OK):
        return None
    return Path(root).parent  # so yearly upgrades keep working


def _chown_tl(target: Path) -> None:
    cmd = ["sudo", "chown", "-R", getpass.getuser(), str(target)]
    _debug_cmd(cmd)
    if subprocess.run(cmd, check=False).returncode != 0:
        console.print("[red]chown failed.[/red]")
        raise typer.Exit(code=1)


def _needs_sudo(what: str, *, yes: bool = False) -> bool:
    """Decide how to run a system TeX Live tool: True = prefix with sudo.

    Writable tree: no sudo. Otherwise offer a one-time chown (so TeX Live tools
    never need sudo again), falling back to sudo after a confirmation.
    """
    if (target := _tl_target()) is None:
        return False
    if not yes and _confirm(
        f"{target} is not writable, so `{what}` needs root. Run "
        f"`sudo chown -R {getpass.getuser()} {target}` so TeX Live tools run without sudo?",
        default=True,
    ):
        _chown_tl(target)
        return False
    if not (yes or _confirm(f"Run `sudo {what}` instead?", default=True)):
        raise typer.Exit(1)
    return True


def plural_word(word: str, n: int, plural: str | None = None) -> str:
    return word if n == 1 else (plural or word + "s")


def _pdf_path(config: TexProjectConfig) -> Path:
    """Where latexmk leaves the final PDF."""
    final_dir = config.build.out2_dir or config.build.out_dir
    return Path.cwd() / final_dir / f"{config.jobname}.pdf"
