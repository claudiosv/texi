"""The texi command: assembles the command modules into one Typer app.

Each group of commands lives in its own module and registers on a Typer app
there; this module adds them to ``app`` and sorts them for ``texi --help``.
"""

from pathlib import Path

import typer

from texi import build_cli, env_setup, maintenance_cli, project_cli
from texi.cli_common import DebugOpt
from texi.pdf_fonts_cli import pdf_fonts_app
from texi.tlpdb_cli import cache_app

app = typer.Typer(
    help=(
        "[bold]texi[/bold]: a workspace manager for LaTeX projects.\n\n"
        "Each project gets its own TeX packages in [cyan].texenv/[/cyan], so builds "
        "are reproducible and your system TeX Live stays clean. "
        "Everything is configured in [cyan]texproject.toml[/cyan]."
    ),
    epilog=(
        "[bold]Quick start:[/bold]  texi init  →  texi sync  →  texi build\n"
        "Run [cyan]texi COMMAND --help[/cyan] for details on a command."
    ),
    rich_markup_mode="rich",
    no_args_is_help=True,
    add_completion=True,
)


@app.callback()
def main(_debug: DebugOpt = False) -> None:
    """LaTeX project workspace manager."""
    env_setup._activate_env(Path.cwd() / ".texenv")


# init, scan, sync, add, install, search, info, outdated, list, tree, unused, activate.
app.registered_commands.extend(project_cli.app.registered_commands)
# build, fmt, export, clean, preview, diff, git-diff, build-tree.
app.registered_commands.extend(build_cli.app.registered_commands)
# doctor, formats, updmap, mktexlsr, luaotfload.
app.registered_commands.extend(maintenance_cli.app.registered_commands)

#: Order of commands within each help panel; others follow in registration order.
_ORDER = [
    "init",
    "add",
    "install",
    "sync",
    "outdated",
    "scan",
    "info",
    "build",
    "clean",
    "preview",
    "fmt",
    "export",
    "unused",
    "list_packages",
    "tree",
    "build_tree",
    "activate",
    "doctor",
    "formats",
    "updmap",
    "mktexlsr",
    "luaotfload",
]


def _order(command: typer.models.CommandInfo) -> int:
    name = getattr(command.callback, "__name__", "")
    return _ORDER.index(name) if name in _ORDER else len(_ORDER)


app.registered_commands.sort(key=_order)
app.add_typer(pdf_fonts_app, name="pdf-fonts", rich_help_panel="Build")
app.add_typer(cache_app, name="cache", rich_help_panel="Cache")


if __name__ == "__main__":
    app()
