# SPDX-License-Identifier: GPL-3.0-or-later
"""Pure tests for the optional recording spectrum analyzer."""

from __future__ import annotations

import math
from itertools import pairwise

import numpy as np
import pytest

from stenographer.lib.contracts.constants import SPECTRUM_BANDS
from stenographer.overlay.spectrum.analysis import (
    ATTACK_SECONDS,
    DISPLAY_GAMMA,
    DISPLAY_RANGE_DBFS,
    FFT_MIN_SIZE,
    MAX_DISPLAY_FLOOR_DBFS,
    RELEASE_SECONDS,
    SPECTRUM_CEILING_DBFS,
    SPECTRUM_FPS,
    WINDOW_SECONDS,
    _band_analysis,
    _band_dbfs,
    display_levels,
    fft_size_for_window,
    logarithmic_band_edges,
    quantize_spectrum,
    smooth_spectrum,
)
from stenographer.overlay.spectrum.spectrum_analyzer import SpectrumAnalyzer

_RATE = 16000
_FRAME_SECONDS = 1.0 / SPECTRUM_FPS
# Two microphones, 30 dB apart.
_QUIET_GAIN = 0.0
_LOUD_GAIN = 30.0


def _levels(samples: object) -> np.ndarray:
    """The analyzer's own unsmoothed path: band dBFS above the start floor."""
    return display_levels(_band_dbfs(samples, _RATE), MAX_DISPLAY_FLOOR_DBFS)


def _tone(
    frequency: float,
    amplitude: float = 0.1,
    *,
    sample_rate: int = _RATE,
) -> np.ndarray:
    times = np.arange(round(sample_rate * WINDOW_SECONDS), dtype=np.float64) / sample_rate
    return (amplitude * np.sin(2.0 * np.pi * frequency * times)).astype(np.float32)


def test_exactly_eighteen_logarithmic_bands_place_tones_by_frequency() -> None:
    edges = logarithmic_band_edges(_RATE)
    assert SPECTRUM_BANDS == 18
    assert edges.size == SPECTRUM_BANDS + 1

    for expected in range(SPECTRUM_BANDS):
        frequency = math.sqrt(edges[expected] * edges[expected + 1])
        levels = _levels(_tone(frequency, amplitude=0.02))
        assert int(np.argmax(levels)) == expected


def test_zero_padding_populates_the_lowest_narrow_band() -> None:
    window_size = round(_RATE * WINDOW_SECONDS)
    assert window_size == 512
    assert fft_size_for_window(window_size) == FFT_MIN_SIZE == 4096

    levels = _levels(_tone(90.0, amplitude=0.02))
    assert levels[0] > 0
    assert int(np.argmax(levels)) == 0


def test_band_range_clamps_to_device_nyquist_and_eight_kilohertz() -> None:
    assert logarithmic_band_edges(8000)[-1] == 4000.0
    assert logarithmic_band_edges(16000)[-1] == 8000.0
    assert logarithmic_band_edges(48000)[-1] == 8000.0


def test_fixed_mapping_is_exact_at_floor_and_ceiling() -> None:
    floor = MAX_DISPLAY_FLOOR_DBFS
    ceiling = min(SPECTRUM_CEILING_DBFS, floor + DISPLAY_RANGE_DBFS)
    midpoint = (floor + ceiling) / 2.0
    dbfs = np.array([floor - 20.0, floor, midpoint, ceiling, 0.0, *([floor] * 13)])

    levels = display_levels(dbfs, floor)

    assert floor == -45.0
    assert SPECTRUM_CEILING_DBFS == -12.0
    assert DISPLAY_RANGE_DBFS == 30.0
    assert levels[0] == levels[1] == 0.0
    assert levels[2] == 0.5**DISPLAY_GAMMA
    assert levels[3] == levels[4] == 1.0
    assert np.array_equal(levels[5:], np.zeros(13))


def test_less_negative_floor_suppresses_more_input() -> None:
    signal = np.full(SPECTRUM_BANDS, -42.0)

    assert max(display_levels(signal, -45.0)) > 0
    assert np.array_equal(display_levels(signal, -40.0), np.zeros(SPECTRUM_BANDS))


def test_per_band_floors_isolate_loud_background_from_quiet_voice_bands() -> None:
    dbfs = np.full(SPECTRUM_BANDS, -58.0)
    floors = np.full(SPECTRUM_BANDS, -65.0)
    floors[0] = -35.0
    dbfs[0] = -36.0

    levels = display_levels(dbfs, floors)

    assert levels[0] == 0.0
    assert np.all(levels[1:] > 0.0)


def test_per_band_mapping_uses_a_fixed_thirty_db_visual_range() -> None:
    floors = np.linspace(-90.0, -45.0, SPECTRUM_BANDS)
    dbfs = floors + 15.0

    levels = display_levels(dbfs, floors)

    assert np.allclose(levels, 0.5**DISPLAY_GAMMA)


def test_display_response_is_monotonic_with_input_loudness() -> None:
    dominant_levels = [
        float(np.max(_levels(_tone(1000.0, amplitude)))) for amplitude in (0.003, 0.01, 0.04)
    ]
    assert dominant_levels[0] < dominant_levels[1] < dominant_levels[2]


def test_digital_silence_and_nonfinite_samples_produce_zero_levels() -> None:
    assert np.array_equal(_levels(np.zeros(512)), np.zeros(SPECTRUM_BANDS))
    invalid = np.full(512, np.nan)
    invalid[0] = np.inf
    invalid[1] = -np.inf
    assert np.array_equal(_levels(invalid), np.zeros(SPECTRUM_BANDS))
    assert np.array_equal(_levels("not samples"), np.zeros(SPECTRUM_BANDS))


def test_first_frame_voice_response_is_immediate() -> None:
    analyzer = SpectrumAnalyzer()
    signal = _tone(1000.0, 0.01)
    first = analyzer.update(signal, _RATE, stream_epoch=1)
    unsmoothed = quantize_spectrum(_levels(signal))

    assert max(first) > 0
    assert max(abs(actual - target) for actual, target in zip(first, unsmoothed, strict=True)) <= 1


def test_release_reaches_near_baseline_within_seven_frames() -> None:
    analyzer = SpectrumAnalyzer()
    tone = _tone(1000.0, 0.01)
    analyzer.update(tone, _RATE, stream_epoch=1)

    for _ in range(7):
        released = analyzer.update(np.zeros(tone.size), _RATE, stream_epoch=1)

    assert max(released) <= 3


def test_attack_and_release_use_their_documented_time_constants() -> None:
    assert SPECTRUM_FPS == 60
    assert ATTACK_SECONDS == 0.0025
    assert RELEASE_SECONDS == 0.0225

    zeros = np.zeros(SPECTRUM_BANDS)
    ones = np.ones(SPECTRUM_BANDS)

    attacked = smooth_spectrum(zeros, ones, _FRAME_SECONDS)
    released = smooth_spectrum(ones, zeros, _FRAME_SECONDS)

    assert np.allclose(attacked, 1.0 - math.exp(-_FRAME_SECONDS / ATTACK_SECONDS))
    assert np.allclose(released, math.exp(-_FRAME_SECONDS / RELEASE_SECONDS))
    assert np.all(attacked > released)


@pytest.mark.parametrize("sample_rate", [_RATE, 48000])
@pytest.mark.parametrize("restart", ["recording", "epoch", "reset"])
def test_samples_and_motion_do_not_reach_the_next_recording(restart: str, sample_rate: int) -> None:
    analyzer = SpectrumAnalyzer()
    # Loud in every band, so the learned floor stays at its start value.
    history = np.random.default_rng(1).standard_normal(4 * 1536) * 0.3
    for block in history.reshape(4, -1):
        analyzer.update(block, sample_rate, stream_epoch=1)

    if restart == "recording":
        analyzer.begin_recording()
    elif restart == "reset":
        analyzer.reset()
    epoch = 2 if restart == "epoch" else 1
    block = _tone(440.0, 0.05)[:128]

    assert analyzer.update(block, _RATE, stream_epoch=epoch) == SpectrumAnalyzer().update(
        block, _RATE, stream_epoch=1
    )


def test_cached_band_ranges_match_boolean_mask_oracle() -> None:
    for sample_rate in (100, 8000, 16000, 44100, 48000, 192000):
        for window_size in (2, 3, 512, 1024):
            analysis = _band_analysis(sample_rate, window_size)
            assert np.array_equal(analysis.window, np.hanning(window_size))
            assert analysis.coherent_gain == float(np.sum(np.hanning(window_size)))
            assert analysis.fft_size == fft_size_for_window(window_size)

            frequencies = np.fft.rfftfreq(analysis.fft_size, d=1.0 / sample_rate)
            edges = logarithmic_band_edges(sample_rate)
            assert len(analysis.bands) == SPECTRUM_BANDS
            for index, (lower, upper) in enumerate(pairwise(edges)):
                key = (sample_rate, window_size, index)
                if upper <= lower:
                    expected = np.zeros(frequencies.size, dtype=bool)
                elif index == SPECTRUM_BANDS - 1:
                    expected = (frequencies >= lower) & (frequencies <= upper)
                else:
                    expected = (frequencies >= lower) & (frequencies < upper)
                band = analysis.bands[index]
                assert (band is None) == (not expected.any()), key
                selected = np.zeros(frequencies.size, dtype=bool)
                if band is not None:
                    selected[band[0] : band[1]] = True
                assert np.array_equal(selected, expected), key

    # The sweep genuinely exercises both None paths.
    assert _band_analysis(100, 512).bands == (None,) * SPECTRUM_BANDS  # degenerate edges
    assert any(band is None for band in _band_analysis(192000, 512).bands)  # empty mask


def test_partial_block_shift_matches_roll_oracle_in_place() -> None:
    rng = np.random.default_rng(7)
    analyzer = SpectrumAnalyzer()
    window_size = round(_RATE * WINDOW_SECONDS)
    fill = rng.uniform(-0.1, 0.1, window_size).astype(np.float32)
    analyzer.update(fill, _RATE, stream_epoch=1)
    retained = analyzer._window
    assert np.array_equal(retained, fill)

    block = rng.uniform(-0.1, 0.1, 100).astype(np.float32)
    expected = np.roll(fill, -block.size)
    expected[-block.size :] = block
    analyzer.update(block, _RATE, stream_epoch=1)

    assert analyzer._window is retained  # begin_recording() relies on buffer identity
    assert np.array_equal(analyzer._window, expected)


def test_quantization_is_clamped_deterministic_and_exactly_eighteen_levels() -> None:
    values = np.array([-1.0, 0.0, 0.5, 1.0, 2.0, np.nan, np.inf, -np.inf, *([0.0] * 10)])

    quantized = quantize_spectrum(values)

    assert len(quantized) == SPECTRUM_BANDS
    assert quantized == (0, 0, 128, 255, 255, 0, 255, 0, *([0] * 10))


@pytest.mark.parametrize("samples", [object(), "audio", {"left": 1}])
def test_an_unreadable_block_leaves_the_window_and_frame_intact(samples: object) -> None:
    analyzer = SpectrumAnalyzer()
    expected = analyzer.update(np.zeros(512, dtype=np.float32), _RATE, stream_epoch=0)

    assert analyzer.update(samples, _RATE, stream_epoch=0) == expected


def test_resetting_forgets_the_stream_so_the_next_block_reconfigures() -> None:
    """A reset analyzer must not carry the previous device's samples into the
    first frame of the next recording.
    """
    analyzer = SpectrumAnalyzer()
    loud = analyzer.update(_tone(1000.0, 0.5), _RATE, stream_epoch=0)
    assert max(loud) > 0

    analyzer.reset()
    first = analyzer.update(np.zeros(0, dtype=np.float32), _RATE, stream_epoch=0)

    assert first == (0,) * SPECTRUM_BANDS


def test_beginning_a_recording_before_any_block_has_nothing_to_clear() -> None:
    analyzer = SpectrumAnalyzer()

    analyzer.begin_recording()

    assert analyzer.update(np.zeros(0, dtype=np.float32), _RATE, stream_epoch=0) == (
        (0,) * SPECTRUM_BANDS
    )


def _room_noise(seconds: float, gain_db: float) -> np.ndarray:
    """Steady noise with band levels near -80 dBFS at 0 dB gain."""
    rng = np.random.default_rng(1)
    return _at_rms(rng.standard_normal(round(seconds * _RATE)), -70.0 + gain_db)


def _speech(seconds: float, gain_db: float) -> np.ndarray:
    """A 120 Hz voice with 3.5 syllables a second, over the room noise."""
    times = np.arange(round(seconds * _RATE)) / _RATE
    voice = sum(np.sin(2 * np.pi * 120 * k * times) / k for k in range(1, 45))
    voice *= np.clip(np.sin(2 * np.pi * 3.5 * times), 0.0, 1.0)
    return _at_rms(voice, -45.0 + gain_db) + _room_noise(seconds, gain_db)


def _at_rms(samples: np.ndarray, dbfs: float) -> np.ndarray:
    return samples / np.sqrt(np.mean(samples**2)) * 10 ** (dbfs / 20)


def _mean_bar(analyzer: SpectrumAnalyzer, samples: np.ndarray, *, stream_epoch: int = 1) -> float:
    """Feed *samples* in capture blocks and return the mean bar height, 0 to 1."""
    size = round(_RATE * WINDOW_SECONDS)
    frames = [
        analyzer.update(block, _RATE, stream_epoch=stream_epoch, elapsed=size / _RATE)
        for block in samples[: samples.size // size * size].reshape(-1, size)
    ]
    return float(np.mean(frames)) / 255


@pytest.mark.parametrize("gain_db", [_QUIET_GAIN, _LOUD_GAIN])
def test_quiet_speech_moves_the_bars_and_room_noise_does_not(gain_db: float) -> None:
    analyzer = SpectrumAnalyzer()

    assert _mean_bar(analyzer, _room_noise(4, gain_db)) < 0.02
    assert _mean_bar(analyzer, _speech(4, gain_db)) > 0.1
    _mean_bar(analyzer, _room_noise(0.5, gain_db))  # the last syllable falls
    assert _mean_bar(analyzer, _room_noise(4, gain_db)) < 0.02


@pytest.mark.parametrize("restart", ["recording", "epoch", "reset"])
def test_the_learned_floor_stays_over_a_new_recording_and_a_new_stream(restart: str) -> None:
    analyzer = SpectrumAnalyzer()
    _mean_bar(analyzer, _room_noise(2, _QUIET_GAIN))
    learned = _mean_bar(analyzer, _speech(0.3, _QUIET_GAIN))
    _mean_bar(analyzer, _room_noise(2, _QUIET_GAIN))

    if restart == "recording":
        analyzer.begin_recording()
    elif restart == "reset":
        analyzer.reset()
    epoch = 2 if restart == "epoch" else 1

    assert learned > 0.1
    # The first syllable shows at once: nothing has to be learned again.
    again = _mean_bar(analyzer, _speech(0.3, _QUIET_GAIN), stream_epoch=epoch)
    assert again == pytest.approx(learned, abs=0.02)


def test_speech_shows_after_a_change_to_a_quieter_microphone() -> None:
    analyzer = SpectrumAnalyzer()
    _mean_bar(analyzer, _speech(4, _LOUD_GAIN))
    analyzer.begin_recording()

    assert _mean_bar(analyzer, _speech(2, _QUIET_GAIN), stream_epoch=2) > 0.1


@pytest.mark.parametrize("onset", [0, 400, 500], ids=["block_start", "in_block", "block_end"])
def test_sound_after_digital_silence_does_not_fill_the_bars(onset: int) -> None:
    """A muted microphone sends zeros, and the sound can start inside a block."""
    sound = _speech(4, _LOUD_GAIN)
    direct = _mean_bar(SpectrumAnalyzer(), sound)
    silence = np.zeros(3 * _RATE // 512 * 512 + onset)

    after_silence = SpectrumAnalyzer()
    assert _mean_bar(after_silence, silence[: silence.size - onset]) == 0
    assert _mean_bar(after_silence, np.concatenate([silence[:onset], sound])) == pytest.approx(
        direct, abs=0.03
    )


def test_the_bars_settle_after_the_room_gets_louder() -> None:
    analyzer = SpectrumAnalyzer()
    _mean_bar(analyzer, _room_noise(2, _QUIET_GAIN))

    assert _mean_bar(analyzer, _room_noise(1, _QUIET_GAIN + 20)) > 0.1
    _mean_bar(analyzer, _room_noise(7, _QUIET_GAIN + 20))
    assert _mean_bar(analyzer, _room_noise(2, _QUIET_GAIN + 20)) < 0.02


def test_a_sustained_loud_signal_stays_visible() -> None:
    analyzer = SpectrumAnalyzer()
    signal = _tone(1000.0, 0.02)

    first = analyzer.update(signal, _RATE, stream_epoch=1)
    for _ in range(SPECTRUM_FPS * 120):
        last = analyzer.update(signal, _RATE, stream_epoch=1)

    assert max(first) > 0
    assert max(last) == pytest.approx(max(first), abs=1)
