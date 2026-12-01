# SPDX-License-Identifier: GPL-3.0-or-later
"""Rename opens on the first speaker without a name: ``Speaker N`` or ``Room N``."""

from __future__ import annotations

from datetime import UTC, datetime

from textual.app import App
from textual.widgets import Input, Select

from stenographer.cli.hub.rename_dialog import RenameDialog
from stenographer.lib.live.session_writer import SessionWriter
from stenographer.lib.live.transcript_line import TranscriptLine
from tests.cli.hub.test_record_screen import _app, _services, _until

LINES = [
    TranscriptLine(1.0, 2.0, "wall", "system", "speaker-1", "Vikas", "alpha"),
    TranscriptLine(2.0, 3.0, "wall", "system", "speaker-2", "Speaker 2", "bravo"),
    TranscriptLine(3.0, 4.0, "wall", "system", "speaker-3", "Speaker 3", "charlie"),
]


async def _selected(speakers: tuple[tuple[str, str], ...]) -> str:
    app = App()
    async with app.run_test() as pilot:
        app.push_screen(RenameDialog(speakers, dict.fromkeys(dict(speakers), "#afff00")))
        await pilot.pause()
        return app.screen.query_one("#speaker-select", Select).value


async def test_the_dialog_selects_the_first_speaker_without_a_name():
    assert await _selected((("a", "Vikas"), ("b", "Speaker 2"), ("c", "Speaker 3"))) == "b"
    assert await _selected((("you", "You"), ("system", "System"), ("r", "Room 1"))) == "r"
    # A zero, a leading zero and another word are names the user gave.
    assert (
        await _selected(
            (
                ("a", "Speaker 0"),
                ("b", "Room 01"),
                ("c", "Speakers 2"),
                ("d", "speaker 2"),
                ("e", "Room 12"),
            )
        )
        == "e"
    )
    # With no speaker without a name, the first speaker of the list.
    assert await _selected((("you", "You"), ("a", "Ann"), ("system", "System"))) == "you"


async def _rename_twice_then_cancel(pilot, app, rename_done) -> None:
    """Check ``r`` on Vikas, Speaker 2, Speaker 3: name Speaker 2, then cancel twice."""
    await pilot.press("r")
    await pilot.pause()
    assert app.screen.query_one("#speaker-select", Select).value == "speaker-2"
    name = app.screen.query_one("#speaker-name", Input)
    assert name.has_focus
    name.value = "Ann"
    await pilot.press("enter")
    await _until(pilot, rename_done)
    app.refresh_view()
    await pilot.pause()

    for _ in range(2):
        await pilot.press("r")
        await pilot.pause()
        assert app.screen.query_one("#speaker-select", Select).value == "speaker-3"
        await pilot.press("escape")
        await pilot.pause()


async def test_record_rename_opens_on_the_first_speaker_without_a_name(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        session.lines = list(LINES)
        session.speakers = tuple((line.speaker_id, line.label) for line in LINES)
        app.refresh_view()
        await pilot.pause()
        await _rename_twice_then_cancel(
            pilot, app, lambda: ("rename", "speaker-2", "Ann") in session.actions
        )

        # The saved session: Speaker 3 is the next speaker without a name.
        session.lines = list(LINES)
        session.speakers = tuple((line.speaker_id, line.label) for line in LINES)
        session.release.set()
        await pilot.press("enter")
        await _until(pilot, lambda: services.stopping_sessions == ())
        await _until(pilot, lambda: not app.is_busy(session.path.name))
        app.refresh_view()
        await pilot.pause()
        store = services.session_store

        def renamed() -> bool:
            detail = store.read(session.path.name)
            return [line.label for line in detail.lines][1] == "Ann"

        await _rename_twice_then_cancel(pilot, app, renamed)


async def test_library_rename_opens_on_the_first_speaker_without_a_name(tmp_path):
    services, _created = _services(tmp_path)
    writer = SessionWriter.open(tmp_path, datetime(2026, 11, 1, tzinfo=UTC))
    for line in LINES:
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

        def renamed() -> bool:
            detail = library.detail
            return detail is not None and "Ann" in [line.label for line in detail.lines]

        await _rename_twice_then_cancel(pilot, app, renamed)
