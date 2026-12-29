# SPDX-License-Identifier: GPL-3.0-or-later
"""Validated, conflict-aware configuration editing for the hub, with row metadata."""

from __future__ import annotations

import pathlib
from dataclasses import replace
from typing import NamedTuple

from stenographer.lib.config.document import ConfigDocument, SaveResult
from stenographer.lib.config.errors import ConfigError
from stenographer.lib.config.models import Config
from stenographer.lib.refine.endpoints import normalize_host


class Setting(NamedTuple):
    """One row of the settings page; ``kind`` is its control."""

    key: str
    group: str
    label: str
    kind: str


# Every setting, in the order of the page.
SETTINGS = (
    Setting("hotkey.binding", "Dictation", "Hotkey", "choice"),
    Setting("audio.input_device", "Dictation", "Microphone", "device"),
    Setting("refine.enabled", "Dictation", "Clean up text", "toggle"),
    Setting("refine.vocabulary", "Dictation", "Vocabulary", "list"),
    Setting("refine.model", "Dictation", "Cleanup model", "text"),
    Setting("refine.host", "Dictation", "Cleanup server", "text"),
    Setting("feedback.volume", "Feedback", "Sound volume", "choice"),
    Setting("feedback.sound_pack", "Feedback", "Sound pack", "choice"),
    Setting("feedback.overlay", "Feedback", "Status pill", "toggle"),
    Setting("live.echo_filter", "Recording", "Echo filter", "toggle"),
)
_KEYS = tuple(setting.key for setting in SETTINGS)
_BY_KEY = {setting.key: setting for setting in SETTINGS}
_HOTKEYS = {
    "KEY_RIGHTALT": "Right Alt",
    "KEY_RIGHTCTRL": "Right Ctrl",
    "KEY_RIGHTSHIFT": "Right Shift",
    "KEY_F13": "F13",
}
_VOLUMES = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)


class ConfigEditor:
    """Keep one validated draft, its saved twin and its preserved source document."""

    def __init__(self, path: pathlib.Path) -> None:
        self.path = pathlib.Path(path)
        self.document: ConfigDocument | None = None
        self.error: ConfigError | None = None
        self.config: Config | None = None
        self._saved: Config | None = None
        self._defaults = Config.defaults()
        self._undo: list[Config] = []
        self.selected_key = _KEYS[0]
        try:
            self.document = ConfigDocument.load(self.path)
        except ConfigError as exc:
            self.error = exc
        else:
            self.config = self.document.config
            self._saved = self.config

    @property
    def read_only(self) -> bool:
        return self.config is None

    @property
    def saved(self) -> Config | None:
        """Return the settings of the file as this editor last read or wrote it."""
        return self._saved

    @property
    def dirty(self) -> bool:
        return self.config is not None and self.config != self._saved

    @property
    def unsaved_change_count(self) -> int:
        return sum(self.is_changed(key) for key in _KEYS)

    def select(self, dotted_key: str) -> None:
        """Select a setting; an unknown key raises ``KeyError``."""
        self.selected_key = _BY_KEY[dotted_key].key

    def move_key(self, offset: int) -> None:
        self.selected_key = _KEYS[(_KEYS.index(self.selected_key) + offset) % len(_KEYS)]

    def value(self, dotted_key: str) -> object:
        if self.config is None:
            raise RuntimeError("configuration is read-only")
        return self._get(self.config, dotted_key)

    def default(self, dotted_key: str) -> object:
        return self._get(self._defaults, dotted_key)

    def is_changed(self, dotted_key: str) -> bool:
        """Return whether the draft value differs from the saved file."""
        if self.config is None or self._saved is None:
            return False
        return self.value(dotted_key) != self._get(self._saved, dotted_key)

    def label(self, dotted_key: str) -> str:
        return _BY_KEY[dotted_key].label

    def kind(self, dotted_key: str) -> str:
        """Return the control of a key: toggle, text, choice, device or list."""
        return _BY_KEY[dotted_key].kind

    def choices(self, dotted_key: str) -> tuple[tuple[object, str], ...]:
        """Return ``(config value, shown text)`` for each option of a choice key.

        The draft value is always an option. The saved value of the hotkey and the
        volume is one too, or another choice would hide it.
        """
        draft = self.value(dotted_key)
        if dotted_key == "feedback.sound_pack":
            from stenographer.lib.sounds.packs import discover_sound_packs

            values = (*discover_sound_packs(self.path.parent), draft)
        else:
            options = _HOTKEYS if dotted_key == "hotkey.binding" else _VOLUMES
            values = (*options, draft, self._get(self._saved, dotted_key))
        return tuple((value, self.text(dotted_key, value)) for value in dict.fromkeys(values))

    @staticmethod
    def text(dotted_key: str, value: object) -> str:
        """Return the words of the page for a value."""
        if isinstance(value, bool):
            return "on" if value else "off"
        match dotted_key:
            case "hotkey.binding":
                return _HOTKEYS.get(value, value)
            case "feedback.volume":
                return f"{value * 100:g} %" if value else "Off"
        return str(value)

    def backups(self) -> tuple[pathlib.Path, ...]:
        """Return the timestamped backups of the config file, oldest first."""
        found = self.path.parent.glob(f"{self.path.name}.bak-*")
        return tuple(sorted(found, key=lambda path: path.name))

    def set_value(self, dotted_key: str, value: object) -> None:
        """Validate the draft with ``value``; a change becomes one undo step."""
        checked = self._checked(dotted_key, value)
        if checked != self.config:
            self._undo.append(self.config)
            self.config = checked

    def check_vocabulary(self, terms: tuple[str, ...]) -> tuple[str, ...]:
        """Return the terms as the config reads them, or raise ``ConfigError``."""
        trimmed = tuple(term.strip() for term in terms)
        return self._checked("refine.vocabulary", trimmed).refine.vocabulary

    def undo(self) -> bool:
        if not self._undo:
            return False
        self.config = self._undo.pop()
        return True

    def discard(self) -> None:
        if self._saved is not None:
            self.config = self._saved
            self._undo.clear()

    def save(self) -> SaveResult:
        if self.config is None or self.document is None:
            raise RuntimeError("configuration is read-only")
        result = self.document.save(self.config)
        self.document = ConfigDocument.load(self.path)
        self.config = self.document.config
        self._saved = self.config
        self._undo.clear()
        return result

    def error_text(self) -> str:
        return f"Configuration is invalid and read-only.\n{self.error}\nFix this file: {self.path}"

    def _checked(self, dotted_key: str, value: object) -> Config:
        if self.config is None or self.document is None:
            raise RuntimeError("configuration is read-only")
        # The document compares its text with this draft, so the draft holds the read form.
        if dotted_key == "refine.host":
            value = normalize_host(value)
        elif dotted_key == "refine.model":
            value = value.strip()
        group, _, key = dotted_key.partition(".")
        section = replace(getattr(self.config, group), **{key: value})
        candidate = replace(self.config, **{group: section})
        return Config.loads(self.document.render(candidate), self.path)

    @staticmethod
    def _get(config: Config, dotted_key: str) -> object:
        group, _, key = dotted_key.partition(".")
        return getattr(getattr(config, group), key)
