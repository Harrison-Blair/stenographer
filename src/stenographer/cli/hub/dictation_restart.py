# SPDX-License-Identifier: GPL-3.0-or-later
"""The restart of the dictation service after a save that changes its settings."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from stenographer.lib.logging.pipeline import fmt_event, log_failure

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from stenographer.cli.hub.app import HubApp
    from stenographer.lib.config.models import Config

log = logging.getLogger(__name__)

# The worker group of the restarts: quit waits for it.
RESTART_GROUP = "dictation-restart"
# A restart reports success before the service checks its microphone and keys.
_SETTLE_SECONDS = 2.0
# A service that did not start is ``failed``, or ``activating`` while its next automatic try
# waits; one that somebody stopped is ``inactive``.
_RESTARTED_STATES = ("active", "activating", "failed")


def service_settings_differ(before: Config | None, after: Config) -> bool:
    """Whether the service must restart; it does not read ``live``.

    ``before`` is ``None`` for a file that did not load.
    """
    return before is None or replace(before, live=after.live) != after


class DictationRestart:
    """Restart the service after saves, off the screen thread and one at a time.

    The service reads the file when it starts, so one more restart covers each save
    that came during a restart.
    """

    def __init__(self, app: HubApp, wait: Callable[[float], Awaitable[None]]) -> None:
        self._app = app
        self._wait = wait
        # The message of the newest save that no restart covers yet.
        self._saved: str | None = None
        self._running = False

    def request(self, saved: str) -> None:
        """Restart the service unless it was stopped; then only show ``saved``."""
        self._saved = saved
        if not self._running:
            self._running = True
            self._app.run_worker(self._run(), group=RESTART_GROUP)

    async def _run(self) -> None:
        services = self._app.services
        # Only a later restart that succeeds clears a failure, not a save without a restart.
        failure = None
        while self._saved is not None:
            saved, self._saved = self._saved, None
            try:
                state = await asyncio.to_thread(services.dictation_state)
                if state in _RESTARTED_STATES:
                    failure = await self._restart()
                    # The last report is from before the restart.
                    self._app.checks_tab.drop_report()
                    saved = "Saved. Dictation restarted."
            except Exception as exc:
                # A crash of this worker would close the hub, and with it a live recording.
                log_failure(log, logging.ERROR, "hub: dictation_restart_failed", exc, safe=False)
                failure = f"Saved. Dictation did not restart: {exc}"
        self._running = False
        if failure is not None:
            self._app.restart_failed(failure)
        else:
            self._app.notify(saved)

    async def _restart(self) -> str | None:
        """Restart the service and look at it again; return the reason of a failure."""
        services = self._app.services
        ok, detail = await asyncio.to_thread(services.restart_dictation)
        if not ok:
            log.error(fmt_event("hub", "dictation_restart_failed"))
            return f"Saved. Dictation did not restart: {detail}"
        await self._wait(_SETTLE_SECONDS)
        if await asyncio.to_thread(services.dictation_state) != "active":
            log.error(fmt_event("hub", "dictation_start_failed"))
            return "Dictation did not start. Open Checks."
        log.info(fmt_event("hub", "dictation_restarted"))
        return None
