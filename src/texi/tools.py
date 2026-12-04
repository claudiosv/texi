"""Wrappers around the TeX Live maintenance tools, and the checks of `texi doctor`."""

import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

_ENGINE_FMT = {
    "pdflatex": ("pdftex", "pdflatex.fmt"),
    "lualatex": ("luahbtex", "lualatex.fmt"),
    "xelatex": ("xetex", "xelatex.fmt"),
}

#: Lines of a failed command's output kept in :class:`ToolError`.
_ERROR_TAIL = 20


class ToolError(Exception):
    """A TeX tool is missing or failed; the message names the command and shows its output."""


def _call(cmd: list[str], *, ok: tuple[int, ...] = (0,)) -> str:
    """Run ``cmd`` and return its stdout.

    The terminal is not handed to it, except that ``sudo`` still asks for a
    password on the terminal itself.

    Raises
    ------
    ToolError
        The program does not exist, or exited with a code not in ``ok``.
    """
    try:
        r = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except FileNotFoundError as e:
        msg = f"{cmd[0]}: command not found"
        raise ToolError(msg) from e
    except OSError as e:
        msg = f"{cmd[0]}: {e}"
        raise ToolError(msg) from e
    if r.returncode not in ok:
        output = (r.stderr.strip() or r.stdout.strip()).splitlines()[-_ERROR_TAIL:]
        msg = f"{' '.join(cmd)} failed (exit {r.returncode})"
        if output:
            msg += ":\n" + "\n".join(output)
        raise ToolError(msg)
    return r.stdout


def kpsewhich(*args: str) -> list[str]:
    """Run kpsewhich; returns one path per output line."""
    # exit 1 just means "not found"
    return _call(["kpsewhich", *args], ok=(0, 1)).splitlines()


def _run_sys(name: str, args: tuple[str, ...], sudo: bool) -> str:
    return _call(["sudo", name, *args] if sudo else [name, *args])


def fmtutil_sys(*args: str, sudo: bool = True) -> str:
    """Rebuild system formats (`--all` by default); via sudo unless the tree is writable."""
    return _run_sys("fmtutil-sys", args or ("--all",), sudo)


def fmtutil_user(*args: str) -> str:
    """Rebuild user-level formats (`--all` by default)."""
    return _call(["fmtutil-user", *(args or ("--all",))])


def updmap_sys(*args: str, sudo: bool = True) -> str:
    """Regenerate system font maps; via sudo unless the tree is writable."""
    return _run_sys("updmap-sys", args, sudo)


def updmap_user(*args: str) -> str:
    """Regenerate user-level font maps."""
    return _call(["updmap-user", *args])


def luaotfload_update(*args: str) -> str:
    """Rebuild the LuaTeX font name database (`--update` by default)."""
    return _call(["luaotfload-tool", *(args or ("--update",))])


def format_paths(engine: str = "pdflatex") -> list[str]:
    """All visible copies of an engine's format; >1 means a stale user format may shadow the system one."""
    kpse_engine, fmt = _ENGINE_FMT[engine]
    return kpsewhich("--all", f"--engine={kpse_engine}", fmt)


# --- texi doctor ---------------------------------------------------------------

#: Engines `texi doctor` knows.
ENGINES = tuple(_ENGINE_FMT)

#: Seconds to wait for one ``--version``. biber's first run unpacks itself into
#: a cache, which can take a while.
VERSION_TIMEOUT = 120
#: Seconds to wait for the test document.
TEST_TIMEOUT = 120
#: Kept for callers: the biber check uses :data:`VERSION_TIMEOUT`.
BIBER_TIMEOUT = VERSION_TIMEOUT

#: TeX Live package that provides each tool, for "did not install" hints.
TOOL_PACKAGES = {
    "kpsewhich": "kpathsea",
    "updmap-sys": "texlive-scripts",
    "updmap-user": "texlive-scripts",
    "fmtutil-sys": "texlive-scripts",
    "fmtutil-user": "texlive-scripts",
    "pdflatex": "latex-bin",
    "lualatex": "latex-bin",
    "xelatex": "xetex",
    "latexmk": "latexmk",
    "biber": "biber",
}

_ABX_VERSION = re.compile(r"\\def\\abx@version\{([^}]*)\}")


@dataclass(frozen=True)
class ToolCheck:
    """Whether one program is there and runs."""

    name: str
    #: Where it was found on PATH, None if nowhere.
    path: str | None
    #: First line of its ``--version`` output (without a leading ``<name> version:``).
    version: str | None
    #: Why it cannot be used, None if it can.
    problem: str | None
    #: False for tools texi can do without (a warning, not a failure).
    required: bool = True

    @property
    def ok(self) -> bool:
        return self.problem is None


def _run(
    cmd: list[str], *, timeout: float, cwd: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run ``cmd`` with no input, stderr folded into stdout."""
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        timeout=timeout,
        cwd=cwd,
        check=False,
    )


def check_tool(
    name: str,
    *,
    tree: Path | None = None,
    required: bool = True,
    args: tuple[str, ...] = ("--version",),
) -> ToolCheck:
    """Find ``name`` on PATH and run it with ``args``.

    With ``tree`` (a standalone ``.texenv/``) the program must come from that
    tree: a copy elsewhere on PATH is reported, as texi will not use it there.
    """
    pkg = TOOL_PACKAGES.get(name)
    path = shutil.which(name)
    if tree is not None and (
        path is None or tree.resolve() not in Path(path).resolve().parents
    ):
        why = f" because {pkg} did not install" if pkg else ""
        where = f"; found {path} instead, which texi does not use" if path else ""
        problem = f"missing from .texenv/{why}{where}"
        return ToolCheck(name, None, None, problem, required)
    if path is None:
        hint = f" (TeX Live package {pkg})" if pkg else ""
        return ToolCheck(name, None, None, f"not found{hint}", required)
    try:
        r = _run([path, *args], timeout=VERSION_TIMEOUT)
    except subprocess.TimeoutExpired:
        problem = f"{name} {' '.join(args)} did not finish within {VERSION_TIMEOUT}s"
        return ToolCheck(name, path, None, problem, required)
    except OSError as e:
        return ToolCheck(name, path, None, f"does not run: {e}", required)
    lines = [line.strip() for line in r.stdout.splitlines() if line.strip()]
    if r.returncode != 0:
        first = lines[0] if lines else "no output"
        problem = f"does not run (exit {r.returncode}): {first}"
        return ToolCheck(name, path, None, problem, required)
    version = lines[0].removeprefix(f"{name} version:").strip() if lines else ""
    return ToolCheck(name, path, version, None, required)


def biblatex_version() -> str | None:
    """The version biblatex.sty declares (``\\abx@version``), None if it is not installed."""
    try:
        paths = kpsewhich("biblatex.sty")
    except ToolError:
        return None
    if not paths:
        return None
    try:
        text = Path(paths[0]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = _ABX_VERSION.search(text)
    return m.group(1) if m else None


@dataclass(frozen=True)
class BiberCheck:
    """What `texi doctor` found out about biber and biblatex."""

    #: Path of the biber on PATH, None if there is none.
    path: str | None
    #: First line of ``biber --version``, None if it did not run.
    version: str | None
    #: biblatex version from biblatex.sty, None if biblatex is not installed.
    biblatex: str | None
    #: Why biber cannot be used, None if it ran.
    problem: str | None


def check_biber(tree: Path | None = None) -> BiberCheck:
    """Find biber, run ``biber --version`` and read the biblatex version.

    biber refuses a biblatex whose control file version it does not support;
    the two versions are reported side by side so a mismatch is easy to spot.
    """
    tool = check_tool("biber", tree=tree, required=False)
    problem = tool.problem
    if problem is not None and tool.path is None and problem.startswith("not found"):
        problem = "biber not found"
    elif problem is not None:
        problem = f"biber {problem}"
    return BiberCheck(tool.path, tool.version, biblatex_version(), problem)


@dataclass(frozen=True)
class FormatCheck:
    """Whether the engine's format loads LaTeX and expl3."""

    #: Every visible copy of the engine's format (>1: a user copy may shadow it).
    formats: list[str]
    #: Path of expl3.sty, None if kpsewhich does not find it.
    expl3: str | None
    #: Why a test document did not compile, None if it did.
    problem: str | None


#: Loads expl3.sty explicitly: LaTeX then compares its date with the copy of
#: the L3 programming layer built into the format.
_TEST_DOCUMENT = (
    "\\RequirePackage{expl3}\\documentclass{article}"
    "\\begin{document}texi doctor\\end{document}\n"
)


def _first_tex_error(log: str) -> str | None:
    """The first ``! ...`` error of a TeX log, with the line after it."""
    lines = log.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("! "):
            more = " ".join(x.strip() for x in lines[i + 1 : i + 3] if x.strip())
            return f"{line[2:].strip()} {more}".strip()
    return None


def check_format(engine: str = "pdflatex") -> FormatCheck:
    """Compile a minimal document with ``engine`` in a temporary directory.

    This catches a missing or outdated format and the "Mismatched LaTeX support
    files" error, where expl3.sty and the format come from different releases.
    """
    try:
        formats = format_paths(engine)
        expl3 = next(iter(kpsewhich("expl3.sty")), None)
    except ToolError:
        formats, expl3 = [], None
    exe = shutil.which(engine)
    if exe is None:
        return FormatCheck(formats, expl3, f"{engine} not found")
    with tempfile.TemporaryDirectory(prefix="texi-doctor-") as tmp:
        tex = Path(tmp) / "doctor.tex"
        tex.write_text(_TEST_DOCUMENT, encoding="utf-8")
        try:
            r = _run(
                [
                    exe,
                    "-interaction=nonstopmode",
                    "-halt-on-error",
                    f"-output-directory={tmp}",
                    str(tex),
                ],
                timeout=TEST_TIMEOUT,
                cwd=tmp,
            )
            if r.returncode != 0:
                log_path = Path(tmp) / "doctor.log"
                log = (
                    log_path.read_text(encoding="utf-8", errors="replace")
                    if log_path.is_file()
                    else r.stdout
                )
                why = _first_tex_error(log) or (
                    log.strip().splitlines()[-1] if log.strip() else "no output"
                )
                problem = f"a test document failed (exit {r.returncode}): {why}"
                return FormatCheck(formats, expl3, problem)
        except subprocess.TimeoutExpired:
            problem = f"a test document did not finish within {TEST_TIMEOUT}s"
            return FormatCheck(formats, expl3, problem)
        except OSError as e:
            return FormatCheck(formats, expl3, f"{engine} does not run: {e}")
    return FormatCheck(formats, expl3, None)


def core_tools(engine: str, *, tree: Path | None, suffix: str) -> list[ToolCheck]:
    """Check the programs texi runs: kpsewhich, the engine, updmap and fmtutil, latexmk.

    ``suffix`` is ``sys`` or ``user`` (which updmap/fmtutil texi runs). latexmk
    is optional: ``texi build`` installs it when it is missing.
    """
    names = ["kpsewhich", engine, f"updmap-{suffix}", f"fmtutil-{suffix}"]
    checks = [check_tool(n, tree=tree) for n in names]
    checks.append(check_tool("latexmk", tree=tree, required=False))
    return checks
