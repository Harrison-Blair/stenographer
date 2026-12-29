# SPDX-License-Identifier: GPL-3.0-or-later
"""The ``with_config`` wrapper: rejected configuration never reaches a handler."""

from __future__ import annotations

import argparse
import pathlib

import pytest

from stenographer.cli.shared.config import with_config
from stenographer.lib.config.errors import ConfigError
from stenographer.lib.config.models import Config


def test_rejected_configuration_is_reported_verbatim_and_never_reaches_the_handler(
    monkeypatch,
    capsys,
):
    from stenographer.lib.config import paths

    calls: list[str] = []

    def refuse() -> Config:
        raise ConfigError(
            pathlib.PurePosixPath("/cfg/config.toml"),
            "feedback.volume",
            "must be in [0.0, 1.0], got 2",
        )

    monkeypatch.setattr(paths, "load_or_default", refuse)

    @with_config
    def handler(args, cfg):
        calls.append("handler")
        return 0

    assert handler(argparse.Namespace()) == 78
    assert calls == []
    assert capsys.readouterr().err == (
        "stenographer: /cfg/config.toml: feedback.volume: must be in [0.0, 1.0], got 2\n"
    )


@pytest.mark.parametrize(
    "leftover",
    ['"KEY_F9"', '"KEY_F8"', '"KEY_ESC"', '"KEY_NOT_A_REAL_KEY"', '""', "5"],
)
def test_a_leftover_general_binding_is_ignored(leftover):
    cfg = Config.loads(f'[stenographer.hotkey]\nbinding = "KEY_F8"\ngeneral_binding = {leftover}\n')
    assert cfg == Config.loads('[stenographer.hotkey]\nbinding = "KEY_F8"\n')
    assert cfg.hotkey.binding == "KEY_F8"
