"""texi doctor and the TeX Live maintenance commands: formats, updmap, mktexlsr, luaotfload."""

import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.markup import escape

from texi import (
    archive,
    lsr,
    texscan,
    tools,
)
from texi.cli_common import (
    _GRAMMAR_LABELS,
    _needs_sudo,
    _note,
    _prefetch_grammar,
    _standalone,
)
from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    pass


# Commands register here; texi.cli adds them to its own app.
app = typer.Typer()


@app.command(
    help="Check that the TeX tools texi runs are there and work, and that LaTeX's format loads.",
    rich_help_panel="TeX Live maintenance",
)
def doctor(
    engine: Annotated[
        str, typer.Option(help=f"Engine to check: {', '.join(tools.ENGINES)}.")
    ] = "pdflatex",
) -> None:
    """Check the tools, the format and biber; exit 1 if something texi needs is broken."""
    if engine not in tools.ENGINES:
        console.print(
            f"[red]Unknown engine {escape(engine)}; use one of "
            f"{', '.join(tools.ENGINES)}.[/red]"
        )
        raise typer.Exit(2)
    env_dir = Path.cwd() / ".texenv"
    if not env_dir.is_dir() and shutil.which("kpsewhich") is None:
        # Nothing to check: listing every tool as missing would only be noise.
        if (Path.cwd() / "texproject.toml").is_file():
            msg = (
                "No .texenv/ here yet. Run `texi sync` to install this project's "
                "TeX Live, then `texi doctor` again."
            )
        else:
            msg = (
                "No texi project here (no .texenv/) and no TeX Live on PATH, so "
                "there is nothing to check. Run `texi doctor` in a project folder, "
                "or `texi init` to start one."
            )
        console.print(f"[yellow]{msg}[/yellow]")
        raise typer.Exit(1)
    tree = env_dir if env_dir.is_dir() and _standalone(env_dir) else None
    usertree = env_dir.is_dir() and tree is None
    where = (
        "the standalone .texenv/"
        if tree
        else ".texenv/ over the system TeX Live"
        if usertree
        else "the system TeX Live"
    )
    with console.status("Checking tools…"):
        checks = tools.core_tools(
            engine, tree=tree, suffix="user" if usertree else "sys"
        )
    failed = _doctor_tools(checks, where, in_project=env_dir.is_dir())
    with console.status(f"Compiling a test document with {engine}…"):
        fmt = tools.check_format(engine)
    failed |= _doctor_format(engine, fmt)
    failed |= _doctor_biber(tree)
    _doctor_grammars()
    if failed:
        raise typer.Exit(1)


def _shown_path(path: str | None) -> str | None:
    """``path`` relative to the project (``.texenv/bin/...``) when it is inside it."""
    if path is None:
        return None
    try:
        return Path(path).relative_to(Path.cwd()).as_posix()
    except ValueError:
        return path


def _doctor_tools(
    checks: list[tools.ToolCheck], where: str, *, in_project: bool
) -> bool:
    """Print one line per tool; True if a required one is broken."""
    lines = []
    for c in checks:
        if c.ok:
            lines.append(
                f"✔ {c.name}: {_shown_path(c.path)} ({c.version or 'no version'})"
            )
        else:
            mark = "✖" if c.required else "⚠"
            lines.append(f"{mark} {c.name}: {c.problem}")
    _note(title=f"Tools in {where}", content=[escape(line) for line in lines])
    broken = [c for c in checks if c.required and not c.ok]
    if in_project and any(c.name == "latexmk" and not c.ok for c in checks):
        console.print("[dim]latexmk is installed by the next `texi build`.[/dim]")
    if broken and any("did not install" in (c.problem or "") for c in broken):
        console.print(
            "[yellow]Run `texi sync` to install the missing packages.[/yellow]"
        )
    return bool(broken)


def _doctor_format(engine: str, fmt: tools.FormatCheck) -> bool:
    """Print the format check; True if the test document failed."""
    _note(
        title=f"{engine} format",
        content=[
            escape(
                "formats: "
                + (", ".join(map(str, map(_shown_path, fmt.formats))) or "none found")
            ),
            escape(f"expl3.sty: {_shown_path(fmt.expl3) or 'not found'}"),
            "test document: ok" if fmt.problem is None else "test document: failed",
        ],
    )
    if len(fmt.formats) > 1:
        console.print(
            "[yellow]Several formats found; a stale user format may shadow the "
            "system one. Run `texi formats --user`.[/yellow]"
        )
    if fmt.problem is None:
        return False
    console.print(f"[red]✖ {escape(fmt.problem)}[/red]")
    if "Mismatched LaTeX support files" in fmt.problem or "format" in fmt.problem:
        console.print("[yellow]Rebuild the formats with `texi formats`.[/yellow]")
    return True


def _doctor_grammars() -> None:
    """Report the tree-sitter grammars, fetching missing ones.

    Never fails doctor: without a grammar, scans fall back to a regular
    expression and build errors from bibtex and biber get no .bib hints.
    """
    _prefetch_grammar()
    _note(
        title="Source grammars",
        content=[
            f"{_GRAMMAR_LABELS[n]}: "
            + ("cached" if texscan.is_cached(n) else "not available")
            for n in texscan.GRAMMARS
        ]
        + [escape(f"cache: {texscan.cache_dir()}")],
    )


def _doctor_biber(tree: Path | None) -> bool:
    """Report biber and biblatex; True if biblatex is installed and biber is broken."""
    with console.status("Running biber --version…"):
        check = tools.check_biber(tree)
    _note(
        title="biber",
        content=[
            escape(f"which biber: {_shown_path(check.path) or 'not found'}"),
            escape(f"biber version: {check.version or '-'}"),
            escape(f"biblatex version: {check.biblatex or 'not installed'}"),
        ],
    )
    if check.problem is None or check.biblatex is None:
        return False  # without biblatex nothing needs biber
    if check.path is None:
        console.print(
            "[yellow]biber not found; documents that use biblatex with its "
            "default backend cannot build. Run `texi add biber`.[/yellow]"
        )
        return False  # bibtex backend documents still build
    console.print(
        f"[red]✖ {escape(check.problem)}; documents that use biblatex with "
        "biber will not build.[/red]"
    )
    return True


@app.command(
    help="Rebuild LaTeX format files (fmtutil). Offers to fix TeX Live permissions if sudo would be needed.",
    rich_help_panel="TeX Live maintenance",
)
def formats(
    user: bool = typer.Option(
        False, "--user", help="Rebuild user formats (fmtutil-user)."
    ),
    missing: bool = typer.Option(
        False, "--missing", help="Only build formats that don't exist yet."
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Don't ask; use sudo if the TeX Live tree isn't writable.",
    ),
) -> None:
    """Rebuild LaTeX formats (system via sudo by default)."""
    flag = "--missing" if missing else "--all"
    sudo = False if user else _needs_sudo(f"fmtutil-sys {flag}", yes=yes)
    try:
        console.print(
            escape(
                tools.fmtutil_user(flag) if user else tools.fmtutil_sys(flag, sudo=sudo)
            )
        )
    except tools.ToolError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
        raise typer.Exit(1) from e


@app.command(
    help="Rebuild font maps (updmap). Run this after installing fonts.",
    rich_help_panel="TeX Live maintenance",
)
def updmap(
    user: bool = typer.Option(
        False, "--user", help="Regenerate user font maps (updmap-user)."
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Don't ask; use sudo if the TeX Live tree isn't writable.",
    ),
) -> None:
    """Regenerate font maps (system via sudo by default); run after installing fonts."""
    sudo = False if user else _needs_sudo("updmap-sys", yes=yes)
    try:
        console.print(
            escape(tools.updmap_user() if user else tools.updmap_sys(sudo=sudo))
        )
    except tools.ToolError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
        raise typer.Exit(1) from e


@app.command(
    help="Rebuild TeX's file-name databases (ls-R) of .texenv/, or of the given directories.",
    rich_help_panel="TeX Live maintenance",
)
def mktexlsr(
    dirs: Annotated[
        list[Path] | None,
        typer.Argument(help="Directories to index. Default: the trees of .texenv/."),
    ] = None,
) -> None:
    """Write ls-R files with texi's own implementation (no mktexlsr program)."""
    env_dir = Path.cwd() / ".texenv"
    targets = dirs or archive.mktexlsr_targets(env_dir, standalone=_standalone(env_dir))
    if not any(t.is_dir() for t in targets):
        console.print("[red]Nothing to index. Run `texi sync` first.[/red]")
        raise typer.Exit(code=1)
    try:
        for path in lsr.write_all(targets):
            console.print(f"[green]✔[/green] {escape(str(path))}")
    except lsr.LsrError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
        raise typer.Exit(code=1) from e


@app.command(
    help="Rebuild the LuaTeX font database, e.g. when lualatex can't find a font.",
    rich_help_panel="TeX Live maintenance",
)
def luaotfload(
    force: bool = typer.Option(
        False, "--force", help="Rebuild the whole database (--update --force)."
    ),
) -> None:
    """Rebuild the LuaTeX font name database (luaotfload-tool --update)."""
    try:
        console.print(
            escape(
                tools.luaotfload_update("--update", "--force")
                if force
                else tools.luaotfload_update()
            )
        )
    except tools.ToolError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
        raise typer.Exit(1) from e
