# SPDX-License-Identifier: GPL-3.0-or-later
"""The Library table: a dim rule between two entries, clicks and keys over three-line entries."""

from __future__ import annotations

import pytest
from rich.color import Color
from rich.style import Style
from rich.text import Text

from stenographer.cli.hub.library_table import LibraryTable, TableRow
from tests.cli.hub.support import _screen_text
from tests.cli.hub.test_layout import _open_library, _rows_text, _write_sessions
from tests.cli.hub.test_record_screen import _app, _services

RULE_COLOR = Color.parse("#3a4150")
TIERS = {"wide": (150, 45), "medium": (100, 30), "narrow": (70, 20)}


def _row(date: str) -> TableRow:
    return TableRow(
        date=date,
        dur=Text("0:03"),
        kind="rec",
        speakers=("You",),
        title="A title",
        size=Text("0 M"),
        state=Text("live"),
        glyph=Text("·"),
    )


def _rule_color(text: Text, line: int) -> Color | None:
    start = sum(len(row) + 1 for row in text.plain.split("\n")[:line])
    return next(
        (
            Style.parse(str(span.style)).color
            for span in text.spans
            if span.start <= start < span.end
        ),
        None,
    )


@pytest.mark.parametrize("tier", ["wide", "medium", "narrow"])
def test_a_dim_rule_sits_between_two_entries_and_not_before_the_message(tier):
    table = LibraryTable()
    table.rows = (_row("01 Nov 00:00"), _row("01 Nov 01:00"), _row("01 Nov 02:00"))
    table.tier = tier
    table.selected_index = 1
    table.message = Text("Searching…")
    text = table.table_text(40)
    lines = text.plain.split("\n")
    rule = "─" * 40
    assert len(lines) == 9
    assert [index for index, line in enumerate(lines) if line == rule] == [2, 5]
    assert lines[0].startswith("  01 Nov 00:00")
    assert lines[3].startswith("▶ 01 Nov 01:00")
    assert lines[6].startswith("  01 Nov 02:00")
    assert lines[8] == "  Searching…"
    assert _rule_color(text, 2) == RULE_COLOR
    assert _rule_color(text, 5) == RULE_COLOR


@pytest.mark.parametrize("tier", list(TIERS))
async def test_the_rules_show_in_each_tier_between_entries_only(tmp_path, tier):
    services, _created = _services(tmp_path)
    _write_sessions(tmp_path, 6)
    app = _app(tmp_path, services)
    async with app.run_test(size=TIERS[tier]) as pilot:
        await _open_library(pilot, app, 6)
        library = app.library_screen
        assert library.tier == tier
        table = app.screen.query_one("#library-list")
        lines = _rows_text(library).split("\n")
        rule = "─" * table.size.width
        # Six entries of two lines and five rules; nothing after the last entry.
        assert len(lines) == 17
        assert [index for index, line in enumerate(lines) if line == rule] == [2, 5, 8, 11, 14]
        assert table.region.height == 17
        screen = _screen_text(app).splitlines()
        columns = app.screen.query_one("#library-columns").region.y
        assert "─" not in screen[columns]
        assert "date" in screen[columns]
        assert screen[table.region.y].lstrip("│ ").startswith("▶")


async def test_a_click_on_either_line_selects_the_entry_and_a_click_on_a_rule_selects_nothing(
    tmp_path,
):
    services, _created = _services(tmp_path)
    _write_sessions(tmp_path, 6)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open_library(pilot, app, 6)
        library = app.library_screen
        ids = [entry.entry_id for entry in library.entries]
        for y, index in ((4, 1), (3, 1), (0, 0), (1, 0), (16, 5), (15, 5), (6, 2), (7, 2)):
            await pilot.click("#library-list", offset=(20, y))
            await pilot.pause()
            assert library.selected_id == ids[index], f"line {y}"
        for y in (2, 5, 14):
            await pilot.click("#library-list", offset=(20, y))
            await pilot.pause()
            assert library.selected_id == ids[2], f"rule {y}"


def _selected_in_view(app) -> bool:
    """Return whether both lines of the selected entry are inside the list view."""
    view = app.screen.query_one("#library-list-scroll").region
    rows = _screen_text(app).splitlines()
    marked = [y for y, row in enumerate(rows) if row[view.x : view.x + 2] == "▶ "]
    return len(marked) == 1 and view.y <= marked[0] and marked[0] + 1 < view.bottom


@pytest.mark.parametrize(("size", "page"), [((100, 30), 8), ((70, 20), 4)])
async def test_keys_keep_both_lines_in_view_and_a_page_is_the_entries_that_fit(
    tmp_path, size, page
):
    services, _created = _services(tmp_path)
    _write_sessions(tmp_path, 30)
    app = _app(tmp_path, services)
    async with app.run_test(size=size) as pilot:
        await _open_library(pilot, app, 30)
        library = app.library_screen
        ids = [entry.entry_id for entry in library.entries]
        assert library.selected_id == ids[0]

        await pilot.press("pagedown")
        await pilot.pause()
        assert library.selected_id == ids[page]
        assert _selected_in_view(app)
        await pilot.press("pagedown")
        await pilot.pause()
        assert library.selected_id == ids[2 * page]
        assert _selected_in_view(app)
        await pilot.press("pageup")
        await pilot.pause()
        assert library.selected_id == ids[page]
        assert _selected_in_view(app)

        for index in range(page + 1, 30):
            await pilot.press("down")
            await pilot.pause()
            assert library.selected_id == ids[index]
            assert _selected_in_view(app), f"down to {index}"
        for index in range(28, -1, -1):
            await pilot.press("up")
            await pilot.pause()
            assert library.selected_id == ids[index]
            assert _selected_in_view(app), f"up to {index}"
