# SPDX-License-Identifier: GPL-3.0-or-later
"""Give each speaker of a transcript one color, in the order the speakers first talk."""

from __future__ import annotations

from typing import TYPE_CHECKING

from stenographer.lib.live.transcript_line import transcript_order

if TYPE_CHECKING:
    from collections.abc import Iterable

# Chosen by the user for colour-blind vision; keep the values and the order.
SPEAKER_PALETTE = (
    "#5fd7ff",
    "#afff00",
    "#87af5f",
    "#87ffd7",
    "#ff00ff",
    "#5fafaf",
    "#87d700",
    "#5fd7af",
    "#ffd787",
    "#ffaf87",
    "#ff87d7",
    "#ff8787",
    "#00ffff",
    "#ff5fff",
    "#ffafd7",
    "#afaf00",
)


def speaker_colors(lines: Iterable) -> dict[str, str]:
    """Return the color of each ``speaker_id`` of ``lines``. PURE.

    Each speaker takes the next palette color in the order of its first line by start
    time, mic and system speakers together; the 17th starts the palette again. Speakers
    that share a label show the color of the first of them; each keeps its own place, so
    a speaker whose label is its own again shows the color of that place.
    """
    labels: dict[str, str] = {}
    for line in sorted(lines, key=transcript_order):
        labels[line.speaker_id] = line.label
    by_label: dict[str, str] = {}
    colors: dict[str, str] = {}
    for index, (speaker_id, label) in enumerate(labels.items()):
        own = SPEAKER_PALETTE[index % len(SPEAKER_PALETTE)]
        colors[speaker_id] = by_label.setdefault(label, own)
    return colors
