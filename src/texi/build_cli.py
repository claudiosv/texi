"""texi build and the other Build commands: fmt, export, clean, preview, diff, git-diff, build-tree."""

import contextlib
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.filesize import decimal
from rich.markup import escape
from rich.text import Text
from rich.tree import Tree
from typer.core import TyperCommand

from texi import (
    cli_common,
    env_setup,
    gitdiff,
    latexmk_files,
    pdffonts,
    texenv,
    texfmt,
    texscan,
    tools,
)
from texi.cli_common import (
    DebugOpt,
    _debug_cmd,
    _pdf_path,
    _standalone,
    load_project_config,
)
from texi.config import (
    GoMode,
    TexFmtConfig,
    TexProjectConfig,
    Verbosity,
)
from texi.diagnostics import _RUN_RE, _location, _print_diagnostics, _report
from texi.latexmkrc import (
    BIBTEX_LINE_LIMIT,
    MAX_PRINT_LINE,
    _skim_app,
    render_latexmkrc,
)
from texi.logparse_texfmt import parse_texfmt
from texi.pyclack.core import ShimmerProgress
from texi.pyclack.prompts import intro, outro
from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    pass


# Pass the generated .latexmkrc to latexmk via `-norc -r` so it is read exactly once.
EXPLICIT_RC = True


# Piping the rc needs /dev/stdin; elsewhere (Windows) it is always written to disk.
PIPE_RC_SUPPORTED = sys.platform != "win32"


def _tool_path(name: str, env_dir: Path) -> str | None:
    """Where `name` runs from: .texenv/'s bin in a standalone tree (never the system's), else PATH."""
    if _standalone(env_dir):
        env_bin = texenv.env_bin(env_dir)
        return shutil.which(name, path=str(env_bin)) if env_bin else None
    return shutil.which(name)


def _tool_env(env_dir: Path) -> dict[str, str]:
    """Environment for running a TeX tool against .texenv/, as latexmk gets it."""
    env = os.environ.copy()
    if env_dir.exists():
        if _standalone(env_dir):  # only .texenv/ is on TeX's search path
            for name in texenv.SCRUBBED:
                env.pop(name, None)
        env.update(env_setup._texenv_vars(env_dir))
    return env


def _ensure_tools(tools: dict[str, list[str]], label: str) -> dict[str, str]:
    """Paths of TeX Live programs, installing them into .texenv/ first if needed.

    `tools` maps each program to the TeX Live packages that provide it. In a
    standalone tree only .texenv/'s own copies count. Exits 1 if one is missing
    and can't be installed.
    """
    env_dir = Path.cwd() / ".texenv"
    if missing := [name for name in tools if not _tool_path(name, env_dir)]:
        if not env_dir.exists():
            console.print(
                f"[red]{', '.join(missing)} not found.[/red] Run `texi sync` to "
                "create .texenv/, then try again."
            )
            raise typer.Exit(code=1)
        console.print(
            f"[yellow]{', '.join(missing)} not found; installing into .texenv/[/yellow]"
        )
        env_setup._archive_tools(
            list(dict.fromkeys(p for m in missing for p in tools[m])), label
        )
    paths: dict[str, str] = {}
    for name in tools:
        if (path := _tool_path(name, env_dir)) is None:
            console.print(f"[red]Could not install {escape(name)}.[/red]")
            raise typer.Exit(code=1)
        paths[name] = path
    return paths


def _make4ht_missing() -> list[str]:
    """TeX Live packages make4ht needs that aren't usable yet."""
    missing = []
    if not _tool_path("make4ht", Path.cwd() / ".texenv"):
        missing += ["make4ht", "tex4ht"]
    if not tools.kpsewhich("luaxml-domobject.lua"):  # make4ht's domfilters require it
        missing.append("luaxml")
    return missing


def _ensure_make4ht() -> None:
    """Install make4ht and its luaxml dependency into .texenv/ from the archive store."""
    missing = _make4ht_missing()
    if not missing:
        return
    console.print(
        f"[yellow]make4ht is not usable; missing: {', '.join(missing)}[/yellow]"
    )
    env_setup._archive_tools(missing, "make4ht")
    if not _make4ht_missing():
        return
    console.print(f"[red]Could not install {', '.join(missing)}.[/red]")
    raise typer.Exit(code=1)


def _warn_type3(pdf: Path, fls_path: Path | None = None) -> None:
    """Orange warning if the PDF has Type 3 fonts. Never raises: a broken PDF must not fail a build."""
    try:
        if not pdf.is_file():
            return
        fonts = pdffonts.find_type3(pdf)
    except Exception as e:
        console.print(
            f"[dim]{escape(f'Could not check {pdf.name} for Type 3 fonts: {e}')}[/dim]"
        )
        return
    if not fonts:
        return
    names = ", ".join(f.name for f in fonts)
    console.print(
        "[orange1]⚠ "
        + escape(
            f"{len(fonts)} Type 3 font(s) in {pdf.name}: {names}. "
            "ACM does not accept Type 3 fonts."
        )
        + "[/orange1]"
    )
    if fls_path is not None:
        try:
            used_files, _ = latexmk_files.tree_used_paths(fls_path)
        except OSError as e:
            console.print(
                f"[dim]  Could not scan included PDFs: {escape(str(e))}[/dim]"
            )
        else:
            for source in sorted(used_files):
                if source.suffix.lower() != ".pdf" or source == pdf.resolve():
                    continue
                try:
                    source_fonts = pdffonts.find_type3(source)
                except Exception as e:
                    console.print(
                        f"[dim]  {escape(f'Could not check {source}: {e}')}[/dim]"
                    )
                    continue
                if source_fonts:
                    display = (
                        source.relative_to(Path.cwd())
                        if source.is_relative_to(Path.cwd())
                        else source
                    )
                    source_names = ", ".join(f.name for f in source_fonts)
                    console.print(
                        f"[orange1]  {escape(str(display))}: "
                        f"{len(source_fonts)} Type 3 font(s): {escape(source_names)}[/orange1]"
                    )
    console.print(
        '[dim]  matplotlib: plt.rcParams["pdf.fonttype"] = 42 (then re-export the figure)[/dim]'
    )
    console.print("[dim]  Run `texi pdf-fonts check` for details.[/dim]")


def _check_type3(config: TexProjectConfig) -> None:
    if config.build.check_type3:
        _warn_type3(
            _pdf_path(config),
            Path.cwd() / config.build.aux_dir / f"{config.jobname}.fls",
        )


def _watch_captured(
    cmd: list[str],
    env: dict[str, str],
    config: TexProjectConfig,
    guess: bool,
    rc_input: str | None = None,
    all_warnings: bool = False,
) -> None:
    """Run `latexmk -pvc`, printing a diagnostics summary after every rebuild."""
    proc = _popen_captured(cmd, env, rc_input)
    assert proc.stdout is not None
    buf: list[str] = []
    started = time.time()
    try:
        for line in proc.stdout:
            if not buf:
                console.print("[bold blue]Compiling…[/bold blue]")
            buf.append(line)
            if "Watching for updated files" in line:  # latexmk is idle: a cycle ended
                output = "".join(buf)
                failed = _report(
                    config, started, output, guess, all_warnings=all_warnings
                ) or ("Errors, in force_mode" in output or "Failure" in output)
                if not failed:
                    _check_type3(config)
                console.print(
                    "[red]✖ Build failed.[/red]"
                    if failed
                    else "[green]✔ Built.[/green]"
                )
                console.print("[dim]Watching for changes (Ctrl-C to stop)…[/dim]\n")
                buf.clear()
                started = time.time()
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        proc.wait()


def _popen_captured(
    cmd: list[str], env: dict[str, str], rc_input: str | None
) -> subprocess.Popen[str]:
    """Start latexmk with merged, piped output; feed rc_input on stdin if given."""
    proc = subprocess.Popen(
        cmd,
        env=env,
        stdin=subprocess.PIPE if rc_input is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
    )
    if rc_input is not None:
        assert proc.stdin is not None
        proc.stdin.write(rc_input)
        proc.stdin.close()  # latexmk reads the rc until EOF
    return proc


def _run_captured(
    cmd: list[str], env: dict[str, str], rc_input: str | None = None
) -> tuple[int, str]:
    """Run latexmk, hiding its output behind a progress line; returns (exit code, output)."""
    lines: list[str] = []
    with ShimmerProgress(console) as prog:
        prog.on_progress("Compiling")
        proc = _popen_captured(cmd, env, rc_input)
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.append(line)
            if m := _RUN_RE.search(line):
                prog.on_progress(f"{m.group(2).split()[0]} (run {m.group(1)})")
        return proc.wait(), "".join(lines)


def _run_latexmk(
    *,
    strict: bool,
    preview: bool,
    full: bool = False,
    clean: str | None = None,
    silent: bool = False,
    diagnostics: bool = False,
    raw: bool = True,
    guess: bool = False,
    all_warnings: bool = False,
    config: TexProjectConfig | None = None,
) -> None:
    """Generate .latexmkrc (with CLI overrides) and run latexmk in the project.

    `config` replaces the project's texproject.toml when given.
    """
    cwd = Path.cwd()
    env_dir = cwd / ".texenv"

    if config is None:
        config = load_project_config(cwd / "texproject.toml")
    execution = config.build
    execution.halt_on_error = execution.halt_on_error or strict
    if full:
        execution.go_mode = GoMode.FULL_REBUILD
    execution.silent = execution.silent or silent
    execution.diagnostics = execution.diagnostics or diagnostics
    parse_output = not (raw or clean)
    if parse_output:
        execution.file_line_error = True  # lets the log parser report file:line
    execution.force_mode = execution.force_mode and not strict
    execution.preview_mode = False
    execution.preview_continuous_mode = preview
    rc_text = render_latexmkrc(config)
    rc_input: str | None = None
    if execution.write_latexmkrc or not PIPE_RC_SUPPORTED:
        rc_path = cwd / ".latexmkrc"
        rc_path.write_text(rc_text, encoding="utf-8")
        rc_arg = str(rc_path)
        if not execution.silent:
            console.print("[dim]Generated .latexmkrc from texproject.toml[/dim]")
    else:
        rc_input = rc_text
        rc_arg = "/dev/stdin"
        if cli_common.state.debug:
            console.print("[dim]Piping generated latexmkrc to latexmk[/dim]")
    if cli_common.state.debug:
        console.print("[dim]--- generated latexmkrc ---[/dim]")
        console.print(
            rc_text.rstrip("\n"), markup=False, highlight=False, soft_wrap=True
        )
        console.print("[dim]--- end latexmkrc ---[/dim]")

    if MAX_PRINT_LINE > BIBTEX_LINE_LIMIT and config.build.bibtex_use != "never":
        console.print(
            f"[yellow]Warning:[/yellow] max_print_line is {MAX_PRINT_LINE}, above "
            f"BibTeX's line limit ({BIBTEX_LINE_LIMIT}); bibtex may fail with "
            "buffer-size errors."
        )

    env = os.environ.copy()
    if env_dir.exists():
        if _standalone(env_dir):
            for name in texenv.SCRUBBED:
                env.pop(name, None)
        env.update(env_setup._texenv_vars(env_dir))
        env["max_print_line"] = str(MAX_PRINT_LINE)  # Avoid line wrapping in logs
        env["error_line"] = "254"  # longest allowed, keeps error context whole
        env["half_error_line"] = "238"
        if cli_common.state.debug:
            console.print("[dim]Using local .texenv for compilation[/dim]")
    else:
        console.print(
            "[yellow]Warning: .texenv not found. Run `texi sync` for isolated dependencies.[/yellow]"
        )

    if not _standalone(env_dir):
        env_setup._ensure_latexmk()
    elif not (
        (b := texenv.env_bin(env_dir)) and (b / "latexmk").exists()
    ):  # never fall back to the system latexmk
        console.print(
            "[red]latexmk not found in .texenv/. Run `texi sync` to install it.[/red]"
        )
        raise typer.Exit(code=1)
    if cli_common.state.debug:
        console.print(f"[dim]latexmk: {escape(str(shutil.which('latexmk')))}[/dim]")
        changed = {k: v for k, v in env.items() if os.environ.get(k) != v}
        if config.src_dir not in {"", "."}:  # set by the generated .latexmkrc
            src = f"{cwd}/{config.src_dir.strip('/')}//:"
            for k in ("BIBINPUTS", "TEXINPUTS"):
                changed[f"{k} (in .latexmkrc)"] = src + os.environ.get(k, "")
        for k, v in changed.items():
            console.print(f"[dim]env {escape(f'{k}={v}')}[/dim]")
    cmd = ["latexmk", *(["-norc", "-r", rc_arg] if EXPLICIT_RC else [])]
    targets = [str(Path(config.src_dir) / f) for f in config.main_files]
    if missing := [t for t in targets if not (cwd / t).is_file()]:
        console.print(
            f"[red]Error:[/red] source file(s) not found: {', '.join(missing)}"
        )
        raise typer.Exit(code=1)
    if clean:
        cmd.append(clean)
    elif (
        not strict and not execution.silent
    ):  # silent mode runs the engines in batchmode
        cmd.append("-interaction=nonstopmode")
    _debug_cmd(cmd)
    if not execution.silent:
        console.print(f"[bold blue]Running latexmk {clean or ''}...[/bold blue]\n")
    if parse_output and preview:
        _watch_captured(cmd, env, config, guess, rc_input, all_warnings)
        return
    if parse_output:
        started = time.time()
        returncode, output = _run_captured(cmd, env, rc_input)
        if (
            returncode != 0
            and execution.go_mode is GoMode.REBUILD
            and not clean
            and "gave an error in previous invocation" in output
        ):
            # latexmk refuses to retry a rule that failed last time; that is
            # rarely what the user wants (the cause, e.g. a missing package, is fixed)
            console.print(
                "[yellow]latexmk skipped recompiling after an earlier failure; "
                "rebuilding with --full.[/yellow]"
            )
            _run_latexmk(
                strict=strict,
                preview=preview,
                full=True,
                clean=clean,
                silent=silent,
                diagnostics=diagnostics,
                raw=raw,
                guess=guess,
                all_warnings=all_warnings,
                config=config,
            )
            return
        had_errors = _report(config, started, output, guess, returncode, all_warnings)
        if returncode != 0 or had_errors:
            if not had_errors:  # nothing parsed: show the tail
                tail = "".join(output.splitlines(keepends=True)[-25:])
                console.print(f"[dim]{escape(tail)}[/dim]")
                console.print("[dim]Run with --raw for the full latexmk output.[/dim]")
            if returncode == 0:  # force_mode (-f) carried on past the errors
                console.print(
                    "\n[red]✖ Build failed: errors were reported although latexmk "
                    "exited 0 (build.force_mode keeps it going past errors); "
                    "the PDF may be incomplete or broken.[/red]"
                )
            else:
                console.print("\n[red]✖ Build failed.[/red]")
            raise typer.Exit(code=1)
        _check_type3(config)
        outro("[green]✔ Build completed successfully![/green]")
        return
    try:
        subprocess.run(cmd, env=env, check=True, input=rc_input, text=True)
    except subprocess.CalledProcessError as e:
        what = "Clean" if clean else "Build"
        console.print(f"\n[red]✖ {what} failed. Check the logs above.[/red]")
        raise typer.Exit(code=1) from e
    except KeyboardInterrupt:  # normal way to leave -pvc
        if not preview:
            raise
        return
    if not clean:
        _check_type3(config)
    outro(
        "[green]✔ Cleaned[/green]"
        if clean
        else "[green]✔ Build completed successfully![/green]"
    )


StrictOpt = Annotated[
    bool,
    typer.Option(
        "--strict",
        help="Stop at the first error instead of pressing on to produce a PDF.",
    ),
]


FullOpt = Annotated[
    bool,
    typer.Option(
        "--full",
        help="Rebuild everything, even if latexmk thinks nothing changed (go_mode = full-rebuild).",
    ),
]


SilentOpt = Annotated[
    bool,
    typer.Option(
        "--silent", "-s", help="Reduce output to errors and the final status."
    ),
]


DiagnosticsOpt = Annotated[
    bool,
    typer.Option(
        "--diagnostics", help="Show latexmk's internal decisions (very verbose)."
    ),
]


RawOpt = Annotated[
    bool,
    typer.Option(
        "--raw", help="Show latexmk's full output instead of a cleaned-up summary."
    ),
]


GuessOpt = Annotated[
    bool,
    typer.Option(
        "--guess-lines",
        help="Estimate a line (marked ~) for warnings that TeX gives none.",
    ),
]


AllWarningsOpt = Annotated[
    bool,
    typer.Option(
        "--all-warnings",
        help="List every warning and over/underfull box, not just the first few.",
    ),
]


RmPdfOpt = Annotated[
    bool,
    typer.Option(
        "--rm-pdf",
        help="Delete the old PDF first, so a failed build leaves none behind.",
    ),
]


def _remove_pdf() -> None:
    config = load_project_config(Path.cwd() / "texproject.toml")
    output_file = _pdf_path(config)
    if output_file.exists():
        console.print(f"[dim]Removing existing output file: {output_file}[/dim]")
        output_file.unlink()


# Commands register here; texi.cli adds them to its own app.
app = typer.Typer()


@app.command(
    help="Compile the project to PDF with latexmk, using the settings in texproject.toml.",
    rich_help_panel="Build",
)
def build(
    strict: StrictOpt = False,
    full: FullOpt = False,
    silent: SilentOpt = False,
    diagnostics: DiagnosticsOpt = False,
    raw: RawOpt = False,
    guess: GuessOpt = False,
    all_warnings: AllWarningsOpt = False,
    rm_pdf: RmPdfOpt = False,
    _debug: DebugOpt = False,
) -> None:
    """Generate .latexmkrc and compile the project."""
    intro("texi build")
    if rm_pdf:
        _remove_pdf()
    _run_latexmk(
        strict=strict,
        preview=False,
        full=full,
        silent=silent,
        diagnostics=diagnostics,
        raw=raw,
        guess=guess,
        all_warnings=all_warnings,
    )


def texfmt_config(cfg: TexFmtConfig) -> str:
    """Render `[tex-fmt]` as a tex-fmt config (flat, hyphenated keys)."""
    lines = []
    for key, value in cfg.model_dump().items():
        if value is None or value == []:
            continue
        if isinstance(value, bool):
            value = str(value).lower()
        elif isinstance(value, list):
            value = "[" + ", ".join(map(env_setup._toml_str, value)) + "]"
        elif isinstance(value, str):
            value = env_setup._toml_str(value)
        lines.append(f"{key.replace('_', '-')} = {value}")
    return "\n".join(lines) + "\n"


def _tex_fmt_binary(env_dir: Path) -> Path | None:
    """The project's own tex-fmt (installed on demand into a standalone tree), else the one on PATH."""
    if (b := texenv.env_bin(env_dir)) and (own := b / texfmt.BINARY).is_file():
        return own
    if _standalone(env_dir) and (
        own := env_setup._install_tex_fmt(env_dir, update=False)
    ):
        return own
    return Path(found) if (found := shutil.which("tex-fmt")) else None


@app.command(
    help="Tidy your .tex files with tex-fmt, using the \\[tex-fmt] settings in texproject.toml.",
    rich_help_panel="Build",
)
def fmt(
    files: Annotated[
        list[Path] | None,
        typer.Argument(help="Files to format. Default: every .tex file under src_dir."),
    ] = None,
    check: bool = typer.Option(
        False,
        "--check",
        "-c",
        help="Only report files that need formatting; change nothing.",
    ),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Show tex-fmt's info messages."
    ),
    quiet: bool = typer.Option(
        False,
        "--quiet",
        "-q",
        help="Print nothing, not even tex-fmt's output; only the exit code reports failure. Not with --check.",
    ),
    trace: bool = typer.Option(False, "--trace", help="Show tex-fmt's trace messages."),
    error: bool = typer.Option(False, "--error", help="Show only errors."),
    warn: bool = typer.Option(
        False, "--warn", help="Show errors and warnings (tex-fmt's default)."
    ),
    info: bool = typer.Option(
        False, "--info", help="Show info messages too (same as --verbose)."
    ),
    raw: bool = typer.Option(
        False,
        "--raw",
        help="Print tex-fmt's output as is, without parsing it. --debug does the same.",
    ),
    _debug: DebugOpt = False,
) -> None:
    """Format .tex files with tex-fmt, using settings from [tex-fmt] in texproject.toml."""
    levels: list[Verbosity] = [
        level
        for level, on in (
            ("info", verbose or info),
            ("error", error),
            ("trace", trace),
            ("warn", warn),
        )
        if on
    ]
    if len(levels) > 1:
        msg = "Use only one of --error, --warn, --info/--verbose and --trace."
        raise typer.BadParameter(msg)
    if quiet and check:
        msg = "--quiet cannot be combined with --check."
        raise typer.BadParameter(msg)
    if not quiet:
        intro("texi fmt")
    cwd = Path.cwd()
    config = load_project_config(cwd / "texproject.toml")
    if levels:
        config.tex_fmt.verbosity = levels[0]
    tex_fmt = _tex_fmt_binary(cwd / ".texenv")
    if tex_fmt is None:
        console.print(
            "[red]tex-fmt not found.[/red] Run `texi sync` to install it into .texenv/, "
            "or `brew install tex-fmt` / `cargo install tex-fmt`."
        )
        raise typer.Exit(code=1)
    skip_dirs = [
        cwd / d
        for d in (config.build.out_dir, config.build.aux_dir, config.build.out2_dir)
        if d
    ]
    targets = files or sorted(
        f
        for f in (cwd / config.src_dir).rglob("*.tex")
        # never the packages in .texenv/ or other hidden dirs, nor build output
        if not any(
            p.startswith(".") for p in f.relative_to(cwd / config.src_dir).parts[:-1]
        )
        and not any(d in f.parents for d in skip_dirs)
    )
    if not targets:
        if not quiet:
            console.print("[yellow]No .tex files found.[/yellow]")
        return
    # The config goes in over stdin, so no temp file. --config alone is enough: it
    # takes precedence over any tex-fmt.toml on disk, while --noconfig would
    # ignore it too.
    cmd = [
        str(tex_fmt),
        "--config",
        "/dev/stdin",
        *(["--check"] if check else []),
        *map(str, targets),
    ]
    _debug_cmd(cmd)
    run = subprocess.run(
        cmd,
        input=texfmt_config(config.tex_fmt),
        text=True,
        check=False,
        stdout=subprocess.DEVNULL if quiet else None,
        # tex-fmt logs to stderr: captured and shown in texi's own style, unless --raw/--debug
        stderr=subprocess.DEVNULL
        if quiet
        else None
        if (raw or cli_common.state.debug)
        else subprocess.PIPE,
    )
    if not quiet and not (raw or cli_common.state.debug):
        diags = parse_texfmt(
            run.stderr or "", formatted=not check
        )  # the file changed unless --check
        for d in diags:
            if d.file and not Path(d.file).is_absolute():
                d.file = str(cwd / d.file)  # tex-fmt echoes the path as given
        for d in diags:
            if d.kind == "info":
                loc = _location(d, config)
                where = f"{escape(loc)}  " if loc else ""
                console.print(f"[dim]· {where}{escape(d.message)}[/dim]")
                for c in d.context:
                    console.print(f"    [dim]{escape(c[:100])}[/dim]")
        _print_diagnostics(diags, config, all_warnings=True)
    if run.returncode != 0:
        if not quiet:
            console.print("[red]✖ tex-fmt reported problems.[/red]")
        raise typer.Exit(code=1)
    if quiet:
        return
    outro(
        "[green]✔ Formatting is up to date[/green]"
        if check
        else "[green]✔ Formatted[/green]"
    )


class ExportFormat(StrEnum):
    MARKDOWN = "markdown"  # pandoc
    HTML = "html"  # pandoc
    TEX4HT = "tex4ht"  # make4ht
    LATEXML = "latexml"  # latexmlc
    EXPAND = "expand"  # latexpand: one .tex file with every \input inlined


_EXPORT_HINTS = {
    "pandoc": "brew install pandoc",
    "make4ht": "texi add make4ht tex4ht luaxml",
    "latexmlc": "brew install latexml",
    "latexpand": "texi add latexpand",
}


@app.command(
    help="Convert the document to Markdown or HTML (pandoc, TeX4ht or LaTeXML), or expand it into one .tex file (latexpand), in build/export/.",
    rich_help_panel="Build",
)
def export(
    fmt: Annotated[
        ExportFormat,
        typer.Argument(
            help="markdown or html (pandoc), tex4ht (make4ht), latexml (latexmlc), expand (latexpand)."
        ),
    ],
    _debug: DebugOpt = False,
) -> None:
    """Export every file in `targets` to Markdown/HTML via pandoc, TeX4ht (make4ht) or LaTeXML, or expand it with latexpand."""
    intro(f"texi export {fmt.value}")
    cwd = Path.cwd()
    config = load_project_config(cwd / "texproject.toml")
    src = (cwd / config.src_dir).resolve()
    mains = config.main_files
    for main in mains:
        if not (src / main).is_file():
            console.print(f"[red]Error:[/red] source file not found: {src / main}")
            raise typer.Exit(code=1)
    out_dir = cwd / "build" / "export" / fmt.value
    aux_dir = (cwd / config.build.aux_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    bibs = sorted(src.rglob("*.bib"))

    tool = {
        ExportFormat.MARKDOWN: "pandoc",
        ExportFormat.HTML: "pandoc",
        ExportFormat.TEX4HT: "make4ht",
        ExportFormat.LATEXML: "latexmlc",
        ExportFormat.EXPAND: "latexpand",
    }[fmt]
    env_dir = cwd / ".texenv"
    # TeX Live programs come from .texenv/ (only from there in a standalone tree)
    if fmt is ExportFormat.TEX4HT:
        _ensure_make4ht()
        program = _tool_path(tool, env_dir)
    elif fmt is ExportFormat.EXPAND:
        program = _ensure_tools({tool: [tool]}, tool)[tool]
    else:
        program = shutil.which(tool)
    if program is None:
        console.print(f"[red]{tool} not found.[/red] Try `{_EXPORT_HINTS[tool]}`.")
        raise typer.Exit(code=1)

    env = _tool_env(env_dir)
    targets: list[Path] = []
    for main in mains:
        name = Path(main).stem  # one output per target
        match fmt:
            case ExportFormat.MARKDOWN | ExportFormat.HTML:
                cmd = [program, main, "-f", "latex"]
                if fmt is ExportFormat.HTML:
                    cmd += ["-t", "html5", "-s", "--math-method=mathjax"]
                    target = out_dir / f"{name}.html"
                else:
                    cmd += ["-t", "markdown"]
                    target = out_dir / f"{name}.md"
                if bibs:
                    cmd += ["--citeproc", *(f"--bibliography={b}" for b in bibs)]
                cmd += ["-o", str(target)]
            case ExportFormat.TEX4HT:
                target = out_dir

                # make4ht mangles absolute -B/-d paths (nests them under the build dir
                # and leaves output in the source dir), so pass them relative to src.
                def rel(p: str | Path, src: str | Path = src) -> str:
                    return os.path.relpath(p, src)

                cmd = [
                    program,
                    "-u",
                    "-B",
                    rel(aux_dir),
                    "-d",
                    rel(target),
                    main,
                    "mathml",
                ]
            case ExportFormat.LATEXML:
                target = out_dir / f"{name}.html"
                cmd = [program, main, f"--dest={target}"]
            case ExportFormat.EXPAND:
                target = out_dir / f"{name}.tex"
                cmd = [program, main, "-o", str(target)]
        _debug_cmd(cmd)
        try:
            subprocess.run(
                cmd, cwd=src, env=env, check=True
            )  # run in src_dir so \input/.bib resolve
        except subprocess.CalledProcessError as e:
            console.print(
                f"\n[red]✖ {tool} failed on {escape(main)}. Check the logs above.[/red]"
            )
            raise typer.Exit(code=1) from e
        targets.append(target)
    shown = ", ".join(escape(str(t.relative_to(cwd))) for t in dict.fromkeys(targets))
    outro(f"[green]✔ Exported to {shown}[/green]")


@app.command(
    help="Delete generated build files (latexmk -c). Add --all to delete the PDF too (-C).",
    rich_help_panel="Build",
)
def clean(
    all_files: bool = typer.Option(
        False, "--all", help="Also delete the PDF and other final outputs (latexmk -C)."
    ),
    _debug: DebugOpt = False,
) -> None:
    """Delete generated files with latexmk."""
    intro("texi clean")
    _run_latexmk(strict=False, preview=False, clean="-C" if all_files else "-c")


@app.command(
    help="Build, open the PDF viewer, and rebuild automatically whenever you save. Ctrl-C to stop.",
    rich_help_panel="Build",
)
def preview(
    strict: StrictOpt = False,
    full: FullOpt = False,
    silent: SilentOpt = False,
    diagnostics: DiagnosticsOpt = False,
    raw: RawOpt = False,
    guess: GuessOpt = False,
    all_warnings: AllWarningsOpt = False,
    rm_pdf: RmPdfOpt = False,
    _debug: DebugOpt = False,
) -> None:
    """Build, open the viewer, and rebuild on every change (latexmk -pvc). Ctrl-C to stop."""
    intro("texi preview")
    if rm_pdf:
        _remove_pdf()
    _run_latexmk(
        strict=strict,
        preview=True,
        full=full,
        silent=silent,
        diagnostics=diagnostics,
        raw=raw,
        guess=guess,
        all_warnings=all_warnings,
    )


class _RawArgsCommand(TyperCommand):
    """Records a `--` argument in ctx.meta["dashdash"] and removes it before parsing.

    git-diff needs to know about `--` (`OLD --` means the working tree), which
    the parser would drop; removed up front, options after it still parse.
    """

    def parse_args(self, ctx, args):
        ctx.meta["dashdash"] = "--" in args
        return super().parse_args(ctx, [a for a in args if a != "--"])


def _ensure_markup_packages(diff: str, new: str, env_dir: Path) -> None:
    """Install the packages latexdiff's markup loads (ulem, changebar, ...) if they're missing."""
    added = texscan.loaded_names(diff.encode()) - texscan.loaded_names(new.encode())
    missing = sorted(
        name
        for name in added
        if not tools.kpsewhich(f"{name}.sty") and not tools.kpsewhich(f"{name}.cls")
    )
    if not missing:
        return
    if not env_dir.exists():
        console.print(
            f"[yellow]latexdiff's markup needs {', '.join(missing)}, which TeX "
            "can't find; the build may fail.[/yellow]"
        )
        return
    packages = env_setup.resolve_dependencies(missing, console)
    console.print(
        f"[yellow]latexdiff's markup needs {', '.join(packages)}; "
        "installing into .texenv/[/yellow]"
    )
    env_setup._archive_tools(packages, ", ".join(packages))


def _open_pdf(pdf: Path, config: TexProjectConfig) -> None:
    """Open `pdf` in the configured previewer, Skim, or the system's default viewer."""
    if previewer := config.build.pdf_previewer:
        # latexmk's placeholders: %S is the file, %O the options (none here)
        cmd = [
            str(pdf) if w == "%S" else w for w in shlex.split(previewer) if w != "%O"
        ]
        if str(pdf) not in cmd:
            cmd.append(str(pdf))
    elif sys.platform == "darwin":
        cmd = ["open", *(["-a", "Skim"] if _skim_app() else []), str(pdf)]
    elif sys.platform == "win32":
        os.startfile(pdf)  # noqa: S606 (opens the PDF viewer)
        return
    else:
        cmd = ["xdg-open", str(pdf)]
    _debug_cmd(cmd)
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # the viewer outlives texi
        )
    except OSError as e:
        console.print(
            f"[yellow]Could not open the PDF viewer ({escape(str(e))}).[/yellow]"
        )


def _run_tool(cmd: list[str], *, cwd: Path, env: dict[str, str]) -> str:
    """Run a helper (latexpand, latexdiff) and return its stdout; exit 1 on failure."""
    _debug_cmd(cmd)
    result = subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        console.print(
            f"[red]✖ {escape(Path(cmd[0]).name)} failed:[/red]\n{escape(result.stderr.strip())}"
        )
        raise typer.Exit(code=1)
    return result.stdout


@dataclass(frozen=True)
class _DiffSide:
    """One side of a diff: the main file `main`, found in directory `src`."""

    label: str  # how messages name it: a revision, a path, "the working tree"
    src: Path
    main: str


@dataclass(frozen=True)
class _DiffTrees:
    old: _DiffSide
    new: _DiffSide
    project: Path  # a writable copy of the new project root, where the diff is built


DiffMainOpt = Annotated[
    str | None,
    typer.Option(
        "--main",
        help="Main .tex file, relative to src_dir. Default: the only file in targets.",
    ),
]


DiffOutputOpt = Annotated[
    Path | None,
    typer.Option(
        "--output",
        "-o",
        help="Where to write the PDF. Default: <out_dir>/<jobname>-diff.pdf.",
    ),
]


DiffViewOpt = Annotated[
    bool | None,
    typer.Option(
        "--view/--no-view",
        help="Open the PDF when done. Default: open it unless --output is given.",
    ),
]


KeepTmpOpt = Annotated[
    bool,
    typer.Option("--keep-tmp", help="Keep the temporary copies for debugging."),
]


def _latexdiff_build(
    prepare: Callable[[Path, TexProjectConfig, str], _DiffTrees],
    *,
    latexdiff_args: list[str],
    main: str | None,
    output: Path | None,
    view: bool | None,
    keep_tmp: bool,
    strict: bool,
    silent: bool,
    raw: bool,
) -> None:
    """Diff two versions of the project with latexdiff and compile the result.

    `prepare(tmp, config, main)` lays out both versions under `tmp` and says
    where they are. Each side's main file is flattened with latexpand, the
    latexdiff output replaces the new project's main file, and texi's build
    compiles it with the current texproject.toml and .texenv/.
    """
    cwd = Path.cwd()
    config = load_project_config(cwd / "texproject.toml")
    if main is None:
        if len(config.main_files) != 1:
            console.print(
                "[red]Error:[/red] texproject.toml lists "
                f"{len(config.main_files)} main files; choose one with --main."
            )
            raise typer.Exit(code=1)
        main = config.main_files[0]
    config.build.default_files = [main]
    env_dir = cwd / ".texenv"
    if not _standalone(env_dir):
        env_setup._ensure_latexmk()  # here, not in the temporary tree, whose .texenv is a link
    programs = _ensure_tools(
        {"latexdiff": ["latexdiff"], "latexpand": ["latexpand"]}, "latexdiff"
    )
    env = _tool_env(env_dir)

    tmp = Path(tempfile.mkdtemp(prefix="texi-diff-"))
    try:
        trees = prepare(tmp, config, main)
        console.print(
            f"[dim]{escape(f'Comparing {trees.old.label} with {trees.new.label}')}[/dim]"
        )
        flat: dict[str, Path] = {}
        for name, side in (("old", trees.old), ("new", trees.new)):
            if not (side.src / side.main).is_file():
                console.print(
                    "[red]Error:[/red] "
                    + escape(f"{side.main} does not exist in {side.label}.")
                )
                raise typer.Exit(code=1)
            # one file per side, with every \input inlined, so latexdiff sees it all
            flat[name] = tmp / f"{name}-flat.tex"
            flat[name].write_text(
                _run_tool([programs["latexpand"], side.main], cwd=side.src, env=env),
                encoding="utf-8",
            )

        diff = _run_tool(
            [
                programs["latexdiff"],
                *latexdiff_args,
                str(flat["old"]),
                str(flat["new"]),
            ],
            cwd=tmp,
            env=env,
        )
        _ensure_markup_packages(diff, flat["new"].read_text(encoding="utf-8"), env_dir)
        target = trees.new.src / trees.new.main
        target.rename(target.with_name(target.name + ".orig"))
        target.write_text(diff, encoding="utf-8")
        shutil.copy2(cwd / "texproject.toml", trees.project / "texproject.toml")
        if env_dir.exists():
            (trees.project / ".texenv").symlink_to(
                env_dir.resolve(), target_is_directory=True
            )

        with contextlib.chdir(trees.project):
            _run_latexmk(
                strict=strict,
                preview=False,
                silent=silent,
                raw=raw,
                config=config,
            )
            built = _pdf_path(config)
        if not built.is_file():
            console.print(
                f"[red]Error:[/red] latexmk did not produce {escape(built.name)}."
            )
            raise typer.Exit(code=1)
        if output is None:
            final_dir = config.build.out2_dir or config.build.out_dir
            dest = cwd / final_dir / f"{config.jobname}-diff.pdf"
        else:
            dest = output if output.is_absolute() else cwd / output
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(built, dest)
    finally:
        if keep_tmp:
            console.print(f"[dim]Kept temporary files in {escape(str(tmp))}[/dim]")
        else:
            shutil.rmtree(tmp, ignore_errors=True)

    if view if view is not None else output is None:
        _open_pdf(dest, config)
    shown = dest.relative_to(cwd) if dest.is_relative_to(cwd) else dest
    outro(f"[green]✔ Wrote {escape(str(shown))}[/green]")


def _path_side(path: Path, src_dir: str, main: str) -> _DiffSide:
    """The old version given as its main .tex file, or as a copy of the project directory."""
    if path.is_file():
        return _DiffSide(str(path), path.parent, path.name)
    if not path.is_dir():
        console.print(f"[red]Error:[/red] {escape(str(path))} does not exist.")
        raise typer.Exit(code=1)
    # a copy of the project root, or a flat folder holding the main file
    for src in (path / src_dir, path):
        if (src / main).is_file():
            return _DiffSide(str(path), src, main)
    return _DiffSide(str(path), path / src_dir, main)  # reported as missing


def _copy_project(root: Path, dest: Path, config: TexProjectConfig) -> None:
    """Copy the project at `root` to `dest`, leaving out .texenv/, VCS data and build output."""
    skip_top = {".texenv"} | {
        Path(d).parts[0]
        for d in (config.build.out_dir, config.build.aux_dir, config.build.out2_dir)
        if d and not Path(d).is_absolute() and Path(d).parts
    }

    def ignore(directory: str, names: list[str]) -> set[str]:
        skip = {n for n in names if n in {".git", ".hg", ".svn"}}
        if Path(directory) == root:
            skip |= skip_top & set(names)
        return skip

    shutil.copytree(root, dest, ignore=ignore, symlinks=False)


@app.command(
    name="diff",
    options_metavar="[OPTIONS] OLD [NEW]",
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
    help=(
        "Compile a PDF that marks the changes between two versions of the document "
        "with latexdiff, without git.\n\n"
        "[cyan]texi diff old/[/cyan]: an older copy of the project against this one.\n\n"
        "[cyan]texi diff submitted.tex[/cyan]: an older main file (with its \\input "
        "files beside it) against this project.\n\n"
        "[cyan]texi diff v1/ v2/[/cyan]: two copies of the project, built with this "
        "project's settings.\n\n"
        "Other options go to latexdiff (write them as --option=value), e.g. "
        "[cyan]--type=CHANGEBAR[/cyan]."
    ),
    rich_help_panel="Build",
)
def diff(
    ctx: typer.Context,
    main: DiffMainOpt = None,
    output: DiffOutputOpt = None,
    view: DiffViewOpt = None,
    keep_tmp: KeepTmpOpt = False,
    strict: StrictOpt = False,
    silent: SilentOpt = False,
    raw: RawOpt = False,
    _debug: DebugOpt = False,
) -> None:
    """Diff an older version of the document (a file or a directory) against a newer one."""
    intro("texi diff")
    paths = [a for a in ctx.args if not a.startswith("-")]
    if not 1 <= len(paths) <= 2:
        console.print(
            "[red]Error:[/red] expected OLD [NEW]: a file or directory, then a directory."
        )
        raise typer.Exit(code=1)
    old = Path(paths[0])
    new = Path(paths[1]) if len(paths) == 2 else Path.cwd()
    if not new.is_dir():
        console.print(
            f"[red]Error:[/red] NEW must be a project directory, not {escape(str(new))}."
        )
        raise typer.Exit(code=1)
    new_label = "this project" if len(paths) == 1 else str(new)

    def prepare(tmp: Path, config: TexProjectConfig, main: str) -> _DiffTrees:
        project = tmp / "new"
        _copy_project(new.resolve(), project, config)
        return _DiffTrees(
            _path_side(old, config.src_dir, main),
            _DiffSide(new_label, project / config.src_dir, main),
            project,
        )

    _latexdiff_build(
        prepare,
        latexdiff_args=[a for a in ctx.args if a.startswith("-")],
        main=main,
        output=output,
        view=view,
        keep_tmp=keep_tmp,
        strict=strict,
        silent=silent,
        raw=raw,
    )


@app.command(
    name="git-diff",
    options_metavar="[OPTIONS] OLD [NEW | --]",
    cls=_RawArgsCommand,
    context_settings={"ignore_unknown_options": True, "allow_extra_args": True},
    help=(
        "Like [cyan]texi diff[/cyan], for git revisions.\n\n"
        "[cyan]texi git-diff HEAD^[/cyan]: previous commit against the latest one.\n\n"
        "[cyan]texi git-diff HEAD --[/cyan]: latest commit against the working tree.\n\n"
        "[cyan]texi git-diff main HEAD[/cyan]: branch main against the latest commit.\n\n"
        "[cyan]texi git-diff --type=CHANGEBAR HEAD^[/cyan]: other options go to latexdiff "
        "(write them as --option=value)."
    ),
    rich_help_panel="Build",
)
def git_diff(
    ctx: typer.Context,
    main: DiffMainOpt = None,
    output: DiffOutputOpt = None,
    view: DiffViewOpt = None,
    keep_tmp: KeepTmpOpt = False,
    strict: StrictOpt = False,
    silent: SilentOpt = False,
    raw: RawOpt = False,
    _debug: DebugOpt = False,
) -> None:
    """Diff two revisions (or a revision and the working tree) with latexdiff and compile the result."""
    intro("texi git-diff")
    cwd = Path.cwd()
    try:
        revs = gitdiff.parse_args(ctx.args, dashdash=ctx.meta.get("dashdash", False))
        top, prefix = gitdiff.repo_info(cwd)
        old_sha = gitdiff.resolve(revs.old, cwd)
        new_sha = (
            None if revs.new == gitdiff.WORKTREE else gitdiff.resolve(revs.new, cwd)
        )
    except gitdiff.GitError as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise typer.Exit(code=1) from e
    new_label = "the working tree" if new_sha is None else revs.new

    def prepare(tmp: Path, config: TexProjectConfig, main: str) -> _DiffTrees:
        try:
            gitdiff.export_rev(old_sha, prefix, tmp / "old", top)
            if new_sha is None:
                gitdiff.export_worktree(prefix, tmp / "new", top)
            else:
                gitdiff.export_rev(new_sha, prefix, tmp / "new", top)
        except gitdiff.GitError as e:
            console.print(f"[red]Error:[/red] {escape(str(e))}")
            raise typer.Exit(code=1) from e
        project = tmp / "new" / prefix
        return _DiffTrees(
            _DiffSide(revs.old, tmp / "old" / prefix / config.src_dir, main),
            _DiffSide(new_label, project / config.src_dir, main),
            project,
        )

    _latexdiff_build(
        prepare,
        latexdiff_args=revs.latexdiff_args,
        main=main,
        output=output,
        view=view,
        keep_tmp=keep_tmp,
        strict=strict,
        silent=silent,
        raw=raw,
    )


def _build_tree_file_icon(path: Path) -> str:
    match path.suffix.lower():
        case ".tex" | ".ltx" | ".sty" | ".cls":
            return "📝 "
        case ".pdf":
            return "📕 "
        case (
            ".png"
            | ".jpg"
            | ".jpeg"
            | ".gif"
            | ".webp"
            | ".svg"
            | ".eps"
            | ".ps"
            | ".tif"
            | ".tiff"
            | ".bmp"
            | ".avif"
            | ".heic"
            | ".mps"
        ):
            return "🖼️ "
        case ".bib":
            return "📚 "
        case ".py":
            return "🐍 "
        case _:
            return "📄 "


@app.command(
    name="build-tree",
    help="Show which files the last build actually read, as a directory tree.",
    rich_help_panel="Build",
)
def build_tree(
    project_dir: Path | None = None,
    fls_filename: str | None = None,
    bib: Annotated[
        bool,
        typer.Option(
            "--bib",
            help="Only list the .bib files the build read (also outside the project).",
        ),
    ] = False,
) -> None:
    if project_dir is None:
        project_dir = Path.cwd()
    config = load_project_config(project_dir / "texproject.toml")
    fls_filename = fls_filename or f"{config.jobname}.fls"
    fls_path = project_dir / config.build.aux_dir / fls_filename
    if not fls_path.exists():
        console.print(
            f"Error: {fls_filename} not found. Is your project built? Did you specify the correct filename (default: main.fls)?"
        )
        return

    used_files, used_folders = latexmk_files.tree_used_paths(fls_path)
    # bibtex/biber inputs are only in .fdb_latexmk, not in the pdflatex .fls
    pf = latexmk_files.ProjectFiles.from_build(
        project_dir / config.build.aux_dir, Path(fls_filename).stem
    )
    for p in pf.all_inputs():
        if p.is_file():
            rp = p.resolve()
            used_files.add(rp)
            used_folders.add(rp.parent)
    bibs = sorted({p.resolve() for p in pf.bib_files()})
    if bib:
        for p in bibs:
            console.print(str(p), soft_wrap=True, markup=False, highlight=False)
        return

    def walk_directory(current_dir: Path, tree: Tree) -> None:
        # Sort dirs first then by filename
        paths = sorted(
            Path(current_dir).iterdir(),
            key=lambda path: (path.is_file(), path.name.lower()),
        )
        for path in paths:
            # Remove hidden files
            if path.name.startswith("."):
                continue
            if path.is_dir() and path.resolve() in used_folders:
                style = "dim" if path.name.startswith("__") else ""
                branch = tree.add(
                    f"[bold magenta]:open_file_folder: [link file://{path}]{escape(path.name)}",
                    style=style,
                    guide_style=style,
                )
                walk_directory(path, branch)
            elif path.is_file() and path.resolve() in used_files:
                text_filename = Text(path.name, "green")
                text_filename.highlight_regex(r"\..*$", "bold red")
                text_filename.stylize(f"link file://{path}")
                file_size = path.stat().st_size
                text_filename.append(f" ({decimal(file_size)})", "blue")
                tree.add(Text(_build_tree_file_icon(path)) + text_filename)

    tree = Tree(
        f":open_file_folder: [link file://{project_dir.resolve()}]{project_dir}",
        guide_style="bold bright_blue",
    )
    walk_directory(project_dir, tree)
    root = project_dir.resolve()
    outside = [p for p in bibs if root not in p.parents]
    if outside:
        branch = tree.add(
            "[bold magenta]:open_file_folder: outside project (.bib only)"
        )
        for p in outside:
            name = Text(str(p), "green")
            name.stylize(f"link file://{p}")
            name.append(f" ({decimal(p.stat().st_size)})", "blue")
            branch.add(Text(_build_tree_file_icon(p)) + name)
    console.print(tree)
