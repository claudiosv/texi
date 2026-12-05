from __future__ import annotations

from rich.text import Text

from texi.pyclack.core import ConfirmPrompt, is_cancel
from texi.pyclack.utils.console import console
from texi.pyclack.utils.styling import (
    S_BAR,
    S_BAR_END,
    S_RADIO_ACTIVE,
    S_RADIO_INACTIVE,
    Color,
    symbol,
)


def _choice(label: str, chosen: bool) -> str:
    if chosen:
        return f"{Color.green(S_RADIO_ACTIVE)} {label}"
    return f"{Color.dim(S_RADIO_INACTIVE)} {Color.dim(label)}"


def confirm(message: str, initial_value: bool = True) -> bool | object:
    """True for yes, False for no, or ``CANCEL``."""

    def render(prompt: ConfirmPrompt) -> str:
        title = f"{Color.gray(S_BAR)}\n{symbol(prompt.state)}  {message}\n"
        if prompt.state == "submit":
            return title
        if prompt.state == "cancel":
            value = "Yes" if prompt.value else "No"
            return (
                f"{title}{Color.gray(S_BAR)}  "
                f"{Color.strikethrough(Color.dim(value))}\n{Color.gray(S_BAR)}\n"
            )
        return (
            f"{title}{Color.cyan(S_BAR)}  {_choice('Yes', prompt.value)} "
            f"{Color.dim('/')} {_choice('No', not prompt.value)}\n"
            f"{Color.cyan(S_BAR_END)}\n"
        )

    result = ConfirmPrompt(render, initial_value).prompt()
    if not is_cancel(result):
        console.print(
            Text.from_markup(f"{Color.gray(S_BAR)}  {Color.dim(str(result))}")
        )
    return result
