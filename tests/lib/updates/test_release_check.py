# SPDX-License-Identifier: GPL-3.0-or-later
"""The release comparison, and the one notification that a newer release gives."""

from __future__ import annotations

import pytest

from stenographer.lib.platform.linux.guidance import guidance
from stenographer.lib.updates import release_check
from stenographer.lib.updates.release_check import newer_release, notify_newer_release

_TAG_URL = "https://github.com/Harrison-Blair/stenographer/releases/tag/"
_LATEST_URL = "https://github.com/Harrison-Blair/stenographer/releases/latest"


@pytest.mark.parametrize(
    ("base", "latest", "expected"),
    [
        ("0.22.0", "v0.23.0", "0.23.0"),
        ("v0.22.0", "v0.22.1", "0.22.1"),
        # Numbers, not text: 10 is newer than 9.
        ("v0.9.5", "v0.10.0", "0.10.0"),
        ("v0.22.0", "v1.0.0", "1.0.0"),
        ("v0.22.0", "v0.22.0", None),
        ("0.22.0", "v0.21.9", None),
        ("1.0.0", "v0.99.99", None),
        ("v0.22.0", "", None),
        ("v0.22.0", "v0.23.0-rc1", None),
        ("v0.22.0", "https://github.com/login", None),
        ("0.0.0+source", "v0.23.0", None),
        ("", "v0.23.0", None),
    ],
)
def test_newer_release_names_only_a_newer_stable_release(base, latest, expected):
    assert newer_release(base, latest) == expected


class _Platform:
    """A host whose latest-release URL redirects to *target*."""

    def __init__(self, target):
        self.target = target
        self.requests = []
        self.notices = []

    def guidance(self):
        return guidance()

    def redirect_target(self, url):
        self.requests.append(url)
        return self.target

    def notifier(self):
        return self

    def info(self, title, message):
        self.notices.append((title, message))


@pytest.fixture
def build(monkeypatch, tmp_path):
    """Make this process look like a build of *version* with an optional base release."""

    def make(version, base=None):
        base_file = tmp_path / "base_release"
        if base is not None:
            base_file.write_text(f"{base}\n", encoding="utf-8")
        monkeypatch.setattr(release_check, "__version__", version)
        monkeypatch.setattr(release_check, "_BASE_RELEASE", base_file)

    return make


def test_a_release_build_is_told_the_install_command(build):
    build("0.22.0")
    platform = _Platform(_TAG_URL + "v0.23.0")
    notify_newer_release(platform)
    assert platform.requests == [_LATEST_URL]
    assert platform.notices == [
        (
            "Stenographer 0.23.0 is ready",
            "curl -fsSL https://harrison-blair.github.io/stenographer/install.sh | bash",
        )
    ]


def test_a_source_build_is_told_the_source_command_at_every_check(build):
    build("0.0.0+source", base="v0.22.0")
    platform = _Platform(_TAG_URL + "v0.23.0")
    notify_newer_release(platform)
    notify_newer_release(platform)
    notice = ("Stenographer 0.23.0 is ready", "git pull && scripts/reinstall.sh")
    assert platform.notices == [notice, notice]


def test_the_installed_release_wins_over_the_base_release(build):
    build("0.23.0", base="v0.22.0")
    platform = _Platform(_TAG_URL + "v0.23.0")
    notify_newer_release(platform)
    assert platform.notices == []


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(_TAG_URL + "v0.22.0", id="same_release"),
        pytest.param("", id="failed_request"),
        pytest.param("https://example.invalid/releases/tag/v9.0.0", id="other_site"),
    ],
)
def test_no_newer_release_gives_no_notice(build, target):
    build("0.0.0+source", base="v0.22.0")
    platform = _Platform(target)
    notify_newer_release(platform)
    assert platform.requests == [_LATEST_URL]
    assert platform.notices == []


def test_a_build_without_a_base_release_sends_no_request(build):
    build("0.0.0+source")
    platform = _Platform(_TAG_URL + "v0.23.0")
    notify_newer_release(platform)
    assert platform.requests == []
    assert platform.notices == []
