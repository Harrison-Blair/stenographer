# SPDX-License-Identifier: GPL-3.0-or-later
"""Select a speaker with an unfilled highlighted row."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.text import Text
from textual.app import ComposeResult
from textual.widgets import Select
from textual.widgets._select import SelectCurrent, SelectOverlay

if TYPE_CHECKING:
    from collections.abc import Mapping


class SpeakerSelectOverlay(SelectOverlay):
    """Add an accent marker to the highlighted speaker option."""

    def __init__(
        self, speakers: tuple[tuple[str, str], ...], colors: Mapping[str, str], **kwargs
    ) -> None:
        super().__init__(**kwargs)
        self._speakers = speakers
        self._colors = colors

    def on_option_list_option_highlighted(self, event: SelectOverlay.OptionHighlighted) -> None:
        for index, (speaker_id, label) in enumerate(self._speakers, start=1):
            prompt = Text()
            if event.option_index == index:
                prompt.append("▶ ", style="bold #5fd7ff")
            else:
                prompt.append("  ")
            prompt.append(label, style=f"bold {self._colors[speaker_id]}")
            self.replace_option_prompt_at_index(index, prompt)
        event.stop()


class SpeakerSelect(Select[str]):
    """Show speaker choices in their colors with a marker on the highlighted option."""

    def __init__(
        self, speakers: tuple[tuple[str, str], ...], colors: Mapping[str, str], **kwargs
    ) -> None:
        super().__init__(
            ((label, speaker_id) for speaker_id, label in speakers),
            **kwargs,
        )
        self._speakers = speakers
        self._colors = colors

    def compose(self) -> ComposeResult:
        yield SelectCurrent(self.prompt)
        yield SpeakerSelectOverlay(
            self._speakers, self._colors, type_to_search=self._type_to_search
        ).data_bind(compact=Select.compact)
