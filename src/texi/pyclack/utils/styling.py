"""Symbols (with ASCII fallbacks) and rich-markup colors of the prompts."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from rich.text import Text

from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    from collections.abc import Callable


def is_unicode_supported() -> bool:
    encoding = getattr(sys.stdout, "encoding", None) or ""
    return encoding.lower().startswith("utf")


UNICODE = is_unicode_supported()


def s(unicode: str, fallback: str) -> str:
    """``unicode`` if the terminal can show it, else ``fallback``."""
    return unicode if UNICODE else fallback


S_STEP_ACTIVE = s("◆", "*")
S_STEP_CANCEL = s("■", "x")
S_STEP_ERROR = s("▲", "x")
S_STEP_SUBMIT = s("◇", "o")

S_BAR_START = s("┌", "T")
S_BAR = s("│", "|")
S_BAR_END = s("└", "—")

S_RADIO_ACTIVE = s("●", ">")
S_RADIO_INACTIVE = s("○", " ")

S_BAR_H = s("─", "-")
S_CORNER_TOP_RIGHT = s("╮", "+")
S_CONNECT_LEFT = s("├", "+")
S_CORNER_BOTTOM_RIGHT = s("╯", "+")


def _wrap(style: str, text: str) -> str:
    return f"[{style}]{text}[/{style}]"


class Color:
    """Wrap text in rich markup: ``Color.cyan("x") == "[cyan]x[/cyan]"``."""

    @staticmethod
    def gray(text: str) -> str:
        return _wrap("bright_black", text)

    @staticmethod
    def cyan(text: str) -> str:
        return _wrap("cyan", text)

    @staticmethod
    def red(text: str) -> str:
        return _wrap("red", text)

    @staticmethod
    def green(text: str) -> str:
        return _wrap("green", text)

    @staticmethod
    def yellow(text: str) -> str:
        return _wrap("yellow", text)

    @staticmethod
    def dim(text: str) -> str:
        return _wrap("dim", text)

    @staticmethod
    def strikethrough(text: str) -> str:
        return _wrap("strike", text)

    @staticmethod
    def reset(text: str) -> str:
        return _wrap("default", text)


def visible_len(text: str) -> int:
    """Cell width of ``text``, ignoring rich markup."""
    return Text.from_markup(text).cell_len


def symbol(state: str) -> str:
    """The step symbol of a prompt in ``state``."""
    if state in {"initial", "active"}:
        return Color.cyan(S_STEP_ACTIVE)
    if state == "cancel":
        return Color.red(S_STEP_CANCEL)
    if state == "error":
        return Color.yellow(S_STEP_ERROR)
    if state == "submit":
        return Color.green(S_STEP_SUBMIT)
    return ""


def limit_options[T](
    options: list[T], cursor: int, style: Callable[[T, bool], str]
) -> list[str]:
    """``options`` styled, windowed around ``cursor`` to fit the terminal.

    ``style(option, active)`` renders one; cut-off ends are shown as ``...``.
    """
    max_items = max(console.size.height - 4, 0)
    start = 0
    if cursor >= max_items - 3:
        start = max(min(cursor - max_items + 3, len(options) - max_items), 0)
    more_above = max_items < len(options) and start > 0
    more_below = max_items < len(options) and start + max_items < len(options)
    visible = options[start : start + max_items]
    last = len(visible) - 1
    return [
        Color.dim("...")
        if (i == 0 and more_above) or (i == last and more_below)
        else style(option, start + i == cursor)
        for i, option in enumerate(visible)
    ]
