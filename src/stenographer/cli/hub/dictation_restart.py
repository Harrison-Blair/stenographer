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

# The worker group of each config write and each restart: quit waits for it.
SAVE_GROUP = "config-save"
# A restart reports success before the service checks its microphone and keys.
_SETTLE_SECONDS = 2.0


def service_settings_differ(before: Config | None, after: Config) -> bool:
    """Whether the service must restart; it does not read ``live``.

    ``before`` is ``None`` for a file that did not load.
    """
    return before is None or replace(before, live=after.live) != after


class DictationRestart:
    """Restart the active service after saves, off the screen thread and one at a time.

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
        """Restart the service if it is active; if not, only show the ``saved`` message."""
        self._saved = saved
        if not self._running:
            self._running = True
            self._app.run_worker(self._run(), name="dictation-restart", group=SAVE_GROUP)

    async def _run(self) -> None:
        services = self._app.services
        active = False
        while self._saved is not None:
            saved, self._saved = self._saved, None
            failure = None
            try:
                # A restart that failed stopped the service: a save during it still restarts.
                active = active or await asyncio.to_thread(services.dictation_active)
                if active:
                    failure = await self._restart()
            except Exception as exc:
                # A crash of this worker would close the hub, and with it a live recording.
                log_failure(log, logging.ERROR, "hub: dictation_restart_failed", exc, safe=False)
                failure = f"Saved. Dictation did not restart: {exc}"
        self._running = False
        if failure is not None:
            self._app.save_failed(failure)
        else:
            self._app.notify("Saved. Dictation restarted." if active else saved)

    async def _restart(self) -> str | None:
        """Restart the service and look at it again; return the reason of a failure."""
        services = self._app.services
        ok, detail = await asyncio.to_thread(services.restart_dictation)
        if not ok:
            log.error(fmt_event("hub", "dictation_restart_failed"))
            return f"Saved. Dictation did not restart: {detail}"
        await self._wait(_SETTLE_SECONDS)
        if not await asyncio.to_thread(services.dictation_active):
            log.error(fmt_event("hub", "dictation_start_failed"))
            # The last report is from before the restart.
            self._app.checks_tab.run_checks()
            return "Dictation did not start. Open Checks."
        log.info(fmt_event("hub", "dictation_restarted"))
        return None
