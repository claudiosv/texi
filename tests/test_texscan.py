import pytest

from texi import texscan

SRC = rb"""\documentclass[11pt,a4paper]{article}
% \usepackage{commented}
\usepackage[opt={a,b}]{amsmath, amssymb}
\RequirePackage{xcolor}[2020/01/01]
\usepackage{hyperref}% trailing
\begin{verbatim}
\usepackage{inverb}
\end{verbatim}
\LoadClassWithOptions{report}
\RequirePackageWithOptions{foo}
\usepackage
  [x]
  {multi,
   line}
\iffalse \usepackage{iffalsepkg} \fi
\newcommand{\pkg}[1]{\usepackage{#1}}
"""

COMMON = {
    "article",
    "amsmath",
    "amssymb",
    "xcolor",
    "hyperref",
    "report",
    "foo",
    "multi",
    "line",
}


@pytest.fixture
def tree():
    if not texscan.prefetch():
        pytest.skip("tree-sitter LaTeX grammar not available")


def test_tree_skips_comments_verbatim_iffalse(tree):
    assert texscan.loaded_names(SRC) == COMMON


def test_regex_fallback(monkeypatch):
    monkeypatch.setattr(texscan, "_parser", lambda: None)
    found = texscan.loaded_names(SRC)
    assert found >= COMMON
    assert {"commented", "inverb", "iffalsepkg"} <= found  # what the tree fixes
    assert "#1" not in found


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (rb"\documentclass[12pt]{article}", True),
        (b"% \\documentclass{article}\nText", False),
        (b"\\documentclass% comment\n [12pt]% comment\n{article}", True),
        (rb"\% \documentclass{article}", True),
        (rb"\\% \documentclass{article}", False),
        (rb"\\\% \documentclass{article}", True),
        (rb"\documentclassfoo{article}", False),
        (rb"\\documentclass{article}", False),
        (rb"\LoadClass{article}", False),
        (rb"\documentclass {report}", True),
    ],
)
def test_documentclass_regex(monkeypatch, source, expected):
    monkeypatch.setattr(texscan, "_parser", lambda: None)
    assert texscan.has_documentclass(source) is expected


def test_documentclass_tree(tree):
    assert texscan.has_documentclass(rb"\documentclass{article}")
    assert not texscan.has_documentclass(rb"% \documentclass{article}")
    assert not texscan.has_documentclass(rb"\LoadClass{article}")
    assert not texscan.has_documentclass(
        rb"\begin{verbatim}\documentclass{article}\end{verbatim}"
    )
    assert not texscan.has_documentclass(rb"\iffalse \documentclass{article}\fi")


def test_prune_old_versions_keeps_current_and_unrelated(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "tree-sitter-language-pack"
    for name in ("v1.25.0", "v1.29.0", "v2.1.0/libs", "notes", "v2-beta"):
        (root / name).mkdir(parents=True)
    (root / "v10").mkdir()

    class FakePack:
        def cache_dir(self) -> str:
            return str(root / "v2.1.0" / "libs")

    monkeypatch.setattr(texscan, "_pack", lambda: FakePack())
    removed = texscan.prune_old_versions()
    assert sorted(p.name for p in removed) == ["v1.25.0", "v1.29.0", "v10"]
    assert sorted(p.name for p in root.iterdir()) == ["notes", "v2-beta", "v2.1.0"]


def test_prune_old_versions_skips_unexpected_layout(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "v1.0.0").mkdir()

    class FakePack:
        def cache_dir(self) -> str:
            return str(tmp_path / "libs")

    monkeypatch.setattr(texscan, "_pack", lambda: FakePack())
    assert texscan.prune_old_versions() == []
    assert (tmp_path / "v1.0.0").is_dir()


def test_prune_bundles_only_when_every_grammar_is_on_disk(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = tmp_path / "v2.1.0"
    (version / "libs").mkdir(parents=True)
    (version / "bundles").mkdir()
    bundle = version / "bundles" / "macos-arm64-abc.tar.zst"
    bundle.write_bytes(b"x")

    class FakePack:
        def cache_dir(self) -> str:
            return str(version / "libs")

    monkeypatch.setattr(texscan, "_pack", lambda: FakePack())
    monkeypatch.setattr(texscan, "missing_grammars", lambda: ["bibtex"])
    assert texscan.prune_bundles() == []
    assert bundle.exists()
    monkeypatch.setattr(texscan, "missing_grammars", list)
    assert texscan.prune_bundles() == [bundle]
    assert not bundle.exists()


def test_grammar_downloads_have_a_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    class FakePack:
        def language_with_deadline(self, name: str, secs: float):
            calls.append((name, secs))
            raise TimeoutError

    monkeypatch.setattr(texscan, "_pack", lambda: FakePack())
    assert texscan.prefetch("bibtex") is False
    with pytest.raises(TimeoutError):
        texscan.grammar_parser("latex")
    assert calls == [
        ("bibtex", texscan.PREFETCH_DEADLINE),
        ("latex", texscan.LAZY_DEADLINE),
    ]
