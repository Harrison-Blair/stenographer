# SPDX-License-Identifier: GPL-3.0-or-later
"""Pilot tests for the Settings page: Field rows, the unsaved model and keys."""

from __future__ import annotations

import asyncio
import threading

import pytest
from textual.widgets import Input

from stenographer.cli.hub.app import HubApp
from stenographer.cli.hub.choice_dialog import ChoiceDialog
from stenographer.cli.hub.config_view import ConfigEditor
from stenographer.cli.hub.widgets.field import Field
from stenographer.lib.config.defaults import default_toml
from stenographer.lib.config.errors import ConfigError
from stenographer.lib.config.models import Config
from tests.cli.hub.support import _config_path, _fields

FAIL = "\N{MULTIPLICATION SIGN}"


class IdleServices:
    recording = False
    files_running = False
    session = None

    def update_config(self, config):
        self.config = config


def _app(tmp_path, content=None, devices=None):
    app = HubApp(IdleServices(), config_editor=ConfigEditor(_config_path(tmp_path, content)))
    app.settings_screen.list_devices = lambda: list(devices or ())
    return app


def _field(app, label: str) -> Field:
    return next(field for field in _fields(app) if field.label == label)


def _plain(field: Field) -> str:
    control = field.control
    return control if isinstance(control, str) else control.plain


def _screen_text(app) -> str:
    """Return the composited screen as plain text: no colour, no style."""
    return "\n".join(strip.text for strip in app.screen._compositor.render_strips())


async def _open(pilot, key=None):
    """Show Settings; with ``key``, select the row of that dotted key."""
    await pilot.press("3")
    if key is not None:
        pilot.app.settings_screen.open_setting(key)
    await pilot.pause()


async def _select(pilot, label):
    app = pilot.app
    for _ in range(len(_fields(app))):
        if _field(app, label).focused:
            return
        await pilot.press("down")
        await pilot.pause()
    raise AssertionError(f"no row {label}")


async def test_settings_each_key_sits_on_the_page_as_one_field_row(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot)
        assert set(app.config_editor.visible_keys) == set(app.config_editor.all_keys)
        assert len(_fields(app)) == len(app.config_editor.all_keys)
        assert "▶ Settings" in _screen_text(app)


def test_settings_has_no_hotkey_mode_row(tmp_path):
    editor = ConfigEditor(_config_path(tmp_path))
    assert "hotkey.mode" not in editor.all_keys


def test_settings_rows_draw_the_control_that_fits_the_key(tmp_path):
    async def exercise():
        app = _app(tmp_path)
        async with app.run_test(size=(150, 45)) as pilot:
            await _open(pilot)
            assert _plain(_field(app, "Idle unload")).strip() == "900 s"
            assert _plain(_field(app, "Refine")) == "(●) on"
            assert _plain(_field(app, "Echo filter")) == "(●) on"
            assert _plain(_field(app, "Vocabulary")) == "[enter] Edit list… 0 terms"
            assert _plain(_field(app, "Model")) == Config.defaults().refine.model
            assert _plain(_field(app, "Sound pack")) == "minimal-ui ▾"
            assert _plain(_field(app, "Microphone")) == "Default input ▾"

    asyncio.run(exercise())


async def test_settings_number_row_rejects_letters_and_marks_the_unsaved_change(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot, "asr.idle_unload_seconds")
        assert not any(field.changed for field in _fields(app))
        await pilot.press("enter")
        await pilot.pause()
        editor_input = app.screen.focused
        assert isinstance(editor_input, Input)
        await pilot.press("ctrl+a", "ctrl+k", "x", "6", "y", "0")
        assert editor_input.value == "60"
        await pilot.press("enter")
        await pilot.pause()
        assert app.config_editor.config.asr.idle_unload_seconds == 60
        assert not app.screen.query(Input)
        row = _field(app, "Idle unload")
        assert row.changed and _plain(row).strip() == "60 s"
        assert "● 1 unsaved change" in _screen_text(app)
        assert "[ctrl+s] Save 1 change" in _screen_text(app).replace("  ", " ")


def test_settings_dot_marks_a_change_from_the_saved_file_not_the_default(tmp_path):
    content = default_toml().replace("idle_unload_seconds = 900", "idle_unload_seconds = 5")

    async def exercise():
        app = _app(tmp_path, content)
        async with app.run_test(size=(150, 45)) as pilot:
            await _open(pilot, "asr.idle_unload_seconds")
            row = _field(app, "Idle unload")
            assert not row.changed
            assert "●" not in _screen_text(app).split("Idle unload")[0].splitlines()[-1]
            await pilot.press("shift+d")
            await pilot.pause()
            assert app.config_editor.config.asr.idle_unload_seconds == 900
            assert _field(app, "Idle unload").changed
            await pilot.press("u")
            await pilot.pause()
            assert app.config_editor.config.asr.idle_unload_seconds == 5
            assert not _field(app, "Idle unload").changed

    asyncio.run(exercise())


async def test_settings_space_toggles_and_undo_reset_and_discard_all(tmp_path):
    path = _config_path(tmp_path)
    app = HubApp(IdleServices(), config_editor=ConfigEditor(path))
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot, "refine.enabled")
        await pilot.press("space")
        await pilot.pause()
        assert app.config_editor.config.refine.enabled is False
        assert _plain(_field(app, "Refine")) == "( ) off"
        await pilot.press("down", "down", "down", "space")
        await pilot.pause()
        assert app.config_editor.unsaved_change_count == 2
        await pilot.press("u")
        assert app.config_editor.unsaved_change_count == 1
        app.settings_screen.open_setting("refine.enabled")
        await pilot.press("shift+d")
        await pilot.pause()
        assert app.config_editor.config.refine.enabled is True
        assert not app.config_editor.dirty

        await pilot.press("space")
        await pilot.click("#config-discard")
        await pilot.pause()
        assert "Discard 1 unsaved change?" in _screen_text(app)
        await pilot.press("n")
        await pilot.pause()
        assert app.config_editor.dirty
        await pilot.click("#config-discard")
        await pilot.pause()
        await pilot.press("y")
        await pilot.pause()
        assert not app.config_editor.dirty
        assert app.config_editor.config.refine.enabled is True
        assert Config.load(path) == app.config_editor.config


def test_settings_choice_and_device_rows_open_their_lists(tmp_path):
    devices = [("3", "3: USB microphone"), ("5", "5: Desk array")]

    async def exercise():
        app = _app(tmp_path, devices=devices)
        async with app.run_test(size=(150, 45)) as pilot:
            await _open(pilot)
            await _select(pilot, "Sound pack")
            await pilot.press("enter")
            await pilot.pause()
            text = _screen_text(app)
            for pack in ("legacy", "warm-desk", "soft-electronic", "▶ minimal-ui"):
                assert pack in text
            await pilot.press("up", "enter")
            await pilot.pause()
            assert app.config_editor.config.feedback.sound_pack == "soft-electronic"
            assert _field(app, "Sound pack").changed

            app.settings_screen.open_setting("audio.input_device")
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            text = _screen_text(app)
            assert "▶ Default input" in text and "5: Desk array" in text
            await pilot.press("down", "down", "enter")
            await pilot.pause()
            assert app.config_editor.config.audio.input_device == "5"
            assert _plain(_field(app, "Microphone")) == "5: Desk array ▾"

            await pilot.press("enter", "escape")
            await pilot.pause()
            assert app.config_editor.config.audio.input_device == "5"

    asyncio.run(exercise())


def test_settings_save_keeps_a_backup_and_a_comment(tmp_path):
    content = "# my note about unload\n" + default_toml()

    async def exercise():
        path = _config_path(tmp_path, content)
        app = HubApp(IdleServices(), config_editor=ConfigEditor(path))
        async with app.run_test(size=(150, 45)) as pilot:
            await _open(pilot, "asr.idle_unload_seconds")
            assert "backups none yet" in app.screen.query_one("#config-summary").render().plain
            await pilot.press("enter", "ctrl+a", "ctrl+k", "3", "enter")
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert Config.load(path).asr.idle_unload_seconds == 3
            assert app.services.config == Config.load(path)
            assert not app.config_editor.dirty
            assert path.read_text(encoding="utf-8").startswith("# my note about unload\n")
            backups = list(tmp_path.glob("config.toml.bak-*"))
            assert len(backups) == 1
            assert backups[0].read_text(encoding="utf-8") == content
            assert not _field(app, "Idle unload").changed
            app.settings_screen.open_setting("hotkey.binding")
            await pilot.pause()
            summary = app.screen.query_one("#config-summary").render().plain
            assert "0 unsaved changes" in summary
            assert f"backups {backups[0].name} · last " in summary
            assert "changes" not in app.screen.query_one("#config-count").render().plain

    asyncio.run(exercise())


async def test_settings_ctrl_s_saves_the_value_typed_in_the_row(tmp_path):
    path = _config_path(tmp_path)
    app = HubApp(IdleServices(), config_editor=ConfigEditor(path))
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot, "asr.idle_unload_seconds")
        await pilot.press("enter", "ctrl+a", "ctrl+k", "7", "5", "ctrl+s")
        await pilot.pause()
        assert Config.load(path).asr.idle_unload_seconds == 75


async def test_settings_letters_go_to_a_focused_text_input(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot, "refine.model")
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("ctrl+a", "ctrl+k", *"Du/1q", "space", "x")
        await pilot.pause()
        assert app.screen.focused.value == "Du/1q x"
        assert app.current_mode == "settings" and app.is_running
        assert app.settings_screen.tab == "settings"
        assert not app.config_editor.dirty
        await pilot.press("escape")
        await pilot.pause()
        assert not app.screen.query(Input)
        assert not app.config_editor.dirty
        await pilot.press("enter", "ctrl+a", "ctrl+k", *"small", "enter")
        await pilot.pause()
        assert app.config_editor.config.refine.model == "small"


@pytest.mark.parametrize(
    ("key", "label"),
    [
        ("feedback.sound_pack", "Sound pack"),
        ("feedback.spectrum_floor_dbfs", "Meter floor dBFS"),
        ("refine.model", "Model"),
        ("live.echo_filter", "Echo filter"),
    ],
)
async def test_settings_open_setting_selects_the_row(tmp_path, key, label):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        app.config_editor.edit("hotkey.binding", "KEY_F9")
        app.open_setting(key)
        await pilot.pause()
        assert app.settings_screen.tab == "settings"
        assert app.config_editor.selected_key == key
        assert [field.label for field in _fields(app) if field.focused] == [label]
        assert app.config_editor.config.hotkey.binding == "KEY_F9"


async def test_settings_search_finds_names_and_escape_clears(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot)
        await pilot.press("slash", *"unload", "enter")
        await pilot.pause()
        assert [field.label for field in _fields(app)] == ["Idle unload"]
        assert "search: unload" in _screen_text(app)
        assert "SYSTEM" in _screen_text(app) and "KEYS" not in _screen_text(app)
        await pilot.press("escape")
        await pilot.pause()
        assert set(app.config_editor.visible_keys) == set(app.config_editor.all_keys)


async def test_settings_footer_and_buttons_print_their_keys(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot)
        text = _screen_text(app)
        for label in ("[ctrl+s] Save", "[u] Undo", "[D] Reset row", "Discard all"):
            assert label in text
        hints = text.splitlines()[-1]
        assert "space toggle" in hints and "D reset" in hints


async def test_settings_click_selects_a_row_and_a_second_click_edits_it(tmp_path):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot)
        await pilot.click(_field(app, "Idle unload"))
        await pilot.pause()
        assert app.config_editor.selected_key == "asr.idle_unload_seconds"
        assert not app.screen.query(Input)
        await pilot.click(_field(app, "Idle unload"))
        await pilot.pause()
        assert app.settings_screen.editing == "asr.idle_unload_seconds"
        assert isinstance(app.screen.focused, Input)


def _message(app) -> str:
    return app.screen.query_one("#config-summary").render().plain


@pytest.mark.parametrize(
    ("key", "label", "typed", "error"),
    [
        ("asr.idle_unload_seconds", "Idle unload", (), f"{FAIL} Idle unload enter a number"),
        ("refine.model", "Model", (), f"{FAIL} Model must be non-empty"),
        ("refine.host", "Host", tuple("ftp://x"), f"{FAIL} Host "),
    ],
)
async def test_settings_row_input_shows_its_rejection_on_screen(tmp_path, key, label, typed, error):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot, key)
        await pilot.press("enter", "ctrl+a", "ctrl+k", *typed, "enter")
        await pilot.pause()
        assert isinstance(app.screen.focused, Input), "the input stays open"
        assert error in _message(app)
        await pilot.press("escape")
        await pilot.pause()
        assert FAIL not in _screen_text(app)


async def test_settings_choice_row_shows_a_rejected_value_on_screen(tmp_path, monkeypatch):
    app = _app(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _open(pilot, "feedback.sound_pack")

        def reject(key, _value):
            raise ConfigError(app.config_editor.path, key, "is not allowed here")

        monkeypatch.setattr(app.config_editor, "set_value", reject)
        await pilot.press("enter", "up", "enter")
        await pilot.pause()
        assert f"{FAIL} Sound pack is not allowed here" in _message(app)
        monkeypatch.undo()
        await pilot.press("enter", "up", "enter")
        await pilot.pause()
        assert FAIL not in _screen_text(app)


def test_settings_device_row_stays_responsive_and_opens_one_list_for_a_slow_enumeration(tmp_path):
    release = threading.Event()
    released = []

    def slow_devices():
        released.append(release.wait(2))
        return [("3", "3: USB microphone")]

    async def exercise():
        app = _app(tmp_path)
        app.settings_screen.list_devices = slow_devices
        async with app.run_test(size=(150, 45)) as pilot:
            await _open(pilot, "audio.input_device")
            await pilot.press("enter", "enter")
            await pilot.pause()
            assert not isinstance(app.screen, ChoiceDialog)
            release.set()
            for _ in range(200):
                if isinstance(app.screen, ChoiceDialog):
                    break
                await pilot.pause(0.01)
            assert isinstance(app.screen, ChoiceDialog)
            for _ in range(200):
                if "3: USB microphone" in _screen_text(app):
                    break
                await pilot.pause(0.01)
            assert "3: USB microphone" in _screen_text(app)
            assert sum(isinstance(screen, ChoiceDialog) for screen in app.screen_stack) == 1

    asyncio.run(exercise())
    assert released[0] is True


@pytest.mark.parametrize("leave_with", ["2", "down"])
def test_settings_device_list_does_not_open_after_the_user_leaves_the_row(tmp_path, leave_with):
    release = threading.Event()

    def slow_devices():
        release.wait(5)
        return [("3", "3: USB microphone")]

    async def exercise():
        app = _app(tmp_path)
        app.settings_screen.list_devices = slow_devices
        async with app.run_test(size=(150, 45)) as pilot:
            await _open(pilot, "audio.input_device")
            await pilot.press("enter")
            await pilot.pause()
            await pilot.press(leave_with)
            await pilot.pause()
            release.set()
            for _ in range(200):
                if not any(worker.group == "settings-devices" for worker in app.workers):
                    break
                await pilot.pause(0.01)
            await pilot.pause()
            assert not any(isinstance(screen, ChoiceDialog) for screen in app.screen_stack)

    asyncio.run(exercise())
