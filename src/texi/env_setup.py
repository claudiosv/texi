"""Set up a project's TeX environment: activate .texenv/, resolve packages, install from the archive."""

import contextlib
import dataclasses
import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer
from rich.markup import escape

from texi import (
    archive,
    cli_common,
    lsr,
    texenv,
    texfmt,
)
from texi import tlpdb as tlpdb_mod
from texi.cli_common import (
    _inflect_engine,
    _peek_project,
    _standalone,
    state,
)
from texi.config import (
    ProjectConfig,
)
from texi.ctan import CtanClient
from texi.pyclack.core import ShimmerProgress
from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    from rich.console import Console


def _texenv_vars(env_dir: Path) -> dict[str, str]:
    """TeX env vars that point TeX (and updmap's generated font maps) at .texenv/."""
    root = env_dir.resolve()
    if (bin_dir := texenv.env_bin(env_dir)) is not None and _standalone(env_dir):
        # no PATH: callers put bin/<arch> in front of their own
        return {
            k: v
            for k, v in texenv.clone_env(root, bin_dir.name, {}).items()
            if k != "PATH"
        }
    return {
        "TEXMFHOME": str(root),
        "TEXMFVAR": str(root / "texmf-var"),
        "TEXMFCONFIG": str(root / "texmf-config"),
    }


def sty_cache_path() -> Path:
    """Location of the persistent .sty -> bundle name lookup cache."""
    cache_home = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return cache_home / "texi" / "sty_bundle_cache.json"


def load_sty_cache() -> dict[str, list[str]]:
    """Loads the persistent .sty -> bundle name cache, tolerating a missing/corrupt file."""
    path = sty_cache_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError, RecursionError:  # ValueError: bad UTF-8 or JSON
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        k: v
        for k, v in data.items()
        if isinstance(v, list) and all(isinstance(n, str) for n in v)
    }


def save_sty_cache(cache: dict[str, list[str]]) -> None:
    """Persists the .sty -> bundle name cache to disk."""
    path = sty_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2, sort_keys=True), encoding="utf-8")


def find_texlive_for_ctan(name: str) -> list[str] | None:
    """Ask CTAN which TeX Live package provides `name`, e.g. binhex -> kastrup.

    Looks `name` up as a CTAN key or alias, then reads the `texlive` field of the
    package record. None means CTAN could not be reached (do not cache that).
    """
    with CtanClient() as client:
        return client.find_texlive(name)


_TLPDB_UNSET: Any = object()


_tlpdb_memo: Any = _TLPDB_UNSET


def _reset_tlpdb_memo() -> None:
    """Forget the index loaded by `_resolver_tlpdb` (for tests)."""
    global _tlpdb_memo
    _tlpdb_memo = _TLPDB_UNSET


def _resolver_tlpdb(
    console: Console,
    refresh: bool = False,
    prog: ShimmerProgress | None = None,
) -> tlpdb_mod.Tlpdb | None:
    """The TeX Live package index for name lookups, loaded once per process.

    Uses the cached index (building it from a download when there is none yet).
    With `refresh` it asks the repository for a newer one (a conditional request,
    so an unchanged index costs almost nothing) and falls back to the cache when
    the repository cannot be reached.
    None when it cannot be loaded; callers then fall back to CTAN.
    A refresh shows its download in `prog` if given (only one may be live).
    """
    global _tlpdb_memo
    if _tlpdb_memo is not _TLPDB_UNSET and not refresh:
        return _tlpdb_memo
    db: tlpdb_mod.Tlpdb | None = None
    try:
        repo, _ = tlpdb_mod.resolve_repository(None, None)
        if not tlpdb_mod.has_cache(repo):
            console.print("[dim]Building TeX Live package index…[/dim]")
        if refresh:
            console.print(
                f"[blue]Fetching the latest package index from {escape(repo)}[/blue]"
            )
            with (
                contextlib.nullcontext(prog) if prog else ShimmerProgress(console)
            ) as shown:
                db = tlpdb_mod.load(
                    repo,
                    refresh=True,
                    progress=lambda done, total: shown.on_progress(
                        "Fetching the latest package index", done, total
                    ),
                    notice=lambda m: console.print(f"[yellow]{escape(m)}[/yellow]"),
                )
            _report_index(console, db, repo)
        else:
            db = tlpdb_mod.load(repo)
        if db.signature_warning:
            console.print(f"[yellow]⚠ {escape(db.signature_warning)}[/yellow]")
    except tlpdb_mod.TlpdbVerifyError as e:
        console.print(f"[red]{escape(str(e))}[/red]")
    except (tlpdb_mod.TlpdbError, OSError, sqlite3.Error) as e:
        if cli_common.DEBUG:
            console.print(f"[dim]tlpdb index unavailable: {escape(str(e))}[/dim]")
    old = _tlpdb_memo
    if isinstance(old, tlpdb_mod.Tlpdb) and old is not db:
        old.close()  # a refresh replaced it; the memo is its only owner
    _tlpdb_memo = db
    return db


def _index_change(db: tlpdb_mod.Tlpdb) -> tuple[str, bool]:
    """Compare a freshly downloaded index with the one it replaced, by package revisions.

    Every package revision is a TeX Live SVN revision, so the highest one dates the
    index: a mirror that is behind serves a lower maximum. Returns the message and
    whether the new index is at least as new as the old one.
    """
    old = db.previous_revisions
    if not old:
        return "Downloaded an updated package index", True
    new = db.revisions()
    changed = sum(1 for n, r in new.items() if n in old and old[n] != r)
    added = len(new.keys() - old.keys())
    removed = len(old.keys() - new.keys())
    top_new, top_old = max(new.values(), default=0), max(old.values(), default=0)
    detail = f"{changed} changed, {added} new, {removed} removed"
    if top_new > top_old:
        return (
            f"Downloaded a newer package index (r{top_old} → r{top_new}; {detail})",
            True,
        )
    if top_new < top_old:
        return (
            f"Downloaded an OLDER package index (r{top_new}, cached r{top_old}; "
            f"{detail}): the mirror looks stale"
        ), False
    return (
        f"Downloaded a package index with the same newest revision r{top_new} ({detail})",
        True,
    )


def _report_index(console: Console, db: tlpdb_mod.Tlpdb, repo: str) -> None:
    """Say where the package index came from and whether it changed."""
    source = str(getattr(db, "source", "") or repo)
    mirror = source.removesuffix("/tlpkg/texlive.tlpdb.xz")
    via = f" (via {escape(mirror)})" if mirror.rstrip("/") != repo.rstrip("/") else ""
    if getattr(db, "offline", False):
        when = f" from {db.fetched:%Y-%m-%d %H:%M}" if db.fetched else ""
        why = getattr(db, "offline_reason", None)
        because = f" ({escape(why)})" if why else ""
        console.print(
            f"[yellow]Could not reach {escape(repo)}{because}; using the cached "
            f"package index{when}.[/yellow]"
        )
    elif getattr(db, "stale_mirror", False):
        console.print(
            "[yellow]⚠ The mirrors offered an older package index than the cached one; "
            f"kept the cached index from {db.fetched:%Y-%m-%d %H:%M}.[/yellow]"
        )
    elif db.from_cache:
        console.print(
            f"[green]✔ Package index is up to date (the repository reports it unchanged){via}[/green]"
        )
    elif db.changed is None:
        console.print(f"[green]✔ Downloaded the package index{via}[/green]")
    elif not db.changed:
        console.print(
            f"[green]✔ Downloaded the package index; identical to the cached copy{via}[/green]"
        )
    else:
        text, fresh = _index_change(db)
        mark = "[green]✔" if fresh else "[yellow]⚠"
        console.print(f"{mark} {escape(text)}{via}[/]")


def _tlpdb_bundles(db: tlpdb_mod.Tlpdb, name: str, exts: tuple[str, ...]) -> list[str]:
    """Packages of the index that provide `name`; see `find_bundle_for_sty`."""
    by_file = db.packages_for_files([f"{name}{e}" for e in exts], section="runfiles")
    found = dict.fromkeys(p for pkgs in by_file.values() for p in pkgs)
    found.update(dict.fromkeys(db.names_by_catalogue(name)))
    names = list(found)
    cats = db.categories(names)
    names = [n for n in names if cats.get(n) == "Package"] or names
    if name in names:
        return [name]
    same_key = set(db.names_by_catalogue_nocase(name))
    by_key = [n for n in names if n in same_key]
    if by_key:
        return by_key
    return names


def find_bundle_for_sty(
    sty_name: str,
    console: Console,
    cache: dict[str, list[str]] | None = None,
    exts: tuple[str, ...] = (".sty", ".cls"),
) -> list[str]:
    """
    Find the TeX Live packages that provide {sty_name}.

    The cache is tried first, then the local TeX Live package index: packages
    shipping a run file {sty_name}{ext}, plus packages whose `catalogue` key is
    {sty_name} (binhex -> kastrup). Collections and schemes are ignored. A
    package called exactly {sty_name} wins, then one whose catalogue key is it,
    then a single candidate; otherwise all candidates are returned. If the
    index is unavailable or knows nothing, or has several candidates, CTAN is asked and its `texlive` field
    settles the choice when it is one of them, otherwise all candidates are
    returned for the caller to choose from. With no candidates, CTAN is the
    last resort.
    """
    if cache is not None and sty_name in cache:
        return cache[sty_name]

    db = _resolver_tlpdb(console)
    consulted = False
    if db is not None:
        try:
            found = _tlpdb_bundles(db, sty_name, exts)
            consulted = True
        except sqlite3.Error:
            found = []
        if found:
            if cli_common.DEBUG:
                console.print(f"[dim]{escape(sty_name)}: found in tlpdb index[/dim]")
            if cache is not None:
                cache[sty_name] = found
            return found

    # the index, then CTAN
    bundles: list[str] = []
    ctan: list[str] | None = None
    settled = len(bundles) == 1
    if not settled:  # none or ambiguous: CTAN knows the TeX Live name
        ctan = find_texlive_for_ctan(sty_name)
        if ctan:
            exact = [b for b in bundles if b in ctan]
            bundles = exact or ([] if bundles else ctan) or bundles
    if cli_common.DEBUG:
        console.print(f"[dim]{escape(sty_name)}: CTAN fallback[/dim]")
    answered = settled or ctan is not None  # an unanswered CTAN query is not remembered
    if cache is not None and answered and (bundles or consulted):
        cache[sty_name] = bundles
    return bundles


def resolve_dependencies(
    packages: list[str],
    console: Console,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[str]:
    r"""Resolves raw \usepackage names to TeX Live package names, using a persistent cache."""
    cache = load_sty_cache()
    dependencies: set[str] = set()

    for i, name in enumerate(packages):
        if on_progress:
            on_progress(i, len(packages))
        bundles = find_bundle_for_sty(name, console, cache=cache)
        dependencies.add(bundles[0] if bundles else name)

    save_sty_cache(cache)

    return sorted(dependencies)


def _usertree_packages(env_dir: Path) -> set[str]:
    """Names of packages recorded in the .texenv tlpdb."""
    tlpdb = env_dir / "tlpkg" / "texlive.tlpdb"
    if not tlpdb.exists():
        return set()
    return {
        line[5:].strip()
        # not splitlines(): U+2028 in a longdesc must not start a new line
        for line in tlpdb.read_text(encoding="utf-8", errors="replace").split("\n")
        if line.startswith("name ")
    }


def _activate_env(env_dir: Path) -> None:
    """Put .texenv/bin/<arch> first on PATH (standalone: also the TEXMF variables).

    Every tool (latexmk, fmtutil, updmap, luaotfload...) then resolves
    to the env's copy before the system one.
    """
    if not (bin_dir := texenv.env_bin(env_dir)):
        return
    if _standalone(env_dir):
        for name in texenv.SCRUBBED:
            os.environ.pop(name, None)
        os.environ.update(_texenv_vars(env_dir))
    path = os.environ.get("PATH")
    # "".split() would give an empty entry, which means the current directory
    paths = path.split(os.pathsep) if path else []
    if paths[:1] != [str(bin_dir)]:
        os.environ["PATH"] = os.pathsep.join([str(bin_dir), *paths])
    state.latexmk_path = shutil.which("latexmk")


def _install_tex_fmt(env_dir: Path, update: bool = True) -> Path | None:
    """tex-fmt from CTAN (`latex-formatter`) into the tree, updated to CTAN's latest version.

    A failure only warns. With `update` false an existing tex-fmt is kept without a request.
    """
    if not _standalone(env_dir):
        return None
    return texfmt.ensure(
        env_dir,
        _target_arch(env_dir),
        notice=lambda m: console.print(f"[yellow]{escape(m)}[/yellow]"),
        update=update,
    )


def _ensure_latexmk() -> None:
    """Install latexmk into .texenv/ from the archive store if it's not there."""
    env_dir = Path.cwd() / ".texenv"
    standalone = _standalone(env_dir)
    env_bin = texenv.env_bin(env_dir) if standalone else None
    found = shutil.which("latexmk")
    if found and (env_bin is None or Path(found).parent == env_bin):
        return
    _archive_tools(["latexmk"], "latexmk")
    found = shutil.which("latexmk")
    if found and (env_bin is None or Path(found).parent == env_bin):
        return
    console.print("[red]Could not install latexmk from the archive.[/red]")
    raise typer.Exit(code=1)


def _archive_tools(packages: list[str], label: str) -> None:
    """Install `packages` into .texenv/ from the archive store; exits on failure."""
    env_dir = Path.cwd() / ".texenv"
    project = _peek_project() or ProjectConfig()
    with ShimmerProgress(console) as prog:
        result = _archive_install(
            prog,
            project.repository,
            env_dir,
            standalone=_standalone(env_dir),
            roots=packages,
            update=False,
        )
    _report_failed(result, label)
    _activate_env(env_dir)


def _report_failed(result: archive.Result, what: str) -> None:
    """Exit 1 if the archive install reported failed downloads or unknown packages."""
    failed = list(getattr(result, "failed", None) or [])
    if failed:
        console.print(
            f"[red]{escape(f'Could not install {what}: ' + ', '.join(map(str, failed)))}[/red]"
        )
        raise typer.Exit(code=1)


def _target_arch(env_dir: Path) -> str | None:
    """TeX Live architecture of the tree: the env's `bin/<arch>`, else the platform's."""
    if (bin_dir := texenv.env_bin(env_dir)) is not None:
        return bin_dir.name
    return tlpdb_mod.system_arch()


def _merge_results(first: archive.Result, retry: archive.Result) -> archive.Result:
    """One result for an install and its retry against a newer index."""
    return dataclasses.replace(
        retry,
        installed=first.installed + retry.installed,
        downloaded=first.downloaded + retry.downloaded,
        updated=first.updated + retry.updated,
        recorded=list(dict.fromkeys(first.recorded + retry.recorded)),
        skipped={**first.skipped, **retry.skipped},
    )


def _archive_install(
    prog: ShimmerProgress,
    repository: str | None,
    env_dir: Path,
    *,
    standalone: bool,
    roots: list[str],
    update: bool,
    infrastructure: bool = False,
) -> archive.Result:
    """Install `roots` into .texenv/ from the archive store."""
    project = _peek_project()
    db = _resolver_tlpdb(console)
    if db is None:
        console.print(
            "[red]Package index unavailable (offline, no cached tlpdb); "
            "cannot install packages.[/red]"
        )
        raise typer.Exit(code=1)
    repo, _ = tlpdb_mod.resolve_repository(repository, None)
    if not standalone:
        texenv.init_usertree(env_dir, repo)  # no-op for an existing usertree

    def progress(label: str, done: int, total: int) -> None:
        if total:
            prog.on_progress(label, done, total)
        else:
            prog.on_progress(label)

    def log(msg: str) -> None:
        if cli_common.DEBUG:
            console.print(f"[dim]{escape(msg)}[/dim]")

    def install(index: tlpdb_mod.Tlpdb) -> archive.Result:
        return archive.install_packages(
            index,
            repo,
            roots,
            env_dir,
            standalone=standalone,
            # a usertree sits over the system TeX Live: read its tlpdb
            system_installed=None if standalone else tlpdb_mod.system_installed,
            update=update,
            arch=_target_arch(env_dir),
            infrastructure=infrastructure or standalone,
            verify=bool(project and project.verify_checksums),
            progress=progress,
            log=log,
            notice=lambda m: console.print(f"[yellow]{escape(m)}[/yellow]"),
        )

    result = install(db)
    if result.mismatched and db.from_cache:
        # The cached index may predate the packages the mirrors now serve.
        console.print(
            "[blue]Fetching the latest package index to retry "
            f"{escape(', '.join(result.mismatched))}[/blue]"
        )
        fresh = _resolver_tlpdb(console, refresh=True, prog=prog)
        if fresh is not None and not fresh.from_cache:
            result = _merge_results(result, install(fresh))
    if result.installed:
        try:
            lsr.write_all(archive.mktexlsr_targets(env_dir, standalone=standalone))
        except lsr.LsrError as e:
            console.print(f"[yellow]{escape(str(e))}[/yellow]")
        n = result.cached
        console.print(
            f"[green]✔ Cloned {n} {_inflect_engine().plural('package', n)} from cache, "
            f"downloaded {len(result.downloaded)}[/green]"
        )
    if result.recorded:
        console.print(
            f"[dim]Collections: {escape(', '.join(sorted(result.recorded)))}[/dim]"
        )
    if result.updated:
        console.print(f"[dim]Updated: {', '.join(sorted(result.updated))}[/dim]")
    for name in sorted(getattr(result, "skipped", None) or []):
        console.print(f"[dim]Skipped {escape(str(name))}[/dim]")
    return result


def _toml_str(value: str) -> str:
    """`value` as a TOML basic string."""
    # JSON escapes are TOML escapes, except the surrogate pairs of ensure_ascii;
    # DEL is the one control character json.dumps then leaves unescaped
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
