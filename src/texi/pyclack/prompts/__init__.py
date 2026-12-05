from __future__ import annotations

from rich.text import Text

from texi.pyclack.prompts.confirm import confirm
from texi.pyclack.prompts.select import select
from texi.pyclack.utils.console import console
from texi.pyclack.utils.styling import (
    S_BAR,
    S_BAR_END,
    S_BAR_H,
    S_BAR_START,
    S_CONNECT_LEFT,
    S_CORNER_BOTTOM_RIGHT,
    S_CORNER_TOP_RIGHT,
    S_STEP_SUBMIT,
    Color,
    visible_len,
)

__all__ = ["confirm", "intro", "note", "outro", "select"]


def intro(title: str) -> None:
    """Open a section: ``┌  title``."""
    console.print(Text.from_markup(f"{Color.gray(S_BAR_START)}  {title}"))


def outro(message: str) -> None:
    """Close a section: ``└  message``."""
    console.print(
        Text.from_markup(f"{Color.gray(S_BAR)}\n{Color.gray(S_BAR_END)}  {message}\n")
    )


def note(lines: list[str], title: str) -> None:
    """``lines`` in a box headed by ``title``."""
    lines = ["", *lines, ""]
    title_len = visible_len(title)
    width = max(*(visible_len(ln) for ln in lines), title_len) + 2
    bar = Color.gray(S_BAR)
    body = "\n".join(
        f"{bar}  {Color.dim(ln)}{' ' * (width - visible_len(ln))}{bar}" for ln in lines
    )
    top = Color.gray(S_BAR_H * max(width - title_len - 1, 1) + S_CORNER_TOP_RIGHT)
    bottom = Color.gray(S_CONNECT_LEFT + S_BAR_H * (width + 2) + S_CORNER_BOTTOM_RIGHT)
    console.print(
        Text.from_markup(
            f"{bar}\n{Color.reset(S_STEP_SUBMIT)}  {Color.reset(title)} {top}\n"
            f"{body}\n{bottom}"
        )
    )
