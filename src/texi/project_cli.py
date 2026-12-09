"""The Project commands: init, scan, sync, add, install, search, info, outdated, list, tree, unused, activate."""

import os
import re
import shlex
import sqlite3
import sys
import tomllib
from collections.abc import Iterable
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from pydantic import ValidationError
from rich.markup import escape
from rich.table import Table
from rich.tree import Tree

from texi import (
    archive,
    deptree,
    env_setup,
    latexmk_files,
    texenv,
    texfmt,
    texscan,
    tlactions,
)
from texi import tlpdb as tlpdb_mod
from texi import unused as unused_mod
from texi.cli_common import (
    DebugOpt,
    _confirm,
    _inflect_engine,
    _note,
    _prefetch_grammar,
    _select,
    _source_files,
    _standalone,
    load_project_config,
    state,
)
from texi.config import (
    ProjectConfig,
    TexProjectConfig,
)
from texi.pyclack.core import ShimmerProgress
from texi.pyclack.prompts import intro, outro
from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    from rich.console import Console


def extract_packages_from_tex(cwd: Path, files: list[Path] | None = None) -> list[str]:
    r"""Scan tex/cls/sty/... files for package and class names, minus ones the project ships itself."""
    packages: set[str] = set()
    files = _source_files(cwd) if files is None else files

    for tex_file in files:
        try:
            src = tex_file.read_bytes()
        except OSError:
            continue
        packages |= texscan.loaded_names(src)

    local = {f.stem for f in files if f.suffix in {".sty", ".cls"}}
    return sorted(packages - local)


def babel_options(files: list[Path]) -> list[str]:
    r"""Options that may name babel languages, if any source loads babel.

    Those of ``\usepackage[..]{babel}`` and, because babel reads global options
    as languages too, of ``\documentclass[..]``. Every option word is returned
    (``main=german`` gives ``german``), noise like ``12pt`` included;
    :func:`language_packages` keeps the ones that name a language.
    """
    babel = False
    package: list[str] = []
    classes: list[str] = []
    for tex_file in files:
        try:
            src = tex_file.read_bytes()
        except OSError:
            continue
        for inc in texscan.includes(src):
            if inc.kind == "class":
                classes += inc.options
            elif "babel" in inc.names:
                babel = True
                package += inc.options
    return sorted(dict.fromkeys(package + classes)) if babel else []


def language_packages(db: tlpdb_mod.Tlpdb, options: Iterable[str]) -> list[str]:
    """TeX Live ``babel-<lang>`` and ``hyphen-<lang>`` packages for babel ``options``.

    An option names a language when a ``babel-*`` package ships ``<option>.ldf``
    (``ngerman`` gives babel-german, ``american`` babel-english); otherwise
    ``babel-<option>`` is tried. Only packages the index knows are returned, so
    options like ``draft`` or ``a4paper`` drop out.
    """
    opts = list(dict.fromkeys(options))
    try:
        by_file = db.packages_for_files([f"{o}.ldf" for o in opts], section="runfiles")
    except sqlite3.Error:
        by_file = {}
    found: dict[str, None] = {}
    for opt in opts:
        pkgs = [p for p in by_file.get(f"{opt}.ldf", []) if p.startswith("babel-")]
        if not pkgs and db.has(f"babel-{opt.lower()}"):
            pkgs = [f"babel-{opt.lower()}"]
        for pkg in pkgs:
            found[pkg] = None
            hyphen = "hyphen-" + pkg.removeprefix("babel-")
            if db.has(hyphen):
                found[hyphen] = None
    return sorted(found)


def inferred_language_packages(files: list[Path], console: Console) -> list[str]:
    """Language packages the sources' babel options call for (none without an index)."""
    options = babel_options(files)
    db = env_setup._resolver_tlpdb(console) if options else None
    return language_packages(db, options) if db is not None else []


def discover_main_files(cwd: Path, files: list[Path]) -> list[Path]:
    r"""Find .tex entry points declaring ``\documentclass``, relative to cwd."""
    found = []
    for path in files:
        if path.suffix != ".tex":
            continue
        try:
            if texscan.has_documentclass(path.read_bytes()):
                found.append(path.relative_to(cwd))
        except OSError:
            continue
    return sorted(found)


# Commands register here; texi.cli adds them to its own app.
app = typer.Typer()


@app.command(
    help="List the packages your source files use, and flag any missing from texproject.toml.",
    rich_help_panel="Project",
)
def scan(
    resolve: bool = typer.Option(
        True, "--resolve/--no-resolve", help="Resolve names to TeX Live packages."
    ),
    _debug: DebugOpt = False,
) -> None:
    """List packages and classes used by tex/cls/sty files in the current directory."""
    intro("texi scan")
    files = _source_files(Path.cwd())
    packages = extract_packages_from_tex(Path.cwd(), files)
    _note(
        title=f"{len(packages)} package(s) across {len(files)} source file(s)",
        content=[escape(", ".join(packages)) or "(none)"],
    )
    if resolve and packages:
        with ShimmerProgress(console) as prog:
            deps = env_setup.resolve_dependencies(
                packages,
                console,
                lambda done, total: prog.on_progress(
                    "Resolving to TeX Live packages", done, total
                ),
            )
        deps = sorted({*deps, *inferred_language_packages(files, console)})
        _note(title="TeX Live packages", content=[escape(", ".join(deps))])
        config_path = Path.cwd() / "texproject.toml"
        if config_path.exists():
            declared = set(load_project_config(config_path).dependencies)
            missing = sorted(set(deps) - declared)
            if missing:
                _note(
                    title=f"{len(missing)} possibly missing from texproject.toml",
                    content=[
                        escape(", ".join(missing)),
                        (
                            "Packages covered by a collection (e.g. collection-latex) "
                            "may be fine already."
                        ),
                        escape(f"Add with: texi add {' '.join(missing)}"),
                    ],
                )
            else:
                console.print(
                    "[green]✔ All used packages are in texproject.toml[/green]"
                )
    outro("[green]✔ Scan complete[/green]")


@app.command(
    help="Create a texproject.toml for this project, filling in packages found in your .tex files.",
    rich_help_panel="Project",
)
def init(
    force: bool = typer.Option(
        False, "--force", help="Replace an existing texproject.toml."
    ),
    _debug: DebugOpt = False,
) -> None:
    """Creates a texproject.toml, scanning any .tex files for package dependencies."""
    intro("texi init")
    _prefetch_grammar()
    cwd = Path.cwd()
    config_path = cwd / "texproject.toml"

    if config_path.exists() and not force:
        if not (
            sys.stdin.isatty()
            and _confirm(f"'{config_path.name}' already exists. Overwrite?")
        ):
            console.print(
                f"[red]Error:[/red] '{config_path.name}' already exists. Use --force to overwrite."
            )
            raise typer.Exit(code=1)

    tex_files = _source_files(cwd)
    main_files = discover_main_files(cwd, tex_files)
    src_dir = "src"
    targets = ["main.tex"]
    if main_files:
        if not all(p.is_relative_to("src") for p in main_files):
            src_dir = "."
        targets = [p.relative_to(src_dir).as_posix() for p in main_files]
        console.print(
            f"Found main TeX file(s): {escape(', '.join(map(str, main_files)))}"
        )
    else:
        console.print("[dim]No \\documentclass found; using src/main.tex.[/dim]")
    packages = extract_packages_from_tex(cwd, tex_files)

    if packages:
        console.print(
            f"Found {len(packages)} package(s) across {len(tex_files)} source file(s)"
        )
        with ShimmerProgress(console) as prog:
            dependencies = env_setup.resolve_dependencies(
                packages,
                console,
                lambda done, total: prog.on_progress(
                    "Resolving to TeX Live packages", done, total
                ),
            )
        dependencies = sorted({
            *dependencies,
            *inferred_language_packages(tex_files, console),
        })
    else:
        dependencies = []
        if tex_files:
            console.print(
                "[dim]No \\usepackage/\\RequirePackage found in .tex files.[/dim]"
            )
        else:
            console.print("[dim]No .tex files found.[/dim]")

    try:
        config = TexProjectConfig(
            project=ProjectConfig(
                name=cwd.name,
                dependencies=dependencies,
                src_dir=src_dir,
                targets=targets,
            )
        )
    except ValidationError as e:
        console.print("[red]Configuration Validation Error:[/red]")
        console.print(e)
        raise typer.Exit(code=1) from e

    lines = [
        "[project]",
        f"name = {env_setup._toml_str(str(config.name))}",
        f"src_dir = {env_setup._toml_str(config.src_dir)}",
        f"targets = [{', '.join(map(env_setup._toml_str, config.project.targets))}]",
        "",
        "dependencies = [",
    ]
    lines += [f"  {env_setup._toml_str(dep)}," for dep in config.dependencies]
    lines.append("]")
    lines.append("")
    config_path.write_text("\n".join(lines), encoding="utf-8")
    _create_env(config.project.repository)

    outro(
        f"[green]✔ Created {config_path.name} with {len(dependencies)} dependencies.[/green]"
    )


LOCK_NAME = "texi.lock"


def _clone_env_tree(repository: str | None) -> None:
    """Build a standalone .texenv/ from the archive store (no install-tl, no system TeX Live)."""
    env_dir = Path.cwd() / ".texenv"
    repo, _ = tlpdb_mod.resolve_repository(repository, None)
    console.print(
        "[blue]Cloning TeX Live into .texenv/ from the archive store...[/blue]"
    )
    texenv.init_clone(env_dir, repo)
    with ShimmerProgress(console) as prog:
        result = env_setup._archive_install(
            prog,
            repository,
            env_dir,
            standalone=True,
            roots=texenv.CLONE_ROOTS,
            update=False,
            infrastructure=True,
        )
    env_setup._report_failed(
        result, "packages"
    )  # exits 1; the next `texi sync` resumes
    env_setup._install_tex_fmt(env_dir, update=False)
    (env_dir / texenv.CLONE_DONE).write_text("ok\n", encoding="utf-8")
    env_setup._activate_env(env_dir)
    console.print("[green]✔ Created .texenv/[/green]")


def _create_env(repository: str | None = None) -> None:
    """Create the standalone .texenv/ from the archive store (no-op if it exists)."""
    env_dir = Path.cwd() / ".texenv"
    if texenv.is_usertree(env_dir):
        return  # an existing usertree stays one; delete .texenv/ to rebuild it
    if (env_dir / texenv.CLONE_DONE).exists():
        return
    _clone_env_tree(repository)  # new, or an earlier run did not finish


def _texlive_year(env_dir: Path) -> str | None:
    """Release year of the TeX Live in use: from the env's own tlpdb, else the system's."""
    own = env_dir / "tlpkg" / "texlive.tlpdb"
    if _standalone(env_dir) and own.is_file():
        return tlpdb_mod.read_system_tlpdb(own).release
    info = tlpdb_mod.load_local_installed()
    return info.release if info else None


def _apply_project(config: TexProjectConfig) -> None:
    """Apply [project] repository / texlive: the repository for texi.lock and a year sanity check."""
    state.project_repository = config.project.repository
    if config.project.texlive and (year := _texlive_year(Path.cwd() / ".texenv")):
        if year != config.project.texlive:
            console.print(
                f"[yellow]Warning: texproject.toml expects TeX Live "
                f"{config.project.texlive}, but {year} is installed.[/yellow]"
            )


def _package_revisions(env_dir: Path, names: list[str]) -> dict[str, int]:
    """Installed revision of each package: from .texenv's tlpdb, else the system tlpdb."""
    revs: dict[str, int] = {}
    tlpdb = env_dir / "tlpkg" / "texlive.tlpdb"
    if tlpdb.exists():
        name = None
        text = tlpdb.read_text(encoding="utf-8", errors="replace")
        for line in text.split(
            "\n"
        ):  # not splitlines(): U+2028 in a longdesc must not start a new line
            if line.startswith("name "):
                name = line[5:].strip()
            elif line.startswith("revision ") and name in names:
                if (rev := tlpdb_mod.parse_int(line[9:].strip())) is not None:
                    revs[name] = rev
    rest = [n for n in names if n not in revs]
    if rest:
        info = tlpdb_mod.load_local_installed()
        if info:
            revs |= {n: info.revisions[n] for n in rest if n in info.revisions}
    return revs


def _read_lock(path: Path) -> dict[str, int]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError, RecursionError:  # ValueError: bad UTF-8 or TOML
        return {}
    packages = data.get("packages")
    if not isinstance(packages, dict):
        return {}
    return {name: rev for name, rev in packages.items() if type(rev) is int}


def _write_lock(path: Path, revs: dict[str, int]) -> None:
    """Write texi.lock at `path`."""
    year = _texlive_year(path.parent / ".texenv")
    lines = [
        "# Generated by `texi sync`. Commit this file to record resolved package revisions.",
        f'texlive = "{year}"' if year else "",
    ]
    if state.project_repository:
        lines.append(f"repository = {env_setup._toml_str(state.project_repository)}")
    lines += ["", "[packages]"]
    for name, rev in sorted(revs.items()):
        key = (
            name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else env_setup._toml_str(name)
        )
        lines.append(f"{key} = {rev}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _update_lock(cwd: Path, installed: set[str], keep: list[str]) -> None:
    """Record installed revisions in texi.lock and report what changed since last time."""
    path = cwd / LOCK_NAME
    old = _read_lock(path)
    new = {n: r for n, r in old.items() if n in keep}
    new |= _package_revisions(cwd / ".texenv", sorted(installed))
    _write_lock(path, new)
    changes = [
        f"{n}: r{old[n]} → r{r}"
        for n, r in sorted(new.items())
        if n in old and old[n] != r
    ] + [f"{n}: new (r{r})" for n, r in sorted(new.items()) if n not in old and old]
    if changes:
        _note(title=f"{LOCK_NAME} changes", content=[escape(c) for c in changes])
    console.print(f"[dim]Wrote {LOCK_NAME} ({len(new)} packages)[/dim]")


@app.command(
    help="Install and update every package listed in texproject.toml into the project's own .texenv/.",
    rich_help_panel="Project",
)
def sync(
    no_upgrade: bool = typer.Option(
        False,
        "--no-upgrade",
        help="Install only: don't fetch a newer package index or update installed packages.",
    ),
    _debug: DebugOpt = False,
) -> None:
    r"""Creates a local texmf tree and installs project dependencies.
    fieldname "\t" value
    ...
    "end-of-header"
    pkgname status localrev serverrev size runtime esttot
    ...
    "end-of-updates"
    other output from post actions, not in machine readable form
    The header section currently has two fields: location-url (the repository source from which updates are being drawn), and total-bytes (the total number of bytes to be downloaded).

    The localrev and serverrev fields for each package are the revision numbers in the local installation and server repository, respectively. The size field is the number of bytes to be downloaded, i.e., the size of the compressed tar file for a network installation, not the unpacked size. The runtime and esttot fields are only present for updated and auto-install packages, and contain the currently passed time since start of installation/updates and the estimated total time.


    --command-logfile file
    --package-logfile file
    """
    intro("texi sync")
    config = load_project_config(Path.cwd() / "texproject.toml")
    _apply_project(config)
    _prefetch_grammar()
    if not no_upgrade:
        env_setup._resolver_tlpdb(
            console, refresh=True
        )  # latest index: changed packages get updated
    _sync(config.dependencies, no_upgrade=no_upgrade)


def _sync_archive(
    project: ProjectConfig,
    packages: list[str],
    *,
    no_upgrade: bool,
    keep: list[str] | None,
) -> None:
    """`texi sync`: nothing is written outside .texenv/."""
    env_dir = Path.cwd() / ".texenv"
    standalone = _standalone(env_dir)
    plural = _inflect_engine().plural
    if not packages:
        console.print(
            "[yellow]No dependencies found in texproject.toml; checking installed package actions.[/yellow]"
        )
        tlactions.run(
            env_dir,
            standalone=standalone,
            batch=tlactions.Batch(),
            arch=env_setup._target_arch(env_dir),
            notice=lambda message: console.print(f"[yellow]{escape(message)}[/yellow]"),
        )
        return
    env_setup._ensure_latexmk()
    n = len(packages)
    console.print(
        f"[blue]Syncing {n} {plural('package', n)}:[/blue]\n"
        f"[dim]{', '.join(sorted(packages))}[/dim]"
    )
    with ShimmerProgress(console) as prog:
        result = env_setup._archive_install(
            prog,
            project.repository,
            env_dir,
            standalone=standalone,
            roots=packages,
            update=not no_upgrade,
        )
    if result.present:
        console.print(
            f"[green]✔ Skipping {len(result.present)} already installed "
            f"{plural('package', len(result.present))}[/green]"
        )
    roots = set(packages)
    for name in sorted(n for n in result.missing if n in roots):
        console.print(
            f"[yellow]Warning: Package '{escape(name)}' is not available in the "
            "current TeX Live repository.[/yellow]"
        )
    env_setup._report_failed(result, "packages")
    env_setup._activate_env(env_dir)  # arch binaries cloned into bin/<arch>
    if standalone or _standalone(env_dir):
        env_setup._install_tex_fmt(env_dir, update=not no_upgrade)
    # font maps and formats are handled by archive.install_packages (tlactions)
    synced = roots - set(result.missing)
    _update_lock(Path.cwd(), synced, keep if keep is not None else packages)
    _note(
        title=f"Synced {len(synced)} {plural('dependency', len(synced))} into .texenv/",
        content=[escape(", ".join(sorted(synced)))],
    )
    outro("[green]✔ Sync complete[/green]")


def _sync(
    packages: list[str], *, no_upgrade: bool, keep: list[str] | None = None
) -> None:
    """Install `packages` into .texenv/ (and update them unless no_upgrade)."""
    project = load_project_config(Path.cwd() / "texproject.toml").project
    _create_env(project.repository)
    _sync_archive(project, packages, no_upgrade=no_upgrade, keep=keep)


def _short_descriptions(names: list[str]) -> dict[str, str]:
    """Package name -> short description from the index. Unknown names are left out."""
    if not names:
        return {}
    db = env_setup._resolver_tlpdb(console)
    return db.shortdesc(names) if db is not None else {}


def _tl_package_exists(name: str) -> bool:
    """True if `name` is a TeX Live package in the index."""
    db = env_setup._resolver_tlpdb(console)
    return db is not None and db.has(name)


def _lookup_packages(names: list[str]) -> dict[str, list[str] | None]:
    """Map each name to None if it's a TeX Live package, else the packages providing a file by that name."""
    found: dict[str, list[str] | None] = {}
    with ShimmerProgress(console) as prog:
        prog.on_progress("Checking package index", 0, len(names))
        for i, name in enumerate(names, 1):
            if _tl_package_exists(name):
                found[name] = None
            else:
                prog.on_progress(f"Searching for {name}", i - 1, len(names))
                found[name] = env_setup.find_bundle_for_sty(
                    name, console, exts=(".sty", ".cls", ".tex")
                )
            prog.on_progress("Checking package index", i, len(names))
    return found


def _choose_package(name: str, candidates: list[str]) -> str | None:
    """Ask which package to use for a name that isn't a TeX Live package.

    e.g. `binhex` is a file shipped inside the `kastrup` package.
    """
    console.print(f"[yellow]'{escape(name)}' is not a TeX Live package.[/yellow]")
    if not candidates:
        console.print(f"[red]No package provides {escape(name)}; skipping.[/red]")
        return None
    if not sys.stdin.isatty():
        console.print(
            f"[red]Provided by {', '.join(candidates)}; "
            "rerun with one of those names.[/red]"
        )
        return None
    if len(candidates) == 1:
        pkg = candidates[0]
        desc = _short_descriptions([pkg]).get(pkg)
        shown = f"'{pkg}' ({desc})" if desc else f"'{pkg}'"
        ok = _confirm(
            f"'{name}' is provided by {shown}. Add '{pkg}' instead?", default=True
        )
        return pkg if ok else None
    return _select(
        f"{name} is provided by several packages. Which one?",
        candidates,
        _short_descriptions(candidates),
    )


# A TOML comment or string: the places where "[", "]" and key names mean nothing.
_TOML_OPAQUE = re.compile(
    r'#[^\n]*|"""(?:\\.|[^\\])*?"""(?!")|\'\'\'.*?\'\'\'(?!\')'
    r'|"(?:\\.|[^"\\\n])*"|\'[^\'\n]*\'',
    re.DOTALL,
)


def _toml_code(text: str) -> str:
    """`text` with comments blanked and strings filled in, character for character."""
    return _TOML_OPAQUE.sub(
        lambda m: (" " if m[0].startswith("#") else "s") * len(m[0]), text
    )


def _closing_bracket(code: str, start: int) -> int:
    """Offset of the "]" closing the array whose contents begin at `start`."""
    depth = 1
    for m in re.compile(r"[\[\]]").finditer(code, start):
        depth += 1 if m[0] == "[" else -1
        if not depth:
            return m.start()
    msg = "unclosed array"
    raise ValueError(msg)


def _add_to_toml(path: Path, new: list[str]) -> None:
    """Append packages to the `dependencies` array, preserving the rest of the file."""
    text = path.read_text(encoding="utf-8")
    expected = tomllib.loads(text)
    project = expected.setdefault("project", {})
    project["dependencies"] = [*project.get("dependencies", []), *new]
    code = _toml_code(text)
    entries = "".join(f"  {env_setup._toml_str(p)},\n" for p in new)
    if m := re.search(
        r"^[ \t]*(?:project[ \t]*\.[ \t]*)?dependencies[ \t]*=[ \t]*\[",
        code,
        re.MULTILINE,
    ):
        start, end = m.end(), _closing_bracket(code, m.end())
        body = text[start:end]
        # the comma goes after the last item, which a comment may follow
        last = len(code[start:end].rstrip())
        if last and body[last - 1] != ",":
            body = body[:last] + "," + body[last:]
        text = text[:start] + body.rstrip() + "\n" + entries + text[end:]
    else:  # top-level keys must precede any [table]
        block = f"dependencies = [\n{entries}]\n"
        if h := re.search(r"^[ \t]*\[[ \t]*project[ \t]*\][^\n]*", code, re.MULTILINE):
            text = text[: h.end()] + "\n" + block + text[h.end() + 1 :]
        elif re.search(r"^[ \t]*project[ \t]*\.", code, re.MULTILINE):  # dotted keys
            text = f"project.{block}" + text
        else:
            text = f"[project]\n{block}\n" + text
    try:
        edited = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        edited = None
    if edited != expected:  # a layout not handled above: leave the file alone
        console.print(
            f"[red]Error:[/red] cannot edit {path.name}; add "
            f"{escape(', '.join(new))} to \\[project] dependencies by hand."
        )
        raise typer.Exit(code=1)
    path.write_text(text, encoding="utf-8")


def _resolve_names(names: list[str], verb: str) -> list[str]:
    """Resolve file-like names (binhex) to TeX Live packages, asking when ambiguous; exits 1 if none."""
    lookup = _lookup_packages(list(dict.fromkeys(names)))
    resolved = [n if c is None else _choose_package(n, c) for n, c in lookup.items()]
    packages = list(dict.fromkeys(r for r in resolved if r))
    if not packages:
        outro(f"[red]Nothing to {verb}.[/red]")
        raise typer.Exit(code=1)
    return packages


@app.command(
    help="Add packages to texproject.toml and install them. File names like binhex are resolved to their package.",
    rich_help_panel="Project",
)
def add(
    packages: Annotated[
        list[str], typer.Argument(help="Package names to add, e.g. acmart or biblatex.")
    ],
    sync_all: bool = typer.Option(
        False,
        "--sync",
        help="Afterwards, install and update all dependencies, as `texi sync` does.",
    ),
    _debug: DebugOpt = False,
) -> None:
    """Add packages to texproject.toml and install them into .texenv/."""
    intro("texi add")
    config_path = Path.cwd() / "texproject.toml"
    config = load_project_config(config_path)
    _apply_project(config)
    packages = _resolve_names(packages, "add")
    new = [p for p in packages if p not in config.dependencies]
    if new:
        _add_to_toml(config_path, new)
        console.print(f"[green]✔ Added to {config_path.name}:[/green] {', '.join(new)}")
    else:
        console.print("[dim]Already in dependencies.[/dim]")
    if sync_all:
        _sync([*config.dependencies, *new], no_upgrade=False)
    else:
        _sync(
            list(dict.fromkeys(packages)),
            no_upgrade=True,
            keep=[*config.dependencies, *new],
        )


@app.command(
    name="search",
    help="Show which TeX Live package `texi add` would pick for each name (a package name, or a file like binhex), without installing.",
    rich_help_panel="Project",
)
def search_packages(
    names: Annotated[
        list[str], typer.Argument(help="Package or file names, e.g. acmart or binhex.")
    ],
    _debug: DebugOpt = False,
) -> None:
    """Resolve names exactly as `texi add` does, and list the result. Exits 1 if any name has no match."""
    lookup = _lookup_packages(list(dict.fromkeys(names)))
    packages = list(
        dict.fromkeys(p for n, c in lookup.items() for p in ([n] if c is None else c))
    )
    descriptions = _short_descriptions(packages)
    table = Table(show_lines=False)
    table.add_column("name", no_wrap=True)
    table.add_column("package", no_wrap=True)
    table.add_column("description", overflow="fold")
    missing = False
    for name, candidates in lookup.items():
        if candidates is None:
            table.add_row(
                escape(name),
                f"[bold]{escape(name)}[/bold]",
                escape(descriptions.get(name, "")),
            )
        elif not candidates:
            missing = True
            table.add_row(escape(name), "[red]no match[/red]", "")
        else:
            for pkg in candidates:
                table.add_row(
                    escape(name),
                    f"[bold]{escape(pkg)}[/bold]",
                    escape(descriptions.get(pkg, "")),
                )
    console.print(table)
    if missing:
        raise typer.Exit(code=1)


@app.command(
    help="Install packages into .texenv/ without adding them to texproject.toml. File names like binhex are resolved to their package.",
    rich_help_panel="Project",
)
def install(
    packages: Annotated[
        list[str], typer.Argument(help="Package names to install, e.g. latexpand.")
    ],
    _debug: DebugOpt = False,
) -> None:
    """Install packages into .texenv/; texproject.toml stays untouched."""
    intro("texi install")
    config_path = Path.cwd() / "texproject.toml"
    config = load_project_config(config_path)
    _apply_project(config)
    packages = _resolve_names(packages, "install")
    locked = list(
        _read_lock(Path.cwd() / LOCK_NAME)
    )  # keep earlier installs in texi.lock
    _sync(packages, no_upgrade=True, keep=[*locked, *config.dependencies, *packages])


@app.command(
    help="Show a package's basic info (description, catalogue, CTAN path, license), or without a name where texi keeps this project's local TeX tree.",
    rich_help_panel="Project",
)
def info(
    package: Annotated[
        str | None,
        typer.Argument(help="TeX Live package name or CTAN key; omit for the project."),
    ] = None,
    repository: Annotated[
        str | None, typer.Option("--repository", help="TeX Live repository (tlnet).")
    ] = None,
    local: Annotated[
        Path | None, typer.Option("--local", help="Use this tlpdb file.")
    ] = None,
    refresh: Annotated[
        bool, typer.Option("--refresh", help="Ignore the cache age, check the server.")
    ] = False,
    _debug: DebugOpt = False,
) -> None:
    """Basic package info, or the current texi environment without a name."""
    if package is not None:
        from texi import tlpdb_cli

        with tlpdb_cli._load(repository, local, refresh) as db:
            for i, p in enumerate(tlpdb_cli._lookup(db, package)):
                if i:
                    console.print("\n" + "-" * 40 + "\n")
                tlpdb_cli.print_summary(p)
        return
    cwd = Path.cwd()
    env_dir = cwd / ".texenv"
    tlpdb_path = env_dir / "tlpkg" / "texlive.tlpdb"

    if not tlpdb_path.exists():
        console.print(
            "[yellow]Warning: .texenv not found. Run `texi sync` to initialize the environment.[/yellow]"
        )
        return

    _note(
        title="Current texi environment",
        content=[
            escape(f"{k}: {v}")
            for k, v in {
                "Environment directory": env_dir.resolve(),
                "TLPDB path": tlpdb_path.resolve(),
                "Latexmk path": state.latexmk_path,
                "Tex-fmt path": state.texfmt_path,
            }.items()
        ],
    )


@app.command(
    help="List packages in .texenv/ that have a newer revision in the repository. Installs nothing.",
    rich_help_panel="Project",
)
def outdated(_debug: DebugOpt = False) -> None:
    """Fetch the latest package index and list what `texi sync` would update."""
    intro("texi outdated")
    config = load_project_config(Path.cwd() / "texproject.toml")
    _apply_project(config)
    env_dir = Path.cwd() / ".texenv"
    if not env_dir.is_dir():
        console.print("[red]No .texenv/ yet. Run `texi sync`.[/red]")
        raise typer.Exit(code=1)
    db = env_setup._resolver_tlpdb(console, refresh=True)
    if db is None:
        console.print(
            "[red]Package index unavailable (offline, no cached tlpdb).[/red]"
        )
        raise typer.Exit(code=1)
    standalone = _standalone(env_dir)
    roots = [*(texenv.CLONE_ROOTS if standalone else []), *config.dependencies]
    pl = archive.plan(
        db,
        roots,
        env_dir,
        standalone=standalone,
        system_installed=None if standalone else tlpdb_mod.system_installed,
        update=True,
        arch=env_setup._target_arch(env_dir),
        infrastructure=standalone,
    )
    rows = [
        (n, archive.installed_revision(env_dir, n), db.packages[n].revision)
        for n in sorted(pl.updates)
    ]
    for name, have, new in rows:
        console.print(f"{escape(name)}  [dim]r{have}[/dim] → [green]r{new}[/green]")
    tex_fmt_row = None
    if standalone and (arch := env_setup._target_arch(env_dir)):
        tex_fmt_row = texfmt.outdated(env_dir, arch)
    if tex_fmt_row:
        console.print(
            f"tex-fmt  [dim]{tex_fmt_row[0]}[/dim] → [green]{tex_fmt_row[1]}[/green]"
        )
    if not rows and not tex_fmt_row:
        outro("[green]✔ Everything is up to date[/green]")
        return
    n = len(rows) + (1 if tex_fmt_row else 0)
    outro(
        f"[yellow]{n} {_inflect_engine().plural('package', n)} can be updated; "
        "run `texi sync`[/yellow]"
    )


@app.command(
    name="list",
    help="List the packages installed in .texenv/ with their revision, one per line (-d adds the caption).",
    rich_help_panel="Project",
)
def list_packages(
    explicit: Annotated[
        bool,
        typer.Option("--explicit", help="Only the dependencies in texproject.toml."),
    ] = False,
    descriptions: Annotated[
        bool,
        typer.Option(
            "--descriptions",
            "-d",
            help="Show each package's short description (caption).",
        ),
    ] = False,
    _debug: DebugOpt = False,
) -> None:
    """Plain `name rREVISION` lines (no banner), so the output can be piped."""
    env_dir = Path.cwd() / ".texenv"
    if not (env_dir / "tlpkg" / "texlive.tlpdb").is_file():
        typer.echo("texi list: no .texenv/ here. Run `texi sync`.", err=True)
        raise typer.Exit(code=1)
    g = deptree.read(env_dir, env_setup._target_arch(env_dir))
    names = sorted(g.revisions)
    if explicit:
        wanted = set(load_project_config(Path.cwd() / "texproject.toml").dependencies)
        names = [n for n in names if n in wanted]
    width = max((len(n) for n in names), default=0)
    rev_width = max((len(g.revisions[n]) for n in names), default=0)
    for n in names:
        line = f"{n:<{width}}  r{g.revisions[n]:<{rev_width}}"
        if descriptions and (caption := g.captions.get(n)):
            line += f"  {caption}"
        typer.echo(line.rstrip())


@app.command(
    help="Show the packages installed in .texenv/ and what depends on what, as a tree.",
    rich_help_panel="Project",
)
def tree(
    depth: Annotated[
        int | None,
        typer.Option(
            "--depth",
            "-d",
            min=0,
            help="Show at most this many levels below each root.",
        ),
    ] = None,
    explicit: Annotated[
        bool,
        typer.Option(
            "--explicit",
            help="Only the dependencies in texproject.toml and what they depend on.",
        ),
    ] = False,
    package: Annotated[
        str | None,
        typer.Option(
            "--package", "-p", help="Show only this package and its dependencies."
        ),
    ] = None,
    invert: Annotated[
        bool,
        typer.Option(
            "--invert",
            "-i",
            help="With --package: show the packages that depend on it instead.",
        ),
    ] = False,
    project_only: Annotated[
        bool,
        typer.Option(
            "--project-only/--no-project-only",
            help="With --package --invert: only packages listed in texproject.toml "
            "(links that run through other packages are kept).",
        ),
    ] = True,
    _debug: DebugOpt = False,
) -> None:
    """List installed packages as a dependency tree."""
    intro("texi tree")
    if invert and package is None:
        console.print("[red]--invert needs --package.[/red]")
        raise typer.Exit(code=1)
    env_dir = Path.cwd() / ".texenv"
    if not (env_dir / "tlpkg" / "texlive.tlpdb").is_file():
        console.print("[red]No .texenv/ yet. Run `texi sync`.[/red]")
        raise typer.Exit(code=1)
    config = load_project_config(Path.cwd() / "texproject.toml")
    g = deptree.read(env_dir, env_setup._target_arch(env_dir))
    installed_count = len(g.revisions)
    only: set[str] | None = None
    if package is not None:
        if package not in g.revisions:
            console.print(f"[red]{escape(package)} is not installed in .texenv/.[/red]")
            raise typer.Exit(code=1)
        roots = [package]
    elif explicit:
        roots = sorted(d for d in config.dependencies if d in g.revisions)
        for d in sorted(set(config.dependencies) - set(g.revisions)):
            console.print(
                f"[yellow]{escape(d)} is in texproject.toml but not installed.[/yellow]"
            )
    else:
        roots = g.roots()
    if explicit and package is None:
        only = deptree.closure(g, roots)
    if invert and project_only and package is not None:
        listed = {d for d in config.dependencies if d in g.revisions}
        g = deptree.contract(g, listed | {package})
    nodes = deptree.build(g, roots, depth=depth, invert=invert, only=only)

    def label(n: deptree.Node) -> str:
        text = f"{escape(n.name)} [dim]r{escape(n.revision)}[/dim]"
        if n.seen:
            text += " [dim](*)[/dim]"
        elif n.cut:
            text += " [dim]…[/dim]"
        return text

    def add(parent: Tree, n: deptree.Node) -> None:
        branch = parent.add(label(n))
        for c in n.children:
            add(branch, c)

    heading = {
        (True, True): f"packages that depend on {package}"
        + (" (in texproject.toml)" if project_only else ""),
        (True, False): f"{package} and its dependencies",
    }.get(
        (package is not None, invert),
        "explicit dependencies" if explicit else "installed packages",
    )
    root_tree = Tree(f"[bold]{escape(heading)}[/bold]", guide_style="bright_blue")
    for n in nodes:
        add(root_tree, n)
    console.print(root_tree)
    if any(_has_seen(n) for n in nodes):
        console.print("[dim](*) already shown above[/dim]")
    outro(f"{installed_count} packages installed")


def _has_seen(n: deptree.Node) -> bool:
    return n.seen or any(_has_seen(c) for c in n.children)


@app.command(
    help="List packages in texproject.toml that the last build and your sources do not use.",
    rich_help_panel="Project",
)
def unused(_debug: DebugOpt = False) -> None:
    """Packages you can remove from texproject.toml without changing the build."""
    intro("texi unused")
    cwd = Path.cwd()
    env_dir = cwd / ".texenv"
    config = load_project_config(cwd / "texproject.toml")
    if not (env_dir / "tlpkg" / "texlive.tlpdb").is_file():
        console.print("[red]No .texenv/ yet. Run `texi sync`.[/red]")
        raise typer.Exit(code=1)
    aux = cwd / config.build.aux_dir
    names = (
        [config.set_jobname]
        if config.set_jobname
        else [Path(f).stem for f in config.main_files]
    )
    roots = [str(env_dir), str(env_dir.resolve())]
    paths: set[str] = set()
    built = False
    for name in dict.fromkeys(names):
        files = latexmk_files.ProjectFiles.from_build(aux, name)
        if files.fls is not None:
            built = True
            paths.update(files.fls.resolved_inputs())
        if (log := aux / f"{name}.log").is_file():
            paths |= unused_mod.log_paths(
                log.read_text(encoding="utf-8", errors="replace"), roots
            )
    if not built:
        console.print(
            "[red]No build record found. Run `texi build` first: without it every package "
            "would look unused.[/red]"
        )
        raise typer.Exit(code=1)
    owners = unused_mod.file_owners(env_dir)
    used = unused_mod.owners_of(paths, env_dir, owners)
    if not used:
        console.print(
            "[red]The build record does not mention this .texenv/ (copied from another "
            "directory, or built before .texenv/ moved?). Run `texi build --full` first.[/red]"
        )
        raise typer.Exit(code=1)
    if any(aux.glob("*.bcf")):  # biber runs from latexmk and leaves no input behind
        used |= {"biber", "biblatex"}
    # what the sources name, even if the build did not need a file of it
    sources = _source_files(cwd)
    found = extract_packages_from_tex(cwd, sources)
    if found:
        used |= set(env_setup.resolve_dependencies(found, console))
        used |= set(inferred_language_packages(sources, console))
    g = deptree.read(env_dir, env_setup._target_arch(env_dir))
    cats = _categories(env_dir)
    rep = unused_mod.analyze(g, config.dependencies, used, cats)
    _print_unused(rep)


def _categories(env_dir: Path) -> dict[str, str]:
    """`name -> category` of the packages in the tree's tlpdb."""
    out: dict[str, str] = {}
    name = None
    text = (env_dir / "tlpkg" / "texlive.tlpdb").read_text(encoding="utf-8")
    for line in text.split(
        "\n"
    ):  # not splitlines(): U+2028 in a longdesc must not start a new line
        if line.startswith("name "):
            name = line[5:].strip()
        elif line.startswith("category ") and name:
            out[name] = line[9:].strip()
    return out


def _print_unused(rep: unused_mod.Report) -> None:
    if rep.unused:
        _note(
            title=f"{len(rep.unused)} unused: likely safe to remove from texproject.toml",
            content=[escape(", ".join(rep.unused))],
        )
    if rep.needed:
        _note(
            title=f"{len(rep.needed)} only needed by other packages (redundant entries)",
            content=[
                escape(f"{n}  ← {', '.join(by[:3])}{' …' if len(by) > 3 else ''}")
                for n, by in sorted(rep.needed.items())
            ],
        )
    if rep.not_installed:
        console.print(
            f"[yellow]Not installed: {escape(', '.join(rep.not_installed))}. Run `texi sync`.[/yellow]"
        )
    kept = len(rep.used) + len(rep.via_collection)
    if not rep.unused and not rep.needed:
        outro(f"[green]✔ All {kept} dependencies are used[/green]")
    else:
        outro(
            f"{kept} used, {len(rep.unused)} unused, {len(rep.needed)} redundant. "
            "Packages the build needs but you did not list are installed anyway."
        )


class ShellName(StrEnum):
    BASH = "bash"
    ZSH = "zsh"
    SH = "sh"
    FISH = "fish"


def _shell_commands(
    shell: ShellName, env_dir: Path, variables: dict[str, str], *, off: bool
) -> str:
    """Shell code that puts `env_dir`'s tools first on PATH (or takes them out again)."""
    bin_dir = texenv.env_bin(env_dir)
    root = str(env_dir.resolve())
    bin_s = str(bin_dir.resolve()) if bin_dir else ""
    # this process already has bin first (the callback activated it); the user's own PATH is the rest
    others = [
        p for p in os.environ.get("PATH", "").split(os.pathsep) if p and p != bin_s
    ]
    names = sorted(variables)
    # a usertree may have no bin/: an empty entry would mean the current directory
    entries = [bin_s, *others] if bin_s else others
    lines: list[str] = []
    if shell is ShellName.FISH:

        def q(v: str) -> str:
            return "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'"

        if off:
            lines += [f"set -gx PATH {' '.join(q(p) for p in others)}"]
            lines += [f"set -e {n}" for n in [*names, "TEXI_ENV"]]
        else:
            lines += [f"set -gx PATH {' '.join(q(p) for p in entries)}"]
            lines += [f"set -gx {n} {q(variables[n])}" for n in names]
            lines += [f"set -e {n}" for n in texenv.SCRUBBED] if bin_dir else []
            lines += [f"set -gx TEXI_ENV {q(root)}"]
    else:
        q = shlex.quote
        if off:
            # PATH='' would search the current directory, so leave PATH alone then
            lines += [f"export PATH={q(os.pathsep.join(others))}"] if others else []
            lines += [f"unset {n}" for n in [*names, "TEXI_ENV"]]
        else:
            lines += [f"export PATH={q(os.pathsep.join(entries))}"] if entries else []
            lines += [f"export {n}={q(variables[n])}" for n in names]
            lines += [f"unset {' '.join(texenv.SCRUBBED)}"] if bin_dir else []
            lines += [f"export TEXI_ENV={q(root)}"]
    return "\n".join(lines) + "\n"


@app.command(
    help='Print shell commands that put .texenv/ first, for: eval "$(texi activate)".',
    rich_help_panel="Project",
)
def activate(
    shell: Annotated[
        ShellName | None,
        typer.Option(
            "--shell", help="Shell syntax. Default: from $SHELL (fish, else POSIX)."
        ),
    ] = None,
    off: Annotated[
        bool,
        typer.Option("--off", help='Undo it: eval "$(texi activate --off)".'),
    ] = False,
) -> None:
    """Print export lines only: stdout is meant to be eval'd, so nothing else goes there."""
    env_dir = Path.cwd() / ".texenv"
    if texenv.env_bin(env_dir) is None and not texenv.is_usertree(env_dir):
        typer.echo("texi activate: no .texenv/ here. Run `texi sync`.", err=True)
        raise typer.Exit(code=1)
    if shell is None:
        shell = (
            ShellName.FISH
            if Path(os.environ.get("SHELL", "")).name == "fish"
            else ShellName.BASH
        )
    variables = env_setup._texenv_vars(env_dir)
    variables.pop("PATH", None)
    typer.echo(_shell_commands(shell, env_dir, variables, off=off), nl=False)
