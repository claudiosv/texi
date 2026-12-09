"""Collect, explain and print the errors and warnings of a LaTeX build."""

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING

from rich.markup import escape

from texi import (
    bibhints,
    bibparse,
    logparse_bib,
    runaway,
)
from texi.cli_common import (
    _SKIP_DIR_NAMES,
    _source_files,
    plural_word,
)
from texi.config import (
    GoMode,
    TexProjectConfig,
)
from texi.logparse import (
    Diagnostic,
    dedupe,
    guess_lines,
    missing_package,
    parse_blg,
    parse_latexmk,
    parse_tex_log,
)
from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    pass


_RUN_RE = re.compile(r"Run number (\d+) of rule '([^']+)'")


def _collect_diagnostics(
    config: TexProjectConfig, since: float, *, stale_ok: bool = False
) -> list[Diagnostic]:
    """Parse this run's TeX and biber/bibtex logs from the aux dir.

    Logs older than the run are skipped unless `stale_ok` (nothing was rerun, so
    the existing logs describe the last build).
    """
    aux = Path.cwd() / config.build.aux_dir
    names = (
        [config.set_jobname]
        if config.set_jobname
        else [Path(f).stem for f in config.main_files]
    )
    diags: list[Diagnostic] = []
    for name in names:
        for ext, parse in (
            (".log", parse_tex_log),
            (
                ".blg",
                lambda t, n=name: parse_blg(
                    t, "biber" if (aux / f"{n}.bcf").exists() else "bibtex"
                ),
            ),
        ):
            path = aux / f"{name}{ext}"
            if path.is_file() and (stale_ok or path.stat().st_mtime >= since - 2):
                diags += parse(path.read_text(encoding="utf-8", errors="replace"))
        _resolve_biber_temp_files(diags, config, aux / f"{name}.bcf")
    _explain_runaways(diags)
    _explain_bib(diags, config)
    return diags


def _explain_runaways(diags: list[Diagnostic]) -> None:
    r"""For "File ended while scanning use of \\x": point at where the argument starts."""
    todo = [
        d
        for d in diags
        if d.kind == "error"
        and d.code in {"file-ended", "paragraph-ended"}
        and runaway.runaway_text(d.stack)
    ]
    if not todo:
        return
    cwd = Path.cwd()
    sources = {
        str(f): f.read_text(encoding="utf-8", errors="replace")
        for f in _source_files(cwd)
    }
    for d in todo:
        found = runaway.locate(
            runaway.runaway_text(d.stack) or "", runaway.macro_of(d.message), sources
        )
        if found:
            d.file, d.line = found.file, found.line
            d.hint = found.hint()


def _find_project_file(name: str, config: TexProjectConfig) -> Path | None:
    """A file named in a log: next to the project, in src_dir, or in a bib_dirs entry."""
    cwd = Path.cwd()
    for base in (cwd, cwd / config.src_dir, *(cwd / d for d in config.build.bib_dirs)):
        if (found := base / name).is_file():
            return found
    return None


def _resolve_biber_temp_files(
    diags: list[Diagnostic], config: TexProjectConfig, bcf: Path
) -> None:
    """Point biber's `<md5>` temp-file diagnostics at the real .bib, with a hint."""
    temp = [d for d in diags if logparse_bib.is_biber_temp_name(d.file)]
    if not temp or not bcf.is_file():
        return
    sources = logparse_bib.biber_temp_sources(
        bcf.read_text(encoding="utf-8", errors="replace")
    )
    for d in temp:
        if (name := sources.get(d.file or "")) and (
            real := _find_project_file(name, config)
        ):
            d.file = str(real)
            lines = real.read_text(encoding="utf-8", errors="replace").splitlines()
            d.hint = logparse_bib.explain_syntax(d, lines)


def _explain_bib(diags: list[Diagnostic], config: TexProjectConfig) -> None:
    """Add hints to bibtex/biber diagnostics that have none, using the project's .bib files."""
    todo = [d for d in diags if d.source in {"bibtex", "biber"} and not d.hint]
    if not todo:
        return
    cwd = Path.cwd()
    dirs = [cwd, cwd / config.src_dir, *(cwd / d for d in config.build.bib_dirs)]
    paths = {
        p.resolve()
        for base in dirs
        if base.is_dir()
        for p in base.rglob("*.bib")
        if not any(
            part in _SKIP_DIR_NAMES or part.startswith(".")
            for part in p.relative_to(base).parts[:-1]
        )
    }
    try:
        bibs = {str(p): bibparse.parse_bib_file(p) for p in sorted(paths)}
    except OSError:
        raise
    except Exception:  # BibTeX grammar not cached and the download failed
        return
    for d in todo:
        d.hint = bibhints.explain(d, bibs)


def _location(d: Diagnostic, config: TexProjectConfig) -> str:
    if not d.file:
        return d.source if d.source != "tex" else ""
    path = Path(d.file)
    cwd = Path.cwd()
    if not path.is_absolute():
        path = (
            Path(config.src_dir) / path
        )  # the log is relative to src_dir (latexmk $do_cd)
    else:
        rel = Path(os.path.relpath(os.path.realpath(path), os.path.realpath(cwd)))
        if not rel.parts or rel.parts[0] != "..":  # inside the project
            path = rel
    loc = os.path.normpath(path)
    if not d.line:
        return loc
    lines = f"{d.line}-{d.end_line}" if d.end_line else str(d.line)
    return f"{loc}:{'~' if d.guessed else ''}{lines}"


def _print_diagnostics(
    diags: list[Diagnostic], config: TexProjectConfig, all_warnings: bool = False
) -> None:
    errors = dedupe([d for d in diags if d.kind == "error"])
    if len(errors) > 1:  # TeX's follow-up fatal messages say nothing new
        errors = [
            e
            for e in errors
            if not e[0].message.lstrip().startswith(("Emergency stop", "==> Fatal"))
        ]
    warnings = dedupe([d for d in diags if d.kind == "warning"])
    boxes = [d for d in diags if d.kind == "box"]
    for d, n in errors:
        loc = _location(d, config)
        times = f" [dim](x{n})[/dim]" if n > 1 else ""
        console.print(
            f"[red]✖[/red] [bold]{escape(loc)}[/bold]  {escape(d.message)}{times}"
            if loc
            else f"[red]✖[/red] {escape(d.message)}{times}"
        )
        if d.hint:
            console.print(f"    [cyan]→ {escape(d.hint)}[/cyan]")
        for c in d.context:
            console.print(f"    [dim]{escape(c)}[/dim]")
        if pkg := missing_package(d):
            console.print(f"    [cyan]→ texi add {escape(pkg)}[/cyan]")
    shown = warnings if all_warnings else warnings[:15]
    for d, n in shown:
        loc = _location(d, config)
        times = f" [dim](x{n})[/dim]" if n > 1 else ""
        console.print(
            f"[yellow]⚠[/yellow] [bold]{escape(loc)}[/bold]  {escape(d.message)}{times}"
            if loc
            else f"[yellow]⚠[/yellow] {escape(d.message)}{times}"
        )
        if d.hint:
            console.print(f"    [cyan]→ {escape(d.hint)}[/cyan]")
        if d.source == "tex-fmt":
            for c in d.context:
                console.print(f"    [dim]{escape(c[:100])}[/dim]")
    if len(warnings) > len(shown):
        console.print(
            f"[dim]  … and {len(warnings) - len(shown)} more warnings (--all-warnings lists them)[/dim]"
        )
    parts = [
        f"{len(errors)} {plural_word('error', len(errors))}",
        f"{len(warnings)} {plural_word('warning', len(warnings))}",
    ]
    shown_boxes = boxes if all_warnings else boxes[:5]
    for d in shown_boxes:
        loc = _location(d, config)
        console.print(f"[dim]▫ {escape((loc + '  ' if loc else '') + d.message)}[/dim]")
    if len(boxes) > len(shown_boxes):
        console.print(
            f"[dim]  … and {len(boxes) - len(shown_boxes)} more boxes "
            "(--all-warnings lists them)[/dim]"
        )
    if boxes:
        parts.append(
            f"{len(boxes)} over/underfull {plural_word('box', len(boxes), 'boxes')}"
        )
    console.print(f"[dim]{', '.join(parts)}[/dim]")


def _report(
    config: TexProjectConfig,
    since: float,
    output: str,
    guess: bool,
    returncode: int | None = None,
    all_warnings: bool = False,
) -> bool:
    """Print the diagnostics of one latexmk run; returns whether any error was found."""
    # incremental and nothing changed: no rule ran, so show the last build's logs
    stale_ok = config.build.go_mode is GoMode.REBUILD and "up-to-date" in output
    diags = _collect_diagnostics(config, since, stale_ok=stale_ok)
    if stale_ok:
        console.print(
            "[dim]Nothing changed; showing diagnostics from the last build.[/dim]"
        )
    if returncode is not None and not any(d.kind == "error" for d in diags):
        # the logs hold no error: latexmk's own output may say what went wrong
        diags += [
            d
            for d in parse_latexmk(output, exit_code=returncode).diagnostics
            if d.kind == "error"
            and not d.message.startswith(
                "latexmk reported a failure"
            )  # generic fallback
        ]
    if guess:
        guess_lines(diags)
    _print_diagnostics(diags, config, all_warnings)
    if "gave an error in previous invocation" in output:
        console.print(
            "[yellow]latexmk skipped recompiling after an earlier failure; "
            "rerun with --full.[/yellow]"
        )
    return any(d.kind == "error" for d in diags)
