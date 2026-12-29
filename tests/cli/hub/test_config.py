# SPDX-License-Identifier: GPL-3.0-or-later
"""Configuration editing behavior in the hub."""

from __future__ import annotations

import asyncio

from rich.color import Color
from textual.widgets import Static

from stenographer.cli.hub.app import HubApp
from stenographer.cli.hub.config_view import ConfigEditor
from stenographer.cli.hub.widgets.field import Field
from stenographer.lib.config.defaults import default_toml
from stenographer.lib.config.models import Config
from tests.cli.hub.support import InactiveDictation, _config_path, _fields


class FakeServices(InactiveDictation):
    recording = False
    files_running = False

    def update_config(self, config):
        self.config = config


async def _edit_model(pilot, value):
    await pilot.press("3")
    pilot.app.settings_screen.open_setting("refine.model")
    await pilot.press("enter", "ctrl+a", "ctrl+k", *value, "enter")


def _field(app, label):
    return next(field for field in _fields(app) if field.label == label)


def _focused(app) -> Field:
    return next(field for field in _fields(app) if field.focused)


def _notification_messages(app):
    return [notification.message for notification in app._notifications]


async def test_settings_page_shows_values_and_rows_move(tmp_path):
    app = HubApp(FakeServices(), config_editor=ConfigEditor(_config_path(tmp_path)))
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("3")
        await pilot.pause()
        focused = _focused(app)
        assert app.settings_screen.tab == "settings"
        assert focused.label == "Hotkey"
        assert focused.control.plain == "Right Alt ▾"
        assert app.screen.query_one("#tab-settings").label.plain.startswith("▶")

        await pilot.press("down")
        assert app.config_editor.selected_key == "audio.input_device"
        assert _focused(app).label == "Microphone"
        await pilot.press("up", "up")
        assert app.config_editor.selected_key == "live.echo_filter"


def test_config_settings_use_one_compact_label_value_row_per_key(tmp_path):
    content = default_toml().replace("volume = 0.6", "volume = 0.2")

    async def exercise():
        app = HubApp(FakeServices(), config_editor=ConfigEditor(_config_path(tmp_path, content)))
        async with app.run_test(size=(100, 45)) as pilot:
            await pilot.press("3")
            app.settings_screen.open_setting("feedback.overlay")
            await pilot.pause()
            rows = [strip.text for strip in app.screen._compositor.render_strips()]
            pill = next(row for row in rows if "Status pill" in row)
            volume = next(row for row in rows if "Sound volume" in row)
            assert "▶  Status pill" in pill and "(●) on" in pill
            assert "▶" not in volume and " 20 % " in volume and "default" not in volume
            assert "Default:" not in "\n".join(rows)
            assert pill.index("Status pill") == volume.index("Sound volume")

    asyncio.run(exercise())


async def test_config_focused_row_is_bold_accent_and_unsaved_change_has_warn_dot(tmp_path):
    app = HubApp(FakeServices(), config_editor=ConfigEditor(_config_path(tmp_path)))
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("3")
        app.settings_screen.open_setting("refine.model")
        await pilot.press("enter", "ctrl+a", "ctrl+k", "5")
        await pilot.press("enter")
        await pilot.pause()
        row = _field(app, "Cleanup model")
        assert row.focused and row.changed
        rendered = app.screen._compositor.render_strips()
        line = next(strip for strip in rendered if "Cleanup model" in strip.text)
        assert "▶● Cleanup model" in line.text
        styles = {segment.text: segment.style for segment in line if segment.text.strip()}
        label = next(style for text, style in styles.items() if "Cleanup model" in text)
        assert label.bold and label.color == Color.parse("#5fd7ff")
        assert label.bgcolor is None or label.bgcolor.is_default
        dot = next(style for text, style in styles.items() if "●" in text)
        assert dot.color == Color.parse("#ffaf5f")


async def test_config_message_shows_the_default_only_when_the_selected_value_differs(tmp_path):
    app = HubApp(FakeServices(), config_editor=ConfigEditor(_config_path(tmp_path)))
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("3")
        app.settings_screen.open_setting("feedback.volume")
        await pilot.pause()
        summary = app.screen.query_one("#config-summary", Static)
        assert "default" not in summary.render().plain
        app.config_editor.set_value("feedback.volume", 0.3)
        app.refresh_view()
        assert "default 60 %" in summary.render().plain
        app.config_editor.undo()
        app.refresh_view()
        assert "default" not in summary.render().plain


async def test_config_summary_shows_path_and_unsaved_change_count(tmp_path):
    path = _config_path(tmp_path)
    app = HubApp(FakeServices(), config_editor=ConfigEditor(path))
    async with app.run_test() as pilot:
        await pilot.press("3")
        summary = app.screen.query_one("#config-summary", Static)
        assert "config.toml" in summary.render().plain
        assert "0 unsaved changes" in summary.render().plain

        app.config_editor.set_value("refine.model", "small")
        app.config_editor.set_value("feedback.volume", 0.3)
        app.refresh_view()
        assert "2 unsaved changes" in summary.render().plain
        rendered = summary.render()
        count_offset = rendered.plain.index("2 unsaved changes")
        count_style = rendered.get_style_at_offset(count_offset).rich_style
        assert count_style.color == Color.parse("#ffaf5f")

        app.config_editor.undo()
        app.refresh_view()
        assert "1 unsaved change" in summary.render().plain


async def test_edit_undo_and_reset_use_validated_config_values(tmp_path):
    path = _config_path(tmp_path)
    app = HubApp(FakeServices(), config_editor=ConfigEditor(path))
    async with app.run_test() as pilot:
        await _edit_model(pilot, "small")
        assert app.config_editor.config.refine.model == "small"
        await _edit_model(pilot, "large")
        assert app.config_editor.config.refine.model == "large"

        await pilot.press("u")
        assert app.config_editor.config.refine.model == "small"
        await pilot.press("shift+d")
        assert app.config_editor.config.refine.model == Config.defaults().refine.model
        assert not app.config_editor.dirty
        assert Config.load(path).refine.model == Config.defaults().refine.model


async def test_config_live_group_edits_and_saves_the_echo_filter(tmp_path):
    path = _config_path(tmp_path)
    app = HubApp(FakeServices(), config_editor=ConfigEditor(path))
    async with app.run_test() as pilot:
        await pilot.press("3")
        app.settings_screen.open_setting("live.echo_filter")
        await pilot.press("enter")
        assert app.config_editor.config.live.echo_filter is False
        await pilot.press("ctrl+s")
        assert Config.load(path).live.echo_filter is False


async def test_invalid_edit_is_rejected_by_config_validation(tmp_path):
    app = HubApp(FakeServices(), config_editor=ConfigEditor(_config_path(tmp_path)))
    async with app.run_test() as pilot:
        await _edit_model(pilot, "")
        assert app.config_editor.config.refine.model == Config.defaults().refine.model
        assert not app.config_editor.dirty
        assert any("refine.model" in message for message in _notification_messages(app))


async def test_conflict_keeps_external_config_and_unsaved_draft(tmp_path):
    path = _config_path(tmp_path)
    app = HubApp(FakeServices(), config_editor=ConfigEditor(path))
    async with app.run_test() as pilot:
        await _edit_model(pilot, "large")
        external = path.read_bytes() + b"\n# external edit\n"
        path.write_bytes(external)
        await pilot.press("ctrl+s")
        assert path.read_bytes() == external
        assert app.config_editor.config.refine.model == "large"
        assert app.config_editor.dirty
        assert any(
            "changed since it was loaded" in message for message in _notification_messages(app)
        )


async def test_invalid_config_is_read_only_and_shows_error_and_fix_path(tmp_path):
    path = _config_path(tmp_path, "[stenographer.feedback]\nvolume = 2\n")
    app = HubApp(FakeServices(), config_editor=ConfigEditor(path))
    async with app.run_test() as pilot:
        await pilot.press("3", "enter", "ctrl+s")
        await pilot.pause()
        content = str(app.screen.query_one("#config-message", Static).render())
        assert app.config_editor.read_only
        assert not app.screen.query_one("#config-save").display
        assert "read-only" in content
        assert str(path) in content
        assert "feedback.volume" in content
        assert path.read_text(encoding="utf-8") == "[stenographer.feedback]\nvolume = 2\n"


async def test_unsaved_navigation_asks_for_discard(tmp_path):
    path = _config_path(tmp_path)
    app = HubApp(FakeServices(), config_editor=ConfigEditor(path))
    async with app.run_test() as pilot:
        await _edit_model(pilot, "small")
        await pilot.press("2")
        assert (
            "unsaved configuration changes"
            in str(app.screen.query_one("#config-prompt-message", Static).render()).lower()
        )
        await pilot.click("#choice-discard")
        assert app.current_mode == "library"
        assert not app.config_editor.dirty
        assert Config.load(path).refine.model == Config.defaults().refine.model
