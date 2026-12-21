# SPDX-License-Identifier: GPL-3.0-or-later
"""One recognized phrase in a live session."""

from __future__ import annotations

from dataclasses import dataclass

_SOURCE_ORDER = {"mic": 0, "system": 1}


@dataclass(frozen=True)
class TranscriptLine:
    start: float
    end: float
    wall: str
    source: str
    speaker_id: str
    label: str
    text: str


def transcript_order(line: TranscriptLine) -> tuple[float, int, float]:
    """Order simultaneous lines mic first, then by end time. Keep exact ties stable."""
    return line.start, _SOURCE_ORDER.get(line.source, 2), line.end
