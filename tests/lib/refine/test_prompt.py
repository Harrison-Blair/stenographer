# SPDX-License-Identifier: GPL-3.0-or-later
"""What the few-shot examples teach must be what the output guard accepts.

The benchmark found that the examples, not the rules, are what move the model,
so an example that demonstrates something the guard refuses would teach the
model to produce replies the stage then throws away.
"""

from __future__ import annotations

import re

import pytest

from stenographer.lib.refine.prompt import FEW_SHOT_EXAMPLES
from stenographer.lib.refine.response import guard


@pytest.mark.parametrize(("spoken", "cleaned"), FEW_SHOT_EXAMPLES)
def test_every_example_answer_passes_the_guard_against_its_own_input(spoken, cleaned):
    assert guard(spoken, cleaned) == cleaned


@pytest.mark.parametrize(("spoken", "cleaned"), FEW_SHOT_EXAMPLES)
def test_every_example_answer_is_plain_running_text(spoken, cleaned):
    """The cleanup adds no lists and no paragraph breaks."""
    assert "\n" not in cleaned
    assert not re.match(r"\s*(?:[-*\u2022]|\d+[.)])\s", cleaned)
