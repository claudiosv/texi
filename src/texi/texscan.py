r"""Find the packages and classes a TeX source loads.

Parses with the tree-sitter LaTeX grammar, so ``\usepackage`` in ``%`` comments,
``verbatim``-like environments and ``\iffalse ... \fi`` blocks is not counted. If the
grammar is not available (no network on first use), falls back to a regular expression.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from tree_sitter import Node, Parser
    from tree_sitter_language_pack import Pack

_INCLUDE_RE = re.compile(
    r"\\(?P<cmd>usepackage|RequirePackage|documentclass|LoadClass)(?:WithOptions)?"
    r"(?:\s*\[(?P<opts>[^\]]*)\])?\s*\{(?P<names>[^}]*)\}"
)
#: What a package or class name may look like; drops ``#1``, ``\foo`` and prose.
_NAME = re.compile(r"[A-Za-z0-9][\w.+-]*(?:/[\w.+-]+)*")
#: Loading commands the grammar parses as plain commands.
_GENERIC = frozenset({
    rb"\LoadClass",
    rb"\LoadClassWithOptions",
    rb"\RequirePackageWithOptions",
})
_INCLUDES = frozenset({"package_include", "class_include"})
#: How far past such a command to look for its names.
_MAX_OPTIONS = 4000
#: What follows such a command when it has options, which the grammar leaves outside
#: the command: blanks and comments, ``[...]`` groups, then the ``{names}``.
_OPTIONS_THEN_NAMES = re.compile(
    rb"(?:\s|%[^\r\n]*[\r\n])*"
    rb"((?:\[(?:\\.|%[^\r\n]*[\r\n]|\{[^{}]*\}|[^]\\%{}])*\](?:\s|%[^\r\n]*[\r\n])*)+)"
    rb"\{([^}]*)\}"
)
#: One ``[...]`` group of :data:`_OPTIONS_THEN_NAMES`'s options part.
_BRACKETS = re.compile(rb"\[((?:\\.|%[^\r\n]*[\r\n]|\{[^{}]*\}|[^]\\%{}])*)\]")
_DOCUMENTCLASS_RE = re.compile(
    r"(?P<declaration>\\documentclass(?![A-Za-z@])"
    r"(?:\s*\[[^\]]*\])?\s*\{[^}]+\})|\\[^\r\n]"
)


def _without_comments(text: str) -> str:
    r"""Strip TeX line comments, respecting escaped percent signs (``\%``)."""
    return re.sub(
        r"\\[^\r\n]|%[^\r\n]*", lambda m: "" if m[0].startswith("%") else m[0], text
    )


def _without_nul(src: bytes) -> bytes:
    """The grammar ends a comment at a NUL byte, TeX does not; offsets stay the same."""
    return src.replace(b"\0", b" ")


def has_documentclass(src: bytes) -> bool:
    r"""Whether a source declares ``\documentclass``; use a comment-aware fallback."""
    parser = _parser()
    if parser is None:
        text = _without_comments(src.decode("utf-8", "ignore"))
        return any(m.group("declaration") for m in _DOCUMENTCLASS_RE.finditer(text))
    stack = [parser.parse(_without_nul(src)).root_node]
    while stack:
        node = stack.pop()
        if node.type == "class_include":
            if any(child.text == rb"\documentclass" for child in node.children):
                return True
        stack.extend(node.children)
    return False


def cache_dir() -> Path:
    """``$XDG_CACHE_HOME/texi/grammar`` (default ``~/.cache/texi/grammar``)."""
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "texi" / "grammar"


@cache
def _pack() -> Pack | None:
    """The language pack, set to keep its grammars in :func:`cache_dir`."""
    try:
        import tree_sitter_language_pack as tslp

        return tslp.pack_with_config(tslp.PackConfig(cache_dir=str(cache_dir())))
    except Exception:  # not installed
        return None


#: Seconds to wait for a grammar download from ``texi init``/``texi sync``.
PREFETCH_DEADLINE = 120.0
#: Seconds to wait when a scan needs a grammar that was never fetched.
LAZY_DEADLINE = 20.0


def grammar_parser(name: str, *, deadline: float = LAZY_DEADLINE) -> Parser:
    """A parser for grammar *name*, downloading it to :func:`cache_dir` if needed.

    A download that takes longer than *deadline* seconds is abandoned, so a
    stalled network cannot hang texi. Raises if the pack is not installed or
    the download fails or times out.
    """
    from tree_sitter import Parser

    if (pack := _pack()) is None:
        msg = "tree-sitter-language-pack is not available"
        raise RuntimeError(msg)
    # ``Pack.parser`` ignores the configured cache_dir; ``Pack.language`` honours it.
    return Parser(pack.language_with_deadline(name, deadline))


@cache
def _parser() -> Parser | None:
    try:
        return grammar_parser("latex")
    except Exception:  # not installed, or the grammar download failed
        return None


#: Grammars texi parses with: LaTeX sources and BibTeX databases.
GRAMMARS = ("latex", "bibtex")


def is_cached(name: str = "latex") -> bool:
    """True if grammar *name* is already on disk, so loading it needs no network."""
    if (pack := _pack()) is None:
        return False
    try:
        return name in pack.downloaded_languages()
    except Exception:
        return False


def missing_grammars() -> list[str]:
    """The :data:`GRAMMARS` not yet on disk."""
    return [name for name in GRAMMARS if not is_cached(name)]


#: A pack version's cache directory, e.g. ``v2.1.0``.
_VERSION_DIR = re.compile(r"v\d+(?:\.\d+)*")


def prune_old_versions() -> list[Path]:
    """Delete the grammar caches of other pack versions; return the removed dirs.

    The pack keeps each version in its own ``v<version>`` directory and never
    removes the old ones, so every upgrade would leave about 30 MB behind.
    """
    if (pack := _pack()) is None:
        return []
    try:
        current = Path(pack.cache_dir()).parent  # .../v<version>/libs -> v<version>
    except Exception:
        return []
    if not _VERSION_DIR.fullmatch(current.name):
        return []  # unexpected layout; delete nothing
    removed = []
    for d in current.parent.iterdir():
        if (
            d != current
            and _VERSION_DIR.fullmatch(d.name)
            and d.is_dir()
            and not d.is_symlink()
        ):
            shutil.rmtree(d, ignore_errors=True)
            removed.append(d)
    return removed


def prefetch(name: str = "latex") -> bool:
    """Download grammar *name* now (while there is network); True if it is usable."""
    try:
        grammar_parser(name, deadline=PREFETCH_DEADLINE)
    except Exception:  # not installed, or the grammar download failed
        return False
    if name == "latex":
        _parser.cache_clear()  # a scan that failed earlier may now parse
    return True


def prune_bundles() -> list[Path]:
    """Delete the downloaded grammar bundle once every grammar is extracted.

    The pack downloads all grammars as one archive (about 27 MB) and extracts
    the ones asked for into ``libs/``. It loads them from there and never reads
    the archive again; a grammar not yet extracted downloads it anew.
    """
    if (pack := _pack()) is None or missing_grammars():
        return []
    try:
        bundles = Path(pack.cache_dir()).parent / "bundles"
    except Exception:
        return []
    removed = []
    for f in bundles.glob("*.tar.zst"):
        if f.is_file() and not f.is_symlink():
            f.unlink(missing_ok=True)
            removed.append(f)
    return removed


@dataclass(frozen=True)
class Include:
    r"""One ``\usepackage``, ``\RequirePackage``, ``\documentclass`` or ``\LoadClass``."""

    #: ``class`` for ``\documentclass`` and ``\LoadClass``, else ``package``.
    kind: Literal["package", "class"]
    #: The package or class names it loads.
    names: frozenset[str]
    #: Its options in order: comments dropped, ``key=value`` as ``value``.
    options: tuple[str, ...]


def _names(raw: str) -> set[str]:
    return {n for part in raw.split(",") if _NAME.fullmatch(n := part.strip())}


def _options(raw: str) -> tuple[str, ...]:
    """Option words of a ``[...]`` argument (without the brackets)."""
    out: list[str] = []
    for item in _without_comments(raw).split(","):
        word = item.rsplit("=", 1)[-1].strip().strip("{}").strip()
        if word:
            out.append(word)
    return tuple(out)


def _kind(command: bytes | str | None) -> Literal["package", "class"]:
    if isinstance(command, bytes):
        name = command.decode("utf-8", "ignore")
    else:
        name = command or ""
    return "class" if "Class" in name or "documentclass" in name else "package"


def _by_regex(text: str) -> list[Include]:
    return [
        Include(
            _kind(m["cmd"]), frozenset(_names(m["names"])), _options(m["opts"] or "")
        )
        for m in _INCLUDE_RE.finditer(text)
    ]


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", "ignore")


def _by_tree(parser: Parser, src: bytes) -> list[Include]:
    found: list[Include] = []
    src = _without_nul(src)
    stack = [parser.parse(src).root_node]
    while stack:
        node = stack.pop()
        if node.type in _INCLUDES:
            cmd = node.child_by_field_name("command")
            group = node.child_by_field_name("paths") or node.child_by_field_name(
                "path"
            )
            opts = node.child_by_field_name("options")
            names: set[str] = set()
            if group is not None:
                for p in group.children_by_field_name("path"):
                    names |= _names(_text(p))
            found.append(
                Include(
                    _kind(cmd.text if cmd is not None else None),
                    frozenset(names),
                    _options(_text(opts)[1:-1]) if opts is not None else (),
                )
            )
            continue
        if node.type == "generic_command":
            cmd = node.child_by_field_name("command")
            # compare bytes: a command name need not be UTF-8
            if cmd is not None and cmd.text in _GENERIC:
                for arg in node.children_by_field_name("arg"):
                    if arg.type == "curly_group":
                        found.append(
                            Include(
                                _kind(cmd.text),
                                frozenset(_names(_text(arg)[1:-1])),
                                (),
                            )
                        )
                        break
                else:
                    # bounded, so many unclosed ``[`` do not cost quadratic time
                    end = cmd.end_byte + _MAX_OPTIONS
                    if m := _OPTIONS_THEN_NAMES.match(src, cmd.end_byte, end):
                        opts = tuple(
                            word
                            for b in _BRACKETS.finditer(m[1])
                            for word in _options(b[1].decode("utf-8", "ignore"))
                        )
                        found.append(
                            Include(
                                _kind(cmd.text),
                                frozenset(_names(m[2].decode("utf-8", "ignore"))),
                                opts,
                            )
                        )
        stack.extend(node.children)
    found.reverse()  # the stack visits the last child first
    return found


def includes(src: bytes) -> list[Include]:
    r"""Every package and class load of a source, with its options.

    Covers ``\usepackage``, ``\RequirePackage``, ``\documentclass``,
    ``\LoadClass`` and their ``WithOptions`` forms, outside comments and
    verbatim-like environments (see the module docstring).
    """
    parser = _parser()
    if parser is None:
        return _by_regex(src.decode("utf-8", "ignore"))
    return _by_tree(parser, src)


def loaded_names(src: bytes) -> set[str]:
    r"""Names in ``\usepackage``, ``\RequirePackage``, ``\documentclass`` and ``\LoadClass``."""
    return {name for inc in includes(src) for name in inc.names}


def unclosed_braces(text: str) -> list[int] | None:
    """Offsets in ``text`` of ``{`` that the parser could not match with a ``}``.

    The grammar also reports some valid LaTeX this way (an environment opened in one
    macro and closed in another), so use the result only to narrow down a brace TeX
    already complained about. None if the grammar is not available.
    """
    parser = _parser()
    if parser is None:
        return None
    src = _without_nul(text.encode("utf-8", "surrogatepass"))
    offsets: set[int] = set()
    stack = [parser.parse(src).root_node]
    while stack:
        node = stack.pop()
        parent = node.parent
        if (
            node.type == "{"
            and not node.is_named
            and parent is not None
            and parent.type == "ERROR"
        ) or (node.type == "ERROR" and src.startswith(b"{", node.start_byte)):
            offsets.add(node.start_byte)
        stack.extend(node.children)
    if text.isascii():
        return sorted(offsets)
    return sorted(len(src[:o].decode("utf-8", "surrogatepass")) for o in offsets)
