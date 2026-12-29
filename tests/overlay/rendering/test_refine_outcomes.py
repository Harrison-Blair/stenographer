# SPDX-License-Identifier: GPL-3.0-or-later
"""The refine outcomes on the overlay."""

from __future__ import annotations

from stenographer.lib.contracts.overlay_state import OverlayState


def test_refine_outcomes_are_transient_states():
    from stenographer.overlay.protocol.ordering import transient_display_seconds

    assert all(
        transient_display_seconds(state) is not None
        for state in (OverlayState.APPLIED, OverlayState.SKIPPED, OverlayState.FALLBACK)
    )
