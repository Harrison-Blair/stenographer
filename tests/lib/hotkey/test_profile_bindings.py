# SPDX-License-Identifier: GPL-3.0-or-later
"""One tracker selects between both dictation bindings."""

from __future__ import annotations

import threading

from stenographer.lib.hotkey.chord_tracker import ChordTracker

from .support import make_tracker

# Default bindings: binding = Right Ctrl (97), general_binding = Right Alt (100).
_DEFAULT_BINDINGS = {"binding": frozenset({97}), "general_binding": frozenset({100})}


def test_one_tracker_reports_the_binding_that_started_each_utterance():
    events = []
    tracker = make_tracker(
        _DEFAULT_BINDINGS,
        on_start=lambda name: events.append(("start", name)),
        on_stop=lambda name: events.append(("stop", name)),
    )

    tracker._key_event(1, 100, 1)
    tracker._key_event(1, 100, 0)
    tracker._key_event(1, 97, 1)
    tracker._key_event(1, 97, 0)

    assert events == [
        ("start", "general_binding"),
        ("stop", "general_binding"),
        ("start", "binding"),
        ("stop", "binding"),
    ]


def test_release_wait_covers_a_partly_held_binding():
    tracker = ChordTracker(
        bindings={"binding": frozenset({97}), "general_binding": frozenset({100, 30})},
        on_binding_start=lambda _name: None,
        on_binding_stop=lambda _name: None,
        lock=threading.RLock(),
    )
    tracker._held_by_device[1] = {30}
    tracker._held = {30}
    assert tracker.wait_binding_released(timeout=0.0) is False


def test_stopping_press_waits_for_its_binding_before_callback_returns():
    waits: list[bool] = []
    recording = False

    def start(_name: str) -> None:
        nonlocal recording
        if recording:
            recording = False
            waits.append(tracker.wait_binding_released(timeout=0.0))
            return
        recording = True

    tracker = make_tracker(_DEFAULT_BINDINGS, on_start=start)
    tracker._key_event(1, 97, 1)
    tracker._key_event(1, 97, 0)
    tracker._key_event(1, 100, 1)

    assert waits == [False]
    assert tracker.wait_binding_released(timeout=0.0) is False
    tracker._key_event(1, 100, 0)
    assert tracker.wait_binding_released(timeout=0.0) is True


def test_release_wait_covers_another_binding_still_held_after_the_session_one():
    # Hold: hold Right Ctrl, press Right Alt, release Right Ctrl. The session
    # binding is released but Right Alt would still modify the paste.
    tracker = make_tracker(_DEFAULT_BINDINGS)
    tracker._key_event(1, 97, 1)
    tracker._key_event(1, 100, 1)
    tracker._key_event(1, 97, 0)

    assert tracker.wait_binding_released(timeout=0.0) is False
    tracker._key_event(1, 100, 0)
    assert tracker.wait_binding_released(timeout=0.0) is True
