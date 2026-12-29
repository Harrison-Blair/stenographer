# SPDX-License-Identifier: GPL-3.0-or-later
"""Binding parsing failures."""

from __future__ import annotations


class BindingError(ValueError):
    """Raised by parse_binding on an empty or unknown key token."""
