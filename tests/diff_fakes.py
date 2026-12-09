"""Fake latexpand/latexdiff and latexmk runs for the `texi diff` and `texi git-diff` tests."""

import os
import stat
import sys
from pathlib import Path

import pytest

from texi import build_cli, env_setup

LATEXDIFF = f"""#!{sys.executable}
import sys
opts, (old, new) = sys.argv[1:-2], sys.argv[-2:]
print("%% latexdiff " + " ".join(opts))
print("%% OLD " + open(old).read().replace("\\n", " "))
sys.stdout.write(open(new).read())
"""
# flattening is enough for the tests: inline \\input{intro}
LATEXPAND = f"""#!{sys.executable}
import re, sys
text = open(sys.argv[1]).read()
print(re.sub(r"\\\\input\\{{(\\w+)\\}}", lambda m: open(m[1] + ".tex").read(), text), end="")
"""


def install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, jobname: str = "p"
) -> dict:
    """Put the fakes first on PATH and stub the build; returns what the build saw.

    The fake latexmk run records its directory (`cwd`), the files there before
    it wrote anything (`files`), the main file (`main`) and whether the
    original was kept (`orig`), then writes build/<jobname>.pdf. Opened PDFs
    are collected in `opened`.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, text in {"latexdiff": LATEXDIFF, "latexpand": LATEXPAND}.items():
        f = bin_dir / name
        f.write_text(text)
        f.chmod(f.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    seen: dict = {"opened": []}

    def fake_captured(cmd, env, rc_input):
        cwd = Path.cwd()
        seen["cwd"] = cwd
        seen["files"] = {p.relative_to(cwd).as_posix() for p in cwd.rglob("*")}
        seen["main"] = (cwd / "src" / "main.tex").read_text()
        seen["orig"] = (cwd / "src" / "main.tex.orig").is_file()
        (cwd / "build").mkdir(exist_ok=True)
        (cwd / "build" / f"{jobname}.pdf").write_bytes(b"%PDF-diff")
        return 0, ""

    monkeypatch.setattr(build_cli, "_run_captured", fake_captured)
    monkeypatch.setattr(env_setup, "_ensure_latexmk", lambda: None)
    monkeypatch.setattr(build_cli, "_check_type3", lambda config: None)
    monkeypatch.setattr(
        build_cli, "_open_pdf", lambda pdf, config: seen["opened"].append(pdf)
    )
    return seen
