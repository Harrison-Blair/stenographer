# SPDX-License-Identifier: GPL-3.0-or-later
"""The redirect lookup against a real stub ``curl``; nothing reaches the network."""

from __future__ import annotations

import sys

from stenographer.lib.platform.linux.provider import LinuxPlatform

_URL = "https://example.invalid/releases/latest"


def _stub_curl(directory, body):
    script = directory / "curl"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)


def test_the_redirect_is_read_with_one_bounded_head_request(tmp_path, monkeypatch):
    record = tmp_path / "argv"
    _stub_curl(
        tmp_path,
        f"printf '%s\\n' \"$@\" >> '{record}'\nprintf https://example.invalid/releases/tag/v1.2.3",
    )
    monkeypatch.setenv("PATH", str(tmp_path))

    assert LinuxPlatform().redirect_target(_URL) == "https://example.invalid/releases/tag/v1.2.3"
    # --disable must come first: it keeps ~/.curlrc out, where "location" empties the answer.
    assert record.read_text().splitlines() == [
        "--disable",
        "--silent",
        "--head",
        "--max-time",
        "5",
        "--output",
        "/dev/null",
        "--write-out",
        "%{redirect_url}",
        _URL,
    ]


def test_a_frozen_build_gives_curl_the_system_library_path(tmp_path, monkeypatch):
    # curl prints its library path, so the result shows what it inherited.
    _stub_curl(tmp_path, 'printf "%s" "$LD_LIBRARY_PATH"')
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path / "bundle"))
    monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", str(tmp_path / "system"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert LinuxPlatform().redirect_target(_URL) == str(tmp_path / "system")


def test_a_failed_request_gives_an_empty_target(tmp_path, monkeypatch, capfd):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert LinuxPlatform().redirect_target(_URL) == ""

    # curl exits 6 when it cannot resolve the host.
    _stub_curl(tmp_path, "echo 'could not resolve host' >&2\nexit 6")
    assert LinuxPlatform().redirect_target(_URL) == ""
    assert capfd.readouterr() == ("", "")
