# SPDX-License-Identifier: GPL-3.0-or-later
"""The service restart guard in :mod:`tests.conftest` guarding itself.

Each test puts a stub ``systemctl`` on ``PATH``, so a broken guard restarts nothing real.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from stenographer.lib.platform import current_platform


@pytest.fixture
def systemctl_calls(monkeypatch, tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    calls = tmp_path / "calls"
    stub = commands / "systemctl"
    stub.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{commands}{os.pathsep}{os.environ['PATH']}")
    return calls


def test_a_service_restart_is_refused(systemctl_calls, refused_service_restarts):
    with pytest.raises(pytest.fail.Exception, match=r"stenographer\.service"):
        current_platform().restart_service()
    assert not systemctl_calls.exists()
    assert len(refused_service_restarts) == 1
    refused_service_restarts.clear()


def test_a_refusal_that_a_thread_swallows_still_fails_the_test(systemctl_calls, tmp_path):
    inner = tmp_path / "test_inner.py"
    inner.write_text(
        "import threading\n"
        "from stenographer.lib.platform import current_platform\n"
        "def test_inner():\n"
        "    def restart():\n"
        "        try:\n"
        "            current_platform().restart_service()\n"
        "        except BaseException:\n"
        "            pass\n"
        "    thread = threading.Thread(target=restart)\n"
        "    thread.start()\n"
        "    thread.join()\n"
    )
    root = Path(__file__).parents[1]
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.conftest", "--rootdir", tmp_path, inner],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "reached the real restart of stenographer.service" in result.stdout
    assert not systemctl_calls.exists()
