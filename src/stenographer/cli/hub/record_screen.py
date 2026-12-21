# SPDX-License-Identifier: GPL-3.0-or-later
"""The Record screen: REC panel, spectrum meters, speaker bar and transcript."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import TYPE_CHECKING, ClassVar

from rich.console import Group
from rich.table import Table
from rich.text import Text
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from stenographer.cli.hub.choice_dialog import ChoiceDialog
from stenographer.cli.hub.hub_screen import HubScreen
from stenographer.cli.hub.rename_dialog import RenameDialog
from stenographer.cli.hub.widgets.button import HubButton
from stenographer.cli.hub.widgets.clock import Clock
from stenographer.cli.hub.widgets.frame import Frame
from stenographer.cli.hub.widgets.key_hints import KeyHints
from stenographer.cli.hub.widgets.speaker_bar import SpeakerBar
from stenographer.cli.hub.widgets.spectrum_meter import SpectrumMeter
from stenographer.cli.hub.widgets.status_token import StatusToken
from stenographer.cli.hub.widgets.tier import tier_for
from stenographer.cli.hub.widgets.transcript_line import TranscriptRows
from stenographer.cli.hub.widgets.update_changed import update_changed
from stenographer.cli.shared.speaker_colors import speaker_colors
from stenographer.cli.shared.transcript_scroll import TranscriptScroll
from stenographer.lib.live.transcript_line import transcript_order
from stenographer.lib.logging.pipeline import fmt_event, log_failure
from stenographer.lib.sessions.reader import session_started_at

if TYPE_CHECKING:
    from collections.abc import Callable

    import numpy as np
    from textual.app import ComposeResult

log = logging.getLogger(__name__)

_IDLE_TEXT = "not recording"
_SYSTEM_DEVICE = "default output"
_STATE_TOKENS = {
    "idle": ("○", "READY", "dim"),
    "recording": ("●", "REC", "danger"),
    "paused": ("Ⅱ", "PAUSED", "warn"),
    "saved": ("■", "SAVED", "ok"),
    "failed": ("!", "SAVE FAILED", "danger"),
}
_RECORD_HINTS = (("m", "mic"), ("s", "system"), ("v", "view"))
_CLOCK_COLORS = {"record": "#ff875f", "saved": "#6ee69a"}
# Status-line button widths (primary, secondary) for the widest label; narrow labels are short.
_LINE_BUTTONS = {False: (22, 16), True: (16, 16)}
# The speaker count and each talk time have a fixed slot, so nothing beside them moves.
_SPEAKER_COUNT_SLOT = 3
_TALK_TIME_SLOT = 5


def recording_token(session, *, updating: bool = False) -> tuple[str, str, str]:
    """Use the same capture status on Record and in the top bar of every screen."""
    if session is not None and session.paused:
        return _STATE_TOKENS["paused"]
    states = getattr(session, "source_states", None)
    if states and "on" not in states.values():
        if updating:
            return "…", "PENDING", "dim"
        return "\N{MULTIPLICATION SIGN}", "NO INPUT", "danger"
    if getattr(session, "failed_sources", ()):
        return "!", "PARTIAL", "warn"
    return _STATE_TOKENS["recording"]


class RecordScreen(HubScreen):
    """Record, pause, stop and save; watch the meters and the transcript; rename speakers."""

    SCREEN_TITLE = "Record"
    STARTING = "Starting recording..."
    BINDINGS: ClassVar[list[Binding | tuple[str, str, str]]] = [
        Binding("space", "record_toggle", "Record, pause or resume"),
        Binding("enter", "stop", "Stop and save"),
        ("o", "open_library", "Open the saved session in Library"),
        ("d", "choose_device", "Input device for the next recording"),
        ("m", "toggle_mic", "Microphone on or off"),
        ("s", "toggle_system", "System audio on or off"),
        ("v", "toggle_view", "Mixed or split transcript"),
        ("r", "rename_speaker", "Rename a speaker"),
        ("up", "scroll_line(-1)", "Scroll transcript up one line"),
        ("down", "scroll_line(1)", "Scroll transcript down one line"),
        ("pageup", "scroll_page(-1)", "Scroll transcript up one page"),
        ("pagedown", "scroll_page(1)", "Scroll transcript down one page"),
        ("home", "scroll_home", "Scroll to transcript start"),
        ("end", "scroll_end", "Scroll to latest transcript line"),
    ]
    DEFAULT_CSS = """
    RecordScreen #section-content {
        height: auto;
        padding: 1 2;
        border: round #3a4150;
        display: none;
    }
    RecordScreen #record-body { height: 1fr; }
    RecordScreen #record-top { height: 14; }
    RecordScreen #rec-panel {
        width: 1fr;
        min-width: 28;
        height: 13;
        margin-right: 1;
    }
    RecordScreen #rec-info { height: 1fr; color: #8b93a1; }
    RecordScreen #rec-clock-line { display: none; }
    RecordScreen #rec-panel HubButton { margin-top: 0; }
    RecordScreen #meters { width: auto; }
    RecordScreen #mic-column { width: 43; margin-right: 1; }
    RecordScreen #system-column { width: 43; }
    RecordScreen #device-button { margin-left: 1; }
    RecordScreen #transcript-frame { height: 1fr; }
    RecordScreen #transcript-head { height: 1; }
    RecordScreen #transcript-title {
        width: 1fr;
        text-style: bold;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    RecordScreen #transcript { height: 1fr; }
    RecordScreen #transcript-hints { height: 1; }

    /* Short and line forms: the REC panel is one status line above the meters. */
    RecordScreen.-form-short #record-top, RecordScreen.-form-line #record-top {
        layout: vertical;
        height: auto;
    }
    RecordScreen.-form-short #rec-panel, RecordScreen.-form-line #rec-panel {
        layout: horizontal;
        width: 1fr;
        min-width: 0;
        height: 1;
        margin: 0;
        padding: 0;
        border: none;
    }
    RecordScreen.-form-short #rec-state, RecordScreen.-form-line #rec-state { width: 14; }
    RecordScreen.-form-short #rec-clock, RecordScreen.-form-line #rec-clock { display: none; }
    RecordScreen.-form-short #rec-clock-line, RecordScreen.-form-line #rec-clock-line {
        display: block;
        width: 10;
    }
    RecordScreen.-narrow #rec-clock-line { width: 9; }
    RecordScreen.-form-short #rec-info, RecordScreen.-form-line #rec-info {
        width: 1fr;
        height: 1;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    RecordScreen.-narrow #rec-info { display: none; }
    RecordScreen.-form-short #device-button, RecordScreen.-form-line #device-button {
        display: none;
    }

    /* Short form: two short spectra side by side. */
    RecordScreen.-form-short #meters { width: 1fr; height: 6; }
    RecordScreen.-form-short #mic-column, RecordScreen.-form-short #system-column {
        width: 1fr;
        height: 6;
    }
    RecordScreen.-form-short #mic-column { margin-right: 0; }
    RecordScreen.-form-short #meters SpectrumMeter { width: 1fr; height: 6; }

    /* Line form: one level line per source. */
    RecordScreen.-form-line #meters { layout: vertical; width: 1fr; height: 2; }
    RecordScreen.-form-line #mic-column, RecordScreen.-form-line #system-column {
        width: 1fr;
        height: 1;
        margin: 0;
    }
    RecordScreen.-form-line #meters SpectrumMeter {
        width: 1fr;
        height: 1;
        padding: 0;
        border: none;
    }
    RecordScreen.-narrow #rename-button, RecordScreen.-form-line #transcript-hints {
        display: none;
    }
    """

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.split = False
        self.meters: dict[str, SpectrumMeter] = {}
        self._state_shown: str | None = None
        self._metered = None
        self._remove_listener: Callable[[], None] | None = None
        self._meter_states: dict[str, tuple[str, str]] = {}
        self._session_devices: dict[str, str] = {}
        self._saved_at: dict[str, datetime] = {}
        self._saved_lines: tuple[str, tuple] | None = None
        self._transcript_key: object = None
        self._transcript_data_key: object = None
        self._transcript_data_value: tuple[tuple, tuple] = ((), ())
        self._rows = TranscriptRows()

    def compose_body(self) -> ComposeResult:
        floor = self.app.current_config().feedback.spectrum_floor_dbfs
        self.meters = {
            "mic": SpectrumMeter("mic", "Default input", floor_dbfs=floor, id="mic-meter"),
            "system": SpectrumMeter("system", _SYSTEM_DEVICE, floor_dbfs=floor, id="system-meter"),
        }
        yield Static("", id="section-content", markup=False)
        with Vertical(id="record-body"):
            with Horizontal(id="record-top"):
                with Frame(id="rec-panel", variant="record"):
                    yield Static("", id="rec-state", markup=False)
                    yield Clock(id="rec-clock")
                    yield Static("", id="rec-clock-line", markup=False)
                    yield Static("", id="rec-info", markup=False)
                    yield HubButton(
                        "● Record",
                        key="space",
                        action="record_toggle",
                        tone="record",
                        tight=True,
                        id="rec-primary",
                    )
                    yield HubButton(
                        "", key="space", action="record_toggle", tight=True, id="rec-secondary"
                    )
                with Horizontal(id="meters"):
                    with Vertical(id="mic-column"):
                        yield self.meters["mic"]
                        yield HubButton(
                            "change device…", key="d", action="choose_device", id="device-button"
                        )
                    with Vertical(id="system-column"):
                        yield self.meters["system"]
            with Frame(id="transcript-frame", variant="fill"):
                with Horizontal(id="transcript-head"):
                    yield Static("", id="transcript-title", markup=False)
                    yield HubButton("Rename…", key="r", action="rename_speaker", id="rename-button")
                    yield HubButton("", key="v", action="toggle_view", id="view-button")
                yield SpeakerBar(id="speaker-bar")
                yield TranscriptScroll(id="transcript", can_focus=False)
                yield KeyHints(footer=False, id="transcript-hints")

    @property
    def form(self) -> str:
        """Return ``full``, ``short`` or ``line``: the top of Record by width and height."""
        width, height = self.app.size
        if width >= 120 and height >= 28:
            return "full"
        return "short" if width >= 80 and height >= 20 else "line"

    def apply_size(self) -> None:
        super().apply_size()
        form = self.form
        for name in ("full", "short", "line"):
            self.set_class(name == form, f"-form-{name}")

    # State

    @property
    def session(self):
        services = self.app.services
        return getattr(services, "session", None) if services.recording else None

    @property
    def saved_session(self):
        services = self.app.services
        failed = self._failed_stops()
        return failed[-1][0] if failed else getattr(services, "last_saved", None)

    def record_state(self) -> str:
        services = self.app.services
        if services.recording:
            session = getattr(services, "session", None)
            return "paused" if session is not None and session.paused else "recording"
        if self._failed_stops():
            return "failed"
        return "saved" if self.saved_session is not None else "idle"

    def _failed_stops(self) -> list:
        return getattr(self.app.services, "failed_stops", [])

    def _stopping(self, session) -> bool:
        return any(item is session for item in getattr(self.app.services, "stopping_sessions", ()))

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        state = self.record_state()
        if action == "stop":
            return state in {"recording", "paused"}
        if action == "choose_device":
            return state in {"idle", "saved", "failed"}
        if action == "open_library":
            return state in {"saved", "failed"}
        return True

    # Drawing

    def refresh_body(self) -> None:
        app = self.app
        state = self.record_state()
        if state != self._state_shown:
            self._state_shown = state
            self.refresh_bindings()
        activity = self.query_one("#section-content", Static)
        update_changed(activity, app.activity_status or "")
        activity.display = app.activity_status is not None
        self.query_one("#record-body").display = app.activity_status is None

        live = self.session
        self._attach_meters(live)
        shown = live if live is not None else self.saved_session if state != "idle" else None
        lines, speakers = self._transcript_data(shown)
        self._draw_rec_panel(state, shown)
        self._draw_meters(live)
        self._draw_transcript(state, shown, lines, speakers)
        self.query_one("#speaker-bar", SpeakerBar).set_items(
            self._speaker_items(shown, lines, speakers),
            speakers=len(speakers),
            max_rows=self._speaker_rows_allowed(),
        )
        self.query_one("#rename-button", HubButton).disabled = (
            state == "failed" or self._rename_busy(shown)
        )

    def footer_hints(self) -> tuple[tuple[str, str], ...]:
        state = self.record_state()
        if state in {"recording", "paused"}:
            space = "resume" if state == "paused" else "pause"
            items = (("enter", "stop & save"), ("space", space), *_RECORD_HINTS, ("r", "rename"))
        elif state == "saved":
            items = (
                ("space", "record again"),
                ("o", "open in Library"),
                ("d", "device"),
                *_RECORD_HINTS,
                ("r", "rename"),
            )
        elif state == "failed":
            items = (
                ("space", "record again"),
                ("o", "open in Library"),
                ("d", "device"),
                *_RECORD_HINTS,
            )
        else:
            items = (("space", "record"), ("d", "device"), *_RECORD_HINTS)
        return items

    def _draw_rec_panel(self, state: str, session) -> None:
        tier = self.tier
        token = recording_token(session) if state == "recording" else _STATE_TOKENS[state]
        update_changed(self.query_one("#rec-state", Static), StatusToken.text(*token))
        seconds = session.elapsed_seconds if session is not None else 0
        tone = "saved" if state == "saved" else "record"
        clock = self.query_one("#rec-clock", Clock)
        clock.set_seconds(seconds)
        clock.set_tone(tone)
        update_changed(
            self.query_one("#rec-clock-line", Static),
            Text(Clock.format(seconds), style=f"bold {_CLOCK_COLORS[tone]}"),
        )
        info = self._rec_info(state, session, self.form != "full")
        update_changed(self.query_one("#rec-info", Static), info)

        primary = self.query_one("#rec-primary", HubButton)
        secondary = self.query_one("#rec-secondary", HubButton)
        full = self.form == "full"
        narrow = tier == "narrow"
        if state in {"recording", "paused"}:
            self._set_button(primary, "enter", "■ Stop" if narrow else "■ Stop & save", "stop")
            resume = state == "paused"
            self._set_button(
                secondary, "space", "▶ Resume" if resume else "Ⅱ Pause", "record_toggle"
            )
        elif state in {"saved", "failed"}:
            again = "● Record" if narrow else "● Record again"
            self._set_button(primary, "space", again, "record_toggle")
            label = "Open in Library" if full else "Open"
            self._set_button(secondary, "o", label, "open_library")
        else:
            self._set_button(primary, "space", "● Record", "record_toggle")
            if not full:
                self._set_button(secondary, "d", "device…", "choose_device")
        secondary.display = state != "idle" or not full
        self.query_one("#device-button").visible = state in {"idle", "saved", "failed"}
        self._size_buttons(primary, secondary, None if full else _LINE_BUTTONS[narrow])

    @staticmethod
    def _size_buttons(primary: HubButton, secondary: HubButton, widths) -> None:
        """Give each status-line button the width of its widest label; the panel uses auto.

        Inline styles: the app rules of HubButton outrank the default CSS of this screen.
        """
        if widths is None:
            sizes, margins = ("auto", "auto"), ((0, 0, 0, 2), (0, 0, 0, 2))
        else:
            sizes, margins = widths, ((0, 0, 0, 1), (0, 0, 0, 2))
        for button, size, margin in zip((primary, secondary), sizes, margins, strict=True):
            if str(button.styles.width) != str(size):
                button.styles.width = size
                button.styles.margin = margin
                button.styles.content_align_horizontal = "left"

    def _rec_info(self, state: str, session, compact: bool) -> str:
        """Return the info rows of the REC panel, or the one note of the status line."""
        if state == "idle":
            return f"mic · {self.mic_device()}"
        if state == "saved":
            session_id = session.path.name
            saved_at = self._saved_at.get(session_id)
            if compact:
                return f"saved {saved_at:%H:%M}" if saved_at else ""
            return f"saved {saved_at:%H:%M}\n{session_id}" if saved_at else session_id
        if state == "failed":
            failures = tuple(reversed(self._failed_stops()))
            if compact:
                return str(failures[0][1]).splitlines()[0] if failures else ""
            return "\n".join(f"{error}\n{failed.path.name}" for failed, error in failures)
        started = session_started_at(session.path.name) if session is not None else None
        return f"started {started.astimezone():%H:%M}" if started else "started"

    @staticmethod
    def _set_button(button: HubButton, key: str, label: str, action: str) -> None:
        if (button.key, button.action_name, str(button.label)) == (
            key,
            action,
            str(HubButton.label_text(label, key)),
        ):
            return
        button.key = key
        button.action_name = action
        button.set_label(label)

    def _draw_meters(self, session) -> None:
        services = self.app.services
        sources = getattr(services, "next_sources", {"mic": True, "system": True})
        speech = getattr(session, "speech_detected", {}) if session is not None else {}
        for source, meter in self.meters.items():
            if session is not None:
                current = session.source_states.get(source, "off")
                wanted = {"on": ("on", ""), "paused": ("idle", "paused")}.get(current, ("off", ""))
            else:
                wanted = ("idle", _IDLE_TEXT) if sources.get(source) else ("off", "")
            if self._meter_states.get(source) != wanted:
                self._meter_states[source] = wanted
                meter.set_state(wanted[0], idle_text=wanted[1])
            heard = bool(speech.get(source, False))
            if meter.model.speech != heard:
                meter.set_speech(heard)
        device = self._session_devices.get(session.path.name) if session is not None else None
        device = device or self.mic_device()
        if self.meters["mic"].model.device != device:
            self.meters["mic"].set_device(device)

    def _draw_transcript(self, state: str, session, lines: tuple, speakers: tuple) -> None:
        count = len(speakers)
        title = (
            f"transcript · {count:>{_SPEAKER_COUNT_SLOT}} {'speaker' if count == 1 else 'speakers'}"
        )
        if state == "saved" and self._stopping(session):
            title += " · saving…"
        update_changed(self.query_one("#transcript-title", Static), title)
        view = "▶ mixed  split" if not self.split else "mixed  ▶ split"
        self._set_button(self.query_one("#view-button", HubButton), "v", view, "toggle_view")
        follow = ("End", "follow") if state in {"recording", "paused"} else ("Home/End", "top/end")
        self.query_one("#transcript-hints", KeyHints).set_hints(
            ("↑↓", "line"), ("PgUp/Dn", "page"), follow
        )

        marker = self._marker(session, lines) if state == "saved" else None
        key = (lines, speakers, self.split, marker)
        if key == self._transcript_key:
            return
        self._transcript_key = key
        layout = "split" if self.split else "mixed"
        rows: list = []
        if self.split:
            header = Table.grid(padding=(0, 1), expand=True)
            header.add_column(width=8)
            header.add_column(ratio=1)
            header.add_column(ratio=1)
            header.add_row(
                "",
                Text("MIC", style="bold #5fd7ff"),
                Text("SYSTEM", style="bold #ffaf5f"),
            )
            rows.append(header)
        rows.extend(self._rows.rows(lines, speaker_colors(lines), layout=layout))
        if marker is not None:
            rows.append(Text(f"── {marker} ──", style="#6ee69a", no_wrap=True))
        self.query_one("#transcript", TranscriptScroll).update_content(Group(*rows))

    def _transcript_data(self, session) -> tuple[tuple, tuple]:
        """Return the sorted lines and speaker rows; compute them again only on a change."""
        key = self._source_lines(session)
        if self._transcript_data_key != key:
            self._transcript_data_key = key
            lines = self._lines(session)
            self._transcript_data_value = (lines, self._speaker_rows(lines))
        return self._transcript_data_value

    def _source_lines(self, session) -> tuple:
        if session is None:
            return ()
        if self._saved_lines is not None and self._saved_lines[0] == session.path.name:
            return tuple(self._saved_lines[1])
        return tuple(session.lines)

    def _lines(self, session) -> tuple:
        return tuple(sorted(self._source_lines(session), key=transcript_order))

    @staticmethod
    def _speaker_rows(lines: tuple) -> tuple[tuple[str, str, float], ...]:
        """Return ``(speaker_id, label, talk seconds)`` in first-line order."""
        labels: dict[str, str] = {}
        seconds: dict[str, float] = {}
        for line in lines:
            labels[line.speaker_id] = line.label
            seconds[line.speaker_id] = seconds.get(line.speaker_id, 0.0) + max(
                0.0, line.end - line.start
            )
        return tuple(
            (speaker_id, label, seconds[speaker_id]) for speaker_id, label in labels.items()
        )

    @staticmethod
    def _marker(session, lines: tuple) -> str:
        parts = [f"saved · {len(lines)} {'phrase' if len(lines) == 1 else 'phrases'}"]
        for name in ("mic.flac", "system.flac"):
            try:
                size = (session.path / name).stat().st_size
            except OSError:
                continue
            megabytes = size / 1024**2
            parts.append(
                f"{name} {megabytes:.1f} MB" if megabytes < 10 else f"{name} {megabytes:.0f} MB"
            )
        return " · ".join(parts)

    def _speaker_items(self, session, lines: tuple, speakers: tuple) -> tuple[Text, ...]:
        """Return one ``label time`` item per speaker, then the warnings of the session."""
        items: list[Text] = []
        colors = speaker_colors(lines)
        for speaker_id, label, seconds in speakers:
            color = colors[speaker_id]
            item = Text()
            item.append(label, style=f"bold {color}")
            item.append(f" {Clock.talk_time(seconds):>{_TALK_TIME_SLOT}}")
            items.append(item)
        if not items:
            items.append(Text("no speakers yet", style="#8b93a1"))
        for source, reason in getattr(session, "capture_errors", {}).items():
            items.append(Text(f"! {source} stopped: {reason}", style="#ffaf5f"))
        silent = getattr(session, "silent_sources", ()) if session is not None else ()
        for source in silent:
            items.append(Text(f"! {source} no audio", style="#ffaf5f"))
        notice = getattr(session, "speaker_notice", None) if session is not None else None
        if notice:
            items.append(Text(f"! {notice}", style="#ffaf5f"))
        failed = getattr(session, "failed_phrase_count", 0) if session is not None else 0
        if failed:
            noun = "phrase" if failed == 1 else "phrases"
            items.append(Text(f"! {failed} {noun} failed", style="#ffaf5f"))
        unsaved = getattr(session, "audio_failed_sources", ()) if session is not None else ()
        if unsaved:
            items.append(Text(f"! {', '.join(unsaved)} audio not saved", style="#ffaf5f"))
        if self._rename_busy(session):
            items.append(Text("rename busy", style="#8b93a1"))
        return tuple(items)

    def _speaker_rows_allowed(self) -> int:
        """Return the rows of the speaker row: one in a short or narrow terminal, else two."""
        width, height = self.app.size
        return 1 if height < 28 or tier_for(width) == "narrow" else 2

    def _rename_busy(self, session) -> bool:
        saved = self.record_state() == "saved" and session is not None
        return saved and self.app.is_busy(session.path.name)

    def mic_device(self) -> str:
        label = getattr(self.app.services, "next_device_label", None)
        if label:
            return label
        device = self.app.current_config().audio.input_device
        return str(device) if device else "Default input"

    # Meters

    def _attach_meters(self, session) -> None:
        if session is self._metered:
            return
        self._detach_meters()
        self._metered = session
        if session is None:
            return
        floor = self.app.current_config().feedback.spectrum_floor_dbfs
        for meter in self.meters.values():
            meter.model.set_floor(floor)
        self._session_devices[session.path.name] = self.mic_device()
        add_listener = getattr(session, "add_block_listener", None)
        if add_listener is not None:
            self._remove_listener = add_listener(self._on_block)

    def _detach_meters(self) -> None:
        remove, self._remove_listener = self._remove_listener, None
        self._metered = None
        if remove is not None:
            remove()

    def _on_block(self, source: str, samples: np.ndarray) -> None:
        meter = self.meters.get(source)
        if meter is not None:
            meter.feed(samples)

    # Actions

    def action_record_toggle(self) -> None:
        app = self.app
        if app.activity_status is not None:
            return
        if app.services.recording:
            session = getattr(app.services, "session", None)
            if session is None:
                return
            action = session.resume if session.paused else session.pause
            status = "Resuming recording..." if session.paused else "Pausing recording..."
            self._run_live_action(action, status=status, name="toggle-recording")
            return
        if app.config_editor.read_only:
            app.notify("Fix the invalid configuration before recording.", severity="error")
            return
        app.activity_status = self.STARTING
        app.refresh_view()
        app.run_worker(self.start_recording(), name="start-recording", group="hub-work")

    async def start_recording(self) -> None:
        app = self.app
        try:
            await asyncio.to_thread(app.services.start_recording)
        except Exception as exc:
            log_failure(log, logging.ERROR, "hub: recording_start_failed", exc, safe=True)
            app.notify(f"Could not start recording: {exc}", severity="error")
        else:
            log.info(fmt_event("hub", "recording_started"))
        app.activity_status = None
        app.refresh_view()

    def action_stop(self) -> None:
        app = self.app
        begin_stop = getattr(app.services, "begin_stop", None)
        if app.activity_status is not None or begin_stop is None:
            return
        session = begin_stop()
        if session is None:
            return
        self._detach_meters()
        session_id = session.path.name
        owner = f"stop-{session_id}"
        app.try_acquire_session(session_id, owner)
        self._saved_at[session_id] = datetime.now()
        self._saved_lines = None
        log.info(fmt_event("hub", "recording_stopping"))
        app.run_worker(self._finish_stop(session, owner), name=owner, group="record-stop")
        app.refresh_view()

    async def _finish_stop(self, session, owner: str) -> None:
        app = self.app
        try:
            await asyncio.to_thread(app.services.finish_stop, session)
        except Exception as exc:
            log_failure(log, logging.ERROR, "hub: recording_stop_failed", exc, safe=True)
            app.notify(f"Could not save the recording: {exc}", severity="error")
        else:
            log.info(fmt_event("hub", "recording_saved"))
        finally:
            app.release_session(session.path.name, owner)
            self._transcript_key = None
            app.refresh_view()

    def action_open_library(self) -> None:
        session = self.saved_session
        if session is not None and not self.app.services.recording:
            self.app.show_library(session.path.name)
            if self._failed_stops():
                self.app.services.show_next_failed_stop()

    def action_choose_device(self) -> None:
        if self.app.services.recording or self.app.activity_status is not None:
            return
        self.app.run_worker(self._open_device_dialog(), name="device-list", group="device-list")

    async def _open_device_dialog(self) -> None:
        app = self.app
        services = app.services
        devices = await asyncio.to_thread(services.input_devices)
        setting = app.current_config().audio.input_device
        choices: tuple[tuple[str | None, str | None], ...] = ((None, None), *devices)
        current = services.next_device
        # A chosen device that is gone stays selected, so Enter cannot replace it by accident.
        unavailable = None
        if current is not None and all(value != current for value, _ in devices):
            unavailable = len(choices)
            label = f"{services.next_device_label or current} · unavailable"
            choices = (*choices, (current, label))
        selected = next((index for index, (value, _) in enumerate(choices) if value == current), 0)
        labels = tuple(
            label or f"Settings default · {setting or 'Default input'}" for _, label in choices
        )
        dialog = ChoiceDialog(
            "Input device", labels, selected, label="Use device", unavailable=unavailable
        )
        app.push_screen(
            dialog, lambda index: self._choose_device(choices[index] if index is not None else None)
        )

    def _choose_device(self, choice: tuple[str | None, str | None] | None) -> None:
        if choice is None:
            return
        self.app.services.choose_device(*choice)
        log.info(fmt_event("hub", "device_chosen", setting=choice[0] is None))
        self.app.refresh_view()

    def action_toggle_mic(self) -> None:
        self._toggle_source("mic", "Toggling microphone...")

    def action_toggle_system(self) -> None:
        self._toggle_source("system", "Toggling system audio...")

    def _toggle_source(self, source: str, status: str) -> None:
        services = self.app.services
        session = self.session
        if session is not None:
            self._run_live_action(
                lambda: session.toggle(source), status=status, name=f"toggle-{source}"
            )
        elif not services.recording and hasattr(services, "toggle_next_source"):
            services.toggle_next_source(source)
            self.app.refresh_view()

    def _run_live_action(self, action: Callable[[], None], *, status: str, name: str) -> None:
        app = self.app
        if app.activity_status is not None:
            return
        app.activity_status = status
        app.refresh_view()
        app.run_worker(self._perform_live_action(action, name), name=name, group="hub-work")

    async def _perform_live_action(self, action: Callable[[], None], name: str) -> None:
        app = self.app
        try:
            await asyncio.to_thread(action)
        except Exception as exc:
            log_failure(log, logging.ERROR, "hub: live_action_failed", exc, safe=True, action=name)
            app.notify(f"Could not update the live session: {exc}", severity="error")
        app.activity_status = None
        app.refresh_view()

    def action_scroll_line(self, offset: int) -> None:
        self._transcript().scroll_line(offset)

    def action_toggle_view(self) -> None:
        self.split = not self.split
        log.info(fmt_event("hub", "live_view_toggled", view="split" if self.split else "mixed"))
        self.app.refresh_view()

    # Rename

    def action_rename_speaker(self) -> None:
        app = self.app
        live = self.session
        if live is not None:
            speakers = live.speakers
            if not speakers:
                app.notify("No speakers are available to rename.")
                return
            colors = speaker_colors(self._transcript_data(live)[0])
            app.push_screen(
                RenameDialog(speakers, colors), lambda result: self._rename_live(live, result)
            )
            return
        saved = self.saved_session
        if saved is None or self.record_state() != "saved":
            return
        session_id = saved.path.name
        if app.is_busy(session_id):
            app.notify("session busy")
            return
        lines = self._lines(saved)
        speakers = tuple(
            (speaker_id, label) for speaker_id, label, _seconds in self._speaker_rows(lines)
        )
        if not speakers:
            app.notify("No speakers are available to rename.")
            return
        app.push_screen(
            RenameDialog(speakers, speaker_colors(lines)),
            lambda result: self._rename_saved(session_id, result),
        )

    def _rename_live(self, session, value: tuple[str, str] | None) -> None:
        if value is None:
            return
        speaker_id, name = value
        try:
            session.rename(speaker_id, name)
        except (OSError, ValueError, RuntimeError) as exc:
            self.app.notify(str(exc))
            return
        self.app.refresh_view()

    def refresh_saved(self) -> None:
        session = self.saved_session
        if session is not None and not self._stopping(session):
            self.app.run_worker(
                self._read_saved(session.path.name), group="record-saved", exclusive=True
            )

    async def _read_saved(self, session_id: str) -> None:
        try:
            detail = await asyncio.to_thread(self.app.services.session_store.read, session_id)
        except (OSError, ValueError, RuntimeError) as exc:
            log_failure(log, logging.ERROR, "hub: session_detail_failed", exc, safe=True)
            self.app.notify("Could not read the saved session.", severity="error")
        else:
            saved = self.saved_session
            if saved is not None and saved.path.name == session_id:
                self._saved_lines = (session_id, detail.lines)
                self.app.refresh_view()

    def _rename_saved(self, session_id: str, value: tuple[str, str] | None) -> None:
        if value is None:
            return
        self.app.run_worker(self._write_rename(session_id, *value), name=f"rename-{session_id}")

    async def _write_rename(self, session_id: str, speaker_id: str, name: str) -> None:
        app = self.app
        owner = f"rename-{session_id}"
        if not app.try_acquire_session(session_id, owner):
            app.notify("session busy")
            return
        store = app.services.session_store
        try:
            await asyncio.to_thread(store.rename_speaker, session_id, speaker_id, name)
        except (OSError, ValueError, RuntimeError) as exc:
            log_failure(log, logging.ERROR, "hub: speaker_rename_failed", exc, safe=True)
            app.notify(f"Could not rename the speaker: {exc}", severity="error")
        else:
            self.refresh_saved()
            log.info(fmt_event("hub", "speaker_renamed", session_id=session_id))
        finally:
            app.release_session(session_id, owner)
            app.refresh_view()
