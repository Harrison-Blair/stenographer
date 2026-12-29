# SPDX-License-Identifier: GPL-3.0-or-later
"""Round-trip rendering and real-filesystem persistence for the configuration."""

from __future__ import annotations

import os
from dataclasses import asdict, replace

import pytest
import tomlkit

from stenographer.lib.config.defaults import default_toml
from stenographer.lib.config.document import ConfigDocument, save_defaults
from stenographer.lib.config.errors import (
    ConfigChangedError,
    ConfigError,
    ConfigPersistenceError,
)
from stenographer.lib.config.models import Config

PRESERVATION_FIXTURE = """\
# hand-written preface

[unrelated]
answer = 42 # unrelated inline comment

[stenographer.asr]
# thread choice comment
cpu_threads = 3 # a removed key stays
idle_unload_seconds = 0x384 # keep this inline comment
mystery = "preserve me"

[stenographer.hotkey] # deliberately after ASR
binding = "KEY_F8"
"""


def _load_document(tmp_path, content):
    path = tmp_path / "config.toml"
    path.write_text(content, encoding="utf-8")
    return ConfigDocument.load(path)


def test_render_preserves_comments_order_and_unknown_content(tmp_path):
    source = _load_document(tmp_path, PRESERVATION_FIXTURE)
    reviewed = replace(source.config, asr=replace(source.config.asr, idle_unload_seconds=5))

    rendered = source.render(reviewed)

    assert "# hand-written preface" in rendered
    assert "answer = 42 # unrelated inline comment" in rendered
    assert "# thread choice comment" in rendered
    assert "idle_unload_seconds = 5 # keep this inline comment" in rendered
    assert "cpu_threads = 3 # a removed key stays" in rendered
    assert 'mystery = "preserve me"' in rendered
    assert rendered.index("[stenographer.asr]") < rendered.index("[stenographer.hotkey]")
    assert Config.loads(rendered) == reviewed


def test_a_save_keeps_a_removed_copy_original_line(tmp_path):
    content = (
        '[stenographer.hotkey]\nbinding = "KEY_F8"\ngeneral_binding = "KEY_F9"\n'
        "[stenographer.delivery]\ncopy_original = true # old setting\n"
    )
    document = _load_document(tmp_path, content)
    assert document.config.hotkey.general_binding == "KEY_F9"
    reviewed = replace(
        document.config, delivery=replace(document.config.delivery, restore_clipboard=False)
    )

    document.save(reviewed)

    saved = document.path.read_text(encoding="utf-8")
    assert "copy_original = true # old setting" in saved
    assert Config.load(document.path) == reviewed


def test_save_keeps_the_retired_update_check_key(tmp_path):
    document = _load_document(tmp_path, "[stenographer.feedback]\nupdate_check = false\n")
    reviewed = replace(document.config, asr=replace(document.config.asr, idle_unload_seconds=5))

    result = document.save(reviewed)

    saved = result.path.read_text(encoding="utf-8")
    assert tomlkit.parse(saved)["stenographer"]["feedback"]["update_check"] is False
    assert Config.loads(saved) == reviewed


def test_render_materializes_every_known_key(tmp_path):
    rendered = _load_document(tmp_path, "").render(Config.defaults())
    root = tomlkit.parse(rendered)["stenographer"]

    assert list(root["hotkey"]) == ["binding", "cancel_binding", "mode", "general_binding"]
    assert list(root["audio"]) == ["input_device"]
    assert list(root["asr"]) == ["idle_unload_seconds"]
    assert list(root["feedback"]) == ["volume", "overlay", "spectrum_floor_dbfs", "sound_pack"]
    assert sum(len(root[name]) for name in ("hotkey", "audio", "asr", "feedback")) == 10


def test_render_encodes_optional_strings_as_empty_strings(tmp_path):
    rendered = _load_document(tmp_path, "").render(Config.defaults())
    root = tomlkit.parse(rendered)["stenographer"]

    assert root["hotkey"]["cancel_binding"] == "KEY_ESC"
    assert root["audio"]["input_device"] == ""


def test_render_round_trips_nondefault_production_config(tmp_path):
    defaults = Config.defaults()
    reviewed = replace(
        defaults,
        hotkey=replace(
            defaults.hotkey,
            binding="KEY_F9",
            cancel_binding=None,
            mode="toggle",
        ),
        audio=replace(
            defaults.audio,
            input_device="USB microphone",
        ),
        asr=replace(defaults.asr, idle_unload_seconds=0),
        feedback=replace(
            defaults.feedback,
            volume=0.25,
            overlay=False,
            spectrum_floor_dbfs=-72.0,
            sound_pack="warm-desk",
        ),
    )

    rendered = _load_document(tmp_path, PRESERVATION_FIXTURE).render(reviewed)

    assert Config.loads(rendered) == reviewed
    assert 'cancel_binding = ""' in rendered


def test_render_round_trips_calibrated_spectrum_profile_as_toml_array(tmp_path):
    source = _load_document(tmp_path, "")
    profile = tuple(float(-80 + index) for index in range(18))
    reviewed = replace(
        source.config,
        feedback=replace(source.config.feedback, spectrum_floor_dbfs=profile),
    )

    rendered = source.render(reviewed)

    assert tomlkit.parse(rendered)["stenographer"]["feedback"]["spectrum_floor_dbfs"] == list(
        profile
    )
    assert Config.loads(rendered) == reviewed


def test_defaults_document_renders_the_annotated_template_verbatim(tmp_path):
    """Seen to FAIL against a writer built on ``ConfigDocument.load`` (the
    hand-written comment survived and none of the annotations appeared)."""
    path = tmp_path / "config.toml"
    path.write_text("[stenographer.asr]\nidle_unload_seconds = 3 # mine\n", encoding="utf-8")

    rendered = ConfigDocument.defaults(path).render(Config.defaults())

    assert rendered == default_toml()
    assert "# mine" not in rendered


def test_load_reports_an_unreadable_path_without_inventing_defaults(tmp_path):
    # A directory where the config belongs is the mode-independent form of
    # "present but unreadable": silently starting from defaults here would
    # later overwrite whatever the user actually has.
    path = tmp_path / "config.toml"
    path.mkdir()

    with pytest.raises(ConfigError) as failure:
        ConfigDocument.load(path)

    assert "cannot read" in str(failure.value)
    assert str(path) in str(failure.value)


def test_load_reports_a_file_that_is_not_utf8(tmp_path):
    path = tmp_path / "config.toml"
    path.write_bytes(b'[stenographer.audio]\ninput_device = "caf\xe9"\n')

    with pytest.raises(ConfigError) as failure:
        ConfigDocument.load(path)

    assert "cannot decode as UTF-8" in str(failure.value)
    assert path.read_bytes().endswith(b'caf\xe9"\n')


def test_save_defaults_leaves_an_identical_file_untouched(tmp_path):
    """The configured path is deliberately un-normalized: the result names the resolved
    target that the save inspected."""
    (tmp_path / "sub").mkdir()
    path = tmp_path / "sub" / ".." / "config.toml"
    # Write bytes because the preservation layer compares the file byte-for-byte.
    path.write_bytes(default_toml().encode("utf-8"))
    before = path.stat().st_mtime_ns

    result = save_defaults(path)

    assert (result.path, result.changed, result.backup_path) == (path.resolve(), False, None)
    assert path.stat().st_mtime_ns == before
    assert list(tmp_path.glob("config.toml.bak-*")) == []


def test_save_defaults_replaces_a_config_too_broken_to_load(tmp_path):
    path = tmp_path / "config.toml"
    broken = b"[stenographer.hotkey\nbinding = \n"
    path.write_bytes(broken)

    result = save_defaults(path)

    assert path.read_text(encoding="utf-8") == default_toml()
    assert result.backup_path.read_bytes() == broken


def test_save_defaults_creates_a_missing_nested_path_without_a_backup(tmp_path):
    path = tmp_path / "nested" / "deeper" / "config.toml"

    result = save_defaults(path)

    assert (result.path, result.changed, result.backup_path) == (path.resolve(), True, None)
    assert path.read_text(encoding="utf-8") == default_toml()


def test_save_defaults_refuses_a_parent_that_is_a_regular_file(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory\n", encoding="utf-8")

    with pytest.raises(ConfigPersistenceError) as failure:
        save_defaults(blocker / "config.toml")

    assert str(blocker) in str(failure.value)
    assert blocker.read_text(encoding="utf-8") == "not a directory\n"


def test_save_writes_the_reviewed_config_and_keeps_the_previous_bytes(tmp_path):
    path = tmp_path / "config.toml"
    original = b"# exact original\n[stenographer.feedback]\nvolume = 0.25 # comment\n"
    path.write_bytes(original)
    document = ConfigDocument.load(path)
    reviewed = replace(document.config, feedback=replace(document.config.feedback, overlay=False))

    result = document.save(reviewed)

    assert result.changed is True
    assert result.path == path.resolve()
    assert result.backup_path is not None
    assert result.backup_path.read_bytes() == original
    assert Config.load(path) == reviewed
    assert "# exact original" in path.read_text(encoding="utf-8")
    assert not list(tmp_path.glob("*.tmp"))


def test_the_retired_min_speech_rms_key_loads_without_effect_and_survives_a_save(
    tmp_path, caplog, recwarn
):
    old_audio = (
        "[stenographer.audio]\n"
        "min_speech_rms = 0.002        # pre-decode energy gate; 0 disables the gate\n"
        'input_device = ""\n'
    )
    path = tmp_path / "config.toml"
    path.write_bytes(old_audio.encode("utf-8"))

    with caplog.at_level("DEBUG"):
        document = ConfigDocument.load(path)

    assert document.config == Config.defaults()
    assert [r for r in caplog.records if r.levelname not in ("DEBUG", "INFO")] == []
    assert len(recwarn) == 0

    reviewed = replace(document.config, asr=replace(document.config.asr, idle_unload_seconds=4))
    document.save(reviewed)

    saved = path.read_text(encoding="utf-8")
    assert saved.startswith(old_audio)
    assert Config.load(path) == reviewed


def test_save_keeps_removed_whisper_keys_byte_for_byte(tmp_path):
    # An older release wrote no hotwords or silence_threshold; a save must
    # neither add removed keys nor touch the ones the user still has.
    old_asr = (
        "[stenographer.asr]\n"
        'model = "distil-whisper/distil-large-v3"\n'
        'compute_type = "auto"          # whisper-only value\n'
        "beam_size = 5\n"
        "vad_filter = true\n"
        "idle_unload_seconds = 900      # kill the idle worker child; 0 disables\n"
        "cpu_threads = 0                # 0 = auto (physical cores, capped at 8)\n"
    )
    path = tmp_path / "config.toml"
    path.write_bytes(old_asr.encode("utf-8"))
    document = ConfigDocument.load(path)
    reviewed = replace(document.config, asr=replace(document.config.asr, idle_unload_seconds=4))

    document.save(reviewed)

    expected = old_asr.replace("idle_unload_seconds = 900  ", "idle_unload_seconds = 4  ")
    saved = path.read_text(encoding="utf-8")
    assert saved.startswith(expected)
    assert "[stenographer.asr]" not in saved[len(expected) :]
    for removed in ("hotwords", "initial_prompt", "silence_threshold"):
        assert removed not in saved
    assert Config.load(path) == reviewed


def test_save_of_unchanged_bytes_writes_nothing_at_all(tmp_path):
    path = tmp_path / "config.toml"
    path.write_bytes(default_toml().encode("utf-8"))
    document = ConfigDocument.load(path)
    before = path.read_bytes()

    result = document.save(document.config)

    assert result.changed is False
    assert result.backup_path is None
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_save_refuses_a_config_edited_since_it_was_loaded(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[stenographer.feedback]\noverlay = true\n", encoding="utf-8")
    document = ConfigDocument.load(path)
    edited = "[stenographer.feedback]\noverlay = false # edited in another window\n"
    path.write_text(edited, encoding="utf-8")

    with pytest.raises(ConfigChangedError):
        document.save(document.config)

    assert path.read_text(encoding="utf-8") == edited
    assert not list(tmp_path.glob("*.bak-*"))


def test_save_refuses_a_symlink_repointed_since_it_was_loaded(tmp_path):
    first = tmp_path / "first.toml"
    first.write_text("[stenographer.feedback]\noverlay = true\n", encoding="utf-8")
    second = tmp_path / "second.toml"
    second.write_text("[stenographer.feedback]\noverlay = true\n", encoding="utf-8")
    link = tmp_path / "config.toml"
    link.symlink_to(first.name)
    document = ConfigDocument.load(link)

    link.unlink()
    link.symlink_to(second.name)
    reviewed = replace(document.config, feedback=replace(document.config.feedback, overlay=False))

    with pytest.raises(ConfigChangedError):
        document.save(reviewed)

    assert second.read_text(encoding="utf-8") == "[stenographer.feedback]\noverlay = true\n"
    assert not list(tmp_path.glob("*.bak-*"))


@pytest.mark.skipif(
    getattr(os, "geteuid", lambda: 1)() == 0, reason="root ignores directory permissions"
)
def test_save_reports_a_parent_directory_it_cannot_create(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.mkdir(mode=0o555)
    path = blocked / "nested" / "config.toml"
    document = ConfigDocument.load(path)
    try:
        with pytest.raises(ConfigPersistenceError) as failure:
            document.save(document.config)
    finally:
        blocked.chmod(0o755)

    assert "cannot create" in str(failure.value)
    assert not path.parent.exists()


def test_save_materializes_a_config_whose_directory_does_not_exist_yet(tmp_path):
    path = tmp_path / "nested" / "deeper" / "config.toml"
    document = ConfigDocument.load(path)

    result = document.save(document.config)

    assert result.changed is True
    assert result.backup_path is None
    assert Config.load(path) == Config.defaults()
    assert path.read_text(encoding="utf-8").startswith("# stenographer configuration.")


def test_render_round_trips_delivery_settings_through_the_preservation_layer(tmp_path):
    defaults = Config.defaults()
    reviewed = replace(
        defaults,
        delivery=replace(defaults.delivery, restore_clipboard=False),
    )

    rendered = _load_document(tmp_path, PRESERVATION_FIXTURE).render(reviewed)

    assert "# hand-written preface" in rendered
    assert "restore_clipboard = false" in rendered
    assert Config.loads(rendered) == reviewed


def test_render_round_trips_live_settings_through_the_preservation_layer(tmp_path):
    defaults = Config.defaults()
    reviewed = replace(defaults, live=replace(defaults.live, echo_filter=False))

    rendered = _load_document(tmp_path, PRESERVATION_FIXTURE).render(reviewed)

    assert "# hand-written preface" in rendered
    assert "# keep this inline comment" in rendered
    assert "[stenographer.live]" in rendered
    assert "echo_filter = false" in rendered
    assert Config.loads(rendered) == reviewed


@pytest.mark.parametrize("value", ["true", "false"])
def test_a_save_of_another_setting_keeps_a_removed_diarize_mic_line(tmp_path, value):
    content = f"[stenographer.live]\ndiarize_mic = {value} # old setting\n"
    document = _load_document(tmp_path, content)
    defaults = Config.defaults()
    reviewed = replace(defaults, live=replace(defaults.live, echo_filter=False))

    result = document.save(reviewed)

    saved = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert result.changed
    assert f"diarize_mic = {value} # old setting" in saved
    assert "echo_filter = false" in saved
    assert Config.loads(saved) == reviewed
    assert "diarize_mic" not in asdict(Config.loads(saved).live)
