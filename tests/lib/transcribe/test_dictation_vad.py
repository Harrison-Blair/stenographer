# SPDX-License-Identifier: GPL-3.0-or-later
"""Dictation silence: count the same speech as the live detector."""

from __future__ import annotations

import sys

import numpy as np

from stenographer.lib.transcribe.dictation_vad import speech_seconds
from tests.lib.live.test_phrase_segmenter import FakeSherpa, FakeVad

_RATE = 16000


def test_speech_seconds_count_every_interval_including_the_flushed_one(monkeypatch):
    vad = FakeVad(active=[(16000, 8000)], flushed=[(48000, 4000)])
    monkeypatch.setitem(sys.modules, "sherpa_onnx", FakeSherpa(vad))
    assert speech_seconds(np.ones(64000, np.float32), "unused.onnx") == 0.75
    assert vad.did_flush


def test_a_silent_capture_has_no_speech_seconds(monkeypatch):
    vad = FakeVad(active=[], flushed=[])
    monkeypatch.setitem(sys.modules, "sherpa_onnx", FakeSherpa(vad))
    assert speech_seconds(np.zeros(32000, np.float32), "unused.onnx") == 0.0


def test_speech_seconds_use_channel_zero_and_the_same_running_gain(monkeypatch):
    vad = FakeVad(active=[], flushed=[])
    monkeypatch.setitem(sys.modules, "sherpa_onnx", FakeSherpa(vad))
    stereo = np.full((1600, 2), -0.5, np.float32)
    stereo[:512, 0] = 0.5
    stereo[512:, 0] = 0.01
    speech_seconds(stereo, "unused.onnx")
    assert [len(window) for window in vad.accepted] == [512, 512, 512, 64]
    np.testing.assert_allclose(vad.accepted[0], 0.1, rtol=1e-4)
    np.testing.assert_allclose(vad.accepted[1], 0.002 * 2 ** (0.032 / 10), rtol=1e-4)


def test_count_long_phrases_and_early_speech_before_buffer_eviction(monkeypatch):
    vad = FakeVad(active=[(3, 26 * _RATE), (120 * _RATE, _RATE)], flushed=[(130 * _RATE, 17)])
    monkeypatch.setitem(sys.modules, "sherpa_onnx", FakeSherpa(vad))
    samples = np.zeros(130 * _RATE + 17, np.float32)
    assert speech_seconds(samples, "unused.onnx") == (27 * _RATE + 17) / _RATE
    assert vad.empty() and vad.did_flush
