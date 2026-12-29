# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import math

import numpy as np

from stenographer.lib.contracts.constants import SPECTRUM_BANDS
from stenographer.overlay.spectrum.analysis import (
    DIGITAL_SILENCE_DBFS,
    MAX_DISPLAY_FLOOR_DBFS,
    NOISE_HEADROOM_DB,
    NOISE_RISE_DB_PER_SECOND,
    NOISE_SMOOTHING_SECONDS,
    SPECTRUM_FPS,
    WINDOW_SECONDS,
    _band_dbfs,
    _validate_sample_rate,
    display_levels,
    quantize_spectrum,
    smooth_spectrum,
)

_MAX_NOISE_DBFS = MAX_DISPLAY_FLOOR_DBFS - NOISE_HEADROOM_DB


class SpectrumAnalyzer:
    """Monitor that learns the noise of each band and shows the levels above it.

    The learned noise stays for the life of the analyzer. Samples and motion belong
    to one recording. Without *learn_noise*, the display floor stays at
    ``MAX_DISPLAY_FLOOR_DBFS``: system sound has no room noise, and a fade-out
    would teach a floor that is far too low.
    """

    def __init__(self, *, learn_noise: bool = True) -> None:
        self._learns_noise = learn_noise
        self._noise = np.full(SPECTRUM_BANDS, _MAX_NOISE_DBFS, dtype=np.float64)
        self._level = np.full(SPECTRUM_BANDS, MAX_DISPLAY_FLOOR_DBFS, dtype=np.float64)
        self._stream_epoch: int | None = None
        self._sample_rate = 0
        self._window = np.empty(0, dtype=np.float32)
        self._smoothed = np.zeros(SPECTRUM_BANDS, dtype=np.float64)

    def begin_recording(self) -> None:
        """Clear samples and motion at the start of every recording."""
        if self._window.size:
            self._window.fill(0.0)
        self._smoothed.fill(0.0)

    def reset(self) -> None:
        """Forget the stream and all sample and motion state, but not the learned noise."""
        self._stream_epoch = None
        self._sample_rate = 0
        self._window = np.empty(0, dtype=np.float32)
        self._smoothed.fill(0.0)

    def _configure_stream(self, sample_rate: int, stream_epoch: int) -> None:
        self._stream_epoch = stream_epoch
        self._sample_rate = sample_rate
        size = max(2, round(sample_rate * WINDOW_SECONDS))
        self._window = np.zeros(size, dtype=np.float32)
        self._smoothed.fill(0.0)

    def _learn_noise(self, dbfs: np.ndarray, elapsed: float) -> None:
        if np.all(dbfs <= DIGITAL_SILENCE_DBFS):
            return
        weight = 1.0 - math.exp(-elapsed / NOISE_SMOOTHING_SECONDS)
        self._level += weight * (np.maximum(dbfs, DIGITAL_SILENCE_DBFS) - self._level)
        risen = np.minimum(self._noise + NOISE_RISE_DB_PER_SECOND * elapsed, _MAX_NOISE_DBFS)
        self._noise = np.minimum(self._level, risen)

    def update(
        self,
        samples: object,
        sample_rate: int,
        *,
        stream_epoch: int,
        elapsed: float = 1.0 / SPECTRUM_FPS,
    ) -> tuple[int, ...]:
        """Append a latest block and return one smoothed protocol frame."""
        _validate_sample_rate(sample_rate)  # validates the negotiated rate
        if isinstance(stream_epoch, bool) or not isinstance(stream_epoch, int) or stream_epoch < 0:
            raise ValueError("stream epoch must be a non-negative integer")
        if sample_rate != self._sample_rate or stream_epoch != self._stream_epoch:
            self._configure_stream(sample_rate, stream_epoch)
        try:
            block = np.asarray(samples, dtype=np.float32).reshape(-1)
        except (TypeError, ValueError):
            block = np.empty(0, dtype=np.float32)
        if block.size:
            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
            if block.size >= self._window.size:
                self._window[:] = block[-self._window.size :]
            else:
                self._window[: -block.size] = self._window[block.size :]
                self._window[-block.size :] = block

        dbfs = _band_dbfs(self._window, sample_rate)
        if self._learns_noise:
            self._learn_noise(dbfs, elapsed)
        target = display_levels(dbfs, self._noise + NOISE_HEADROOM_DB)
        self._smoothed = smooth_spectrum(self._smoothed, target, elapsed)
        return quantize_spectrum(self._smoothed)
