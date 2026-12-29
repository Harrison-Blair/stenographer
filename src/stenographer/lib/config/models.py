# SPDX-License-Identifier: GPL-3.0-or-later
"""Frozen configuration sections and their validated aggregate."""

from __future__ import annotations

import pathlib
import tomllib
from dataclasses import asdict, dataclass, fields

from stenographer.lib.config.constants import (
    DEFAULT_SOUND_PACK,
    MAX_VOCABULARY_TERM_CHARS,
    MAX_VOCABULARY_TERMS,
    SOUND_PACK_PATTERN,
)
from stenographer.lib.config.errors import ConfigError
from stenographer.lib.hotkey.binding import CANCEL_KEY, parse_binding
from stenographer.lib.hotkey.errors import BindingError
from stenographer.lib.platform import current_platform
from stenographer.lib.refine.endpoints import validated_host
from stenographer.lib.refine.prompt import DEFAULT_MODEL


@dataclass(frozen=True)
class HotkeyConfig:
    binding: str = "KEY_RIGHTALT"


@dataclass(frozen=True)
class AudioConfig:
    input_device: str | None = None


@dataclass(frozen=True)
class FeedbackConfig:
    volume: float = 0.6
    overlay: bool = True
    sound_pack: str = DEFAULT_SOUND_PACK


@dataclass(frozen=True)
class RefineConfig:
    """The local-model cleanup pass. On by default, loopback by default."""

    enabled: bool = True
    host: str = "http://127.0.0.1:11434"
    model: str = DEFAULT_MODEL
    vocabulary: tuple[str, ...] = ()


@dataclass(frozen=True)
class LiveConfig:
    """Live-session options.

    The echo filter removes the system audio that the microphone hears from the
    microphone transcript.
    """

    echo_filter: bool = True


@dataclass(frozen=True)
class Config:
    hotkey: HotkeyConfig = HotkeyConfig()
    audio: AudioConfig = AudioConfig()
    feedback: FeedbackConfig = FeedbackConfig()
    refine: RefineConfig = RefineConfig()
    live: LiveConfig = LiveConfig()

    @classmethod
    def defaults(cls) -> Config:
        return cls()

    @classmethod
    def load(cls, path: pathlib.Path) -> Config:
        try:
            content = path.read_text(encoding="utf-8")
        except OSError as e:
            raise ConfigError(path, "<file>", f"cannot read: {e}") from e
        except UnicodeDecodeError as e:
            raise ConfigError(path, "<file>", f"cannot decode as UTF-8: {e}") from e

        return cls.loads(content, path)

    @classmethod
    def loads(cls, content: str, path: pathlib.Path = pathlib.Path("<memory>")) -> Config:
        """Load and validate TOML already held in memory."""

        try:
            raw = tomllib.loads(content)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(path, "<toml>", f"malformed TOML: {e}") from e
        table = raw.get("stenographer", {})
        if not isinstance(table, dict):
            raise ConfigError(path, "stenographer", f"must be a table, got {type(table).__name__}")
        merged = _merge(asdict(cls.defaults()), table)
        for field in fields(cls):
            name = field.name
            if not isinstance(merged[name], dict):
                raise ConfigError(path, name, f"must be a table, got {type(merged[name]).__name__}")
        return cls(
            hotkey=_build_hotkey(merged["hotkey"], path),
            audio=_build_audio(merged["audio"], path),
            feedback=_build_feedback(merged["feedback"], path),
            refine=_build_refine(merged["refine"], path),
            live=_build_live(merged["live"], path),
        )


@dataclass(frozen=True)
class _Reader:
    """Typed accessors over one TOML table, raising a dotted ConfigError."""

    table: dict
    path: pathlib.Path
    prefix: str

    def _err(self, key: str, reason: str) -> ConfigError:
        return ConfigError(self.path, f"{self.prefix}.{key}", reason)

    def str(self, key: str) -> str:
        value = self.table.get(key)
        if not isinstance(value, str):
            raise self._err(key, f"expected string, got {type(value).__name__}: {value!r}")
        return value

    def bool(self, key: str) -> bool:
        value = self.table.get(key)
        if not isinstance(value, bool):
            raise self._err(key, f"expected bool, got {type(value).__name__}: {value!r}")
        return value

    def optional_str(self, key: str) -> str | None:
        value = self.table.get(key)
        if value is None or value == "":
            return None
        if not isinstance(value, str):
            raise self._err(key, f"expected string, got {type(value).__name__}: {value!r}")
        return value

    def str_list(self, key: str) -> list[str]:
        """A TOML array of strings; the tuple is a merged dataclass default."""
        value = self.table.get(key)
        if not isinstance(value, list | tuple):
            raise self._err(key, f"expected a list of strings, got {type(value).__name__}")
        for position, item in enumerate(value, start=1):
            if not isinstance(item, str):
                raise self._err(key, f"term {position} must be a string, got {type(item).__name__}")
        return list(value)

    def ranged_number(self, key: str, lo: float, hi: float) -> float:
        value = self.table.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise self._err(key, f"expected number, got {type(value).__name__}: {value!r}")
        if not lo <= value <= hi:
            raise self._err(key, f"must be in [{lo}, {hi}], got {value}")
        return float(value)


def _build_hotkey(table: dict, path: pathlib.Path) -> HotkeyConfig:
    r = _Reader(table, path, "hotkey")
    binding = r.str("binding")
    if not binding:
        raise ConfigError(path, "hotkey.binding", "must be non-empty")
    keys = current_platform().keys()
    try:
        codes = parse_binding(binding, keys)
    except BindingError as exc:
        reason = str(exc).removeprefix("hotkey.binding: ")
        raise ConfigError(path, "hotkey.binding", reason) from exc
    if keys.code(CANCEL_KEY) in codes:
        raise ConfigError(path, "hotkey.binding", "must not hold Escape: Escape is the cancel key")
    return HotkeyConfig(binding)


def _build_audio(table: dict, path: pathlib.Path) -> AudioConfig:
    r = _Reader(table, path, "audio")
    return AudioConfig(r.optional_str("input_device"))


def _build_feedback(table: dict, path: pathlib.Path) -> FeedbackConfig:
    r = _Reader(table, path, "feedback")
    sound_pack = r.str("sound_pack")
    if SOUND_PACK_PATTERN.fullmatch(sound_pack) is None:
        raise ConfigError(
            path,
            "feedback.sound_pack",
            "must match [a-z0-9][a-z0-9-]{0,63}",
        )
    return FeedbackConfig(
        volume=r.ranged_number("volume", 0.0, 1.0),
        overlay=r.bool("overlay"),
        sound_pack=sound_pack,
    )


def _build_refine(table: dict, path: pathlib.Path) -> RefineConfig:
    r = _Reader(table, path, "refine")
    raw_host = r.str("host")
    try:
        host = validated_host(raw_host)
    except ValueError as exc:
        raise ConfigError(path, "refine.host", str(exc)) from exc
    model = r.str("model").strip()
    if not model:
        raise ConfigError(path, "refine.model", "must be non-empty")
    return RefineConfig(
        enabled=r.bool("enabled"),
        host=host,
        model=model,
        vocabulary=_vocabulary(r, path),
    )


def _vocabulary(r: _Reader, path: pathlib.Path) -> tuple[str, ...]:
    """Trimmed refine terms. Errors name the term's position, never its text."""

    key = "refine.vocabulary"
    terms = tuple(term.strip() for term in r.str_list("vocabulary"))
    if len(terms) > MAX_VOCABULARY_TERMS:
        raise ConfigError(path, key, f"must hold at most {MAX_VOCABULARY_TERMS} terms")
    seen: set[str] = set()
    for position, term in enumerate(terms, start=1):
        if not term:
            raise ConfigError(path, key, f"term {position} must be non-empty")
        if "\n" in term or "\r" in term:
            raise ConfigError(path, key, f"term {position} must not hold a line break")
        if len(term) > MAX_VOCABULARY_TERM_CHARS:
            limit = MAX_VOCABULARY_TERM_CHARS
            raise ConfigError(path, key, f"term {position} must have at most {limit} characters")
        folded = term.casefold()
        if folded in seen:
            raise ConfigError(path, key, f"term {position} repeats an earlier term")
        seen.add(folded)
    return terms


def _build_live(table: dict, path: pathlib.Path) -> LiveConfig:
    r = _Reader(table, path, "live")
    return LiveConfig(echo_filter=r.bool("echo_filter"))


def _merge(base: dict, overlay: dict) -> dict:
    result = dict(base)
    for key, value in overlay.items():
        if isinstance(result.get(key), dict) and isinstance(value, dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result
