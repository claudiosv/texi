"""babel language options to TeX Live babel-<lang>/hyphen-<lang> packages."""

from pathlib import Path

import pytest

from texi import texscan
from texi import tlpdb as tl
from texi.project_cli import babel_options, language_packages

TLPDB = """\
name babel
category Package
revision 1

name babel-english
category Package
revision 1
runfiles size=3
 texmf-dist/tex/generic/babel-english/american.ldf
 texmf-dist/tex/generic/babel-english/british.ldf
 texmf-dist/tex/generic/babel-english/english.ldf

name babel-german
category Package
revision 1
runfiles size=2
 texmf-dist/tex/generic/babel-german/german.ldf
 texmf-dist/tex/generic/babel-german/ngerman.ldf

name babel-latin
category Package
revision 1

name hyphen-english
category Package
revision 1

name hyphen-german
category Package
revision 1
"""


@pytest.fixture(scope="module")
def db() -> tl.Tlpdb:
    return tl.parse_tlpdb(TLPDB)


def _scan(tmp_path: Path, **files: str) -> list[str]:
    paths = []
    for name, text in files.items():
        path = tmp_path / f"{name}.tex"
        path.write_text(text, encoding="utf-8")
        paths.append(path)
    return babel_options(paths)


def test_package_options(tmp_path: Path) -> None:
    got = _scan(tmp_path, a=r"\usepackage[english,ngerman]{babel}")
    assert got == ["english", "ngerman"]


def test_multiline_comments_and_keys(tmp_path: Path) -> None:
    src = "\\usepackage[\n  main=german, % the main one\n  % french,\n  english\n]{babel}\n"
    assert _scan(tmp_path, a=src) == ["english", "german"]


def test_class_options_need_babel(tmp_path: Path) -> None:
    doc = r"\documentclass[12pt, british]{article}"
    assert _scan(tmp_path, a=doc) == []
    got = _scan(tmp_path, a=doc, b=r"\RequirePackage{babel}")
    assert got == ["12pt", "british"]


def test_other_packages_ignored(tmp_path: Path) -> None:
    src = r"\usepackage[french]{hyperref}\usepackage[latin]{babel}"
    assert _scan(tmp_path, a=src) == ["latin"]


def test_polyglossia_not_handled(tmp_path: Path) -> None:
    assert _scan(tmp_path, a=r"\usepackage[german]{polyglossia}") == []


def test_mapping(db: tl.Tlpdb) -> None:
    assert language_packages(db, ["english"]) == ["babel-english", "hyphen-english"]
    assert language_packages(db, ["ngerman", "german"]) == [
        "babel-german",
        "hyphen-german",
    ]
    assert language_packages(db, ["american", "british"]) == [
        "babel-english",
        "hyphen-english",
    ]


def test_mapping_name_fallback_and_noise(db: tl.Tlpdb) -> None:
    assert language_packages(db, ["latin"]) == ["babel-latin"]
    assert language_packages(db, ["draft", "a4paper", "12pt", "off"]) == []


def test_commented_out_babel_is_ignored(tmp_path: Path) -> None:
    src = "\\documentclass[ngerman]{article}\n% \\usepackage[french]{babel}\n"
    assert _scan(tmp_path, a=src) == []


def test_options_through_the_regex_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(texscan, "_parser", lambda: None)
    src = "\\usepackage[\n  main=german, % the main one\n  english\n]{babel}\n"
    assert _scan(tmp_path, a=src) == ["english", "german"]


def test_includes_reports_options_in_order() -> None:
    src = rb"\documentclass[12pt,ngerman]{article}\usepackage[T1]{fontenc}"
    assert texscan.includes(src) == [
        texscan.Include("class", frozenset({"article"}), ("12pt", "ngerman")),
        texscan.Include("package", frozenset({"fontenc"}), ("T1",)),
    ]
