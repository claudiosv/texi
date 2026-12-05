from __future__ import annotations

from texi.pyclack.core.prompt import Prompt


class ConfirmPrompt(Prompt):
    """Yes (``value`` True) or no; arrows toggle, y/n answer at once."""

    def move(self, direction: str) -> None:
        self.value = not self.value

    def handle_key(self, key: str) -> bool:
        if key.lower() in {"y", "n"}:
            self.value = key.lower() == "y"
            self.state = "submit"
            return False
        return super().handle_key(key)
