# SPDX-License-Identifier: GPL-3.0-or-later
"""Pilot tests for the restart of the dictation service after a save in the hub."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest
from textual.widgets import Input, Static

from stenographer.cli.hub.config_dialog import ConfigPrompt
from stenographer.cli.hub.config_view import ConfigEditor
from stenographer.cli.hub.defaults_dialog import DefaultsDialog
from stenographer.cli.hub.dialogs import QuitConfirm
from stenographer.cli.hub.doctor_view import DoctorReport
from stenographer.cli.hub.services import HubServices
from stenographer.cli.hub.vocabulary_dialog import VocabularyDialog
from stenographer.lib.config import document
from stenographer.lib.config.defaults import default_toml
from stenographer.lib.config.errors import ConfigPersistenceError
from stenographer.lib.config.models import Config
from stenographer.lib.sessions import SessionStore
from tests.cli.hub.support import _config_path, _screen_text
from tests.cli.hub.test_record_screen import FakeLiveSession, FakePlatform, _app, _until
from tests.lib.files.test_engine import _audio, _engine, _file_asr_process

RESTARTED = "Saved. Dictation restarted."
NOT_STARTED = "Dictation did not start. Open Checks."
SHIFTED = default_toml().replace('binding = "KEY_RIGHTALT"', 'binding = "KEY_RIGHTSHIFT"', 1)


class DictationHost(FakePlatform):
    """A host with a fake dictation service that reads the config file at each start."""

    def __init__(self, data_dir, config_path):
        super().__init__(data_dir)
        self.config_path = config_path
        self.state = "active"
        # The hotkey that each start of the service read, and the thread that asked for it.
        self.started_with = []
        self.threads = []
        self.probe_threads = []
        # One systemctl failure for each restart, or None.
        self.refusals = []
        # Whether each start still runs 2 s later; a missing entry means yes.
        self.stays_up = []
        self.stopped_state = "failed"
        self.overlapped = False
        self.waits = []
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def probe_host(self):
        self.probe_threads.append(threading.current_thread())
        return SimpleNamespace(service_active=self.state)

    def restart_service(self):
        self.overlapped |= self.state == "deactivating"
        self.state = "deactivating"
        self.threads.append(threading.current_thread())
        self.started_with.append(Config.load(self.config_path).hotkey.binding)
        self.entered.set()
        # Bounded, so a failed assertion ends the test instead of hanging its exit.
        self.release.wait(5)
        refusal = self.refusals.pop(0) if self.refusals else None
        self.state = "active" if refusal is None else "failed"
        return refusal is None, refusal or ""

    async def wait(self, seconds):
        self.waits.append(seconds)
        if self.stays_up and not self.stays_up.pop(0):
            self.state = self.stopped_state


def _hub(tmp_path, content=None, files_engine=None, **kwargs):
    """Return the hub on real services, and its fake host."""
    path = _config_path(tmp_path, content)
    host = DictationHost(tmp_path, path)
    root = tmp_path / "sessions"
    services = HubServices(
        Config.defaults(),
        host,
        session_factory=lambda _config, **options: FakeLiveSession(root, 1, **options),
        session_store=SessionStore(root),
        device_query=lambda: [],
        files_engine_factory=lambda _config, **_options: files_engine,
    )
    kwargs.setdefault("doctor_probe", lambda _config: DoctorReport((), ()))
    app = _app(
        tmp_path, services, config_editor=ConfigEditor(path), restart_wait=host.wait, **kwargs
    )
    return app, host


def _notices(app) -> list[str]:
    return [notice.message for notice in app._notifications]


def _saved(app) -> Config:
    return Config.load(app.config_editor.path)


async def _change(pilot, key="hotkey.binding", value="KEY_F13"):
    """Show Settings and change one setting of the draft."""
    await pilot.press("3")
    pilot.app.config_editor.set_value(key, value)
    pilot.app.refresh_view()
    await pilot.pause()


async def _type(pilot, key, text):
    """Type a value in the row of ``key`` and leave its input open."""
    await pilot.press("3")
    pilot.app.settings_screen.open_setting(key)
    await pilot.pause()
    await pilot.press("enter", "ctrl+a", "ctrl+k", *text)
    await pilot.pause()


async def _write_defaults(pilot):
    await pilot.press("3", "left")
    await pilot.pause()
    await pilot.press("shift+d")
    await pilot.pause()
    await pilot.press("y")


async def _closed(pilot):
    await _until(pilot, lambda: not pilot.app.is_running, "the hub did not close")


# Each path that writes the config


async def test_ctrl_s_restarts_the_active_service_and_says_so(tmp_path):
    app, host = _hub(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: RESTARTED in _notices(app))
        assert host.started_with == ["KEY_F13"]
        assert threading.main_thread() not in host.threads
        assert len(host.probe_threads) == 2
        assert threading.main_thread() not in host.probe_threads
        assert host.waits == [2.0]
        assert _notices(app) == [RESTARTED]
        app.settings_screen.open_setting("audio.input_device")
        await pilot.pause()
        [backup] = tmp_path.glob("config.toml.bak-*")
        assert f"backups {backup.name}" in _screen_text(app)


async def test_save_in_the_question_on_leaving_settings_restarts(tmp_path):
    app, host = _hub(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("1")
        await pilot.pause()
        await pilot.press("s")
        await _until(pilot, lambda: RESTARTED in _notices(app))
        assert app.current_mode == "record"
        assert host.started_with == ["KEY_F13"]


async def test_save_in_the_quit_question_restarts_before_the_hub_closes(tmp_path):
    app, host = _hub(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("q")
        await pilot.pause()
        await pilot.press("s")
        await _closed(pilot)
    assert host.started_with == ["KEY_F13"]
    assert host.waits == [2.0]


async def test_the_defaults_dialog_restarts(tmp_path):
    app, host = _hub(tmp_path, SHIFTED)
    async with app.run_test(size=(150, 45)) as pilot:
        await _write_defaults(pilot)
        await _until(pilot, lambda: RESTARTED in _notices(app))
        assert host.started_with == ["KEY_RIGHTALT"]


async def test_the_defaults_dialog_restarts_after_an_invalid_file(tmp_path):
    app, host = _hub(tmp_path, "[stenographer.feedback]\nvolume = 2\n")
    async with app.run_test(size=(150, 45)) as pilot:
        await _write_defaults(pilot)
        await _until(pilot, lambda: RESTARTED in _notices(app))
        assert host.started_with == ["KEY_RIGHTALT"]


# Saves that do not restart


async def test_a_save_of_only_the_echo_filter_does_not_restart(tmp_path):
    app, host = _hub(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot, "live.echo_filter", False)
        await pilot.press("ctrl+s")
        await pilot.pause(0.1)
        assert _saved(app).live.echo_filter is False
        assert host.started_with == []
        [notice] = _notices(app)
        assert notice.startswith(f"Saved {app.config_editor.path}; backup: ")


async def test_a_save_that_only_adds_missing_lines_does_not_restart(tmp_path):
    partial = "[stenographer.feedback]\nvolume = 0.2\n"
    app, host = _hub(tmp_path, partial)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("3", "ctrl+s")
        await pilot.pause(0.1)
        assert app.config_editor.path.read_text() != partial
        assert host.started_with == []


async def test_defaults_that_reset_only_the_echo_filter_do_not_restart(tmp_path):
    content = default_toml().replace("echo_filter = true", "echo_filter = false", 1)
    assert content != default_toml()
    app, host = _hub(tmp_path, content)
    async with app.run_test(size=(150, 45)) as pilot:
        # The unsaved hotkey was never in the file, so the service does not have it.
        await _change(pilot)
        await _write_defaults(pilot)
        await _until(pilot, lambda: any("Wrote default" in text for text in _notices(app)))
        await pilot.pause(0.1)
        assert _saved(app) == Config.defaults()
        assert host.started_with == []


@pytest.mark.parametrize("state", ["inactive", "deactivating", None])
async def test_a_save_does_not_start_a_service_that_was_stopped_or_is_unknown(tmp_path, state):
    app, host = _hub(tmp_path)
    host.state = state
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: _notices(app) != [])
        assert host.started_with == []
        [notice] = _notices(app)
        assert notice.startswith(f"Saved {app.config_editor.path}; backup: ")


async def test_a_custom_config_file_does_not_restart_and_names_the_manual_step(
    tmp_path, monkeypatch
):
    app, host = _hub(tmp_path)
    monkeypatch.setenv("STENOGRAPHER_CONFIG", str(app.config_editor.path))
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await pilot.pause(0.1)
        assert host.started_with == []
        [notice] = _notices(app)
        assert notice.startswith(f"Saved {app.config_editor.path}")
        assert "Restart dictation" in notice


# One restart after the other


async def test_saves_during_a_restart_cause_one_more_restart_with_the_last_values(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, host.entered.is_set)
        for key in ("KEY_RIGHTCTRL", "KEY_RIGHTSHIFT"):
            await _change(pilot, value=key)
            await pilot.press("ctrl+s")
            await pilot.pause()
        assert host.started_with == ["KEY_F13"]
        host.release.set()
        await _until(pilot, lambda: RESTARTED in _notices(app))
        assert host.started_with == ["KEY_F13", "KEY_RIGHTSHIFT"]
        assert not host.overlapped
        assert _notices(app).count(RESTARTED) == 1


async def test_a_save_during_a_restart_that_fails_still_gets_its_restart(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    host.stays_up = [False]
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, host.entered.is_set)
        await _change(pilot, value="KEY_RIGHTSHIFT")
        await pilot.press("ctrl+s")
        host.release.set()
        await _until(pilot, lambda: RESTARTED in _notices(app))
        assert host.started_with == ["KEY_F13", "KEY_RIGHTSHIFT"]
        assert NOT_STARTED not in _notices(app)


@pytest.mark.parametrize("state", ["inactive", "deactivating", None])
async def test_a_save_without_a_restart_does_not_hide_the_restart_that_failed(tmp_path, state):
    app, host = _hub(tmp_path)
    host.release.clear()
    host.stays_up = [False]
    host.stopped_state = state
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, host.entered.is_set)
        await _change(pilot, value="KEY_RIGHTSHIFT")
        await pilot.press("ctrl+s", "q")
        host.release.set()
        await _until(pilot, lambda: f"{NOT_STARTED} Quit again to close the hub." in _notices(app))
        assert NOT_STARTED in _notices(app)
        assert app.is_running
        assert host.started_with == ["KEY_F13"]


# Failures


async def test_a_refused_restart_shows_the_reason_and_keeps_the_saved_file(tmp_path):
    app, host = _hub(tmp_path)
    host.refusals = ["Failed to connect to bus: No medium found"]
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: _notices(app) != [])
        [notice] = _notices(app)
        assert "Failed to connect to bus: No medium found" in notice
        assert _saved(app).hotkey.binding == "KEY_F13"
        assert not app.config_editor.dirty
        assert host.waits == []


async def test_a_service_that_stops_after_the_restart_is_reported(tmp_path):
    app, host = _hub(tmp_path)
    host.stays_up = [False]
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: _notices(app) != [])
        assert _notices(app) == [NOT_STARTED]


async def test_a_service_that_tries_to_start_again_is_not_a_successful_restart(tmp_path):
    app, host = _hub(tmp_path)
    host.stays_up = [False]
    host.stopped_state = "activating"
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: _notices(app) != [])
        assert _notices(app) == [NOT_STARTED]


async def test_a_corrected_microphone_restarts_the_service_that_did_not_start(tmp_path):
    app, host = _hub(tmp_path)
    host.stays_up = [False]
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot, "audio.input_device", "missing microphone")
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: NOT_STARTED in _notices(app))
        await _change(pilot, "audio.input_device", "desk microphone")
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: RESTARTED in _notices(app))
        assert len(host.started_with) == 2


@pytest.mark.parametrize("state", ["failed", "activating"])
async def test_a_save_restarts_a_service_that_did_not_start(tmp_path, state):
    app, host = _hub(tmp_path)
    host.state = state
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: RESTARTED in _notices(app))
        assert host.started_with == ["KEY_F13"]


# The report of Checks


class CountingProbe:
    """A check probe that numbers its reports; each run can wait for its release."""

    def __init__(self):
        self.runs = 0
        self.release = threading.Event()
        self.release.set()

    def __call__(self, _config):
        self.runs += 1
        run = self.runs
        self.release.wait(5)
        return DoctorReport((), (f"run {run}",))


def _report(app) -> str | None:
    report = app.checks_tab.report
    return None if report is None else report.warnings[0]


@pytest.mark.parametrize("starts", [True, False])
async def test_a_restart_drops_the_report_and_the_next_look_runs_the_checks(tmp_path, starts):
    probe = CountingProbe()
    app, host = _hub(tmp_path, doctor_probe=probe)
    host.stays_up = [starts]
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("3", "left")
        await _until(pilot, lambda: _report(app) == "run 1")
        await pilot.press("left")
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: _notices(app) != [])
        await pilot.pause(0.1)
        assert _report(app) is None
        assert probe.runs == 1
        await pilot.press("left")
        await _until(pilot, lambda: _report(app) == "run 2")


async def test_a_restart_runs_the_checks_at_once_while_they_are_on_screen(tmp_path):
    probe = CountingProbe()
    app, host = _hub(tmp_path, doctor_probe=probe)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s", "left")
        await _until(pilot, lambda: _report(app) == "run 1")
        host.release.set()
        await _until(pilot, lambda: _report(app) == "run 2")


async def test_checks_run_when_the_user_returns_to_them_after_a_restart(tmp_path):
    probe = CountingProbe()
    app, host = _hub(tmp_path, doctor_probe=probe)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s", "left")
        await _until(pilot, lambda: _report(app) == "run 1")
        await pilot.press("1")
        host.release.set()
        await _until(pilot, lambda: RESTARTED in _notices(app))
        await pilot.pause(0.1)
        assert probe.runs == 1
        await pilot.press("3")
        await _until(pilot, lambda: _report(app) == "run 2")


async def test_a_check_run_from_before_the_restart_does_not_put_its_report_back(tmp_path):
    probe = CountingProbe()
    probe.release.clear()
    app, _host = _hub(tmp_path, doctor_probe=probe)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("3", "left")
        await _until(pilot, lambda: probe.runs == 1)
        await pilot.press("left")
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: RESTARTED in _notices(app))
        probe.release.set()
        await pilot.pause(0.2)
        assert _report(app) is None
        await pilot.press("left")
        await _until(pilot, lambda: _report(app) == "run 2")


# A recording in the hub


async def test_a_recording_goes_on_with_its_controls_during_a_restart(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: app.services.recording and app.activity_status is None)
        session = app.services.session
        session.release.set()
        await _change(pilot)
        await pilot.press("ctrl+s", "1")
        await _until(pilot, host.entered.is_set)
        assert app.activity_status is None
        assert "● REC" in _screen_text(app)
        await pilot.press("space")
        await _until(pilot, lambda: session.paused and app.activity_status is None)
        await pilot.press("space")
        await _until(pilot, lambda: not session.paused and app.activity_status is None)
        await pilot.press("enter")
        await _until(pilot, lambda: not app.services.recording)
        assert not host.release.is_set()
        host.release.set()
        await _until(pilot, lambda: RESTARTED in _notices(app))


# Quit


async def test_quit_waits_for_a_running_restart(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("ctrl+s", "q")
        await _until(pilot, host.entered.is_set)
        await pilot.pause(0.1)
        assert app.is_running
        assert "Restarting dictation..." in _screen_text(app)
        host.release.set()
        await _closed(pilot)
    assert host.waits == [2.0]


async def _start_recording(pilot):
    """Start a recording in the hub and let its later stop end at once."""
    app = pilot.app
    await pilot.press("space")
    await _until(pilot, lambda: app.services.recording and app.activity_status is None)
    app.services.session.release.set()
    return app.services.session


async def test_ctrl_q_asks_about_the_recording_and_waits_for_the_restart(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        session = await _start_recording(pilot)
        await _change(pilot)
        await pilot.press("ctrl+s", "ctrl+q")
        await pilot.pause()
        assert isinstance(app.screen, QuitConfirm)
        assert "stop" not in session.actions
        await pilot.press("y")
        await _until(pilot, lambda: "stop" in session.actions)
        await pilot.press("ctrl+q")
        await pilot.pause(0.1)
        assert app.is_running
        host.release.set()
        await _closed(pilot)


async def test_ctrl_q_does_not_close_the_hub_from_a_dialog(tmp_path):
    app, _host = _hub(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("3", "left")
        await pilot.press("shift+d")
        await pilot.pause()
        dialog = app.screen
        assert isinstance(dialog, DefaultsDialog)
        await pilot.press("ctrl+q")
        await pilot.pause(0.1)
        assert app.is_running
        assert app.screen is dialog


@pytest.mark.parametrize("recording", [False, True])
async def test_a_restart_that_fails_during_a_quit_question_keeps_the_hub_open(tmp_path, recording):
    app, host = _hub(tmp_path)
    host.release.clear()
    host.stays_up = [False]
    async with app.run_test(size=(150, 45)) as pilot:
        if recording:
            await _start_recording(pilot)
        await _change(pilot)
        await pilot.press("ctrl+s")
        await _change(pilot, value="KEY_RIGHTSHIFT")
        await pilot.press("q")
        await pilot.pause()
        assert isinstance(app.screen, ConfigPrompt)
        host.release.set()
        await _until(pilot, lambda: NOT_STARTED in _notices(app))
        await pilot.press("d")
        await pilot.pause()
        if recording:
            assert isinstance(app.screen, QuitConfirm)
            await pilot.press("y")
        await _until(pilot, lambda: f"{NOT_STARTED} Quit again to close the hub." in _notices(app))
        assert app.is_running
        await pilot.press("q")
        await _closed(pilot)


async def _wait_of_quit(pilot, host):
    """Quit while a restart runs, so that the hub waits for it."""
    await _change(pilot)
    await pilot.press("ctrl+s", "q")
    await _until(pilot, lambda: "Restarting dictation..." in _screen_text(pilot.app))


@pytest.mark.parametrize("typed", [False, True])
async def test_quit_asks_again_about_a_change_from_during_its_wait(tmp_path, typed):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await _wait_of_quit(pilot, host)
        if typed:
            await _type(pilot, "refine.model", "small")
        else:
            await _change(pilot, "refine.model", "small")
        host.release.set()
        await _until(pilot, lambda: isinstance(app.screen, ConfigPrompt))
        await pilot.press("s")
        await _closed(pilot)
    assert _saved(app).refine.model == "small"
    assert len(host.started_with) == 2


async def test_quit_stays_open_for_a_refused_value_from_during_its_wait(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await _wait_of_quit(pilot, host)
        await _type(pilot, "refine.model", "")
        host.release.set()
        await _until(pilot, lambda: "Cleanup model must be non-empty" in _screen_text(app))
        assert app.is_running
        assert app.activity_status is None


async def test_quit_asks_again_about_a_file_job_from_during_its_wait(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await _wait_of_quit(pilot, host)
        app.library_screen.files_submitting = 1
        host.release.set()
        await _until(pilot, lambda: "Cancel the running file job." in _screen_text(app))
        assert isinstance(app.screen, QuitConfirm)
        await pilot.press("n")
        app.library_screen.files_submitting = 0
        assert app.is_running
        await pilot.press("q")
        await _closed(pilot)


async def test_quit_does_not_close_over_a_dialog_from_during_its_wait(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await _wait_of_quit(pilot, host)
        await pilot.press("3")
        app.settings_screen.open_setting("refine.vocabulary")
        await pilot.press("enter")
        await pilot.pause()
        dialog = app.screen
        assert isinstance(dialog, VocabularyDialog)
        host.release.set()
        await _until(pilot, lambda: any("Quit again" in text for text in _notices(app)))
        assert app.is_running
        assert app.screen is dialog


class FileJobs:
    """A real file engine whose first decode waits for its release."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.decoding = threading.Event()
        self.release = threading.Event()
        process = _file_asr_process(started=self.decoding, release=self.release)
        self.engine = _engine(tmp_path, process)

    def submit(self, app, name):
        return app.services.submit_file(_audio(self.tmp_path / name), diarize=False)


@pytest.fixture
def file_jobs(tmp_path):
    jobs = FileJobs(tmp_path)
    yield jobs
    jobs.release.set()
    jobs.engine.close()


async def _wait_of_quit_with_a_file_job(pilot, host, file_jobs):
    """Quit during a restart, and say yes to the cancel of a running file job."""
    app = pilot.app
    job = file_jobs.submit(app, "first.wav")
    await _until(pilot, file_jobs.decoding.is_set)
    await _change(pilot)
    await pilot.press("ctrl+s", "q")
    await _until(pilot, lambda: "Cancel the running file job." in _screen_text(app))
    assert isinstance(app.screen, QuitConfirm)
    await pilot.press("y")
    await _until(pilot, lambda: "Restarting dictation..." in _screen_text(app))
    return job


@pytest.mark.parametrize("reason", ["failed restart", "new edit", "dialog"])
async def test_a_quit_that_stays_open_keeps_the_file_job_and_takes_new_ones(
    tmp_path, file_jobs, reason
):
    app, host = _hub(tmp_path, files_engine=file_jobs.engine)
    host.release.clear()
    host.stays_up = [reason != "failed restart"]
    async with app.run_test(size=(150, 45)) as pilot:
        job = await _wait_of_quit_with_a_file_job(pilot, host, file_jobs)
        if reason == "new edit":
            await _change(pilot, "refine.model", "small")
        elif reason == "dialog":
            await pilot.press("3")
            app.settings_screen.open_setting("refine.vocabulary")
            await pilot.press("enter")
        host.release.set()
        if reason == "new edit":
            await _until(pilot, lambda: isinstance(app.screen, ConfigPrompt))
            await pilot.press("escape")
        else:
            await _until(pilot, lambda: any("Quit again" in text for text in _notices(app)))
        await pilot.pause()
        assert app.is_running
        assert app.activity_status is None
        assert job.state == "running"
        later = file_jobs.submit(app, "later.wav")
        file_jobs.release.set()
        await _until(pilot, lambda: later.state == "completed")
        assert job.state == "completed"


@pytest.mark.parametrize("edit", [False, True])
async def test_quit_asks_once_about_a_file_job_and_cancels_it_last(tmp_path, file_jobs, edit):
    app, host = _hub(tmp_path, files_engine=file_jobs.engine)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        job = await _wait_of_quit_with_a_file_job(pilot, host, file_jobs)
        assert not job.cancel_requested
        if edit:
            await _change(pilot, "refine.model", "small")
        host.release.set()
        if edit:
            await _until(pilot, lambda: isinstance(app.screen, ConfigPrompt))
            await pilot.press("s")
        await _until(pilot, lambda: job.cancel_requested)
        assert len(host.started_with) == (2 if edit else 1)
        file_jobs.release.set()
        await _closed(pilot)
    assert job.state == "cancelled"


async def test_quit_asks_again_about_a_file_job_that_the_question_did_not_have(tmp_path, file_jobs):
    app, host = _hub(tmp_path, files_engine=file_jobs.engine)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        job = await _wait_of_quit_with_a_file_job(pilot, host, file_jobs)
        later = file_jobs.submit(app, "later.wav")
        host.release.set()
        await _until(pilot, lambda: isinstance(app.screen, QuitConfirm))
        await pilot.press("n")
        await pilot.pause()
        assert app.is_running
        assert (job.state, later.state) == ("running", "queued")


# The write of the defaults


async def test_no_edit_comes_between_the_yes_and_the_write_of_the_defaults(tmp_path, monkeypatch):
    save = document.save_defaults
    threads = []

    def slow_save(path):
        threads.append(threading.current_thread())
        time.sleep(1)
        return save(path)

    monkeypatch.setattr(document, "save_defaults", slow_save)
    app, _host = _hub(tmp_path, SHIFTED)
    async with app.run_test(size=(150, 45)) as pilot:
        await _write_defaults(pilot)
        await pilot.pause()
        await _type(pilot, "refine.model", "small")
        await pilot.press("ctrl+s")
        await _until(pilot, lambda: RESTARTED in _notices(app))
        await pilot.pause(1.2)
        assert _saved(app).refine.model == "small"
    assert threads == [threading.main_thread()]


async def test_defaults_that_cannot_be_written_show_the_reason_and_keep_the_draft(
    tmp_path, monkeypatch
):
    def failing_save(_path):
        raise ConfigPersistenceError("no space left on device")

    monkeypatch.setattr(document, "save_defaults", failing_save)
    app, host = _hub(tmp_path, SHIFTED)
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot, "refine.model", "small")
        await _write_defaults(pilot)
        await _until(pilot, lambda: _notices(app) != [])
        assert _notices(app) == ["no space left on device"]
        assert app.config_editor.config.refine.model == "small"
        assert host.started_with == []


@pytest.mark.parametrize("failure", ["systemctl", "stopped"])
async def test_quit_stays_open_after_a_failed_restart_and_the_next_quit_closes(tmp_path, failure):
    app, host = _hub(tmp_path)
    if failure == "systemctl":
        host.refusals = ["Unit stenographer.service not found."]
        reason = "Unit stenographer.service not found."
    else:
        host.stays_up = [False]
        reason = NOT_STARTED
    async with app.run_test(size=(150, 45)) as pilot:
        await _change(pilot)
        await pilot.press("q")
        await pilot.pause()
        await pilot.press("s")
        await _until(pilot, lambda: any("Quit again" in text for text in _notices(app)))
        assert app.is_running
        assert reason in _notices(app)[-1]
        assert app.activity_status is None
        await pilot.press("q")
        await _closed(pilot)
    assert len(host.started_with) == 1


async def test_quit_asks_about_the_recording_and_then_waits_for_the_restart(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: app.services.recording and app.activity_status is None)
        session = app.services.session
        session.release.set()
        await _change(pilot)
        await pilot.press("ctrl+s", "q")
        await pilot.pause()
        assert isinstance(app.screen, QuitConfirm)
        await pilot.press("y")
        await _until(pilot, lambda: "stop" in session.actions)
        await pilot.pause(0.1)
        assert app.is_running
        host.release.set()
        await _closed(pilot)


async def test_a_restart_that_fails_while_quit_saves_the_recording_keeps_the_hub_open(tmp_path):
    app, host = _hub(tmp_path)
    host.release.clear()
    host.stays_up = [False]
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: app.services.recording and app.activity_status is None)
        session = app.services.session
        await _change(pilot)
        await pilot.press("ctrl+s", "q")
        await pilot.pause()
        await pilot.press("y")
        await _until(pilot, session.stop_entered.is_set)
        host.release.set()
        await _until(pilot, lambda: NOT_STARTED in _notices(app))
        session.release.set()
        await _until(pilot, lambda: any("Quit again" in text for text in _notices(app)))
        assert app.is_running
        assert not app.services.recording


# A typed value that is still open


async def _leave(pilot, way):
    if way == "quit":
        await pilot.press("ctrl+c")
    else:
        await pilot.click("#nav-library")
    await pilot.pause()


@pytest.mark.parametrize("other_change", [False, True])
@pytest.mark.parametrize("way", ["leave", "quit"])
async def test_a_typed_value_is_kept_when_the_user_leaves_with_its_input_open(
    tmp_path, way, other_change
):
    app, _host = _hub(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        if other_change:
            await _change(pilot)
        await _type(pilot, "refine.host", "http://10.0.0.5:11434")
        await _leave(pilot, way)
        prompt = str(app.screen.query_one("#config-prompt-message", Static).render())
        assert prompt == "Save or discard unsaved configuration changes?"
        await pilot.press("s")
        if way == "quit":
            await _closed(pilot)
        else:
            await pilot.pause()
            assert app.current_mode == "library"
    assert _saved(app).refine.host == "http://10.0.0.5:11434"


@pytest.mark.parametrize("way", ["leave", "quit"])
async def test_a_wrong_typed_value_keeps_the_user_in_settings_with_the_refusal(tmp_path, way):
    app, _host = _hub(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _type(pilot, "refine.model", "")
        await _leave(pilot, way)
        assert app.is_running
        assert app.current_mode == "settings"
        assert app.screen is app.settings_screen
        assert "Cleanup model must be non-empty" in _screen_text(app)
        assert isinstance(app.screen.focused, Input), "the input stays open"


@pytest.mark.parametrize("way", ["leave", "quit"])
async def test_an_open_input_without_a_change_does_not_ask(tmp_path, way):
    app, _host = _hub(tmp_path)
    async with app.run_test(size=(150, 45)) as pilot:
        await _type(pilot, "refine.model", Config.defaults().refine.model)
        await _leave(pilot, way)
        if way == "quit":
            await _closed(pilot)
        else:
            assert app.current_mode == "library"
