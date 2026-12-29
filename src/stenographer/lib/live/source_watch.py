# SPDX-License-Identifier: GPL-3.0-or-later
"""Find live sources that stopped delivering or lost audio. PURE: the caller passes the time."""

from __future__ import annotations

from dataclasses import dataclass

from stenographer.lib.audio.constants import SAMPLE_RATE

SILENT_SECONDS = 5.0
# A reader that is late catches up within this time; lost audio never catches up.
_WINDOW_SECONDS = 30.0
_LOST_SECONDS = 0.05
_ORDER = ("mic", "system")


@dataclass
class _Run:
    """One run of a source. A delay is the time since the start minus the audio delivered."""

    started: float
    last_block: float
    samples: int = 0
    # The time of the first block in this window: one block alone decides nothing.
    window_start: float | None = None
    # The smallest delay in this window, and in all windows before it.
    window_delay: float = float("inf")
    normal_delay: float = float("inf")


class SourceWatch:
    """The time of the last block and the count of delivered samples of each running source.

    A source that delivered no block for ``SILENT_SECONDS`` is silent. Nothing
    restarts it; the session only reports it until a block arrives.
    """

    def __init__(self) -> None:
        self._runs: dict[str, _Run] = {}
        self._warned: set[str] = set()

    def started(self, source: str, now: float) -> None:
        self._runs[source] = _Run(started=now, last_block=now)

    def block(self, source: str, now: float, samples: int) -> int:
        """Count a block of *samples*. Return how many samples the source lost before it.

        The caller must add that many samples to the source: the count includes them.
        """
        run = self._runs.get(source)
        if run is None:
            return 0
        run.last_block = now
        run.samples += samples
        run.window_delay = min(run.window_delay, now - run.started - run.samples / SAMPLE_RATE)
        if run.window_start is None:
            run.window_start = now
        if now - run.window_start < _WINDOW_SECONDS:
            return 0
        run.normal_delay = min(run.normal_delay, run.window_delay)
        behind = run.window_delay - run.normal_delay
        run.window_start = None
        run.window_delay = float("inf")
        if behind <= _LOST_SECONDS:
            return 0
        lost = round(behind * SAMPLE_RATE)
        run.samples += lost
        return lost

    def stopped(self, source: str) -> None:
        self._runs.pop(source, None)
        self._warned.discard(source)

    def silent(self, now: float) -> tuple[str, ...]:
        return tuple(
            source
            for source in _ORDER
            if source in self._runs and now - self._runs[source].last_block >= SILENT_SECONDS
        )

    def check(self, now: float) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Return the sources that became silent and the sources that delivered again."""
        silent = self.silent(now)
        became_silent = tuple(source for source in silent if source not in self._warned)
        resumed = tuple(source for source in _ORDER if source in self._warned - set(silent))
        self._warned = set(silent)
        return became_silent, resumed
