"""Thin `sh` wrappers around the TeX Live maintenance tools."""

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import sh

_ENGINE_FMT = {
    "pdflatex": ("pdftex", "pdflatex.fmt"),
    "lualatex": ("luahbtex", "lualatex.fmt"),
    "xelatex": ("xetex", "xelatex.fmt"),
}


def _cmd(name: str) -> sh.Command:
    return sh.Command(name)


def which(name: str) -> str:
    return str(sh.which(name)).strip()


def kpsewhich(*args: str) -> list[str]:
    """Run kpsewhich; returns one path per output line."""
    # exit 1 just means "not found"
    return str(_cmd("kpsewhich")(*args, _ok_code=[0, 1])).splitlines()


def engine_version(engine: str = "pdflatex") -> str:
    return str(_cmd(engine)("--version")).splitlines()[0]


def _run_sys(name: str, args: tuple[str, ...], sudo: bool) -> str:
    cmd = _cmd(name)
    return str(sh.sudo(cmd, *args) if sudo else cmd(*args))


def fmtutil_sys(*args: str, sudo: bool = True) -> str:
    """Rebuild system formats (`--all` by default); via sudo unless the tree is writable."""
    return _run_sys("fmtutil-sys", args or ("--all",), sudo)


def fmtutil_user(*args: str) -> str:
    """Rebuild user-level formats (`--all` by default)."""
    return str(_cmd("fmtutil-user")(*(args or ("--all",))))


def updmap_sys(*args: str, sudo: bool = True) -> str:
    """Regenerate system font maps; via sudo unless the tree is writable."""
    return _run_sys("updmap-sys", args, sudo)


def updmap_user(*args: str) -> str:
    """Regenerate user-level font maps."""
    return str(_cmd("updmap-user")(*args))


def luaotfload_update(*args: str) -> str:
    """Rebuild the LuaTeX font name database (`--update` by default)."""
    return str(_cmd("luaotfload-tool")(*(args or ("--update",))))


def format_paths(engine: str = "pdflatex") -> list[str]:
    """All visible copies of an engine's format; >1 means a stale user format may shadow the system one."""
    kpse_engine, fmt = _ENGINE_FMT[engine]
    return kpsewhich("--all", f"--engine={kpse_engine}", fmt)


def diagnose(engine: str = "pdflatex") -> dict[str, list[str] | str]:
    """The checks from the 'rebuild formats' recipe: all paths should share one TeX Live."""
    return {
        "which engine": which(engine),
        "which fmtutil-sys": which("fmtutil-sys"),
        "expl3.sty": kpsewhich("expl3.sty"),
        "latex.fmt": kpsewhich("latex.fmt"),
        "version": engine_version(engine),
        "formats": format_paths(engine),
    }


#: Seconds to wait for ``biber --version``: the first run of the packed binary
#: unpacks itself into a cache, which can take a while.
BIBER_TIMEOUT = 120

_ABX_VERSION = re.compile(r"\\def\\abx@version\{([^}]*)\}")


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


def biblatex_version() -> str | None:
    """The version biblatex.sty declares (``\\abx@version``), None if it is not installed."""
    paths = kpsewhich("biblatex.sty")
    if not paths:
        return None
    try:
        text = Path(paths[0]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = _ABX_VERSION.search(text)
    return m.group(1) if m else None


def check_biber() -> BiberCheck:
    """Find biber, run ``biber --version`` and read the biblatex version.

    biber refuses a biblatex whose control file version it does not support;
    the two versions are reported side by side so a mismatch is easy to spot.
    """
    biblatex = biblatex_version()
    path = shutil.which("biber")
    if path is None:
        return BiberCheck(None, None, biblatex, "biber not found")
    try:
        out = str(_cmd(path)("--version", _timeout=BIBER_TIMEOUT, _err_to_out=True))
    except sh.ErrorReturnCode as e:
        output = (e.stdout or b"").decode(errors="replace").strip()
        first = output.splitlines()[0] if output else "no output"
        problem = f"biber does not run (exit {e.exit_code}): {first}"
        return BiberCheck(path, None, biblatex, problem)
    except sh.TimeoutException:
        problem = f"biber --version did not finish within {BIBER_TIMEOUT}s"
        return BiberCheck(path, None, biblatex, problem)
    except OSError as e:
        return BiberCheck(path, None, biblatex, f"biber does not run: {e}")
    lines = out.strip().splitlines()
    version = lines[0].removeprefix("biber version:").strip() if lines else ""
    return BiberCheck(path, version, biblatex, None)
