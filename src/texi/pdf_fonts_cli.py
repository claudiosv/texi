"""texi pdf-fonts: check PDF font sources, outline Type 3 fonts, substitute fonts."""

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.markup import escape
from rich.table import Table

from texi import (
    fontsub,
    pdffont_sources,
    pdffonts,
)
from texi.cli_common import (
    _confirm,
    _pdf_path,
    load_project_config,
)
from texi.pyclack.prompts import intro, outro
from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    pass


PdfFontPaths = Annotated[
    list[Path] | None,
    typer.Argument(help="PDFs to inspect. Default: the build recorder's PDF inputs."),
]


pdf_fonts_app = typer.Typer(
    help="Check PDF font sources, convert outlines, or substitute fonts.",
    no_args_is_help=True,
)


def _print_type3_report(fonts: list[pdffonts.Type3Font]) -> None:
    for f in fonts:
        pages = ", ".join(map(str, f.pages[:15])) + (" …" if len(f.pages) > 15 else "")
        extra = f"; {f.origin}" if f.origin else ""
        if f.kind == "empty" and not f.glyph_kinds:
            extra += "; empty glyph dictionary (no glyph programs)"
        if f.kind == "unknown":
            extra += "; unrecognized drawing instructions, not classified as bitmap"
        if f.glyph_kinds:
            counts = {
                k: list(f.glyph_kinds.values()).count(k)
                for k in sorted(set(f.glyph_kinds.values()))
            }
            extra += "; glyphs: " + ", ".join(f"{n} {k}" for k, n in counts.items())
        console.print(
            f"[orange1]•[/orange1] [bold]{escape(f.name)}[/bold]  "
            f"{f.kind or 'unclassified'}{escape(extra)}  [dim](pages {pages})[/dim]"
        )


def _print_outline_report(report: pdffonts.Report, *, written: bool = True) -> None:
    if report.converted:
        console.print(
            f"[green]✔ Converted {len(report.converted)} vector font(s) to TrueType: "
            f"{escape(', '.join(f.name for f in report.converted))}[/green]"
        )
    for f in report.removed:
        console.print(
            f"[green]✔ Removed unused empty font resource: {escape(f.name)}[/green]"
        )
    for f in report.skipped:
        why = report.errors.get(f.xref) or {
            "bitmap": "contains raster glyphs; outline conversion is unsupported",
            "stroked": "contains stroked paths; outline conversion is unsupported",
            "empty": "only empty glyphs; no outlines to convert",
            "mixed": "mixed glyph types; outline conversion is unsupported",
            "unknown": "unrecognized glyph drawing instructions; this does not mean bitmap",
        }.get(f.kind, f.kind)
        console.print(f"[yellow]{escape(f'Left alone: {f.name} ({why})')}[/yellow]")
    if written:
        console.print(f"[dim]Wrote {escape(str(report.output))}[/dim]")
    if report.remaining:
        console.print(f"[red]✖ {len(report.remaining)} Type 3 font(s) remain:[/red]")
        _print_type3_report(report.remaining)


def _font_build_inputs(required: bool = False) -> pdffont_sources.BuildInputs | None:
    project = Path.cwd()
    if not required and not (project / "texproject.toml").is_file():
        return None
    config = load_project_config(project / "texproject.toml")
    try:
        return pdffont_sources.BuildInputs.read(
            project / config.build.aux_dir / f"{config.jobname}.fls",
            _pdf_path(config),
            project,
        )
    except OSError as e:
        if required:
            console.print(
                f"[red]Error:[/red] cannot read build recorder: {escape(str(e))}"
            )
            raise typer.Exit(code=1) from e
        return None


def _pdf_font_paths(
    pdfs: list[Path] | None,
    *,
    include_built: bool = False,
) -> tuple[list[Path], pdffont_sources.BuildInputs | None]:
    build = _font_build_inputs(required=not pdfs)
    if not pdfs:
        assert build is not None
        pdfs = build.pdfs
        if include_built and build.pdf.is_file():
            pdfs = [build.pdf, *pdfs]
    paths = list(dict.fromkeys(p.resolve() for p in pdfs))
    if not paths:
        console.print("[yellow]No PDF inputs recorded in the build.[/yellow]")
    for pdf in paths:
        if not pdf.is_file():
            console.print(f"[red]Error:[/red] PDF not found: {escape(str(pdf))}")
            raise typer.Exit(code=1)
    return paths, build


def _pdf_display_path(path: Path) -> str:
    return str(
        path.relative_to(Path.cwd()) if path.is_relative_to(Path.cwd()) else path
    )


def _print_pdf_font_group(
    name: str,
    occurrences: list[tuple[Path, pdffonts.Type3Font, pdffont_sources.Source]],
) -> None:
    kinds = sorted({font.kind or "unclassified" for _, font, _ in occurrences})
    glyphs: dict[str, set[str]] = {}
    locations: dict[Path, set[int]] = {}
    source_files: dict[str, set[Path]] = {}
    reasons: dict[str, set[str]] = {}
    for pdf, font, source in occurrences:
        locations.setdefault(pdf, set()).update(font.pages)
        for glyph, kind in font.glyph_kinds.items():
            glyphs.setdefault(kind, set()).add(glyph)
        if source.kind != "empty" and (source.kind != "unknown" or source.files):
            source_files.setdefault(source.kind, set()).update(source.files)
            reasons.setdefault(source.kind, set()).add(source.reason)
    description = ", ".join(kinds)
    if glyphs:
        description += "; glyphs: " + ", ".join(
            f"{len(names)} {kind}" for kind, names in sorted(glyphs.items())
        )
    if "unknown" in kinds:
        description += "; unrecognized drawing instructions, not classified as bitmap"
    if "empty" in kinds and any(not font.glyph_kinds for _, font, _ in occurrences):
        description += "; empty glyph dictionary (no glyph programs)"
    console.print(
        f"[orange1]•[/orange1] [bold]{escape(name)}[/bold]  {escape(description)}"
    )
    found_in = []
    for pdf, pages in locations.items():
        label = "page" if len(pages) == 1 else "pages"
        found_in.append(
            f"{_pdf_display_path(pdf)} ({label} {', '.join(map(str, sorted(pages)))})"
        )
    console.print(f"  {escape(', '.join(found_in))}")
    for kind, files in source_files.items():
        label = {
            "native": "native TeX font",
            "included": "included PDF",
            "empty": "empty resource",
            "unknown": "possible included PDF",
        }[kind]
        paths = ", ".join(_pdf_display_path(p) for p in sorted(files))
        evidence = "; ".join(sorted(reasons[kind]))
        console.print(
            f"[dim]  Source: {escape(f'{label}' + (': ' + paths if paths else '') + f'. {evidence}.')}[/dim]"
        )


def _check_pdf_fonts(pdfs: list[Path] | None) -> None:
    paths, build = _pdf_font_paths(pdfs, include_built=True)
    sources = pdffont_sources.FontSources(build)
    groups: dict[
        str, list[tuple[Path, pdffonts.Type3Font, pdffont_sources.Source]]
    ] = {}
    clean = 0
    for pdf in paths:
        try:
            fonts = pdffonts.classify(pdf)
            origins = sources.attribute(pdf, fonts) if fonts else {}
        except Exception as e:
            console.print(f"[red]Error:[/red] {escape(f'cannot read {pdf}: {e}')}")
            raise typer.Exit(code=1) from e
        if not fonts:
            clean += 1
            continue
        for font in fonts:
            name = re.sub(r"^[A-Z]{6}\+", "", font.name)
            groups.setdefault(name, []).append((pdf, font, origins[font.xref]))
    if groups:
        console.print(f"[orange1]⚠ {len(groups)} Type 3 font(s):[/orange1]")
    for name, occurrences in groups.items():
        _print_pdf_font_group(name, occurrences)
    if groups:
        hints = dict.fromkeys([
            "Run texi pdf-fonts substitute to substitute with matching scalable fonts, followed by texi pdf-fonts outline to convert vector glyphs and remove unreferenced resources.",
            *(
                hint
                for occurrences in groups.values()
                for _, font, source in occurrences
                for hint in pdffont_sources.advice(source, font)
            ),
        ])
        console.print(f"[dim]Hint: {escape(' '.join(hints))}[/dim]")
    if clean:
        other = " other" if groups else ""
        plural = "s" if clean != 1 else ""
        console.print(
            f"[green]✔ Checked {clean}{other} PDF{plural} and found no Type 3 fonts[/green]"
        )
    if groups:
        raise typer.Exit(code=1)


def _confirm_pdf_changes(changes: list[tuple[Path, Path, str]], in_place: bool) -> bool:
    base = Path(os.path.commonpath([str(src.parent) for src, _, _ in changes]))
    count = len(changes)
    console.print(
        f"[bold]Will update {count} PDF{'s' if count != 1 else ''} in {escape(str(base))}[/bold]"
    )
    if in_place:
        console.print("[dim]Backups: <filename>.bak[/dim]")
    rows = Table.grid(padding=(0, 2))
    for src, dst, action in changes:
        label = str(src.relative_to(base))
        if src != dst:
            label += " → " + _pdf_display_path(dst)
        rows.add_row(escape(label), escape(action))
    console.print(rows)
    return _confirm("Apply these changes?")


def _outline_pdf_fonts(
    pdfs: list[Path] | None, output: Path | None, in_place: bool
) -> None:
    discovered = not pdfs
    paths, _ = _pdf_font_paths(pdfs)
    if output is not None and len(paths) != 1:
        raise typer.BadParameter("--output requires exactly one PDF.")
    if output is not None:
        in_place = False
    staged: list[tuple[Path, Path, Path, pdffonts.Report, bytes]] = []
    failed = False
    try:
        for pdf in paths:
            target = pdf if in_place else output or pdf.with_suffix(".fixed.pdf")
            target = target.resolve()
            if not in_place and target == pdf:
                raise typer.BadParameter(
                    "Omit --output to update the input with a backup."
                )
            with tempfile.NamedTemporaryFile(
                dir=target.parent, suffix=".pdf", delete=False
            ) as temp:
                temporary = Path(temp.name)
            try:
                original = hashlib.sha256(pdf.read_bytes()).digest()
                report = pdffonts.convert_outlines(pdf, temporary)
            except Exception as e:
                temporary.unlink(missing_ok=True)
                console.print(
                    f"[red]Error:[/red] {escape(f'cannot convert {pdf}: {e}')}"
                )
                raise typer.Exit(code=1) from e
            if report.remaining:
                failed = True
            if not report.converted and not report.removed:
                temporary.unlink(missing_ok=True)
                if report.remaining:
                    console.print(
                        f"[yellow]{escape(_pdf_display_path(pdf))}: no supported changes[/yellow]"
                    )
                    _print_outline_report(report, written=False)
                continue
            staged.append((pdf, target, temporary, report, original))
        if discovered and staged:
            changes = []
            for pdf, target, _, report, _ in staged:
                actions = []
                glyphs = sum(len(f.glyph_kinds) for f in report.converted)
                if report.converted:
                    actions.append(f"{glyphs} glyphs to convert")
                if report.removed:
                    actions.append(f"remove {len(report.removed)} unused empty font(s)")
                changes.append((pdf, target, "; ".join(actions)))
            if not _confirm_pdf_changes(changes, in_place):
                outro("Cancelled; no PDFs changed.")
                return
        for pdf, _, _, _, original in staged:
            if hashlib.sha256(pdf.read_bytes()).digest() != original:
                console.print(
                    f"[red]Error:[/red] {escape(str(pdf))} changed during preparation; rerun the command."
                )
                raise typer.Exit(code=1)
        for pdf, target, temporary, report, _ in staged:
            if in_place:
                shutil.copy2(pdf, pdf.with_suffix(pdf.suffix + ".bak"))
                shutil.copymode(pdf, temporary)
            temporary.replace(target)
            report.output = target
            console.print(f"[bold]{escape(_pdf_display_path(target))}[/bold]")
            _print_outline_report(report)
        if failed:
            raise typer.Exit(code=1)
        if paths:
            outro("[green]✔ No Type 3 fonts left[/green]")
    finally:
        for _, _, temporary, _, _ in staged:
            temporary.unlink(missing_ok=True)


@pdf_fonts_app.command(
    "check", help="Report Type 3 fonts, their build sources and appropriate fixes."
)
def pdf_fonts_check(pdfs: PdfFontPaths = None) -> None:
    intro("texi pdf-fonts check")
    _check_pdf_fonts(pdfs)


@pdf_fonts_app.command(
    "outline",
    help="Convert vector glyphs and remove unused empty fonts; in-place with .bak by default.",
)
def pdf_fonts_outline(
    pdfs: PdfFontPaths = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Write a separate output (one PDF only)."),
    ] = None,
    in_place: Annotated[
        bool,
        typer.Option(
            "--in-place/--no-in-place",
            help="Overwrite inputs with .bak backups (default); --no-in-place writes .fixed.pdf files.",
        ),
    ] = True,
) -> None:
    intro("texi pdf-fonts outline")
    _outline_pdf_fonts(pdfs, output, in_place)


@pdf_fonts_app.command(
    "substitute", help="Substitute a Type 3 font; in-place with a .bak by default."
)
def substitute_font(
    pdf: Annotated[Path, typer.Argument(help="PDF to repair.")],
    font: Annotated[
        str,
        typer.Argument(help="PDF font name (subset prefix optional when unambiguous)."),
    ],
    font_file: Annotated[
        Path | None, typer.Option(help="Replacement TTF/OTF/TTC file.")
    ] = None,
    font_name: Annotated[
        str | None,
        typer.Option(help="Replacement full/PostScript name; default: PDF font name."),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Write a separate output PDF."),
    ] = None,
    in_place: Annotated[
        bool,
        typer.Option(
            "--in-place/--no-in-place",
            help="Replace input with a .bak (default); --no-in-place writes .substituted.pdf.",
        ),
    ] = True,
) -> None:
    """Verify every glyph mapping and preserve PDF text advances and positions."""
    intro("texi pdf-fonts substitute")
    if output is not None:
        in_place = False
    target = output or pdf.with_suffix(".substituted.pdf")
    if target.resolve() == pdf.resolve():
        raise typer.BadParameter("Omit --output to update the input PDF with a backup.")
    temporary = None
    try:
        matches = fontsub.matching_fonts(pdf, font)
        face = None
        if any(f.kind != "empty" or f.glyph_kinds for f in matches):
            face = fontsub.find_font(font_name or font, font_file)
            console.print(
                f"[dim]Replacement: {escape(str(face.path))} (face {face.index})[/dim]"
            )
        if in_place:
            with tempfile.NamedTemporaryFile(
                dir=pdf.parent, suffix=".pdf", delete=False
            ) as temp:
                temporary = Path(temp.name)
            target = temporary
        count = fontsub.substitute_font(pdf, target, font, face)
        if in_place:
            backup = pdf.with_suffix(pdf.suffix + ".bak")
            shutil.copy2(pdf, backup)
            shutil.copymode(pdf, target)
            target.replace(pdf)
            target = pdf
        if count:
            console.print(
                f"[green]✔ Verified {count} glyph(s); preserved text and positions.[/green]"
            )
        else:
            console.print(
                "[green]✔ Removed unused empty font resource; preserved text and positions.[/green]"
            )
        outro(f"Wrote {escape(str(target))}")
    except Exception as e:
        console.print(f"[red]Error:[/red] {escape(str(e))}")
        raise typer.Exit(code=1) from e
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
