# SPDX-License-Identifier: GPL-3.0-or-later
"""One speaker has one color in the speaker bar, the transcript and the Rename list."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from rich.style import Style
from textual.widgets import Input, Select

from stenographer.cli.hub.speaker_select import SpeakerSelectOverlay
from stenographer.lib.live.session_writer import SessionWriter
from stenographer.lib.live.transcript_line import TranscriptLine
from tests.cli.hub.support import _screen_text
from tests.cli.hub.test_record_screen import _app, _services, _until

# Five room and five system speakers; each first talks in this order.
TEN_LINES = [
    TranscriptLine(
        float(index),
        index + 0.8,
        "wall",
        "mic" if index % 2 == 0 else "system",
        f"room-{index // 2 + 1}" if index % 2 == 0 else f"speaker-{index // 2 + 1}",
        f"Room {index // 2 + 1}" if index % 2 == 0 else f"Speaker {index // 2 + 1}",
        f"words {index}",
    )
    for index in range(10)
]
EXPECTED = {
    "Room 1": "#5fd7ff",
    "Speaker 1": "#afff00",
    "Room 2": "#87af5f",
    "Speaker 2": "#87ffd7",
    "Room 3": "#ff00ff",
    "Speaker 3": "#5fafaf",
    "Room 4": "#87d700",
    "Speaker 4": "#5fd7af",
    "Room 5": "#ffd787",
    "Speaker 5": "#ffaf87",
}


def _colors_in(app, selector: str, labels=EXPECTED) -> dict[str, set[str]]:
    """Return the colors of each of ``labels`` painted inside the widget of ``selector``."""
    region = app.screen.query_one(selector).region
    colors: dict[str, set[str]] = {}
    for y, strip in enumerate(app.screen._compositor.render_strips()):
        if not region.y <= y < region.bottom:
            continue
        x = 0
        for segment in strip._segments:
            label = segment.text.strip()
            if label in labels and region.x <= x < region.right:
                assert segment.style.bold, label
                assert segment.style.bgcolor is None or segment.style.bgcolor.is_default
                colors.setdefault(label, set()).add(segment.style.color.triplet.hex)
            x += segment.cell_length
    return colors


def _one_each(colors: dict[str, set[str]]) -> dict[str, str]:
    assert all(len(found) == 1 for found in colors.values()), colors
    return {label: found.pop() for label, found in colors.items()}


async def _rename_list_colors(pilot, app) -> dict[str, str]:
    await pilot.press("r")
    await pilot.pause()
    select = app.screen.query_one("#speaker-select", Select)
    select.focus()
    await pilot.press("enter")
    await pilot.pause()
    overlay = app.screen.query_one(SpeakerSelectOverlay)
    colors = {}
    for index in range(1, overlay.option_count):
        prompt = overlay.get_option_at_index(index).prompt
        span = next(
            span for span in prompt.spans if prompt.plain[span.start : span.end] in EXPECTED
        )
        style = Style.parse(str(span.style))
        assert style.bold
        colors[prompt.plain[span.start : span.end]] = style.color.triplet.hex
    await pilot.press("escape")
    await pilot.press("escape")
    await pilot.pause()
    return colors


async def test_tied_speakers_keep_mic_first_and_the_same_colors_in_library(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        session.release.set()
        session.lines = [replace(TEN_LINES[1], start=0.0), TEN_LINES[0]]
        app.refresh_view()
        await pilot.pause()
        expected = {"Room 1": "#5fd7ff", "Speaker 1": "#afff00"}
        assert _one_each(_colors_in(app, "#speaker-bar")) == expected
        assert list(_colors_in(app, "#transcript")) == list(expected)
        await pilot.press("enter")
        await _until(pilot, lambda: not services.stopping_sessions)
        await pilot.press("o")
        await _until(pilot, lambda: app.library_screen.detail is not None)
        await pilot.pause()
        # Library ranks the speaker bar by talk time, but keeps transcript order and colors.
        assert _one_each(_colors_in(app, "#library-speakers")) == expected
        assert list(_colors_in(app, "#library-transcript")) == list(expected)


async def test_record_gives_ten_speakers_ten_colors_in_every_view(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        session.lines = list(TEN_LINES)
        # The live session lists its system speakers first, then the room speakers.
        session.speakers = tuple(
            (line.speaker_id, line.label)
            for source in ("system", "mic")
            for line in TEN_LINES
            if line.source == source
        )
        app.refresh_view()
        await pilot.pause()

        assert _one_each(_colors_in(app, "#speaker-bar")) == EXPECTED
        assert _one_each(_colors_in(app, "#transcript")) == EXPECTED
        await pilot.press("v")
        await pilot.pause()
        assert _one_each(_colors_in(app, "#transcript")) == EXPECTED
        await pilot.press("v")
        await pilot.pause()
        assert await _rename_list_colors(pilot, app) == EXPECTED

        session.release.set()
        await pilot.press("enter")
        await _until(pilot, lambda: services.stopping_sessions == ())
        await _until(pilot, lambda: not app.is_busy(session.path.name))
        app.refresh_view()
        await pilot.pause()
        assert app.record_screen.record_state() == "saved"
        assert _one_each(_colors_in(app, "#speaker-bar")) == EXPECTED
        assert _one_each(_colors_in(app, "#transcript")) == EXPECTED
        assert await _rename_list_colors(pilot, app) == EXPECTED


async def test_the_open_library_session_gives_ten_speakers_ten_colors_in_every_view(tmp_path):
    services, _created = _services(tmp_path)
    writer = SessionWriter.open(tmp_path, datetime(2026, 11, 1, tzinfo=UTC))
    for line in TEN_LINES:
        writer.append_line(line)
    writer.close()
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("2")
        library = app.library_screen
        await _until(pilot, lambda: library.entry_count == 1)
        await _until(pilot, lambda: library.detail is not None)
        await pilot.press("enter")
        await pilot.pause()
        app.refresh_view()
        await pilot.pause()

        assert _one_each(_colors_in(app, "#library-speakers")) == EXPECTED
        assert _one_each(_colors_in(app, "#library-transcript")) == EXPECTED
        assert await _rename_list_colors(pilot, app) == EXPECTED


async def test_a_saved_speaker_that_leaves_a_shared_name_shows_its_own_color(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        session.lines = [
            TranscriptLine(0.0, 0.8, "wall", "mic", "room-1", "Dana", "first"),
            TranscriptLine(1.0, 1.8, "wall", "mic", "room-2", "Dana", "second"),
            TranscriptLine(2.0, 2.8, "wall", "system", "speaker-1", "Speaker 1", "third"),
        ]
        session.release.set()
        await pilot.press("enter")
        await _until(pilot, lambda: services.stopping_sessions == ())
        await _until(pilot, lambda: not app.is_busy(session.path.name))
        app.refresh_view()
        await pilot.pause()
        labels = {"Dana", "Diana", "Speaker 1"}
        before = {"Dana": {"#5fd7ff"}, "Speaker 1": {"#87af5f"}}
        assert _colors_in(app, "#speaker-bar", labels) == before
        assert _colors_in(app, "#transcript", labels) == before

        await pilot.press("r")
        await pilot.pause()
        app.screen.query_one("#speaker-select", Select).value = "room-2"
        app.screen.query_one("#speaker-name", Input).value = "Diana"
        await pilot.press("enter")
        await _until(pilot, lambda: "Diana" in _screen_text(app))
        app.refresh_view()
        await pilot.pause()
        after = {"Dana": {"#5fd7ff"}, "Diana": {"#afff00"}, "Speaker 1": {"#87af5f"}}
        assert _colors_in(app, "#speaker-bar", labels) == after
        assert _colors_in(app, "#transcript", labels) == after
