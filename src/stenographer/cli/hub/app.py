# SPDX-License-Identifier: GPL-3.0-or-later
"""Textual shell for the stenographer hub: three screens, top bar, help and quit."""

from __future__ import annotations

import asyncio
import logging
import pathlib
import threading
from collections.abc import Awaitable, Callable, Coroutine
from typing import ClassVar

from textual.app import App
from textual.binding import Binding
from textual.worker import Worker

from stenographer.cli.hub.checks_tab import ChecksTab
from stenographer.cli.hub.config_dialog import ConfigPrompt
from stenographer.cli.hub.config_view import ConfigEditor
from stenographer.cli.hub.dialogs import QuitConfirm
from stenographer.cli.hub.dictation_restart import (
    RESTART_GROUP,
    DictationRestart,
    service_settings_differ,
)
from stenographer.cli.hub.doctor_view import (
    DoctorReport,
    ModelEntry,
    build_report,
    default_model_download,
    default_model_status,
)
from stenographer.cli.hub.engine_sampler import EngineSampler
from stenographer.cli.hub.hub_screen import HubScreen
from stenographer.cli.hub.library_screen import LibraryScreen
from stenographer.cli.hub.record_screen import RecordScreen, recording_token
from stenographer.cli.hub.settings_screen import SettingsScreen
from stenographer.cli.hub.setup_test import test_step as test_setup_step
from stenographer.cli.hub.widgets.button import HubButton
from stenographer.cli.hub.widgets.clock import Clock
from stenographer.cli.hub.widgets.help_overlay import HelpOverlay
from stenographer.cli.hub.widgets.top_bar import TopBar
from stenographer.cli.shared.no_background_css import NO_BACKGROUND_CSS
from stenographer.cli.shared.terminal import custom_config_selected
from stenographer.lib.config.errors import ConfigError, ConfigPersistenceError
from stenographer.lib.config.models import Config
from stenographer.lib.logging.pipeline import fmt_event, log_failure

log = logging.getLogger(__name__)


class HubApp(App[None]):
    """Show Record, Library and Settings while shared work continues in the services."""

    ENABLE_COMMAND_PALETTE = False
    BINDINGS: ClassVar[list[Binding | tuple[str, str, str]]] = [
        ("1", "show_screen('record')", "Record screen"),
        ("2", "show_screen('library')", "Library screen"),
        ("3", "show_screen('settings')", "Settings screen"),
        Binding("question_mark", "help", "Help for this screen", key_display="?"),
        ("q", "request_quit", "Quit"),
        ("ctrl+c", "request_quit", "Quit"),
        # Also replaces the binding of Textual, which closes the hub without a question.
        ("ctrl+q", "request_quit", "Quit"),
    ]
    CSS = (
        NO_BACKGROUND_CSS
        + HubButton.APP_CSS
        + """
    #screen-body {
        width: 1fr;
        height: 1fr;
        padding: 0 1;
    }
    #transcript-scroll-content {
        width: 1fr;
        height: auto;
    }
    """
    )

    def __init__(
        self,
        services,
        *,
        config_editor: ConfigEditor,
        setup_test: Callable[[str, Config], str] | None = None,
        model_download: Callable[[str], None] | None = None,
        model_status: Callable[[], tuple[ModelEntry, ...]] | None = None,
        doctor_probe: Callable[[Config], DoctorReport] | None = None,
        open_log: Callable[[pathlib.Path], bool] | None = None,
        copy_report: Callable[[str], None] | None = None,
        files_home: pathlib.Path | None = None,
        engine_sampler: EngineSampler | None = None,
        restart_wait: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        super().__init__(ansi_color=True)
        self.services = services
        self.config_editor = config_editor
        self.activity_status: str | None = None
        self.engine_sampler = engine_sampler or EngineSampler(services)
        self.dictation_restart = DictationRestart(self, restart_wait)
        self.restart_failures: list[str] = []
        self._busy: dict[str, str] = {}
        self._busy_lock = threading.Lock()
        if open_log is None:
            from stenographer.cli.hub.doctor_view import default_log_opener

            open_log = default_log_opener
        self.checks_tab = ChecksTab(
            doctor_probe=doctor_probe or build_report,
            setup_test=setup_test or self._default_setup_test,
            model_download=model_download or default_model_download,
            model_status=model_status or default_model_status,
            open_log=open_log,
            copy_report=copy_report,
            id="checks-tab",
        )
        self.record_screen = RecordScreen()
        self.library_screen = LibraryScreen(services, files_home=files_home)
        self.settings_screen = SettingsScreen(self.checks_tab)
        self.hub_screens: dict[str, HubScreen] = {
            "record": self.record_screen,
            "library": self.library_screen,
            "settings": self.settings_screen,
        }
        for name, screen in self.hub_screens.items():
            self.add_mode(name, lambda screen=screen: screen)

    @property
    def current_hub_screen(self) -> HubScreen | None:
        return self.hub_screens.get(self.current_mode)

    def on_mount(self) -> None:
        self.switch_mode("record")
        self.engine_sampler.sample()
        self.set_interval(0.1, self._refresh_live)
        self.set_interval(1.0, self._sample_engine)
        if self.config_editor.read_only:
            self.notify(
                "Invalid configuration. Open Settings to view the error and fix "
                f"{self.config_editor.path}.",
                severity="error",
            )
        self.library_screen.load_sessions()
        log.info(fmt_event("hub", "started"))

    def on_unmount(self) -> None:
        stop_playback = getattr(self.services, "stop_session_playback", None)
        if stop_playback is not None:
            try:
                stop_playback()
            except Exception as exc:
                log_failure(
                    log, logging.ERROR, "hub: session_playback_cleanup_failed", exc, safe=False
                )
        close_files = getattr(self.services, "close_files", None)
        if close_files is not None:
            try:
                close_files()
            except Exception as exc:
                log_failure(log, logging.ERROR, "hub: files_cleanup_failed", exc, safe=True)

    # Shell contracts (README §4.1a)

    def show_screen(self, name: str) -> None:
        """Show ``record``, ``library`` or ``settings``; guard unsaved settings."""
        if name == "settings":
            self._switch(name)
        else:
            self._guard_settings(lambda: self._switch(name))

    def show_library(self, session_id: str | None = None) -> None:
        """Show Library; select ``session_id``, reloading the list when needed."""

        def proceed() -> None:
            self._switch("library")
            if session_id is not None:
                self.library_screen.show_session(session_id)

        self._guard_settings(proceed)

    def open_setting(self, key: str) -> None:
        """Show Settings with the tab and row of a dotted key; unsaved changes stay."""
        self._switch("settings")
        self.settings_screen.open_setting(key)

    def try_acquire_session(self, session_id: str, owner: str) -> bool:
        """Mark a session busy for ``owner``; false when another owner holds it."""
        with self._busy_lock:
            holder = self._busy.get(session_id)
            if holder is not None and holder != owner:
                return False
            self._busy[session_id] = owner
            return True

    def release_session(self, session_id: str, owner: str) -> None:
        """Clear the busy mark only when ``owner`` holds it."""
        with self._busy_lock:
            if self._busy.get(session_id) == owner:
                del self._busy[session_id]

    def is_busy(self, session_id: str) -> bool:
        with self._busy_lock:
            return session_id in self._busy

    # Navigation

    def action_show_screen(self, name: str) -> None:
        self.show_screen(name)

    def _switch(self, name: str) -> None:
        if name == self.current_mode:
            self.refresh_view()
            return
        self.switch_mode(name)
        log.info(fmt_event("hub", "screen_changed", screen=name))
        if name == "library":
            self.library_screen.load_sessions()
        elif name == "record":
            self.record_screen.refresh_saved()

    def _guard_settings(self, proceed: Callable[[], None]) -> None:
        if not self.settings_screen.commit_input():
            return
        if self.current_mode != "settings" or not self.config_editor.dirty:
            proceed()
            return
        self._prompt_unsaved(proceed)

    def _prompt_unsaved(self, proceed: Callable[[], None]) -> None:
        self.push_screen(
            ConfigPrompt(
                "Save or discard unsaved configuration changes?",
                choices=(("Save", "save"), ("Discard", "discard"), ("Stay", "stay")),
            ),
            lambda choice: self._resolve_guard(choice, proceed),
        )

    def _resolve_guard(self, choice: str | None, proceed: Callable[[], None]) -> None:
        if choice in {None, "stay"}:
            return
        if choice == "save" and not self.save_config():
            return
        if choice == "discard":
            self.config_editor.discard()
        proceed()

    def action_help(self) -> None:
        screen = self.current_hub_screen
        if screen is None or isinstance(self.screen, HelpOverlay):
            return
        if self.screen is screen:
            self.push_screen(HelpOverlay(screen.SCREEN_TITLE, screen.active_bindings))
            return
        # A dialog: its bindings stop at the modal, so the overlay lists its own keys.
        dialog = self.screen
        title = getattr(dialog, "dialog_title", "") or "dialog"
        self.push_screen(HelpOverlay(title, dialog.active_bindings))

    # Drawing

    def refresh_view(self) -> None:
        """Redraw the current screen body, its top bar and its footer."""
        screen = self.current_hub_screen
        if screen is None or not self.is_running or not screen.ready or not screen.is_attached:
            return
        screen.refresh_body()
        screen.query_one(TopBar).show(
            self.current_mode, self._badges(), self.engine_sampler.snapshot()
        )
        screen.draw_hints()

    def _badges(self) -> dict:
        badges: dict = {}
        session = getattr(self.services, "session", None)
        # The session exists during warm-up, before either input starts.
        if self.services.recording and self.activity_status != RecordScreen.STARTING:
            glyph, _, tone = recording_token(session, updating=self.activity_status is not None)
            elapsed = session.elapsed_seconds if session is not None else 0
            badges["record"] = glyph, Clock.format(elapsed), tone
        count = self.library_screen.entry_count
        if count is not None:
            badges["library"] = count
        report = self.checks_tab.report
        if report is not None:
            warned, failed = report.warn_count, report.fail_count
            if failed:
                badges["settings"] = (f"{failed}F", "danger")
            elif warned:
                badges["settings"] = (f"{warned}W", "warn")
        return badges

    def _refresh_live(self) -> None:
        if self.current_mode == "record":
            self.refresh_view()

    def _sample_engine(self) -> None:
        self.engine_sampler.sample()
        self.refresh_view()

    # Shared state

    def current_config(self) -> Config:
        config = self.config_editor.config
        return config if config is not None else Config.defaults()

    def save_config(self) -> bool:
        editor = self.config_editor
        if editor.read_only:
            return False
        before = editor.saved
        try:
            result = editor.save()
        except (ConfigError, ConfigPersistenceError) as exc:
            self.notify(str(exc), severity="error")
            self.refresh_view()
            return False
        if result.changed:
            message = f"Saved {result.path}"
            if result.backup_path is not None:
                message += f"; backup: {result.backup_path}"
            self.config_saved(before, message)
        else:
            self.notify("Configuration is unchanged.")
        self.refresh_view()
        return True

    def config_saved(self, before: Config | None, message: str) -> None:
        """Use the saved settings in the hub and in the dictation service.

        ``before`` holds the settings of the file before the write, ``None`` when it was invalid.
        """
        after = self.current_config()
        update_config = getattr(self.services, "update_config", None)
        if update_config is not None:
            update_config(after)
        if not service_settings_differ(before, after):
            self.notify(message)
        elif custom_config_selected():
            self.notify(f"{message}. Restart dictation to use the new settings.")
        else:
            self.dictation_restart.request(message)

    def restart_failed(self, message: str) -> None:
        """Show why a restart failed; a quit that waits for it then keeps the hub open."""
        self.restart_failures.append(message)
        self.notify(message, severity="error")

    def _default_setup_test(self, step_id: str, config: Config) -> str:
        return test_setup_step(step_id, config, self.config_editor.path.parent)

    # Quit rules (README §4.1)

    def action_request_quit(self) -> None:
        if self.activity_status is None:
            self._ask_to_quit(self._failure_counts())

    def _failure_counts(self) -> tuple[int, int]:
        """Return how many recordings could not save and how many restarts failed."""
        return len(getattr(self.services, "failed_stops", ())), len(self.restart_failures)

    def _new_failure(self, before: tuple[int, int]) -> str | None:
        """Return why the hub stays open, from what failed since the user asked to quit."""
        stops, restarts = self._failure_counts()
        if stops > before[0]:
            return "A recording could not save, so the hub stays open."
        if restarts > before[1]:
            return f"{self.restart_failures[-1]} Quit again to close the hub."
        return None

    def _ask_to_quit(self, failures: tuple[int, int], confirmed_jobs: tuple | None = None) -> None:
        """Ask about unsaved changes and running work, one question at a time; then quit.

        ``failures`` are the counts from when the user asked to quit. ``confirmed_jobs`` are the
        file jobs that the user agreed to cancel, ``None`` before a question.
        """
        if not self.settings_screen.commit_input():
            return
        if self.config_editor.dirty:
            self._prompt_unsaved(lambda: self._ask_to_quit(failures, confirmed_jobs))
            return
        recording = self.services.recording
        work = []
        if recording:
            work.append(("recording", "Stop and save the recording."))
        if getattr(self.services, "stopping_sessions", ()):
            work.append(("saving", "Finish saving the stopped recordings."))
        files_running = self.library_screen.files_running
        if files_running and (work or self._has_unconfirmed_job(confirmed_jobs)):
            work.append(("files", "Cancel the running file job."))
        if not work:
            if self._restarts():
                self._start_quit(self._finish_work_and_quit(failures, confirmed_jobs))
            elif reason := self._new_failure(failures):
                self._quit_step_failed(reason)
            elif files_running:
                self._start_quit(self._cancel_files_and_quit(failures, confirmed_jobs))
            else:
                self.exit()
            return
        names = ",".join(name for name, _line in work)
        log.info(fmt_event("hub", "quit_prompted", work=names))
        lines = "\n".join(f"· {line}" for _name, line in work)
        self.push_screen(
            QuitConfirm(
                f"Quit and do this first?\n{lines}",
                confirm="Save and quit" if recording else "Quit",
                cancel="Keep recording" if recording else "Cancel",
                quit_keys=True,
            ),
            lambda confirmed: self._confirm_quit(names, failures, confirmed),
        )

    def _confirm_quit(self, work: str, failures: tuple[int, int], confirmed: bool | None) -> None:
        log.info(fmt_event("hub", "quit_confirmed", work=work, confirmed=bool(confirmed)))
        if confirmed:
            jobs = self.library_screen.active_jobs
            self._start_quit(self._finish_work_and_quit(failures, jobs))

    def _has_unconfirmed_job(self, confirmed_jobs: tuple | None) -> bool:
        """Return whether a file job runs, or starts, that the user did not agree to cancel."""
        library = self.library_screen
        return (
            confirmed_jobs is None
            or library.files_submitting > 0
            or any(job not in confirmed_jobs for job in library.active_jobs)
        )

    def _start_quit(self, work: Coroutine[None, None, None]) -> None:
        self._switch("record")
        self.run_worker(work, name="quit-work", group="hub-work")

    def _restarts(self) -> list[Worker]:
        """Return the worker that restarts the dictation service, if one runs."""
        return [worker for worker in self.workers if worker.group == RESTART_GROUP]

    def _show_quit_status(self, status: str) -> None:
        self.activity_status = status
        self.refresh_view()

    async def _finish_work_and_quit(
        self, failures: tuple[int, int], confirmed_jobs: tuple | None
    ) -> None:
        services = self.services
        if services.recording:
            self._show_quit_status("Saving recording...")
            try:
                await asyncio.to_thread(services.stop_recording)
            except Exception as exc:
                log_failure(log, logging.ERROR, "hub: recording_stop_failed", exc, safe=True)
                self._quit_step_failed(f"Could not save the recording: {exc}")
                return
        if getattr(services, "stopping_sessions", ()):
            self._show_quit_status("Saving recordings...")
            await asyncio.to_thread(services.wait_for_stops)
        if restarts := self._restarts():
            self._show_quit_status("Restarting dictation...")
            await self.workers.wait_for_complete(restarts)
        # A stop that failed after the question opened: Record must show it before the hub leaves.
        if reason := self._new_failure(failures):
            self._quit_step_failed(reason)
            return
        self.activity_status = None
        if self.screen is not self.current_hub_screen:
            # The user opened a dialog during the wait, and the quit keys do not act in one.
            self._quit_step_failed("The hub stays open for this dialog. Quit again to close it.")
            return
        # Settings and Library stay usable during the wait, so look again.
        self._ask_to_quit(failures, confirmed_jobs)

    async def _cancel_files_and_quit(
        self, failures: tuple[int, int], confirmed_jobs: tuple | None
    ) -> None:
        """Cancel the confirmed file jobs as the last step: the file service then takes no more."""
        self._show_quit_status("Canceling the file job...")
        try:
            await asyncio.to_thread(self.services.cancel_files)
        except Exception as exc:
            log_failure(log, logging.ERROR, "hub: files_cancel_failed", exc, safe=True)
            self._quit_step_failed(f"Could not cancel the file job: {exc}")
            return
        self.activity_status = None
        # This closes the hub, unless the user changed a setting during the cancel.
        self._ask_to_quit(failures, confirmed_jobs)

    def _quit_step_failed(self, message: str) -> None:
        self.notify(message, severity="error")
        self.activity_status = None
        self.refresh_view()
