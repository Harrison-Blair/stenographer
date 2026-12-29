# SPDX-License-Identifier: GPL-3.0-or-later
"""The question about unsaved configuration changes."""

from __future__ import annotations

from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import Button

from stenographer.cli.hub.prompt_screen import PromptScreen
from stenographer.cli.hub.widgets.button import HubButton
from stenographer.cli.hub.widgets.focus_button import FocusButton


class ConfigPrompt(PromptScreen[str | None]):
    """Show a save/discard prompt and return its choice.

    Each choice button prints its key; ``escape`` stays (it returns ``None``).
    """

    BINDINGS: ClassVar[list[Binding | tuple[str, str, str]]] = [
        ("escape", "cancel", "Cancel"),
        ("s", "choose('save')", "Save"),
        ("d", "choose('discard')", "Discard"),
        Binding("question_mark", "app.help", "Help", show=False),
    ]
    CSS = PromptScreen.PROMPT_CSS + "#config-prompt { width: 72; }"
    _dialog_id = "config-prompt"
    _message_id = "config-prompt-message"
    _buttons_id = "config-prompt-buttons"

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def prompt_buttons(self) -> ComposeResult:
        yield FocusButton(HubButton.label_text("Save", "s"), id="choice-save")
        yield FocusButton(HubButton.label_text("Discard", "d"), id="choice-discard")
        yield FocusButton(HubButton.label_text("Stay", "esc"), id="choice-stay")

    def on_mount(self) -> None:
        self.query_one("#choice-stay", Button).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        value = event.button.id.removeprefix("choice-")
        self.dismiss(value)

    def action_choose(self, value: str) -> None:
        self.dismiss(value)

    def action_cancel(self) -> None:
        self.dismiss(None)
