# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import logging
import pathlib
import shutil
from importlib.resources import files

from stenographer.lib.logging.pipeline import log_failure
from stenographer.lib.platform.linux.process import spawn_detached

log = logging.getLogger(__name__)


def bundled_icon_path() -> pathlib.Path:
    """The bundled app icon, anchored on the package like every other asset.

    Package-relative so the frozen bundle resolves it under
    ``_internal/stenographer/assets/`` with no ``sys._MEIPASS`` special-casing
    (see ``packaging/entry.py``).
    """
    return pathlib.Path(str(files("stenographer"))) / "assets" / "icons" / "stenographer.png"


def build_notify_command(
    message: str,
    icon: str | None = None,
    *,
    title: str = "Stenographer",
    urgency: str = "critical",
) -> list[str]:
    """The ``notify-send`` argv for a notification. PURE."""
    argv = ["notify-send", "-a", "Stenographer", "-u", urgency]
    if icon is not None:
        argv += ["-i", icon]
    return [*argv, title, message]


class NotifySendNotifier:
    """Fires notifications, degrading to a no-op when notify-send is absent."""

    def __init__(self) -> None:
        self._available = shutil.which("notify-send") is not None
        self._icon = self._resolve_icon()

    @staticmethod
    def _resolve_icon() -> str | None:
        """The icon path once at construction, or None when it is not readable."""
        try:
            icon = bundled_icon_path()
            return str(icon) if icon.is_file() else None
        except OSError as exc:
            # An unreadable icon costs the notification its logo, never its text.
            log_failure(log, logging.DEBUG, "notify: icon_unavailable", exc, safe=True)
            return None

    def error(self, message: str) -> None:
        """Show *message* as a critical notification, non-blocking."""
        self._send(build_notify_command(message, self._icon))

    def info(self, title: str, message: str) -> None:
        """Show *message* under *title* at normal urgency, non-blocking."""
        self._send(build_notify_command(message, self._icon, title=title, urgency="normal"))

    def _send(self, argv: list[str]) -> None:
        """No-op when unavailable; failures are swallowed to log.debug (a broken
        notifier must never take the daemon down)."""
        if not self._available:
            return
        try:
            spawn_detached(argv)
        except OSError as exc:
            log_failure(log, logging.DEBUG, "notify: send_failed", exc, safe=True)
