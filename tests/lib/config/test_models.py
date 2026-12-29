# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure-logic tests for the config loader."""

from __future__ import annotations

import logging
import pathlib
import warnings
from dataclasses import asdict, replace

import pytest

from stenographer.lib.config.defaults import default_toml
from stenographer.lib.config.errors import ConfigError
from stenographer.lib.config.models import Config, LiveConfig
from stenographer.lib.config.paths import load_or_default


def test_config_error_message():
    # Interpolate the path so the assertion follows pathlib's representation.
    path = pathlib.Path("/x")
    err = ConfigError(path, "feedback.volume", "bad")
    assert str(err) == f"{path}: feedback.volume: bad"
    assert err.key == "feedback.volume"


def test_defaults_match_spec():
    d = Config.defaults()
    assert d.hotkey.binding == "KEY_RIGHTALT"
    assert d.audio.input_device is None
    assert d.feedback.volume == 0.6
    assert d.feedback.overlay is True
    assert d.feedback.sound_pack == "minimal-ui"
    assert d.live == LiveConfig(echo_filter=True)


#: An ASR section as a Whisper-era release wrote it, with every removed key.
#: ``compute_type = "auto"`` was a valid CTranslate value the old
#: validator rejected; a removed key is not validated at all.
OLD_WHISPER_ASR = """\
[stenographer.asr]
model = "distil-whisper/distil-large-v3"
compute_type = "auto"          # int8 | int8_float16 | float16 | float32 | default
beam_size = 5
hotwords = "Kubernetes, Ada"   # proper nouns
initial_prompt = "Technical dictation."
vad_filter = false
silence_threshold = 0.4        # post-decode no-speech-probability gate
idle_unload_seconds = 120
cpu_threads = 4
"""


def test_an_old_whisper_config_loads_without_error_or_warning(tmp_path, caplog):
    p = tmp_path / "config.toml"
    p.write_text(OLD_WHISPER_ASR)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        cfg = Config.load(p)

    assert cfg == Config.defaults()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert p.read_text() == OLD_WHISPER_ASR


def test_write_default_round_trips(tmp_path):
    p = tmp_path / "config.toml"
    p.write_bytes(default_toml().encode("utf-8"))
    assert Config.load(p) == Config.defaults()


def test_default_template_ships_one_dictation_binding():
    text = default_toml()
    assert 'binding = "KEY_RIGHTALT"' in text
    assert "general_binding" not in text
    # No placeholder survived, and nothing else is left unrendered.
    assert "{" not in text


def test_loads_uses_supplied_path_in_errors():
    path = pathlib.Path("reviewed-config.toml")
    with pytest.raises(ConfigError) as exc:
        Config.loads("[stenographer.feedback]\nvolume = -1\n", path)
    assert exc.value.path == path


def test_load_or_default_writes_missing_file(tmp_path, monkeypatch):
    p = tmp_path / "nested" / "config.toml"
    monkeypatch.setenv("STENOGRAPHER_CONFIG", str(p))
    cfg = load_or_default()
    assert p.is_file()
    assert cfg == Config.defaults()


@pytest.mark.parametrize("value", ["false", "true", '"yes"'])
def test_retired_update_check_key_loads_and_has_no_effect(value):
    """Configs written before the update notice was removed keep the key."""

    cfg = Config.loads(f"[stenographer.feedback]\nupdate_check = {value}\n")

    assert cfg == Config.defaults()


def test_default_template_leaves_no_placeholder_unfilled():
    """Every ``{...}`` in ``assets/default_config.toml.in`` must be rendered.

    ``str.format`` raises on an unknown placeholder, but a stray brace that is
    not a field can survive rendering; either way the written config must hold
    none. Seen to FAIL with ``{typo}`` added to the template (``KeyError``).
    """

    rendered = default_toml()
    assert "{" not in rendered
    assert "}" not in rendered


def test_empty_string_is_unset(tmp_path):
    p = tmp_path / "config.toml"
    p.write_text('[stenographer.audio]\ninput_device = ""\n')
    assert Config.load(p).audio.input_device is None


@pytest.mark.parametrize(
    ("toml_text", "section", "overrides"),
    [
        ('[stenographer.hotkey]\nbinding = "KEY_F8"', "hotkey", {"binding": "KEY_F8"}),
        ("[stenographer.feedback]\nvolume = 0.25", "feedback", {"volume": 0.25}),
        ("[stenographer.feedback]\noverlay = false", "feedback", {"overlay": False}),
        *[
            (f'[stenographer.feedback]\nsound_pack = "{name}"', "feedback", {"sound_pack": name})
            for name in ("legacy", "warm-desk", "a", "a" * 64, "0-quiet")
        ],
        ("[stenographer.live]\necho_filter = false", "live", {"echo_filter": False}),
    ],
)
def test_partial_overrides_preserve_other_defaults(toml_text, section, overrides):
    defaults = Config.defaults()
    assert Config.loads(toml_text) == replace(
        defaults, **{section: replace(getattr(defaults, section), **overrides)}
    )


def test_old_config_inherits_defaults_without_rewriting(tmp_path):
    path = tmp_path / "config.toml"
    content = "[stenographer.feedback]\noverlay = false # preserved\n"
    path.write_text(content)
    defaults = Config.defaults()
    assert Config.load(path) == replace(
        defaults, feedback=replace(defaults.feedback, overlay=False)
    )
    assert path.read_text() == content


@pytest.mark.parametrize("value", ["true", "false"])
def test_a_removed_diarize_mic_key_loads_as_ignored_text(tmp_path, value):
    path = tmp_path / "config.toml"
    content = f"[stenographer.live]\ndiarize_mic = {value}\necho_filter = false\n"
    path.write_text(content)
    defaults = Config.defaults()

    loaded = Config.load(path)

    assert loaded == replace(defaults, live=replace(defaults.live, echo_filter=False))
    assert "diarize_mic" not in asdict(loaded.live)
    assert path.read_text() == content


@pytest.mark.parametrize(
    ("toml_text", "key"),
    [
        ("[stenographer]\nhotkey = 1", "hotkey"),
        ("[stenographer]\naudio = true", "audio"),
        ('[stenographer]\nfeedback = "x"', "feedback"),
        ("this is = = not valid", "<toml>"),
        *[
            (f"[stenographer.live]\n{line}", "live.echo_filter")
            for line in ('echo_filter = "no"', "echo_filter = 0")
        ],
        ("[stenographer]\nlive = 1", "live"),
        ("[stenographer.feedback]\nvolume = -1\n", "feedback.volume"),
        ('[stenographer.feedback]\nvolume = "x"\n', "feedback.volume"),
        ('[stenographer.feedback]\noverlay = "yes"\n', "feedback.overlay"),
        ('[stenographer.feedback]\nsound_pack = "Minimal UI"\n', "feedback.sound_pack"),
        ('[stenographer.feedback]\nsound_pack = "-minimal"\n', "feedback.sound_pack"),
        ('[stenographer.feedback]\nsound_pack = "a_thing"\n', "feedback.sound_pack"),
        (
            f'[stenographer.feedback]\nsound_pack = "{"a" * 65}"\n',
            "feedback.sound_pack",
        ),
        ('[stenographer.hotkey]\nbinding = ""\n', "hotkey.binding"),
    ],
)
def test_out_of_range_or_wrong_type_raises(toml_text, key):
    with pytest.raises(ConfigError) as exc:
        Config.loads(toml_text)
    assert exc.value.key == key


def test_default_template_documents_the_live_section(tmp_path):
    p = tmp_path / "config.toml"
    p.write_bytes(default_toml().encode("utf-8"))
    text = p.read_text()

    assert "[stenographer.live]" in text
    assert "diarize_mic" not in text
    assert "echo_filter = true" in text
    assert Config.load(p).live == LiveConfig()


def test_invalid_utf8_is_a_file_config_error(tmp_path):
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xff")
    with pytest.raises(ConfigError) as exc:
        Config.load(path)
    assert exc.value.path == path
    assert exc.value.key == "<file>"
    assert "UTF-8" in exc.value.reason


@pytest.mark.parametrize("chord", ["KEY_F8+", "KEY_NOT_A_REAL_KEY"])
def test_invalid_hotkey_chord_names_its_field(chord):
    with pytest.raises(ConfigError) as exc:
        Config.loads(f'[stenographer.hotkey]\nbinding = "{chord}"\n')
    assert exc.value.key == "hotkey.binding"


def test_vocabulary_invalid_entry_reports_position_and_type():
    with pytest.raises(ConfigError) as exc:
        Config.loads('[stenographer.refine]\nvocabulary = ["private term", 42]\n')
    assert exc.value.key == "refine.vocabulary"
    assert "term 2" in exc.value.reason
    assert "int" in exc.value.reason
    assert "private term" not in str(exc.value)


def test_invalid_refine_scheme_does_not_expose_credentials():
    with pytest.raises(ConfigError) as exc:
        Config.loads('[stenographer.refine]\nhost = "ftp://user:secret@example.com"\n')
    assert exc.value.key == "refine.host"
    assert "secret" not in str(exc.value)


#: The ten settings removed in the Settings reduction, each with a value
#: other than its old default, as the user's two machines may still hold them.
REMOVED_SETTINGS = """\
[stenographer.hotkey]
device = "/dev/input/event3"
hybrid_threshold_seconds = 1.5

[stenographer.audio]
max_recording_seconds = 120

[stenographer.asr]
cpu_threads = 4

[stenographer.feedback]
mute = true
log_level = "debug"

[stenographer.refine]
min_words = 3
structured_output = true

[stenographer.delivery]
restore_delay_ms = 2000

[stenographer.analytics]
resource_profiling = false
"""


@pytest.mark.parametrize("value", ['"hold"', '"hybrid"', '"toggle"', '"latch"', "3"])
def test_a_retired_hotkey_mode_line_loads_and_has_no_effect(value, caplog):
    cfg = Config.loads(f"[stenographer.hotkey]\nmode = {value}\n")

    assert cfg == Config.defaults()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_a_config_with_the_removed_settings_loads_as_the_defaults(tmp_path, caplog):
    """Acceptance check 5: a removed key loads without error and has no effect.

    Seen to FAIL against the model that still read the ten keys (the loaded
    config differed from the defaults).
    """

    p = tmp_path / "config.toml"
    p.write_text(REMOVED_SETTINGS)

    cfg = Config.load(p)

    assert cfg == Config.defaults()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
