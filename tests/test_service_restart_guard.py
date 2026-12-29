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

# The alias is bound before the guard is set up.
from stenographer.lib.platform.linux.probe import restart_service

REFUSAL = r"stenographer\.service"


@pytest.fixture
def systemctl_calls(tmp_path):
    commands = tmp_path / "bin"
    commands.mkdir()
    calls = tmp_path / "calls"
    stub = commands / "systemctl"
    stub.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n')
    stub.chmod(0o755)
    # Its own patch context: ``monkeypatch.undo()`` in a test must not lift the stub.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PATH", f"{commands}{os.pathsep}{os.environ['PATH']}")
        yield calls


def _run_inner(tmp_path, text, **environment):
    """Run ``text`` as a test file of its own under the real conftest."""
    inner = tmp_path / "test_inner.py"
    inner.write_text(text)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.conftest", "--rootdir", tmp_path, inner],
        cwd=Path(__file__).parents[1],
        env={**os.environ, **environment},
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_a_service_restart_is_refused(systemctl_calls, refused_service_restarts):
    with pytest.raises(pytest.fail.Exception, match=REFUSAL):
        current_platform().restart_service()
    assert not systemctl_calls.exists()
    assert len(refused_service_restarts) == 1
    refused_service_restarts.clear()


def test_an_imported_alias_of_the_restart_is_refused(systemctl_calls, refused_service_restarts):
    with pytest.raises(pytest.fail.Exception, match=REFUSAL):
        restart_service()
    assert not systemctl_calls.exists()
    refused_service_restarts.clear()


def test_the_guard_lets_other_service_commands_run(systemctl_calls):
    subprocess.run(["systemctl", "--user", "is-active", "stenographer.service"], check=True)
    assert systemctl_calls.read_text() == "--user is-active stenographer.service\n"


def test_an_undo_in_a_test_lifts_neither_guard(systemctl_calls, tmp_path):
    inherited = tmp_path / "inherited.toml"
    result = _run_inner(
        tmp_path,
        "import os\n"
        "import pytest\n"
        "from stenographer.lib.platform import current_platform\n"
        "def test_inner(monkeypatch, refused_service_restarts):\n"
        "    isolated = os.environ['XDG_CONFIG_HOME']\n"
        "    monkeypatch.undo()\n"
        "    with pytest.raises(pytest.fail.Exception):\n"
        "        current_platform().restart_service()\n"
        "    refused_service_restarts.clear()\n"
        "    assert 'STENOGRAPHER_CONFIG' not in os.environ\n"
        "    assert os.environ['XDG_CONFIG_HOME'] == isolated\n",
        STENOGRAPHER_CONFIG=str(inherited),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert not systemctl_calls.exists()


def test_a_host_directory_that_a_test_sets_does_not_outlive_it(tmp_path):
    result = _run_inner(
        tmp_path,
        "import os\n"
        "import pytest\n"
        "def test_first(monkeypatch):\n"
        "    monkeypatch.setenv('XDG_CONFIG_HOME', '/from/the/first/test')\n"
        "@pytest.mark.integration\n"
        "def test_second():\n"
        "    assert os.environ['XDG_CONFIG_HOME'] == '/inherited'\n",
        XDG_CONFIG_HOME="/inherited",
        STENOGRAPHER_INTEGRATION="1",
    )
    assert "2 passed" in result.stdout, result.stdout + result.stderr


def test_a_refusal_that_a_thread_swallows_still_fails_the_test(systemctl_calls, tmp_path):
    result = _run_inner(
        tmp_path,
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
        "    thread.join()\n",
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "reached the real restart of stenographer.service" in result.stdout
    assert not systemctl_calls.exists()
