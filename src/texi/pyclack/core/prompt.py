"""Base prompt: read keys until Enter or Ctrl-C, redrawing a rich Live view."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import readchar
from rich.live import Live
from rich.text import Text

from texi.pyclack.utils.console import console

if TYPE_CHECKING:
    from collections.abc import Callable

CANCEL = object()
"""What a prompt returns when it was cancelled."""

_DIRECTIONS = {
    readchar.key.UP: "up",
    "k": "up",
    readchar.key.DOWN: "down",
    "j": "down",
    readchar.key.LEFT: "left",
    "h": "left",
    readchar.key.RIGHT: "right",
    "l": "right",
}


def is_cancel(value: object) -> bool:
    return value is CANCEL


class Prompt:
    """A prompt whose ``state`` is ``active``, then ``submit`` or ``cancel``.

    ``render`` draws the prompt as rich markup; subclasses react to the arrow
    keys (and h/j/k/l) in :meth:`move`.
    """

    def __init__(self, render: Callable[[Any], str], initial_value: Any = None) -> None:
        self.render_fn = render
        self.state = "initial"
        self.value = initial_value

    def move(self, direction: str) -> None:
        """Handle ``up``, ``down``, ``left`` or ``right``."""

    def handle_key(self, key: str) -> bool:
        """React to ``key``; False once the prompt is answered or cancelled."""
        if key == readchar.key.CTRL_C:
            self.state = "cancel"
            return False
        if key == readchar.key.ENTER:
            self.state = "submit"
            return False
        if direction := _DIRECTIONS.get(key):
            self.move(direction)
        return True

    def _frame(self) -> Text:
        return Text.from_markup(self.render_fn(self))

    def prompt(self) -> Any:
        """The submitted value, or :data:`CANCEL`."""
        self.state = "active"
        with Live(
            self._frame(), console=console, auto_refresh=False, transient=True
        ) as live:
            while True:
                try:
                    if not self.handle_key(readchar.readkey()):
                        break
                except KeyboardInterrupt:
                    self.state = "cancel"
                    break
                live.update(self._frame(), refresh=True)
        console.print(self._frame(), end="")
        return self.value if self.state == "submit" else CANCEL
