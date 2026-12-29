# SPDX-License-Identifier: GPL-3.0-or-later
"""A live source that stops delivering audio: the pure watch and the session report."""

from __future__ import annotations

import logging
import time
from queue import Queue

import numpy as np
import pytest

from stenographer.lib.live.source_watch import SILENT_SECONDS, SourceWatch
from stenographer.lib.platform.errors import MicCaptureError
from tests.lib.live.test_live_session import RATE, FakeClock, _make_session


def test_a_source_is_silent_after_five_seconds_without_a_block():
    watch = SourceWatch()
    watch.started("mic", 100.0)
    watch.started("system", 100.0)
    watch.block("system", 104.0, 512)

    assert watch.silent(104.9) == ()
    assert watch.silent(105.0) == ("mic",)
    assert watch.silent(109.0) == ("mic", "system")


def test_check_reports_each_change_once():
    watch = SourceWatch()
    watch.started("mic", 0.0)

    assert watch.check(4.0) == ((), ())
    assert watch.check(5.0) == (("mic",), ())
    assert watch.check(9.0) == ((), ())
    watch.block("mic", 9.5, 512)
    assert watch.check(10.0) == ((), ("mic",))
    assert watch.check(11.0) == ((), ())
    assert watch.check(14.5) == (("mic",), ())


def test_a_stopped_source_is_never_silent_and_a_block_does_not_start_it():
    watch = SourceWatch()
    watch.started("mic", 0.0)
    watch.check(SILENT_SECONDS)
    watch.stopped("mic")
    watch.block("mic", 1.0, 512)

    assert watch.silent(100.0) == ()
    assert watch.check(100.0) == ((), ())


def _arrivals(size, seconds, *, delay=0.05, start=0.0, lost=(0.0, 0.0), late=(0.0, 0.0, 0.0)):
    """The ``(index, time)`` of each delivered block of *size* samples.

    ``lost`` is the start and the length of a loss. ``late`` is the start, the end
    and the extra delay of a stall that loses nothing and catches up at its end.
    """
    first, count = (round(part * RATE / size) for part in lost)
    arrivals = []
    for index in range(round(seconds * RATE / size)):
        if first <= index < first + count:
            continue
        now = start + (index + 1) * size / RATE + delay
        if late[0] <= now < late[1]:
            now = min(now + late[2], late[1])
        arrivals.append((index, now))
    return arrivals


def _corrections(size, arrivals):
    """The ``(time, lost samples)`` that the watch reports for *arrivals*."""
    watch = SourceWatch()
    watch.started("mic", 0.0)
    reports = [(now, watch.block("mic", now, size)) for _index, now in arrivals]
    return [(now, lost) for now, lost in reports if lost]


@pytest.mark.parametrize(("size", "seconds", "samples"), [(1600, 0.4, 6400), (1536, 0.096, 1536)])
def test_lost_audio_is_reported_once_30_to_60_seconds_later(size, seconds, samples):
    corrections = _corrections(size, _arrivals(size, 150, lost=(48.0, seconds)))

    assert [lost for _now, lost in corrections] == [samples]
    assert 78.0 <= corrections[0][0] <= 108.5


def test_small_losses_of_one_source_are_corrected_together():
    # One block of 0.032 s is lost at 20 s and one at 100 s: each is below the limit.
    arrivals = [(index, now) for index, now in _arrivals(512, 200) if index not in (625, 3125)]
    corrections = _corrections(512, arrivals)

    assert [lost for _now, lost in corrections] == [1024]
    assert 130.0 <= corrections[0][0] <= 160.5


@pytest.mark.parametrize(
    "delivery",
    [
        pytest.param({"late": (59.0, 61.0, float("inf"))}, id="2 s stop and a burst"),
        pytest.param({"late": (39.0, 51.0, 0.32)}, id="12 s at 0.32 s behind"),
        pytest.param({"delay": 0.25}, id="steady delay from the start"),
        pytest.param({"lost": (20.0, 0.04)}, id="loss below the limit"),
    ],
)
def test_a_late_source_that_lost_no_audio_gets_no_correction(delivery):
    assert _corrections(640, _arrivals(640, 150, **delivery)) == []


# The last block before the outage ends a window that starts with the run, or one that
# starts with the first block.
@pytest.mark.parametrize("start", [29.952, 30.048])
def test_blocks_that_queue_after_an_outage_do_not_make_the_correction_longer(start):
    # 970 blocks are lost; the first blocks after them all arrive at 61.632 s.
    arrivals = _arrivals(512, 150, lost=(start, 31.04), late=(60.0, 61.632, float("inf")))

    assert [lost for _now, lost in _corrections(512, arrivals)] == [970 * 512]


def _play(rig, clock, size, arrivals, order=("mic", "system")):
    """Deliver blocks of ones: ``size`` and ``arrivals`` are by source."""
    events = [(now, order.index(s), s) for s in arrivals for _index, now in arrivals[s]]
    for now, _order, source in sorted(events):
        clock.now = now
        capture = rig.recorder if source == "mic" else rig.system
        capture.on_block(np.ones(size[source], dtype=np.float32))


def _heard(rig):
    """Record the samples that the voice detector of each source gets."""
    heard = {}
    for segmenter in rig.segmenters:
        chunks = heard[segmenter.source] = []
        segmenter.accept = lambda samples, chunks=chunks: chunks.append(samples) or []
    return heard


def _saved(rig, source):
    return [samples for name, samples in rig.writer.audio if name == source]


def _silence(chunks):
    """The start and the length in samples of the one silence between blocks of ones."""
    zeros = np.flatnonzero(np.concatenate(chunks) == 0)
    assert zeros.size, "no silence was added"
    assert zeros[-1] - zeros[0] + 1 == zeros.size, "more than one silence was added"
    return int(zeros[0]), int(zeros.size)


class PassingEchoFilter:
    """An echo filter that records its input and gives the microphone audio back."""

    cleaned_samples = raw_samples = 0

    def __init__(self):
        self.taken = {"mic": [], "system": []}

    def start(self, source, position):
        pass

    def stop(self, source):
        return []

    def mic(self, samples):
        self.taken["mic"].append(samples)
        return [samples]

    def system(self, samples):
        self.taken["system"].append(samples)
        return []


def _passing_filter(monkeypatch):
    import stenographer.lib.live.live_session as live_session

    echo = PassingEchoFilter()
    monkeypatch.setattr(live_session, "EchoFilter", lambda: echo)
    return echo


def test_each_source_gets_its_own_lost_time_in_its_file_and_its_echo_position(
    monkeypatch, tmp_path, caplog
):
    clock = FakeClock()
    echo = _passing_filter(monkeypatch)
    rig = _make_session(monkeypatch, tmp_path, clock=clock, echo_filter=True)
    _heard(rig)
    try:
        with caplog.at_level(logging.INFO, logger="stenographer.lib.live.live_session"):
            _play(
                rig,
                clock,
                {"mic": 1536, "system": 1600},
                {
                    "mic": _arrivals(1536, 150, lost=(72.0, 0.096)),
                    "system": _arrivals(1600, 150, lost=(20.0, 0.4)),
                },
            )
        assert _silence(_saved(rig, "system"))[1] == 6400
        assert _silence(echo.taken["system"])[1] == 6400
        assert _silence(_saved(rig, "mic"))[1] == 1536
        assert _silence(echo.taken["mic"])[1] == 1536
    finally:
        rig.session.stop()
    lines = [r for r in caplog.records if "audio_gap_filled" in r.getMessage()]
    assert [(r.levelno, r.getMessage()) for r in lines] == [
        (logging.INFO, "live: audio_gap_filled source=system seconds=0.4"),
        (logging.INFO, "live: audio_gap_filled source=mic seconds=0.096"),
    ]


@pytest.mark.parametrize("echo_filter", [True, False])
@pytest.mark.parametrize("source", ["mic", "system"])
def test_the_silence_reaches_each_reader_of_the_source_before_the_block(
    monkeypatch, tmp_path, source, echo_filter
):
    clock = FakeClock()
    echo = _passing_filter(monkeypatch)
    rig = _make_session(
        monkeypatch,
        tmp_path,
        clock=clock,
        mic=source == "mic",
        system=source == "system",
        echo_filter=echo_filter,
    )
    heard = _heard(rig)
    streamed = []
    rig.diarizer.streams[source].push = streamed.append
    offered = Queue()
    rig.session.add_block_listener(lambda _source, samples: offered.put(samples))
    capture = rig.recorder if source == "mic" else rig.system
    arrivals = _arrivals(1600, 80, lost=(20.0, 0.4))
    try:
        for _index, now in arrivals:
            clock.now = now
            capture.on_block(np.ones(1600, dtype=np.float32))
            # The real block comes last, also after a silence.
            assert streamed[-1].all()
            # The meter and the listeners get the real block only.
            assert rig.session.levels_dbfs[source] == 0.0
            assert offered.get(timeout=2).tolist() == [1.0] * 1600
        assert offered.empty()

        readers = {
            "file": _saved(rig, source),
            "detector": heard[source],
            "speaker stream": streamed,
        }
        if echo_filter:
            readers["filter"] = echo.taken[source]
        places = {name: _silence(chunks) for name, chunks in readers.items()}
        start, length = places["file"]
        assert set(places.values()) == {(start, length)}
        assert length == 6400
        # It is between two blocks, and every delivered block is still there.
        assert start % 1600 == 0
        assert 50.0 <= start / RATE <= 80.0
        assert np.concatenate(streamed).sum() == len(arrivals) * 1600
    finally:
        rig.session.stop()


@pytest.mark.parametrize("order", [("mic", "system"), ("system", "mic")])
def test_a_stall_at_the_decision_does_not_make_the_silence_longer(monkeypatch, tmp_path, order):
    clock = FakeClock()
    rig = _make_session(monkeypatch, tmp_path, clock=clock)
    heard = _heard(rig)
    try:
        _play(
            rig,
            clock,
            {"mic": 1600, "system": 1600},
            {
                "mic": _arrivals(1600, 150),
                "system": _arrivals(1600, 150, lost=(20.0, 0.4), late=(58.0, 63.0, 0.2)),
            },
            order,
        )
        assert _silence(heard["system"])[1] == 6400
        assert np.concatenate(heard["mic"]).all()
    finally:
        rig.session.stop()


@pytest.mark.parametrize("end", ["pause", "toggle", "failure"])
def test_a_new_run_of_a_source_starts_a_new_count(monkeypatch, tmp_path, end):
    clock = FakeClock()
    rig = _make_session(monkeypatch, tmp_path, clock=clock, mic=False)
    try:
        # The end of the first run comes before the correction: the padding of the
        # file covers the loss, and the next run has a longer steady delay.
        _play(rig, clock, {"system": 1600}, {"system": _arrivals(1600, 50, lost=(45.0, 0.4))})
        clock.now = 51.0
        if end == "pause":
            rig.session.pause()
        elif end == "toggle":
            rig.session.toggle("system")
        else:
            _fail(rig, "system")
        clock.now = 100.0
        if end == "pause":
            rig.session.resume()
        else:
            rig.session.toggle("system")
        later = _arrivals(1600, 100, start=100.0, delay=0.25)
        _play(rig, clock, {"system": 1600}, {"system": later})

        assert np.concatenate(_saved(rig, "system")).all()
    finally:
        rig.session.stop()


def test_a_failed_file_write_does_not_count_as_lost_audio(monkeypatch, tmp_path):
    clock = FakeClock()
    rig = _make_session(monkeypatch, tmp_path, clock=clock, system=False)
    heard = _heard(rig)
    # The real writer refuses to replace an existing audio file.
    (rig.session.path / "mic.flac").touch()
    try:
        _play(rig, clock, {"mic": 1600}, {"mic": _arrivals(1600, 150, lost=(20.0, 0.4))})

        assert rig.session.audio_failed_sources == ("mic",)
        assert _silence(heard["mic"])[1] == 6400
    finally:
        rig.session.stop()


def _rest_of_echo(monkeypatch, tmp_path, lost):
    """The level in dBFS that the voice detector of the microphone gets in a settled
    interval, when the microphone hears only an echo of the system audio."""
    seconds, block = 112, 512
    random = np.random.default_rng(3)
    loudness = np.repeat(random.uniform(0.05, 1, seconds * 10), RATE // 10)
    system = (random.normal(0, 0.1, seconds * RATE) * loudness).astype(np.float32)
    echo_delay = round(0.09 * RATE)
    mic = np.zeros_like(system)
    mic[echo_delay:] = 0.5 * system[:-echo_delay]

    clock = FakeClock()
    rig = _make_session(monkeypatch, tmp_path, clock=clock, echo_filter=True)
    heard = _heard(rig)
    events = [
        (now, source, audio[index * block : (index + 1) * block])
        for source, audio, delay in (("mic", mic, 0.05), ("system", system, 0.15))
        for index, now in _arrivals(block, seconds, delay=delay, lost=lost.get(source, (0, 0)))
    ]
    try:
        for now, source, samples in sorted(events, key=lambda event: event[:2]):
            clock.now = now
            (rig.recorder if source == "mic" else rig.system).on_block(samples)
    finally:
        rig.session.stop()
    detected = np.concatenate(heard["mic"])
    # Every sample came out, with the silence in the place of the lost audio.
    assert detected.size == seconds * RATE
    settled = slice(90 * RATE, 110 * RATE)
    levels = [
        10 * np.log10(np.mean(np.square(audio[settled], dtype=np.float64)))
        for audio in (detected, mic)
    ]
    assert np.isfinite(levels).all()
    return levels


def test_the_real_echo_filter_works_again_after_a_loss(monkeypatch, tmp_path):
    intact, echo = _rest_of_echo(monkeypatch, tmp_path / "intact", {})
    assert intact < echo - 10

    rest = {
        f"{source} {seconds} s": _rest_of_echo(
            monkeypatch, tmp_path / f"{source}-{seconds}", {source: (20.0, seconds)}
        )[0]
        - intact
        for source, seconds in (("system", 0.4), ("mic", 0.096), ("mic", 3.0))
    }
    assert {case: rise for case, rise in rest.items() if rise > 3} == {}


def test_the_session_shows_a_silent_source_until_audio_returns(monkeypatch, tmp_path):
    clock = FakeClock()
    rig = _make_session(monkeypatch, tmp_path, clock=clock)
    try:
        rig.recorder.emit(1)
        rig.system.emit(1)
        clock.now = 4.0
        rig.system.emit(1)
        clock.now = 5.0

        assert rig.session.silent_sources == ("mic",)

        rig.recorder.emit(1)
        assert rig.session.silent_sources == ()
        assert rig.recorder.running
    finally:
        rig.session.stop()


def test_a_paused_session_has_no_silent_source(monkeypatch, tmp_path):
    clock = FakeClock()
    rig = _make_session(monkeypatch, tmp_path, clock=clock)
    try:
        rig.session.pause()
        clock.now = 60.0

        assert rig.session.silent_sources == ()
    finally:
        rig.session.stop()


def test_the_session_logs_one_warning_and_the_return(monkeypatch, tmp_path, caplog):
    import stenographer.lib.live.live_session as live_session

    monkeypatch.setattr(live_session, "_WATCH_INTERVAL_SECONDS", 0.01)
    clock = FakeClock()
    with caplog.at_level(logging.INFO, logger="stenographer.lib.live.live_session"):
        rig = _make_session(monkeypatch, tmp_path, clock=clock, system=False)
        try:
            clock.now = 6.0
            _wait_for(lambda: "live: source_silent" in caplog.text)
            time.sleep(0.05)
            rig.recorder.emit(1)
            _wait_for(lambda: "live: source_resumed" in caplog.text)
        finally:
            rig.session.stop()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert [r.getMessage() for r in warnings] == ["live: source_silent source=mic seconds=5"]


def test_a_mic_capture_failure_turns_the_mic_off_and_keeps_system(monkeypatch, tmp_path, caplog):
    rig = _make_session(monkeypatch, tmp_path)
    try:
        with caplog.at_level(logging.WARNING, logger="stenographer.lib.live.live_session"):
            rig.recorder.on_block(MicCaptureError("pw-record exited unexpectedly with status 1"))

        assert rig.session.source_states == {"mic": "off", "system": "on"}
        assert "live: mic_source_failed" in caplog.text
        assert rig.session.silent_sources == ()
    finally:
        rig.session.stop()


def _wait_for(condition) -> None:
    deadline = time.monotonic() + 2
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.parametrize("source", ["mic", "system"])
def test_a_source_that_fails_before_start_returns_is_not_watched(monkeypatch, tmp_path, source):
    from stenographer.lib.platform.errors import SystemAudioCaptureError

    clock = FakeClock()
    rig = _make_session(
        monkeypatch,
        tmp_path,
        clock=clock,
        mic=source == "mic",
        system=source == "system",
        start=False,
    )
    if source == "mic":
        rig.recorder.start = lambda target, on_block: on_block(MicCaptureError("pw-record exited"))
    else:
        rig.system.start = lambda on_block: on_block(SystemAudioCaptureError("pw-record exited"))
    try:
        rig.session.start()
        assert rig.session.source_states[source] == "off"
        clock.now = 6.0

        assert rig.session.silent_sources == ()
    finally:
        rig.session.stop()


def _record_warnings(session) -> list[str]:
    """The warning items that Record's speaker bar shows for *session*."""
    from types import SimpleNamespace

    from stenographer.cli.hub.record_screen import RecordScreen

    screen = SimpleNamespace(_rename_busy=lambda _session: False)
    items = RecordScreen._speaker_items(screen, session, (), ())
    return [item.plain for item in items if item.plain.startswith("!")]


def _fail(rig, source: str) -> None:
    from stenographer.lib.platform.errors import SystemAudioCaptureError

    if source == "mic":
        rig.recorder.on_block(MicCaptureError("pw-record exited unexpectedly with status 1"))
    else:
        rig.system.on_block(SystemAudioCaptureError("pw-record exited unexpectedly with status 1"))


@pytest.mark.parametrize("source", ["mic", "system"])
def test_record_shows_a_source_whose_capture_fails_as_stopped(monkeypatch, tmp_path, source):
    clock = FakeClock()
    rig = _make_session(monkeypatch, tmp_path, clock=clock)
    try:
        _fail(rig, source)
        clock.now = 6.0  # past the silence time: stopped only, never also no audio

        assert rig.session.source_states[source] == "off"
        warnings = [text for text in _record_warnings(rig.session) if f" {source} " in text]
        assert warnings == [f"! {source} stopped: pw-record exited unexpectedly with status 1"]
    finally:
        rig.session.stop()
    assert _record_warnings(rig.session) == warnings


@pytest.mark.parametrize("source", ["mic", "system"])
def test_record_shows_a_source_that_fails_before_start_returns_as_stopped(
    monkeypatch, tmp_path, source
):
    from stenographer.lib.platform.errors import SystemAudioCaptureError

    rig = _make_session(monkeypatch, tmp_path, start=False)
    if source == "mic":
        rig.recorder.start = lambda target, on_block: on_block(MicCaptureError("pw-record exited"))
    else:
        rig.system.start = lambda on_block: on_block(SystemAudioCaptureError("pw-record exited"))
    try:
        rig.session.start()
        assert _record_warnings(rig.session) == [f"! {source} stopped: pw-record exited"]
    finally:
        rig.session.stop()


def test_availability_can_change_between_construction_and_start(monkeypatch, tmp_path):
    rig = _make_session(monkeypatch, tmp_path, start=False)
    rig.system.availability = False, "no system output"
    try:
        rig.session.start()
        assert rig.recorder.running and not rig.system.running
        assert _record_warnings(rig.session) == ["! system stopped: no system output"]
    finally:
        rig.session.stop()


def test_a_source_the_user_turns_off_shows_no_warning(monkeypatch, tmp_path):
    clock = FakeClock()
    rig = _make_session(monkeypatch, tmp_path, clock=clock)
    try:
        rig.session.toggle("mic")
        clock.now = 6.0
        assert rig.session.source_states["mic"] == "off"
        assert [text for text in _record_warnings(rig.session) if " mic " in text] == []
    finally:
        rig.session.stop()


def test_the_stopped_warning_ends_when_the_user_turns_the_source_on_again(monkeypatch, tmp_path):
    rig = _make_session(monkeypatch, tmp_path)
    try:
        _fail(rig, "mic")
        assert _record_warnings(rig.session) == [
            "! mic stopped: pw-record exited unexpectedly with status 1"
        ]

        rig.session.toggle("mic")

        assert rig.session.source_states["mic"] == "on"
        assert _record_warnings(rig.session) == []
    finally:
        rig.session.stop()


@pytest.mark.parametrize("source", ["mic", "system"])
def test_a_failure_delivered_while_the_user_turns_the_source_off_shows_no_warning(
    monkeypatch, tmp_path, source
):
    # The reader has already seen the child exit; its callback lands during
    # the stop that the user's toggle runs, before the reader is joined.
    rig = _make_session(monkeypatch, tmp_path)
    capture = rig.recorder if source == "mic" else rig.system
    original_stop = capture.stop

    def stop_with_late_failure(*args, **kwargs):
        _fail(rig, source)
        return original_stop(*args, **kwargs)

    capture.stop = stop_with_late_failure
    try:
        rig.session.toggle(source)

        assert rig.session.source_states[source] == "off"
        assert rig.session.failed_sources == ()
        assert f"! {source} stopped" not in _record_warnings(rig.session)
    finally:
        capture.stop = original_stop
        rig.session.stop()


def test_a_start_that_raises_shows_stopped_and_a_failed_retry_shows_it_again(monkeypatch, tmp_path):
    rig = _make_session(monkeypatch, tmp_path, system=False, start=False)
    working_start = rig.recorder.start

    def broken_start(target, on_block):
        raise MicCaptureError("pw-record is not installed")

    rig.recorder.start = broken_start
    try:
        rig.session.start()
        assert rig.session.failed_sources == ("mic",)

        rig.session.toggle("mic")  # on again; the start raises again
        assert rig.session.source_states["mic"] == "off"
        assert rig.session.failed_sources == ("mic",)

        rig.recorder.start = working_start
        rig.session.toggle("mic")  # on again: the capture starts
        assert rig.session.source_states["mic"] == "on"
        assert rig.session.failed_sources == ()
    finally:
        rig.session.stop()


def test_paused_retry_keeps_the_warning_until_capture_starts(monkeypatch, tmp_path):
    rig = _make_session(monkeypatch, tmp_path)
    try:
        _fail(rig, "mic")
        rig.session.pause()
        rig.session.toggle("mic")
        assert rig.session.failed_sources == ("mic",)
        rig.session.resume()
        assert rig.session.source_states["mic"] == "on"
        assert not rig.session.failed_sources
    finally:
        rig.session.stop()


def test_pause_and_resume_keep_a_failure_and_restart_nothing(monkeypatch, tmp_path):
    rig = _make_session(monkeypatch, tmp_path)
    try:
        starts = len(rig.recorder.targets)
        _fail(rig, "mic")
        rig.session.pause()
        assert rig.session.failed_sources == ("mic",)
        rig.session.resume()

        assert rig.session.failed_sources == ("mic",)
        assert rig.session.source_states["mic"] == "off"
        assert len(rig.recorder.targets) == starts
    finally:
        rig.session.stop()
    assert rig.session.failed_sources == ()

    fresh = _make_session(monkeypatch, tmp_path / "next")
    try:
        assert fresh.session.failed_sources == ()
    finally:
        fresh.session.stop()
