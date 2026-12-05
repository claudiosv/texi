from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from texi.pyclack.core.prompt import Prompt

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass
class Option:
    value: Any
    label: str = ""  # str(value) when empty
    hint: str = ""


class SelectPrompt(Prompt):
    """One of ``options``; up/down move the cursor, wrapping around."""

    def __init__(
        self,
        render: Callable[[Any], str],
        options: list[Option],
        initial_value: Any = None,
    ) -> None:
        self.options = options
        self.cursor = next(
            (i for i, o in enumerate(options) if o.value == initial_value), 0
        )
        super().__init__(render, options[self.cursor].value)

    def move(self, direction: str) -> None:
        step = {"up": -1, "down": 1}.get(direction)
        if step:
            self.cursor = (self.cursor + step) % len(self.options)
            self.value = self.options[self.cursor].value
