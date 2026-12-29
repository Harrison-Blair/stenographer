# SPDX-License-Identifier: GPL-3.0-or-later
"""Pilot tests for the one-page Settings tab: rows, lists, message line and fixed slots."""

from __future__ import annotations

import tomllib
from itertools import pairwise

import pytest
from textual.widgets import Input

from stenographer.cli.hub.app import HubApp
from stenographer.cli.hub.choice_dialog import ChoiceDialog
from stenographer.cli.hub.config_view import ConfigEditor
from stenographer.lib.config.defaults import default_toml
from stenographer.lib.config.models import Config
from tests.cli.hub.support import InactiveDictation, _config_path, _fields, _layout_problems

FAIL = "\N{MULTIPLICATION SIGN}"
PAGE = (
    (
        "DICTATION",
        (
            ("hotkey.binding", "Hotkey"),
            ("audio.input_device", "Microphone"),
            ("refine.enabled", "Clean up text"),
            ("refine.vocabulary", "Vocabulary"),
            ("refine.model", "Cleanup model"),
            ("refine.host", "Cleanup server"),
        ),
    ),
    (
        "FEEDBACK",
        (
            ("feedback.volume", "Sound volume"),
            ("feedback.sound_pack", "Sound pack"),
            ("feedback.overlay", "Status pill"),
        ),
    ),
    ("RECORDING", (("live.echo_filter", "Echo filter"),)),
)
ROWS = [row for _group, rows in PAGE for row in rows]
SIZES = [(150, 45), (120, 35), (100, 30), (80, 24), (60, 16)]
SHIFTED = default_toml().replace('binding = "KEY_RIGHTALT"', 'binding = "KEY_RIGHTSHIFT"', 1)


class IdleServices(InactiveDictation):
    recording = False
    files_running = False
    session = None

    def update_config(self, config):
        self.config = config


def _app(tmp_path, content=None):
    app = HubApp(IdleServices(), config_editor=ConfigEditor(_config_path(tmp_path, content)))
    app.settings_screen.list_devices = lambda: []
    return app


def _lines(app) -> list[str]:
    return [strip.text for strip in app.screen._compositor.render_strips()]


def _find(app, text: str) -> tuple[int, int]:
    """Return (row, column) of the first screen cell that starts ``text``."""
    for row, line in enumerate(_lines(app)):
        if text in line:
            return row, line.index(text)
    raise AssertionError(f"{text!r} is not on screen")


def _message(app) -> str:
    return app.settings_screen.query_one("#config-summary").render().plain


async def _open(pilot):
    await pilot.press("3")
    await pilot.pause()


async def test_settings_is_one_page_of_ten_rows_in_three_groups(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot)
        assert [field.label for field in _fields(app)] == [label for _key, label in ROWS]
        lines = _lines(app)
        assert "▶ Settings" in lines[2] and "Checks" in lines[2]
        page = [name for group, rows in PAGE for name in (group, *(label for _key, label in rows))]
        names = [line.strip(" │▶").split("  ")[0] for line in lines[5:]]
        assert [name for name in names if name][: len(page)] == page


@pytest.mark.parametrize("size", SIZES)
async def test_settings_has_one_column_at_each_width(tmp_path, size):
    app = _app(tmp_path)
    async with app.run_test(size=size) as pilot:
        await _open(pilot)
        regions = [field.virtual_region for field in _fields(app)]
        assert len({region.x for region in regions}) == 1
        assert all(above.bottom <= below.y for above, below in pairwise(regions))


def _selected_line(app) -> str:
    [line] = [line for line in _lines(app)[3:] if "▶" in line]
    return line


@pytest.mark.parametrize("size", [(150, 45), (80, 24), (60, 16)])
async def test_each_setting_is_reached_in_order_and_stays_in_view(tmp_path, size):
    app = _app(tmp_path)
    async with app.run_test(size=size) as pilot:
        await _open(pilot)
        for key, label in ROWS:
            assert app.config_editor.selected_key == key
            assert f"▶  {label} " in _selected_line(app)
            await pilot.press("down")
            await pilot.pause()
        assert app.config_editor.selected_key == ROWS[0][0]
        assert "▶  Hotkey " in _selected_line(app)


async def test_the_selected_setting_stays_in_view_when_the_window_gets_low(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot)
        await pilot.press("up")
        await pilot.pause()
        assert "▶  Echo filter " in _selected_line(app)
        for size in ((150, 16), (60, 16)):
            await pilot.resize_terminal(*size)
            await pilot.pause()
            await pilot.pause()
            assert "▶  Echo filter " in _selected_line(app)


def _options(app) -> list[str]:
    assert isinstance(app.screen, ChoiceDialog)
    return list(app.screen.options)


async def _choose(pilot, option: str):
    """Open the list of the selected row, go to ``option`` with the keys and choose it."""
    await pilot.press("enter")
    await pilot.pause()
    dialog = pilot.app.screen
    steps = _options(pilot.app).index(option) - dialog.selected
    await pilot.press(*["down" if steps > 0 else "up"] * abs(steps), "enter")
    await pilot.pause()


def _row(app, label: str) -> str:
    return next(line for line in _lines(app) if f" {label} " in line)


async def test_the_hotkey_list_saves_the_key_name_of_the_config(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        assert "Right Alt ▾" in _row(app, "Hotkey")
        await pilot.press("enter")
        await pilot.pause()
        assert _options(app) == ["Right Alt", "Right Ctrl", "Right Shift", "F13"]
        assert app.screen.selected == 0
        await pilot.press("escape")
        for option, name in (
            ("Right Ctrl", "KEY_RIGHTCTRL"),
            ("Right Shift", "KEY_RIGHTSHIFT"),
            ("F13", "KEY_F13"),
            ("Right Alt", "KEY_RIGHTALT"),
        ):
            await _choose(pilot, option)
            assert f"{option} ▾" in _row(app, "Hotkey")
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert Config.load(app.config_editor.path).hotkey.binding == name


async def test_the_volume_list_saves_a_number(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        app.open_setting("feedback.volume")
        await pilot.pause()
        assert "60 % ▾" in _row(app, "Sound volume")
        await pilot.press("enter")
        await pilot.pause()
        assert _options(app) == ["Off", "20 %", "40 %", "60 %", "80 %", "100 %"]
        await pilot.press("escape")
        for option, volume in (("Off", 0.0), ("20 %", 0.2), ("100 %", 1.0)):
            await _choose(pilot, option)
            assert f"{option} ▾" in _row(app, "Sound volume")
            await pilot.press("ctrl+s")
            await pilot.pause()
            path = app.config_editor.path
            assert tomllib.loads(path.read_text())["stenographer"]["feedback"]["volume"] == volume


CHORD = "KEY_LEFTCTRL+KEY_F9"


@pytest.mark.parametrize(
    ("key", "label", "line", "saved_line", "saved", "shown", "other"),
    [
        (
            "hotkey.binding",
            "Hotkey",
            'binding = "KEY_RIGHTALT"',
            f'binding = "{CHORD}"',
            CHORD,
            CHORD,
            "Right Alt",
        ),
        (
            "feedback.volume",
            "Sound volume",
            "volume = 0.6",
            "volume = 0.65",
            0.65,
            "65 %",
            "80 %",
        ),
    ],
)
async def test_a_list_shows_the_saved_value_of_the_file_also_after_another_choice(
    tmp_path, key, label, line, saved_line, saved, shown, other
):
    app = _app(tmp_path, default_toml().replace(line, saved_line, 1))
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        app.open_setting(key)
        await pilot.pause()
        assert f"{shown} ▾" in _row(app, label)
        await _choose(pilot, other)
        assert f"{other} ▾" in _row(app, label)
        assert app.config_editor.dirty
        await _choose(pilot, shown)
        assert app.config_editor.value(key) == saved
        assert not app.config_editor.dirty


async def test_a_list_shows_the_draft_value_that_is_not_one_of_its_choices(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        app.config_editor.set_value("hotkey.binding", CHORD)
        app.refresh_view()
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert _options(app) == ["Right Alt", "Right Ctrl", "Right Shift", "F13", CHORD]
        assert app.screen.selected == 4


async def test_settings_has_no_search(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        assert "search" not in "\n".join(_lines(app)).casefold()
        await pilot.press("slash")
        await pilot.pause()
        assert app.screen is app.settings_screen


@pytest.mark.parametrize(("size", "gap"), [((100, 30), 1), ((60, 16), 0)])
async def test_settings_leaves_a_line_between_groups_except_when_narrow(tmp_path, size, gap):
    app = _app(tmp_path)
    async with app.run_test(size=size) as pilot:
        await _open(pilot)
        screen = app.settings_screen
        last_row = next(f for f in _fields(app) if f.label == "Cleanup server")
        feedback = screen.query_one(".group-feedback")
        assert feedback.virtual_region.y == last_row.virtual_region.bottom + gap


@pytest.mark.parametrize("size", [(150, 45), (120, 35)])
async def test_wide_save_button_keeps_its_place_while_the_count_grows(tmp_path, size):
    app = _app(tmp_path)
    async with app.run_test(size=size) as pilot:
        await _open(pilot)
        editor = app.config_editor
        editor.set_value("feedback.volume", 0.2)
        app.refresh_view()
        await pilot.pause()
        save = _find(app, "[ctrl+s] Save")
        discard = _find(app, "Discard all")
        editor.set_value("feedback.overlay", False)
        app.refresh_view()
        await pilot.pause()
        assert _find(app, "[ctrl+s] Save") == save
        assert _find(app, "Discard all") == discard
        row = _lines(app)[save[0]]
        assert row[save[1] :].split("Save", 1)[1].strip().startswith("2 changes")


async def test_medium_tab_row_has_no_count_and_the_message_line_has_it(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(100, 30)) as pilot:
        await _open(pilot)
        app.config_editor.set_value("feedback.overlay", False)
        app.refresh_view()
        await pilot.pause()
        row, _col = _find(app, "[ctrl+s] Save")
        assert "change" not in _lines(app)[row]
        assert "● 1 unsaved change" in _message(app)
        assert _message(app).startswith("config.toml · ")


async def test_narrow_message_line_drops_the_file_name(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(60, 16)) as pilot:
        await _open(pilot)
        assert _message(app).startswith("0 unsaved changes")


async def test_message_line_shows_the_default_of_the_selected_row_not_the_row(tmp_path):
    app = _app(tmp_path, SHIFTED)
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        assert "default Right Alt" in _message(app)
        row, _col = _find(app, "Hotkey")
        assert "default" not in _lines(app)[row]
        await pilot.press("down")
        await pilot.pause()
        assert "default" not in _message(app)
        assert "backups none yet" in _message(app)


async def test_message_line_shows_a_refused_input_and_the_row_does_not(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        app.settings_screen.open_setting("refine.model")
        await pilot.pause()
        await pilot.press("enter", "ctrl+a", "ctrl+k", "enter")
        await pilot.pause()
        assert isinstance(app.screen.focused, Input), "the input stays open"
        assert f"{FAIL} Cleanup model must be non-empty" in _message(app)
        row = next(
            line for line in _lines(app) if "Cleanup model" in line and "config.toml" not in line
        )
        assert FAIL not in row
        await pilot.press("escape")
        await pilot.pause()
        assert FAIL not in _message(app)


@pytest.mark.parametrize("size", SIZES)
async def test_settings_page_has_no_cut_or_overlapping_widget(tmp_path, size):
    app = _app(tmp_path, SHIFTED)
    async with app.run_test(size=size) as pilot:
        await _open(pilot)
        app.config_editor.set_value("feedback.overlay", False)
        app.refresh_view()
        await pilot.pause()
        assert _layout_problems(app) == []
        app.settings_screen.open_setting("refine.host")
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        assert _layout_problems(app) == []


async def test_an_open_input_keeps_its_text_when_the_width_tier_changes(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        app.settings_screen.open_setting("refine.model")
        await pilot.pause()
        await pilot.press("enter", "ctrl+a", "ctrl+k", *"new-model")
        await pilot.pause()
        await pilot.resize_terminal(100, 30)
        await pilot.pause()
        await pilot.pause()
        focused = app.screen.focused
        assert isinstance(focused, Input)
        assert focused.value == "new-model"
        assert app.settings_screen.editing == "refine.model"
        await pilot.press("enter")
        await pilot.pause()
        assert app.config_editor.config.refine.model == "new-model"


LONG_SOURCE = "alsa_input.pci-0000_00_1f.3.analog-stereo"


@pytest.mark.parametrize("size", [(120, 35), (60, 16)])
async def test_a_long_microphone_name_stays_on_one_row(tmp_path, size):
    content = default_toml().replace('input_device = ""', f'input_device = "{LONG_SOURCE}"', 1)
    app = _app(tmp_path, content)
    async with app.run_test(size=size) as pilot:
        await _open(pilot)
        app.settings_screen.open_setting("audio.input_device")
        await pilot.pause()
        rows = {field.label: field for field in _fields(app)}
        microphone, below = rows["Microphone"], rows["Clean up text"]
        assert microphone.virtual_region.height == 1
        assert below.virtual_region.y == microphone.virtual_region.y + 1


async def test_a_selection_in_an_open_input_survives_a_width_tier_change(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(120, 35)) as pilot:
        await _open(pilot)
        app.settings_screen.open_setting("refine.model")
        await pilot.pause()
        await pilot.press("enter", "ctrl+a", "ctrl+k", *"new-model", *["shift+left"] * 5)
        await pilot.pause()
        await pilot.resize_terminal(100, 30)
        await pilot.pause()
        await pilot.pause()
        await pilot.press("x")
        await pilot.pause()
        assert app.screen.focused.value == "new-x"
