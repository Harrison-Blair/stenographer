# SPDX-License-Identifier: GPL-3.0-or-later
"""Host and process resource sampling against real psutil.

psutil samples this interpreter and this host for real.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

from stenographer.lib.platform.resource_probe import ResourceProbe


def test_a_sample_starts_no_gpu_tool_and_has_no_gpu_field(monkeypatch, tmp_path):
    called = tmp_path / "called"
    tool = tmp_path / "nvidia-smi"
    tool.write_text(f'#!/bin/sh\ntouch "{called}"\necho "12, 2048"\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")

    sample = ResourceProbe()()

    assert not called.exists()
    assert not any("gpu" in name for name in (*sample, *sample["reasons"]))


def test_an_unknown_process_makes_the_whole_application_sample_incomplete():
    probe = ResourceProbe()

    sample = probe((999_999_999,))

    # A missing child never masquerades as zero usage for the registered set.
    assert sample["cpu_seconds"] is None
    assert sample["resident_bytes"] is None
    assert sample["reasons"]["application"] == "registered_process_unavailable"
    assert sample["host_memory_total_bytes"] > 0


def test_registered_process_cpu_accumulates_and_memory_is_measured():
    probe = ResourceProbe()

    first = probe()
    second = probe((os.getpid(),))

    assert first["cpu_seconds"] is not None
    assert first["resident_bytes"] > 0
    # Sampling this interpreter twice (once implicitly, once as a registered
    # pid) must not double-count its accumulated CPU time.
    assert second["cpu_seconds"] >= first["cpu_seconds"]
    assert second["cpu_seconds"] < first["cpu_seconds"] + 5.0
    assert second["monotonic_seconds"] >= first["monotonic_seconds"]


def test_retired_process_baselines_are_released_without_recounting_live_processes():
    probe = ResourceProbe()
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; start = time.process_time(); "
            "exec('while time.process_time() - start < 0.2: pass'); "
            "print('ready', flush=True); time.sleep(30)",
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "ready"
        first = probe((child.pid,))
        probe()
        assert any(pid == child.pid for pid, _ in probe._process_cpu)
        resumed = probe((child.pid,))
        assert resumed["cpu_seconds"] - first["cpu_seconds"] < 0.15
    finally:
        child.terminate()
        child.wait()
        child.stdout.close()

    after_exit = probe()
    assert not any(pid == child.pid for pid, _ in probe._process_cpu)
    assert after_exit["cpu_seconds"] >= resumed["cpu_seconds"]


def test_host_cpu_percent_needs_a_baseline_before_it_can_be_reported():
    probe = ResourceProbe()

    first = probe()

    assert first["host_cpu_percent"] is None
    assert first["reasons"]["host_cpu"] == "baseline_required"

    deadline = time.monotonic() + 5.0
    sample = probe()
    while sample["host_cpu_percent"] is None and time.monotonic() < deadline:
        sample = probe()

    assert sample["host_cpu_percent"] is not None
    assert 0.0 <= sample["host_cpu_percent"] <= 100.0
    assert "host_cpu" not in sample["reasons"]
