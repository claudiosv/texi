"""Rich markup built from escaped parts must not let the parts form a tag together.

``escape()`` only escapes a ``[`` that starts a complete tag within its own
argument. So ``f"{escape(a)}: {escape(b)}"`` with ``a = "x[/"`` and
``b = "]"`` prints the markup ``x[/: ]``, and Rich raises ``MarkupError``.
Escape the joined text once instead: ``escape(f"{a}: {b}")``.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

SRC = Path(__file__).parent.parent / "src" / "texi"
#: A Rich tag such as ``[bold]``, ``[/red]`` or ``[/]``; text with one separates parts.
_TAG = re.compile(r"\[/?[a-z#@]?[^\[\]]*\]")


def _is_escape(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "escape"
    )


def _joined_escapes(tree: ast.AST) -> list[int]:
    """Lines of f-strings with two escape() parts and only plain text between them."""
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        between: str | None = None  # text since the last escape(), if any
        for part in node.values:
            if isinstance(part, ast.FormattedValue) and _is_escape(part.value):
                if between is not None and not _TAG.search(between):
                    bad.append(node.lineno)
                    break
                between = ""
            elif isinstance(part, ast.Constant) and between is not None:
                between += str(part.value)
            elif isinstance(part, ast.FormattedValue):
                between = None  # unknown text: may itself be markup
    return bad


@pytest.mark.parametrize(
    "path", sorted(SRC.rglob("*.py")), ids=lambda p: str(p.relative_to(SRC))
)
def test_escaped_parts_are_not_joined_by_plain_text(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assert _joined_escapes(tree) == [], (
        f"{path.name}: escape the joined text once instead (see module docstring)"
    )


def test_the_check_finds_the_pattern() -> None:
    joined = ast.parse('f"[dim]{escape(a)}: {escape(b)}[/dim]"')
    split = ast.parse('f"[bold]{escape(a)}[/bold] {escape(b)}"')
    multiline = ast.parse('(f"x {escape(a)}"\n f" y {escape(b)}")')
    assert _joined_escapes(joined) == [1]
    assert _joined_escapes(split) == []
    assert _joined_escapes(multiline) == [1]
