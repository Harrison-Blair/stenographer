# SPDX-License-Identifier: GPL-3.0-or-later
"""Tell the user when a newer release exists. Nothing here downloads or installs."""

from __future__ import annotations

import re
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING

from stenographer._version import __version__

if TYPE_CHECKING:
    from stenographer.lib.platform.platform import Platform

LATEST_RELEASE_URL = "https://github.com/Harrison-Blair/stenographer/releases/latest"
_TAG_URL_PREFIX = "https://github.com/Harrison-Blair/stenographer/releases/tag/"
_RELEASE_RE = re.compile(r"v?([0-9]+)\.([0-9]+)\.([0-9]+)")

# scripts/build.sh writes the release tag that a source build is based on.
_BASE_RELEASE = Path(str(files("stenographer"))) / "assets" / "base_release"


def newer_release(base: str, latest: str) -> str | None:
    """The ``X.Y.Z`` of *latest* when it is newer than *base*, else None. PURE."""
    base_match = _RELEASE_RE.fullmatch(base)
    latest_match = _RELEASE_RE.fullmatch(latest)
    if base_match is None or latest_match is None:
        return None
    if tuple(map(int, latest_match.groups())) <= tuple(map(int, base_match.groups())):
        return None
    return ".".join(latest_match.groups())


def notify_newer_release(platform: Platform) -> None:
    """Ask GitHub for the newest release and notify when this build is older.

    A build that knows no release, such as a run from a checkout, does not ask.
    """
    guidance = platform.guidance()
    if _RELEASE_RE.fullmatch(__version__):
        base, command = __version__, guidance.release_update_command
    elif _BASE_RELEASE.is_file():
        base = _BASE_RELEASE.read_text(encoding="utf-8").strip()
        command = guidance.source_update_command
    else:
        return
    latest = platform.redirect_target(LATEST_RELEASE_URL).removeprefix(_TAG_URL_PREFIX)
    version = newer_release(base, latest)
    if version is not None:
        platform.notifier().info(f"Stenographer {version} is ready", command)
