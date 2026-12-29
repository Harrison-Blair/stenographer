# SPDX-License-Identifier: GPL-3.0-or-later
"""Dictation decodes the whole capture only if the live detector finds speech."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from stenographer.lib.audio.constants import SAMPLE_RATE
from stenographer.lib.live.phrase_segmenter import speech_frames
from stenographer.lib.transcribe.pipeline import downmix


def speech_seconds(samples: np.ndarray, vad_model_path: Path | str) -> float:
    """Count detected speech on channel zero, including the last partial window."""
    mono = np.asarray(downmix(samples), dtype=np.float32)
    return speech_frames(mono, vad_model_path) / SAMPLE_RATE
