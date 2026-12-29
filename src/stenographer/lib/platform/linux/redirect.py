# SPDX-License-Identifier: GPL-3.0-or-later
"""Read where a URL redirects to, through the system ``curl``."""

from __future__ import annotations

import logging
import subprocess

from stenographer.lib.logging.pipeline import log_failure
from stenographer.lib.platform.linux.process import child_env

log = logging.getLogger(__name__)


def build_redirect_command(url: str) -> list[str]:
    """The ``curl`` argv for one HEAD request that follows no redirect. PURE."""
    return [
        "curl",
        "--disable",  # first: ~/.curlrc with "location" would empty the answer
        "--silent",
        "--head",
        "--max-time",
        "5",
        "--output",
        "/dev/null",
        "--write-out",
        "%{redirect_url}",
        url,
    ]


def redirect_target(url: str) -> str:
    """The URL that *url* redirects to; empty when the request fails."""
    try:
        result = subprocess.run(
            build_redirect_command(url),
            capture_output=True,
            text=True,
            check=False,
            env=child_env(),
        )
    except OSError as exc:
        log_failure(log, logging.DEBUG, "redirect: curl_failed", exc, safe=True)
        return ""
    return result.stdout
