# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional host checks for hub and doctor reports."""

from __future__ import annotations

import shutil
from dataclasses import dataclass

import numpy as np

from stenographer.lib.platform import current_platform
from stenographer.lib.platform.errors import (
    SpeakerDiarizerError,
    SystemAudioCaptureError,
    UnsupportedPlatformError,
)
from stenographer.lib.platform.speaker_diarizer import SAMPLE_RATE


@dataclass(frozen=True)
class DiagnosticCheck:
    """One passing or warned optional capability."""

    check_id: str
    status: str
    detail: str
    fix: str


def system_capture_check() -> DiagnosticCheck:
    """Check the PipeWire tools and the configured default sink without capture."""
    try:
        sink = current_platform().system_audio_capture().checked_output()
    except (SystemAudioCaptureError, UnsupportedPlatformError) as exc:
        return DiagnosticCheck(
            "system_capture",
            "warn",
            str(exc),
            "Check the PipeWire tools, pactl and the default output device.",
        )
    return DiagnosticCheck("system_capture", "ok", f"default sink: {sink}", "")


def ffmpeg_check() -> DiagnosticCheck:
    """Check for the system FFmpeg executable used to read M4A and AAC files."""
    if shutil.which("ffmpeg") is None:
        return DiagnosticCheck(
            "ffmpeg",
            "warn",
            "ffmpeg is not installed",
            "Install ffmpeg with the system package manager.",
        )
    return DiagnosticCheck("ffmpeg", "ok", "ffmpeg is installed", "")


def python_venv_check(python: str | None = None) -> DiagnosticCheck:
    """Check that the system Python 3 can make the temporary venv of the ASR model build."""
    from stenographer.lib.transcribe import bark_download

    python = bark_download.SYSTEM_PYTHON if python is None else python
    if not bark_download.venv_available(python):
        return DiagnosticCheck(
            "python_venv",
            "warn",
            f"`{python} -m venv` would fail; `stenographer model download --asr` needs it",
            "Run `sudo apt install python3-venv`.",
        )
    return DiagnosticCheck("python_venv", "ok", f"`{python} -m venv` works", "")


def speaker_reason() -> str | None:
    """Why speaker labels cannot run here, or ``None``.

    After the host check, this starts the helper and labels one second of silence,
    so a helper or model that cannot load shows its own reason.
    """
    diarizer = current_platform().speaker_diarizer()
    try:
        reason = diarizer.unavailable_reason()
        if reason is None:
            diarizer.diarize_file(np.zeros(SAMPLE_RATE, np.float32))
        return reason
    except SpeakerDiarizerError as exc:
        return str(exc)
    finally:
        diarizer.close()


def speaker_check(reason: str | None) -> DiagnosticCheck:
    """Report *reason*, why speaker labels cannot run here, or that they can."""
    if reason is None:
        return DiagnosticCheck("speakers", "ok", "available", "")
    return DiagnosticCheck(
        "speakers", "warn", reason, "Recordings and files get no speaker labels."
    )


def collect_additional_checks() -> tuple[DiagnosticCheck, ...]:
    """Collect optional checks that never change the required capability gate."""
    return (
        system_capture_check(),
        ffmpeg_check(),
        python_venv_check(),
        speaker_check(speaker_reason()),
    )
