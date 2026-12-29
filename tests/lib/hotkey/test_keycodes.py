# SPDX-License-Identifier: GPL-3.0-or-later
"""The core key table loads from its generated data file and is self-consistent.

Pure and OS-free: the Linux drift test proves the data still matches evdev;
this proves the loader and its mapping are sound anywhere.
"""

from __future__ import annotations

from stenographer.lib.hotkey.keycodes import KEY_CODES


def test_table_is_populated():
    assert len(KEY_CODES) > 0


def test_every_name_carries_a_key_or_button_prefix():
    prefixes = ("KEY_", "BTN_")
    assert [n for n in KEY_CODES if not n.startswith(prefixes)] == []
