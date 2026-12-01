# SPDX-License-Identifier: GPL-3.0-or-later
"""One palette color per speaker, in the order of each speaker's first line."""

from __future__ import annotations

from stenographer.cli.shared.speaker_colors import speaker_colors
from stenographer.lib.live.transcript_line import TranscriptLine


def _line(start: float, source: str, speaker_id: str, label: str) -> TranscriptLine:
    return TranscriptLine(start, start + 0.5, "", source, speaker_id, label, "words")


def test_speakers_take_the_palette_in_the_order_of_their_first_line_and_you_has_no_fixed_color():
    lines = (
        _line(4.0, "mic", "room-1", "Room 1"),
        _line(0.5, "system", "speaker-2", "Speaker 2"),
        _line(2.0, "mic", "you", "You"),
        _line(1.0, "system", "system", "System"),
        _line(5.0, "system", "speaker-2", "Speaker 2"),
    )
    assert speaker_colors(lines) == {
        "speaker-2": "#5fd7ff",
        "system": "#afff00",
        "you": "#87af5f",
        "room-1": "#87ffd7",
    }


def test_the_seventeenth_speaker_takes_the_first_color_again():
    lines = tuple(
        _line(float(n), "system" if n % 2 else "mic", f"speaker-{n}", f"Speaker {n}")
        for n in range(1, 19)
    )
    assert list(speaker_colors(lines).values()) == [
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
        "#5fd7ff",
        "#afff00",
    ]


def test_speakers_that_share_a_name_show_the_color_of_the_first_and_others_keep_theirs():
    lines = (
        _line(0.0, "system", "speaker-1", "Ann"),
        _line(1.0, "mic", "room-1", "Room 1"),
        _line(2.0, "mic", "room-2", "Ann"),
        _line(3.0, "system", "speaker-2", "Speaker 2"),
    )
    assert speaker_colors(lines) == {
        "speaker-1": "#5fd7ff",
        "room-1": "#afff00",
        "room-2": "#5fd7ff",
        "speaker-2": "#87ffd7",
    }


def test_a_later_speaker_and_a_rename_of_an_unshared_name_to_a_new_name_keep_each_color():
    first = (
        _line(0.0, "mic", "room-1", "Room 1"),
        _line(1.0, "system", "speaker-1", "Speaker 1"),
    )
    assert speaker_colors(first) == {"room-1": "#5fd7ff", "speaker-1": "#afff00"}
    later = (*first, _line(2.0, "system", "speaker-2", "Speaker 2"))
    assert speaker_colors(later) == {
        "room-1": "#5fd7ff",
        "speaker-1": "#afff00",
        "speaker-2": "#87af5f",
    }
    renamed = tuple(
        TranscriptLine(line.start, line.end, "", line.source, line.speaker_id, "Vikas", line.text)
        if line.speaker_id == "speaker-1"
        else line
        for line in later
    )
    assert speaker_colors(renamed) == {
        "room-1": "#5fd7ff",
        "speaker-1": "#afff00",
        "speaker-2": "#87af5f",
    }


def _renamed(lines, speaker_id: str, label: str) -> tuple[TranscriptLine, ...]:
    return tuple(
        TranscriptLine(line.start, line.end, "", line.source, line.speaker_id, label, line.text)
        if line.speaker_id == speaker_id
        else line
        for line in lines
    )


_DANA_TWICE = (
    _line(0.0, "mic", "room-1", "Dana"),
    _line(1.0, "mic", "room-2", "Dana"),
    _line(2.0, "system", "speaker-1", "Speaker 1"),
)


def test_the_second_speaker_of_a_shared_name_shows_its_own_place_after_a_new_name():
    assert speaker_colors(_DANA_TWICE) == {
        "room-1": "#5fd7ff",
        "room-2": "#5fd7ff",
        "speaker-1": "#87af5f",
    }
    assert speaker_colors(_renamed(_DANA_TWICE, "room-2", "Diana")) == {
        "room-1": "#5fd7ff",
        "room-2": "#afff00",
        "speaker-1": "#87af5f",
    }


def test_the_first_speaker_of_a_shared_name_keeps_its_color_after_a_new_name():
    assert speaker_colors(_renamed(_DANA_TWICE, "room-1", "Diana")) == {
        "room-1": "#5fd7ff",
        "room-2": "#afff00",
        "speaker-1": "#87af5f",
    }


def test_a_rename_to_the_name_of_an_earlier_speaker_shows_its_color():
    lines = (
        _line(0.0, "mic", "room-1", "Dana"),
        _line(1.0, "mic", "room-2", "Eli"),
        _line(2.0, "system", "speaker-1", "Speaker 1"),
    )
    assert speaker_colors(lines) == {
        "room-1": "#5fd7ff",
        "room-2": "#afff00",
        "speaker-1": "#87af5f",
    }
    assert speaker_colors(_renamed(lines, "speaker-1", "Dana")) == {
        "room-1": "#5fd7ff",
        "room-2": "#afff00",
        "speaker-1": "#5fd7ff",
    }
