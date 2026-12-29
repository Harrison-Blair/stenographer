# SPDX-License-Identifier: GPL-3.0-or-later
"""Hold the bands, level, peak and state text of one source meter."""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import TYPE_CHECKING

import numpy as np

from stenographer.lib.contracts.constants import SPECTRUM_BANDS
from stenographer.overlay.spectrum.spectrum_analyzer import SpectrumAnalyzer

if TYPE_CHECKING:
    from collections.abc import Callable

ROWS = 8
SCALE = "100  200  400  800 1k6 3k2 6k4"
_RATE = 16000
_PEAK_SECONDS = 3.0
_KEYS = {"mic": "m", "system": "s"}
_SHORT_NAMES = {"mic": "MIC", "system": "SYS"}
# The state word of the head (on, off, idle) has a slot, so the device does not move.
_STATE_SLOT = 4
# The widest right token of each source: ``● speech``, and ``[d] device`` for the mic.
# Without the device key (the short spectrum, where the status line has it), ``● speech``.
_RIGHT_WIDTHS = {"mic": 10, "system": 8}
_SPEECH_WIDTH = 8
# The level and peak slots hold ``-99.9`` and ``-inf`` right-aligned.
_LEVEL_SLOT = 6
# The level bar of the one-line meter spans this range below 0 dBFS.
_BAR_RANGE_DB = 60.0


class SpectrumMeterModel:
    """Turn blocks of one source into 18 bands x 8 rows and the meter text rows."""

    def __init__(
        self,
        source: str,
        device: str,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.source = source
        self.device = device
        self.speech = False
        self._analyzer = SpectrumAnalyzer(learn_noise=source == "mic")
        self._clock = clock if clock is not None else time.monotonic
        self._lock = threading.Lock()
        self._state = "idle"
        self._idle_text = ""
        self._epoch = 0
        self._bands: tuple[int, ...] = (0,) * SPECTRUM_BANDS
        self._level = -math.inf
        self._levels: deque[tuple[float, float]] = deque()

    def set_device(self, device: str) -> None:
        """Show *device*; another one has another noise, so the floor is learned again."""
        with self._lock:
            if device != self.device:
                self.device = device
                self._analyzer = SpectrumAnalyzer(learn_noise=self.source == "mic")

    @property
    def state(self) -> str:
        return self._state

    def set_state(self, state: str, *, idle_text: str = "") -> None:
        """Show *state*; *idle_text* is the level row of the idle state."""
        with self._lock:
            if state == "on" and self._state != "on":
                self._epoch += 1
                self._analyzer.reset()
                self._bands = (0,) * SPECTRUM_BANDS
                self._level = -math.inf
                self._levels.clear()
            self._state = state
            self._idle_text = idle_text

    def feed(self, samples: np.ndarray) -> None:
        """Analyze one 16 kHz mono block; safe to call from any thread."""
        block = np.asarray(samples, dtype=np.float32).reshape(-1)
        rms = float(np.sqrt(np.mean(np.square(block, dtype=np.float64)))) if block.size else 0.0
        level = 20 * math.log10(rms) if rms > 0 else -math.inf
        with self._lock:
            if self._state != "on":
                return
            self._bands = self._analyzer.update(
                block, _RATE, stream_epoch=self._epoch, elapsed=block.size / _RATE
            )
            now = self._clock()
            self._level = level
            self._levels.append((now, level))
            while self._levels and self._levels[0][0] < now - _PEAK_SECONDS:
                self._levels.popleft()

    def head_for(self, *, device_key: bool = True) -> tuple[str, str]:
        """Return the left head text and the right token; ``device_key`` allows ``[d] device``."""
        left, right = self.head
        return (left, right) if device_key or right != "[d] device" else (left, "")

    def right_width_for(self, *, device_key: bool = True) -> int:
        """Return the cells the head keeps for its widest right token."""
        return self.right_width if device_key else _SPEECH_WIDTH

    @property
    def head(self) -> tuple[str, str]:
        """Return the left head text and the right token."""
        prefix = f"[{_KEYS[self.source]}] {self.source.upper()}"
        left = f"{prefix} {self._state:<{_STATE_SLOT}} {self.device}"
        if self._state == "on":
            right = "● speech" if self.speech else "○ quiet"
        elif self._state == "idle" and self.source == "mic":
            right = "[d] device"
        else:
            right = ""
        return left, right

    @property
    def right_width(self) -> int:
        """Return the cells the head keeps for its widest right token."""
        return _RIGHT_WIDTHS[self.source]

    @property
    def head_label(self) -> str:
        """Return the head text without the device, such as ``[m] MIC on``."""
        return f"[{_KEYS[self.source]}] {self.source.upper()} {self._state}"

    @property
    def line_label(self) -> str:
        """Return the label of the one-line meter, such as ``[s] SYS``."""
        return f"[{_KEYS[self.source]}] {_SHORT_NAMES[self.source]}"

    @property
    def rows(self) -> tuple[str, ...]:
        """Return 8 rows, top first; band *i* is column ``2 * i``."""
        return self.band_rows(ROWS)

    def band_rows(self, count: int) -> tuple[str, ...]:
        """Return ``count`` rows, top first; band *i* is column ``2 * i``."""
        if self._state == "idle":
            return (" ".join("·" * SPECTRUM_BANDS),) * count
        with self._lock:
            bands = self._bands if self._state == "on" else (0,) * SPECTRUM_BANDS
        heights = [round(value * count / 255) for value in bands]
        return tuple(
            " ".join("█" if height >= count - row else " " for height in heights)
            for row in range(count)
        )

    @property
    def level_fraction(self) -> float:
        """Return the level as a share of the bar, 0 at -60 dBFS and 1 at 0 dBFS."""
        with self._lock:
            level = self._level
        if not math.isfinite(level):
            return 0.0
        return min(1.0, max(0.0, 1 + level / _BAR_RANGE_DB))

    @property
    def level_slot(self) -> str:
        """Return the current level in its slot."""
        with self._lock:
            level = self._level
        return f"{self._dbfs(level):>{_LEVEL_SLOT}}"

    @property
    def scale(self) -> str:
        return SCALE

    @property
    def level_text(self) -> str:
        if self._state == "idle":
            return self._idle_text
        if self._state == "off":
            return f"off · press {_KEYS[self.source]} to enable"
        with self._lock:
            level = self._level
            peak = max((value for _time, value in self._levels), default=-math.inf)
        return f"{self._dbfs(level):>{_LEVEL_SLOT}} dBFS  peak {self._dbfs(peak):>{_LEVEL_SLOT}}"

    @staticmethod
    def _dbfs(value: float) -> str:
        return f"{value:.1f}" if math.isfinite(value) else "-inf"
