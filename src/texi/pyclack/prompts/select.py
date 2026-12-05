from __future__ import annotations

from typing import Any

from rich.text import Text

from texi.pyclack.core import Option, SelectPrompt, is_cancel
from texi.pyclack.utils.console import console
from texi.pyclack.utils.styling import (
    S_BAR,
    S_BAR_END,
    S_RADIO_ACTIVE,
    S_RADIO_INACTIVE,
    Color,
    limit_options,
    symbol,
)


def _option(option: Option, state: str) -> str:
    label = option.label or str(option.value)
    if state == "active":
        hint = Color.dim(f"({option.hint})") if option.hint else ""
        return f"{Color.green(S_RADIO_ACTIVE)} {label} {hint}"
    if state == "cancelled":
        return Color.strikethrough(Color.dim(label))
    return f"{Color.dim(S_RADIO_INACTIVE)} {Color.dim(label)}"


def select(message: str, options: list[Option], initial_value: Any = None) -> Any:
    """The chosen option's value, or ``CANCEL``."""

    def render(prompt: SelectPrompt) -> str:
        title = f"{Color.gray(S_BAR)}\n{symbol(prompt.state)}  {message}\n"
        if prompt.state == "submit":
            return title
        if prompt.state == "cancel":
            shown = limit_options(
                prompt.options, prompt.cursor, lambda o, _: _option(o, "cancelled")
            )
            sep = f"\n{Color.red(S_BAR)}  "
            return (
                f"{title}{Color.red(S_BAR)}  {sep.join(shown)}\n"
                f"{Color.red(S_BAR_END)}  {Color.red('Operation cancelled')}\n"
            )
        shown = limit_options(
            prompt.options,
            prompt.cursor,
            lambda o, active: _option(o, "active" if active else "inactive"),
        )
        sep = f"\n{Color.cyan(S_BAR)}  "
        return (
            f"{title}{Color.cyan(S_BAR)}  {sep.join(shown)}\n{Color.cyan(S_BAR_END)}\n"
        )

    prompt = SelectPrompt(render, options, initial_value)
    result = prompt.prompt()
    if not is_cancel(result):
        chosen = options[prompt.cursor]
        label = chosen.label or str(chosen.value)
        console.print(Text.from_markup(f"{Color.gray(S_BAR)}  {Color.dim(label)}"))
    return result
