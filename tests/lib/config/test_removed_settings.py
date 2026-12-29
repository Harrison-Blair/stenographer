# SPDX-License-Identifier: GPL-3.0-or-later
"""The settings that became fixed values: old lines load, have no effect and stay in the file."""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest

from stenographer.lib.config.defaults import default_toml
from stenographer.lib.config.document import ConfigDocument
from stenographer.lib.config.errors import ConfigError
from stenographer.lib.config.models import Config

OLD_LINES = [
    '[stenographer.hotkey]\ncancel_binding = "KEY_F12" # mine\n',
    '[stenographer.hotkey]\ncancel_binding = "KEY_RIGHTALT" # mine\n',
    '[stenographer.hotkey]\ncancel_binding = "KEY_NOPE" # mine\n',
    "[stenographer.hotkey]\ncancel_binding = 3 # mine\n",
    "[stenographer.delivery]\nrestore_clipboard = false # mine\n",
    '[stenographer.delivery]\nrestore_clipboard = "no" # mine\n',
    "[stenographer.analytics]\nenabled = false # mine\n",
    "[stenographer.analytics]\nenabled = 0 # mine\n",
    "[stenographer.asr]\nidle_unload_seconds = 120 # mine\n",
    "[stenographer.asr]\nidle_unload_seconds = -1 # mine\n",
    '[stenographer.asr]\nidle_unload_seconds = "long" # mine\n',
    "[stenographer.feedback]\nspectrum_floor_dbfs = -72.0 # mine\n",
    "[stenographer.feedback]\nspectrum_floor_dbfs = [-60, -50] # mine\n",
    '[stenographer.feedback]\nspectrum_floor_dbfs = "low" # mine\n',
    '[stenographer]\nasr = "medium" # mine\n',
    "[stenographer]\ndelivery = 1 # mine\n",
    "[stenographer]\nanalytics = false # mine\n",
]


@pytest.mark.parametrize("content", OLD_LINES)
def test_an_old_line_loads_as_the_defaults_and_stays_after_a_save(tmp_path, caplog, content):
    path = tmp_path / "config.toml"
    path.write_text(content, encoding="utf-8")

    document = ConfigDocument.load(path)

    assert document.config == Config.defaults()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []

    reviewed = replace(document.config, feedback=replace(document.config.feedback, volume=0.2))
    document.save(reviewed)

    saved = path.read_text(encoding="utf-8")
    assert content.splitlines()[1] in saved.splitlines()
    assert Config.load(path) == reviewed


def test_the_default_file_names_no_removed_setting():
    text = default_toml()
    for name in ("cancel_binding", "spectrum_floor_dbfs", "asr", "delivery", "analytics"):
        assert name not in text


@pytest.mark.parametrize("binding", ["KEY_ESC", " KEY_ESC ", "KEY_LEFTCTRL+KEY_ESC"])
def test_a_hotkey_with_escape_is_refused_because_escape_cancels(binding):
    with pytest.raises(ConfigError) as exc:
        Config.loads(f'[stenographer.hotkey]\nbinding = "{binding}"\n')

    assert exc.value.key == "hotkey.binding"
    assert "Escape is the cancel key" in exc.value.reason
