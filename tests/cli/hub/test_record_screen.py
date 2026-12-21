# SPDX-License-Identifier: GPL-3.0-or-later
"""Pilot tests for the Record screen through the real hub services and a fake live session."""

from __future__ import annotations

import json
import math
import subprocess
import threading
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pytest
from textual.widget import Widget
from textual.widgets import Input, Select, Static

from stenographer.cli.hub.app import HubApp
from stenographer.cli.hub.choice_dialog import ChoiceDialog
from stenographer.cli.hub.config_view import ConfigEditor
from stenographer.cli.hub.engine_sampler import EngineSampler
from stenographer.cli.hub.rename_dialog import RenameDialog
from stenographer.cli.hub.services import HubServices
from stenographer.cli.hub.widgets.button import HubButton
from stenographer.lib.config.defaults import default_toml
from stenographer.lib.config.models import Config
from stenographer.lib.live.transcript_line import TranscriptLine
from stenographer.lib.sessions import SessionStore
from tests.cli.hub.support import _has_split_header, _screen_text, _speaker_bar, make_app
from tests.lib.platform.support import NullProcessCounters

MIC_BYTES = 88 * 1024 * 1024
SYSTEM_BYTES = 209_716
FAIL = "\N{MULTIPLICATION SIGN}"


class FakeLiveSession:
    """Stand in for ``LiveSession``: no audio, no worker; the test drives each state."""

    def __init__(self, root: Path, number: int, **options) -> None:
        self.options = options
        self.path = root / f"20261027T13035{number}Z"
        self.path.mkdir(parents=True)
        (self.path / "session.json").write_text(
            json.dumps({"current_revision": "transcript.jsonl", "kind": "rec"}), encoding="utf-8"
        )
        self.paused = False
        self.elapsed_seconds = 728.0
        self.source_states = {
            "mic": "on" if options.get("mic", True) else "off",
            "system": "on" if options.get("system", True) else "off",
        }
        self.speech_detected = {"mic": False, "system": False}
        self.levels_dbfs = {"mic": -31.0, "system": -52.0}
        self.meter_floor_dbfs = -70.0
        self.failed_phrase_count = 0
        self.audio_failed_sources = ()
        self.queue_depth = 0
        self.idle_unload_deadline = None
        self.process_ids = ()
        self.model_name = "bark-pro-int8"
        self.labelling_speakers = False
        # True: the stop labels speakers from saved audio, as after a stream fell behind.
        self.labels_at_stop = False
        self.speaker_notice = None
        self.lines = [
            TranscriptLine(1.0, 3.5, "wall", "mic", "you", "You", "alpha bravo charlie"),
            TranscriptLine(4.0, 5.0, "wall", "system", "speaker-1", "Speaker 1", "delta echo"),
        ]
        self.speakers = (("speaker-1", "Speaker 1"),)
        self.listeners = []
        self.actions = []
        self.stop_entered = threading.Event()
        self.release = threading.Event()

    def start(self):
        self.actions.append("start")

    def add_block_listener(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener)

    def toggle(self, source):
        self.actions.append(("toggle", source))
        self.source_states[source] = "off" if self.source_states[source] == "on" else "on"

    def pause(self):
        self.actions.append("pause")
        self.paused = True

    def resume(self):
        self.actions.append("resume")
        self.paused = False

    def rename(self, speaker_id, name):
        self.actions.append(("rename", speaker_id, name))
        self.speakers = tuple(
            (current, name if current == speaker_id else label) for current, label in self.speakers
        )
        self.lines = [
            replace(line, label=name) if line.speaker_id == speaker_id else line
            for line in self.lines
        ]

    def stop(self):
        """Save the audio and the transcript; stay in the stop until the test releases it."""
        self.actions.append("stop")
        with open(self.path / "mic.flac", "wb") as audio:
            audio.truncate(MIC_BYTES)
        with open(self.path / "system.flac", "wb") as audio:
            audio.truncate(SYSTEM_BYTES)
        (self.path / "transcript.jsonl").write_text(
            "".join(json.dumps(asdict(line)) + "\n" for line in self.lines), encoding="utf-8"
        )
        self.labelling_speakers = self.labels_at_stop
        self.stop_entered.set()
        # Bounded, so a failed assertion ends the test instead of hanging its exit.
        self.release.wait(5)
        self.labelling_speakers = False


class FakePlatform:
    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir

    def data_dir(self, _env, _home):
        return self._data_dir

    def asr_transport(self):
        return "fake-transport"

    def process_counters(self):
        return NullProcessCounters()


def _services(tmp_path: Path, devices=()):
    sessions_root = tmp_path / "sessions"
    created: list[FakeLiveSession] = []

    def factory(_config, **options):
        session = FakeLiveSession(sessions_root, len(created) + 1, **options)
        created.append(session)
        return session

    services = HubServices(
        Config.defaults(),
        FakePlatform(tmp_path),
        session_factory=factory,
        session_store=SessionStore(sessions_root),
        device_query=lambda: list(devices),
    )
    return services, created


def _app(tmp_path, services, **kwargs) -> HubApp:
    sampler = EngineSampler(services, counters=NullProcessCounters(), cpu_count=1)
    return make_app(tmp_path, services, engine_sampler=sampler, **kwargs)


def _hints(app: HubApp) -> str:
    return app.screen.query_one("#key-hints", Static).render().plain


def _engine_state(app: HubApp) -> str:
    engine = str(app.screen.query_one("#top-engine", Static).render())
    return engine.split()[1]


async def _until(pilot, condition, message="condition not met") -> None:
    for _ in range(200):
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError(message)


IDLE_HINTS = "? help · q quit · space record · d device · m mic · s system · v view"
RECORDING_HINTS = (
    "? help · q quit · enter stop & save · space pause · m mic · s system · v view · r rename"
)
SAVED_HINTS = (
    "? help · q quit · space record again · o open in Library · d device · m mic · s system"
    " · v view · r rename"
)


async def test_record_lifecycle_stops_without_quit_and_shows_the_saved_session(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        text = _screen_text(app)
        assert "[space] ● Record" in text
        assert "Default input" in text
        assert "not recording" in text
        assert _hints(app) == IDLE_HINTS

        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        app.refresh_view()
        await pilot.pause()
        session = created[0]
        text = _screen_text(app)
        assert "● REC" in text and "started " in text
        assert "[enter] ■ Stop & save" in text and "[space] Ⅱ Pause" in text
        assert _hints(app) == RECORDING_HINTS
        assert _engine_state(app) == "ready"

        await pilot.press("space")
        await _until(pilot, lambda: session.paused)
        app.refresh_view()
        await pilot.pause()
        assert "Ⅱ PAUSED" in _screen_text(app)
        assert "[space] ▶ Resume" in _screen_text(app)
        assert _hints(app) == RECORDING_HINTS.replace("space pause", "space resume")
        await pilot.press("space")
        await _until(pilot, lambda: not session.paused)

        await pilot.press("enter")
        await _until(pilot, session.stop_entered.is_set)
        await pilot.pause()
        assert app.is_running
        assert services.stopping_sessions == (session,)
        assert not services.recording
        assert app.is_busy(session.path.name)
        app.refresh_view()
        await pilot.pause()
        text = _screen_text(app)
        assert "■ SAVED" in text and "saved " in text
        assert session.path.name in text
        assert "[space] ● Record again" in text and "[o] Open in Library" in text
        assert "saving…" in text
        assert "busy" in _speaker_bar(app)
        assert _hints(app) == SAVED_HINTS
        # The app answers keys during the slow pass.
        await pilot.press("v")
        assert _has_split_header(_screen_text(app))
        await pilot.press("v")
        await pilot.press("r")
        await pilot.pause()
        assert not isinstance(app.screen, RenameDialog)
        assert any("session busy" in notice.message for notice in app._notifications)

        session.release.set()
        await _until(pilot, lambda: services.stopping_sessions == ())
        await _until(pilot, lambda: not app.is_busy(session.path.name))
        app.refresh_view()
        await pilot.pause()
        text = _screen_text(app)
        assert "saving…" not in text
        assert "── saved · 2 phrases · mic.flac 88 MB · system.flac 0.2 MB ──" in text
        assert "busy" not in _speaker_bar(app)

        await pilot.press("o")
        assert app.current_mode == "library"
        panel = app.library_screen
        await _until(pilot, lambda: panel.selected_id == session.path.name)

        await pilot.press("1")
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        assert len(created) == 2 and services.session is created[1]


async def test_record_rename_button_is_disabled_while_the_session_is_busy(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        await pilot.press("enter")
        await _until(pilot, session.stop_entered.is_set)
        await _until(pilot, lambda: app.is_busy(session.path.name))
        app.refresh_view()
        await pilot.pause()
        button = app.screen.query_one("#rename-button", HubButton)
        assert button.disabled
        assert "busy" in _speaker_bar(app)

        await pilot.click("#rename-button")
        await pilot.pause()
        assert not isinstance(app.screen, RenameDialog)

        session.release.set()
        await _until(pilot, lambda: not app.is_busy(session.path.name))
        await _until(pilot, lambda: not app.screen.query_one("#rename-button", HubButton).disabled)
        await pilot.click("#rename-button")
        await pilot.pause()
        assert isinstance(app.screen, RenameDialog)


async def test_record_saved_buttons_by_click_match_their_keys(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        await pilot.click("#rec-primary")
        await _until(pilot, lambda: services.recording)
        app.refresh_view()
        await pilot.pause()
        await pilot.click("#rec-secondary")
        await _until(pilot, lambda: created[0].paused)
        app.refresh_view()
        await pilot.pause()
        await pilot.click("#rec-primary")
        await _until(pilot, lambda: services.stopping_sessions == (created[0],))
        created[0].release.set()
        await _until(pilot, lambda: services.stopping_sessions == ())
        app.refresh_view()
        await pilot.pause()
        await pilot.click("#rec-secondary")
        await pilot.pause()
        assert app.current_mode == "library"


async def test_record_overlapping_stops_keep_the_first_in_the_engine_status(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        for _ in range(2):
            await pilot.press("space")
            await _until(pilot, lambda: services.recording)
            created[-1].labels_at_stop = True
            await pilot.press("enter")
            await _until(pilot, lambda: not services.recording)
        first, second = created
        await _until(pilot, second.stop_entered.is_set)
        assert services.stopping_sessions == (first, second)
        assert app.is_busy(first.path.name) and app.is_busy(second.path.name)

        await pilot.press("2")
        await pilot.press("1")
        app.refresh_view()
        await pilot.pause()
        assert _engine_state(app) == "labelling"
        assert second.path.name in _screen_text(app)

        first.release.set()
        await _until(pilot, lambda: services.stopping_sessions == (second,))
        await _until(pilot, lambda: not app.is_busy(first.path.name))
        assert app.is_busy(second.path.name)
        app.refresh_view()
        await pilot.pause()
        assert _engine_state(app) == "labelling"

        second.release.set()
        await _until(pilot, lambda: not app.is_busy(second.path.name))
        assert services.stopping_sessions == ()


async def test_record_quit_during_two_stops_waits_for_both(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        for _ in range(2):
            await pilot.press("space")
            await _until(pilot, lambda: services.recording)
            await pilot.press("enter")
            await _until(pilot, lambda: not services.recording)
        await _until(pilot, created[1].stop_entered.is_set)

        await pilot.press("q")
        await pilot.pause()
        prompt = str(app.screen.query_one("#quit-prompt", Static).render())
        assert prompt == ("Quit and do this first?\n· Finish saving the stopped recordings.")
        await pilot.press("n")
        await pilot.pause()
        assert app.is_running

        await pilot.press("q")
        await pilot.press("y")
        await pilot.pause()
        assert app.is_running
        for session in created:
            session.release.set()
        await _until(pilot, lambda: not app.is_running, "the hub did not quit")
    assert services.stopping_sessions == ()


@pytest.mark.parametrize("fails_during", ["prompt", "wait"])
async def test_record_quit_stays_open_when_a_running_stop_fails(tmp_path, fails_during):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    release = threading.Event()

    def slow_failing_stop():
        assert release.wait(5)
        raise OSError("no space left on device")

    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        created[0].stop = slow_failing_stop
        await pilot.press("enter")
        await _until(pilot, lambda: not services.recording)

        await pilot.press("q")
        await pilot.pause()
        if fails_during == "prompt":
            release.set()
            await _until(pilot, lambda: services.stopping_sessions == ())
            await pilot.press("y")
        else:
            await pilot.press("y")
            await _until(pilot, lambda: app.activity_status is not None)
            release.set()
        await _until(pilot, lambda: services.failed_stops != [])
        for _ in range(30):
            app.refresh_view()
            await pilot.pause(0.02)

        assert app.is_running, "the quit must not hide a save that failed"
        assert app.activity_status is None
        text = _screen_text(app)
        assert "! SAVE FAILED" in text
        assert created[0].path.name in text
        await pilot.press("o")
        await pilot.pause()
        assert app.library_screen.selected_id == created[0].path.name

        # The failure is on screen now, so the next quit leaves.
        await pilot.press("q")
        await _until(pilot, lambda: not app.is_running, "the hub did not quit")


async def test_record_quit_while_recording_asks_then_saves(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        await pilot.press("q")
        await pilot.pause()
        prompt = str(app.screen.query_one("#quit-prompt", Static).render())
        assert prompt == "Quit and do this first?\n· Stop and save the recording."
        await pilot.press("n")
        assert services.recording
        created[0].release.set()
        await pilot.press("q")
        await pilot.press("y")
        await _until(pilot, lambda: not app.is_running, "the hub did not quit")
    assert "stop" in created[0].actions


async def test_record_meters_follow_blocks_speech_and_source_choice(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        mic = app.screen.query_one("#mic-meter")
        system = app.screen.query_one("#system-meter")
        assert mic.model.state == "idle" and system.model.state == "idle"

        await pilot.press("s")
        await pilot.pause()
        assert system.model.state == "off"
        assert "off · press s to enable" in _screen_text(app)
        await pilot.press("m")
        await pilot.pause()
        assert "off · press m to enable" in _screen_text(app)
        await pilot.press("m")
        await pilot.pause()
        assert mic.model.state == "idle"

        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        assert session.options["mic"] is True and session.options["system"] is False
        app.refresh_view()
        await pilot.pause()
        assert mic.model.state == "on" and system.model.state == "off"
        assert len(session.listeners) == 1
        assert mic.model.rows == (" " * 35,) * 8

        tone = 0.5 * np.sin(2 * math.pi * 440 * np.arange(1600) / 16000).astype(np.float32)
        for _ in range(5):
            session.listeners[0]("mic", tone)
        assert any("█" in row for row in mic.model.rows)
        assert "dBFS  peak" in mic.model.level_text

        assert "○ quiet" in _screen_text(app)
        session.speech_detected = {"mic": True, "system": False}
        app.refresh_view()
        await pilot.pause()
        assert "● speech" in _screen_text(app)

        await pilot.press("m")
        await _until(pilot, lambda: ("toggle", "mic") in session.actions)
        app.refresh_view()
        await pilot.pause()
        assert mic.model.state == "off"

        await pilot.press("enter")
        await _until(pilot, session.stop_entered.is_set)
        assert session.listeners == []
        session.release.set()


async def test_record_device_dialog_sets_the_next_session_device_only(tmp_path):
    config_path = tmp_path / "config.toml"
    config_path.write_text(default_toml(), encoding="utf-8")
    before = config_path.read_bytes()
    devices = (("2", "2: Alpha USB mic"), ("5", "5: Bravo headset"))
    services, created = _services(tmp_path, devices)
    app = _app(tmp_path, services, config_editor=ConfigEditor(config_path))
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("d")
        await pilot.pause()
        text = _screen_text(app)
        assert "Input device" in text
        assert "2: Alpha USB mic" in text and "5: Bravo headset" in text
        await pilot.press("down", "down")
        await pilot.press("enter")
        await pilot.pause()
        assert "5: Bravo headset" in _screen_text(app)
        assert "Default input" not in _screen_text(app)

        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        assert created[0].options["device"] == "5"
        await pilot.press("d")
        await pilot.pause()
        assert app.screen is app.record_screen
        created[0].release.set()

        # A click opens the dialog too and picks the clicked choice.
        await pilot.press("enter")
        await _until(pilot, lambda: services.stopping_sessions == ())
        await pilot.click("#device-button")
        await pilot.pause()
        assert "Input device" in _screen_text(app)
        await pilot.click("#dialog-cancel")
        await pilot.pause()
        assert app.screen is app.record_screen
    assert config_path.read_bytes() == before


async def test_record_transcript_split_view_and_talk_time(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        app.refresh_view()
        await pilot.pause()
        text = _screen_text(app)
        assert "transcript ·   2 speakers" in text
        mixed = [row for row in text.splitlines() if "alpha bravo" in row]
        assert len(mixed) == 1 and "00:00:01" in mixed[0] and "You" in mixed[0]
        assert _speaker_bar(app) == "You  0:02   Speaker 1  0:01"
        assert "[r] Rename…" in text

        await pilot.press("v")
        split = _screen_text(app)
        assert _has_split_header(split)
        rows = [row for row in split.splitlines() if "alpha" in row or "delta" in row]
        assert len(rows) == 2
        assert "alpha" in rows[0] and "delta" not in rows[0]
        assert "delta" in rows[1] and "alpha" not in rows[1]
        await pilot.click("#view-button")
        assert not _has_split_header(_screen_text(app))
        created[0].release.set()


async def test_record_transcript_follows_at_bottom_and_holds_when_scrolled_up(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        session.lines = [
            TranscriptLine(float(i), float(i + 1), "wall", "mic", "you", "You", f"line {i}")
            for i in range(60)
        ]
        app.refresh_view()
        await pilot.pause()
        scroll = app.screen.query_one("#transcript")
        await _until(pilot, lambda: scroll.max_scroll_y > 0)
        assert scroll.scroll_y == scroll.max_scroll_y

        await pilot.press("home")
        await pilot.press("down")
        assert scroll.scroll_y == 1
        session.lines.append(TranscriptLine(60.0, 61.0, "wall", "mic", "you", "You", "new"))
        app.refresh_view()
        await pilot.pause()
        assert scroll.scroll_y == 1

        await pilot.press("end")
        session.lines.append(TranscriptLine(61.0, 62.0, "wall", "mic", "you", "You", "last"))
        app.refresh_view()
        await pilot.pause()
        assert scroll.scroll_y == scroll.max_scroll_y
        session.release.set()


async def test_record_rename_on_the_live_session_by_key_and_by_click(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]

        await pilot.press("r")
        await pilot.pause()
        assert isinstance(app.screen, RenameDialog)
        assert "Rename speaker" in _screen_text(app)
        assert "[esc] Cancel" in _screen_text(app) and "[enter] Rename" in _screen_text(app)
        app.screen.query_one("#speaker-select", Select).value = "speaker-1"
        name = app.screen.query_one("#speaker-name", Input)
        name.focus()
        name.value = "Golf"
        await pilot.press("enter")
        await pilot.pause()
        assert ("rename", "speaker-1", "Golf") in session.actions

        await pilot.press("r")
        await pilot.pause()
        app.screen.query_one("#speaker-select", Select).value = "speaker-1"
        app.screen.query_one("#speaker-name", Input).value = "Hotel"
        await pilot.click("#dialog-rename")
        await pilot.pause()
        assert ("rename", "speaker-1", "Hotel") in session.actions
        assert "Hotel" in _screen_text(app)

        await pilot.press("r")
        await pilot.press("escape")
        await pilot.press("r")
        await pilot.click("#dialog-cancel")
        await pilot.pause()
        assert len([a for a in session.actions if a[0] == "rename"]) == 2
        session.release.set()


async def test_record_rename_on_the_saved_session_writes_a_revision(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        session.release.set()
        await pilot.press("enter")
        await _until(pilot, lambda: services.stopping_sessions == ())
        await _until(pilot, lambda: not app.is_busy(session.path.name))

        await pilot.press("r")
        await pilot.pause()
        assert isinstance(app.screen, RenameDialog)
        app.screen.query_one("#speaker-select", Select).value = "you"
        app.screen.query_one("#speaker-name", Input).value = "India"
        await pilot.click("#dialog-rename")
        store = services.session_store
        await _until(pilot, lambda: store.read(session.path.name).revision != "transcript.jsonl")
        detail = store.read(session.path.name)
        assert [line.label for line in detail.lines] == ["India", "Speaker 1"]
        await _until(pilot, lambda: "India" in _screen_text(app))
        assert not any(action[0] == "rename" for action in session.actions)


def test_record_hub_modules_do_not_import_the_live_command():
    hub = Path(__file__).parents[3] / "src" / "stenographer" / "cli" / "hub"
    result = subprocess.run(
        ["grep", "-rn", "cli.live", str(hub)], capture_output=True, text=True, check=False
    )
    assert result.stdout == ""


def test_record_services_choose_sources_and_device_for_this_run_only(tmp_path):
    services, created = _services(tmp_path, (("3", "3: Charlie mic"),))
    assert services.input_devices() == [("3", "3: Charlie mic")]
    services.toggle_next_source("system")
    services.choose_device("3", "3: Charlie mic")
    services.start_recording()
    assert created[0].options == {
        "echo_filter": True,
        "platform": services._platform,
        "mic": True,
        "system": False,
        "device": "3",
    }
    assert services.next_device_label == "3: Charlie mic"
    assert services.update_config(Config.defaults()) is None
    assert services.next_device == "3"
    created[0].release.set()
    stopped = services.begin_stop()
    assert stopped is created[0] and services.last_saved is stopped
    assert services.stopping_sessions == (stopped,)
    services.finish_stop(stopped)
    assert services.stopping_sessions == ()
    assert services.wait_for_stops(timeout=0.1)


async def test_record_device_dialog_keeps_a_disconnected_device_until_an_explicit_choice(tmp_path):
    services, _created = _services(tmp_path, (("2", "2: Alpha USB mic"),))
    services.choose_device("5", "5: Bravo headset")
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("d")
        await pilot.pause()
        assert "▶ 5: Bravo headset · unavailable" in _screen_text(app)

        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(app.screen, ChoiceDialog), "enter must not replace the missing device"
        assert services.next_device == "5"

        await pilot.press("escape")
        await pilot.pause()
        assert services.next_device == "5"

        await pilot.press("d")
        await pilot.pause()
        await pilot.press("up")
        await pilot.press("enter")
        await pilot.pause()
        assert services.next_device == "2"
        assert services.next_device_label == "2: Alpha USB mic"

        services.choose_device("5", "5: Bravo headset")
        await pilot.press("d")
        await pilot.pause()
        await pilot.press("up", "up")
        await pilot.press("enter")
        await pilot.pause()
        assert services.next_device is None


def _fail_stop(session):
    def stop():
        raise OSError("no space left on device")

    session.stop = stop


async def test_record_failed_stop_shows_a_lasting_failure_and_keeps_library_access(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        _fail_stop(created[0])
        await pilot.press("enter")
        await _until(pilot, lambda: services.stopping_sessions == ())
        for _ in range(30):
            app.refresh_view()
            await pilot.pause(0.02)

        text = _screen_text(app)
        assert "! SAVE FAILED" in text
        assert "■ SAVED" not in text
        assert "no space left on device" in text
        assert created[0].path.name in text
        assert "── saved" not in text
        assert app.record_screen.check_action("open_library", ()) is True

        await pilot.press("o")
        await pilot.pause()
        assert app.current_mode == "library"
        await pilot.press("1")
        await pilot.pause()

        # The next recording that saves leaves the failed state.
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        created[1].release.set()
        await pilot.press("enter")
        await _until(pilot, lambda: services.stopping_sessions == ())
        for _ in range(5):
            app.refresh_view()
            await pilot.pause(0.02)
        text = _screen_text(app)
        assert "■ SAVED" in text
        assert "SAVE FAILED" not in text


async def test_record_failed_stop_of_an_older_session_still_shows_that_session(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    release_older = threading.Event()
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)

        def slow_failing_stop():
            assert release_older.wait(5)
            raise OSError("no space left on device")

        created[0].stop = slow_failing_stop
        await pilot.press("enter")
        await _until(pilot, lambda: not services.recording)

        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        created[1].release.set()
        await pilot.press("enter")
        await _until(pilot, lambda: services.stopping_sessions == (created[0],))

        release_older.set()
        await _until(pilot, lambda: services.stopping_sessions == ())
        for _ in range(30):
            app.refresh_view()
            await pilot.pause(0.02)

        text = _screen_text(app)
        assert "! SAVE FAILED" in text
        assert created[0].path.name in text
        assert app.record_screen.saved_session is created[0]


async def test_record_two_failed_stops_keep_each_error_and_library_link(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    release_first = threading.Event()
    release_second = threading.Event()

    def failing_stop(release, error):
        def stop():
            assert release.wait(5)
            raise OSError(error)

        return stop

    created_stops = (
        failing_stop(release_first, "no space left on device"),
        failing_stop(release_second, "session folder is gone"),
    )
    async with app.run_test(size=(150, 45)) as pilot:
        for index, stop in enumerate(created_stops):
            await pilot.press("space")
            await _until(pilot, lambda: services.recording)
            created[index].stop = stop
            await pilot.press("enter")
            await _until(pilot, lambda: not services.recording)
        await _until(pilot, lambda: len(services.stopping_sessions) == 2)

        release_first.set()
        await _until(pilot, lambda: len(services.stopping_sessions) == 1)
        release_second.set()
        await _until(pilot, lambda: services.stopping_sessions == ())
        for _ in range(30):
            app.refresh_view()
            await pilot.pause(0.02)

        first, second = created[0].path.name, created[1].path.name
        text = _screen_text(app)
        assert "! SAVE FAILED" in text
        for shown in (first, second, "no space left on device", "session folder is gone"):
            assert shown in text

        opened = []
        for _ in range(2):
            await pilot.press("o")
            await pilot.pause()
            assert app.current_mode == "library"
            opened.append(app.library_screen.selected_id)
            await pilot.press("1")
            await pilot.pause()
        assert sorted(opened) == sorted([first, second])


def test_record_services_keep_a_failed_stop_until_the_next_recording_starts(tmp_path):
    services, created = _services(tmp_path)
    services.start_recording()
    older = services.begin_stop()
    services.start_recording()
    _fail_stop(older)

    # The failure arrives during the next recording, and that recording then stops.
    with pytest.raises(OSError, match="no space"):
        services.finish_stop(older)
    newer = services.begin_stop()
    created[1].release.set()
    services.finish_stop(newer)

    assert services.last_saved is newer
    assert services.failed_stops == [(older, "no space left on device")]

    services.start_recording()
    assert services.failed_stops == []
    created[2].release.set()
    services.stop_recording()


async def test_record_meter_head_clicks_match_their_keys(tmp_path):
    services, created = _services(tmp_path, devices=[(3, "USB mic")])
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        mic = app.screen.query_one("#mic-meter")
        system = app.screen.query_one("#system-meter")
        assert mic.model.head[0].startswith("[m] MIC")
        assert system.model.head[0].startswith("[s] SYSTEM")

        # Offset (2, 1) is the first head cell inside the border and padding.
        await pilot.click("#mic-meter", offset=(2, 1))
        await pilot.pause()
        assert mic.model.state == "off" and system.model.state == "idle"
        await pilot.click("#system-meter", offset=(2, 1))
        await pilot.pause()
        assert system.model.state == "off"
        await pilot.click("#system-meter", offset=(2, 1))
        await pilot.click("#mic-meter", offset=(2, 1))
        await pilot.pause()
        assert mic.model.state == "idle" and system.model.state == "idle"

        # A click on the bars is not a control.
        await pilot.click("#mic-meter", offset=(2, 4))
        await pilot.pause()
        assert mic.model.state == "idle"

        # The right token "[d] device" ends at the last content cell.
        assert mic.model.head[1] == "[d] device"
        await pilot.click("#mic-meter", offset=(mic.size.width - 3, 1))
        await _until(pilot, lambda: "Input device" in _screen_text(app), "no device dialog")
        await pilot.press("escape")
        await pilot.pause()

        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        await pilot.click("#mic-meter", offset=(2, 1))
        await _until(pilot, lambda: ("toggle", "mic") in session.actions)
        await pilot.click("#system-meter", offset=(2, 1))
        await _until(pilot, lambda: ("toggle", "system") in session.actions)
        session.release.set()


async def test_record_bar_reports_a_source_whose_audio_was_not_saved(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        app.refresh_view()
        await pilot.pause()
        assert "not saved" not in _speaker_bar(app)
        created[-1].audio_failed_sources = ("mic",)
        app.refresh_view()
        await pilot.pause()
        assert "! mic audio not saved" in _speaker_bar(app)


async def test_record_bar_warns_while_a_source_delivers_no_audio(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        created[-1].silent_sources = ("mic",)
        app.refresh_view()
        await pilot.pause()
        assert "! mic no audio" in _speaker_bar(app)
        created[-1].silent_sources = ()
        app.refresh_view()
        await pilot.pause()
        assert "no audio" not in _speaker_bar(app)
        created[-1].release.set()


def test_record_meters_use_configured_spectrum_floor(tmp_path):
    import asyncio

    services, _ = _services(tmp_path)
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        default_toml().replace("spectrum_floor_dbfs = -45.0", "spectrum_floor_dbfs = -13.0")
    )
    app = _app(tmp_path, services, config_editor=ConfigEditor(config_path))

    async def exercise():
        async with app.run_test(size=(150, 45)):
            meter = app.record_screen.meters["mic"]
            meter.set_state("on")
            samples = (0.01 * np.sin(2 * np.pi * 1000 * np.arange(16000) / 16000)).astype(
                np.float32
            )
            meter.feed(samples)
            assert all("█" not in row for row in meter.model.rows)

    asyncio.run(exercise())


async def test_record_refresh_without_a_change_requests_no_redraw(tmp_path, monkeypatch):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        app.refresh_view()
        await pilot.pause()

        requests = []
        refresh = Widget.refresh

        def count_refresh(widget, *args, **kwargs):
            requests.append(widget)
            return refresh(widget, *args, **kwargs)

        monkeypatch.setattr(Widget, "refresh", count_refresh)
        app.refresh_view()
        assert requests == []

        session.elapsed_seconds += 1
        app.refresh_view()
        assert app.screen.query_one("#rec-clock").value == "00:12:09"
        assert requests
        session.release.set()


async def test_record_transcript_data_follows_lines_and_speakers(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        session = created[0]
        app.refresh_view()
        assert [line.text for line in app.record_screen._lines(session)] == [
            "alpha bravo charlie",
            "delta echo",
        ]

        session.lines.append(
            TranscriptLine(0.5, 0.75, "wall", "system", "speaker-2", "Speaker 2", "earlier")
        )
        app.refresh_view()
        await pilot.pause()
        assert "earlier" in _screen_text(app)
        assert "Speaker 2" in _speaker_bar(app)
        assert _screen_text(app).index("earlier") < _screen_text(app).index("alpha bravo")

        session.lines[0] = replace(session.lines[0], label="Renamed")
        app.refresh_view()
        await pilot.pause()
        assert "Renamed" in _speaker_bar(app)
        session.release.set()


def _capture_services(tmp_path, rig):
    config = Config.defaults()
    return HubServices(
        replace(config, refine=replace(config.refine, enabled=False)),
        FakePlatform(tmp_path),
        session_factory=lambda *args, **kwargs: rig.session,
    )


async def test_record_badge_waits_for_capture_start_before_signalling_success_or_failure(
    tmp_path, monkeypatch
):
    from tests.lib.live.test_live_session import _make_session

    rig = _make_session(monkeypatch, tmp_path, start=False)
    ready = threading.Event()
    rig.worker.warmup = lambda: ready.wait(5)
    services = _capture_services(tmp_path, rig)
    app = _app(tmp_path, services)
    async with app.run_test(size=(100, 26)) as pilot:
        try:
            await pilot.press("space")
            await _until(pilot, lambda: services.recording)
            app.refresh_view()
            await pilot.pause()
            assert "Starting recording..." in _screen_text(app)
            label = app.screen.query_one("#nav-record", HubButton).label
            assert str(label).split() == ["▶", "1", "Record"]
            ready.set()
            await _until(pilot, lambda: "Record ●" in _screen_text(app))
        finally:
            ready.set()
            rig.session.stop()


@pytest.mark.parametrize("resume", [False, True])
async def test_record_badge_during_a_slow_system_audio_check(tmp_path, monkeypatch, resume):
    from tests.lib.live.test_live_session import _make_session

    rig = _make_session(monkeypatch, tmp_path, start=False, system=resume, mic=not resume)
    checking = threading.Event()
    ready = threading.Event()

    def check_output():
        checking.set()
        ready.wait(5)
        return True, None

    app = _app(tmp_path, _capture_services(tmp_path, rig))
    async with app.run_test(size=(100, 26)) as pilot:
        try:
            await pilot.press("space")
            await _until(pilot, lambda: "Record ●" in _screen_text(app))
            if resume:
                await pilot.press("space")
                await _until(pilot, lambda: "Ⅱ PAUSED" in _screen_text(app))
            rig.system.available = check_output
            await pilot.press("space" if resume else "s")
            await _until(pilot, checking.is_set)
            app.refresh_view()
            await pilot.pause()
            # The mic keeps recording during a toggle. On a system-only resume,
            # the check is still pending and no input has failed.
            assert ("Record …" if resume else "Record ●") in _screen_text(app)
            ready.set()
            await _until(pilot, lambda: "● REC" in _screen_text(app))
        finally:
            ready.set()
            await _until(pilot, lambda: app.activity_status is None)
            rig.session.stop()


@pytest.mark.parametrize("failure", ["unavailable", "exception", "callback"])
def test_hub_rejects_empty_start_and_releases_resources(tmp_path, monkeypatch, failure):
    from stenographer.lib.platform.errors import MicCaptureError
    from tests.lib.live.test_live_session import _make_session

    rig = _make_session(
        monkeypatch,
        tmp_path,
        mic=failure != "unavailable",
        start=False,
        availability=(False, "no link inspector"),
    )

    def fail(target, on_block):
        if failure == "exception":
            raise MicCaptureError("missing microphone")
        on_block(MicCaptureError("missing microphone"))

    rig.recorder.start = fail
    services = _capture_services(tmp_path, rig)
    try:
        with pytest.raises(RuntimeError, match="no link inspector"):
            services.start_recording()
        assert not services.recording
        assert rig.worker.stopped and rig.diarizer.closed
        assert not rig.session.path.exists()
        assert not services.session_store.list_sessions()
    finally:
        rig.session.stop()

    retry = _make_session(monkeypatch, tmp_path, start=False, mic=False)
    services = _capture_services(tmp_path, retry)
    services.start_recording()
    retry.system.emit(1)
    services.stop_recording()
    assert len(services.session_store.list_sessions()) == 1


def test_rejected_start_preserves_audio_received_before_the_error(tmp_path, monkeypatch):
    from stenographer.lib.platform.errors import MicCaptureError
    from tests.lib.live.test_live_session import _make_session

    rig = _make_session(monkeypatch, tmp_path, system=False, start=False)

    def short_capture(target, on_block):
        on_block(np.ones(512, np.float32))
        on_block(MicCaptureError("microphone lost"))

    rig.recorder.start = short_capture
    services = _capture_services(tmp_path, rig)
    try:
        with pytest.raises(RuntimeError, match="microphone lost"):
            services.start_recording()
        assert (rig.session.path / "mic.flac").stat().st_size > 0
        assert services.session_store.read(rig.session.path.name).lines
    finally:
        rig.session.stop()


@pytest.mark.parametrize("size", [(60, 16), (150, 45)])
async def test_record_marks_partial_capture_and_late_loss_of_both_inputs(
    tmp_path, monkeypatch, size
):
    from stenographer.lib.platform.errors import MicCaptureError
    from tests.lib.live.test_live_session import _make_session

    rig = _make_session(monkeypatch, tmp_path, start=False, availability=(False, "no default sink"))
    services = _capture_services(tmp_path, rig)
    app = _app(tmp_path, services)
    async with app.run_test(size=size) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording and app.activity_status is None)
        try:
            await pilot.pause()
            text = _screen_text(app)
            assert "! PARTIAL" in text and "! system stopped: no default sink" in text
            assert "Record !" in text.splitlines()[0]
            rig.recorder.emit(1)
            rig.recorder.on_block(MicCaptureError("mic disconnected"))
            await _until(pilot, lambda: "NO INPUT" in _screen_text(app))
            assert "mic disconnected" in _screen_text(app)
            assert f"Record {FAIL}" in _screen_text(app).splitlines()[0]
            await pilot.press("m")
            await _until(pilot, lambda: "! PARTIAL" in _screen_text(app))
            assert "mic disconnected" not in _screen_text(app)
            await pilot.press("enter")
            await _until(pilot, lambda: not services.recording and not services.stopping_sessions)
            await pilot.pause()
            assert "! system stopped: no default sink" in _screen_text(app)
            assert (rig.session.path / "mic.flac").is_file()
        finally:
            rig.session.stop()


async def test_record_marks_failed_resume_and_distinguishes_deliberate_toggles(
    tmp_path, monkeypatch
):
    from tests.lib.live.test_live_session import _make_session

    rig = _make_session(monkeypatch, tmp_path, start=False, mic=False)
    services = _capture_services(tmp_path, rig)
    app = _app(tmp_path, services)
    async with app.run_test(size=(110, 26)) as pilot:
        try:
            await pilot.press("space")
            await _until(pilot, lambda: "● REC" in _screen_text(app))
            await pilot.press("s")
            await _until(pilot, lambda: f"{FAIL} NO INPUT" in _screen_text(app))
            assert "stopped" not in _speaker_bar(app)
            await pilot.press("s", "space")
            await _until(pilot, lambda: "Ⅱ PAUSED" in _screen_text(app))
            rig.system.availability = False, "output disconnected"
            await pilot.press("space")
            await _until(pilot, lambda: f"{FAIL} NO INPUT" in _screen_text(app))
            assert "output disconnected" in _screen_text(app)
            rig.system.availability = True, None
            await pilot.press("s")
            await _until(pilot, lambda: "● REC" in _screen_text(app))
            assert "output disconnected" not in _screen_text(app)
        finally:
            rig.session.stop()


async def test_record_bar_shows_why_lines_get_no_speaker_label(tmp_path):
    services, created = _services(tmp_path)
    app = _app(tmp_path, services)
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.press("space")
        await _until(pilot, lambda: services.recording)
        app.refresh_view()
        await pilot.pause()
        assert "!" not in _speaker_bar(app)
        created[-1].speaker_notice = "system speakers behind"
        app.refresh_view()
        await pilot.pause()
        assert "! system speakers behind" in _speaker_bar(app)
        created[-1].release.set()


@pytest.mark.parametrize(("source", "key"), [("mic", "m"), ("system", "s")])
async def test_record_drops_the_stopped_warning_of_a_source_the_user_turned_off(
    tmp_path, monkeypatch, source, key
):
    # A failure, then pause, then on and off while paused: the user turned the
    # source off, so Record shows no stopped warning, also after resume.
    from stenographer.lib.platform.errors import MicCaptureError, SystemAudioCaptureError
    from tests.lib.live.test_live_session import _make_session

    rigs = []

    def factory(_config, **options):
        rigs.append(_make_session(monkeypatch, tmp_path / "live", start=False))
        return rigs[-1].session

    services = HubServices(
        Config.defaults(),
        FakePlatform(tmp_path),
        session_factory=factory,
        session_store=SessionStore(tmp_path / "sessions"),
        device_query=lambda: [],
    )
    app = _app(tmp_path, services)
    warning = f"! {source} stopped"
    async with app.run_test(size=(150, 45)) as pilot:
        await pilot.pause()
        await pilot.press("space")
        await _until(pilot, lambda: services.recording and app.activity_status is None)
        rig = rigs[0]
        if source == "mic":
            rig.recorder.on_block(MicCaptureError("pw-record exited unexpectedly with status 1"))
        else:
            rig.system.on_block(
                SystemAudioCaptureError("pw-record exited unexpectedly with status 1")
            )
        await _until(pilot, lambda: warning in _speaker_bar(app), "no stopped warning shown")

        for press in ("space", key, key):
            await pilot.press(press)
            await _until(pilot, lambda: app.activity_status is None)
        assert rig.session.paused
        assert rig.session.source_states[source] == "off"
        await pilot.pause(0.2)
        assert warning not in _speaker_bar(app)

        await pilot.press("space")
        await _until(pilot, lambda: app.activity_status is None and not rig.session.paused)
        await pilot.pause(0.2)
        assert warning not in _speaker_bar(app)
        rig.session.stop()
