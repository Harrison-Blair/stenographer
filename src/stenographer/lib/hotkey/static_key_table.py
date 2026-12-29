# SPDX-License-Identifier: GPL-3.0-or-later
"""Platform-independent access to the generated key vocabulary."""

from __future__ import annotations

from stenographer.lib.hotkey.keycodes import KEY_CODES


class StaticKeyTable:
    """:class:`~stenographer.lib.platform.key_table.KeyTable` over the generated table."""

    def code(self, name: str) -> int:
        return KEY_CODES[name]
