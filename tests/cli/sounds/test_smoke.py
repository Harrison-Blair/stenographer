# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in real restart of the active user service.

The check restarts only a unit that is already active. It never installs,
enables, or starts one.
"""

from __future__ import annotations

import io
import os

import pytest

from stenographer.cli.shared.capabilities import missing_required, probe
from stenographer.cli.shared.console import Console
from stenographer.cli.shared.terminal import restart_service
from stenographer.lib.config.models import Config

pytestmark = pytest.mark.integration


def test_real_active_service_restart():
    if os.environ.get("STENOGRAPHER_RESTART_SMOKE") != "1":
        pytest.skip("set STENOGRAPHER_RESTART_SMOKE=1 to restart an active user service")
    if os.environ.get("STENOGRAPHER_CONFIG"):
        pytest.skip("a custom STENOGRAPHER_CONFIG must never trigger service restart")
    caps = probe(Config.defaults())
    if caps.service_active != "active":
        pytest.skip("stenographer.service is not active; this test must not start it")
    if missing_required(caps):
        pytest.skip("the service is not restarted while a required capability is missing")

    output = io.StringIO()
    console = Console(io.StringIO(), output, output)

    assert restart_service(console) is True
    assert "Restarted stenographer.service" in output.getvalue()
