# SPDX-License-Identifier: GPL-3.0-or-later
"""Untrusted replies traverse production parsing and fail-open delivery."""

from __future__ import annotations

import json
import logging

import pytest

from stenographer.lib.refine.errors import (
    RefineRejectedError,
    RefineResponseError,
    RefineTransportError,
)
from stenographer.lib.refine.response import refined_text
from stenographer.lib.refine.results import OUTCOME_FAILED, OUTCOME_REJECTED
from tests.lib.refine.helpers import _answer, _refiner
from tests.lib.refine.helpers import transport as transport

SPOKEN = "The request was rejected by the server because the credentials had expired. "
EDITED = "The server rejected the request because the credentials expired."


def test_rejected_reply_falls_back_without_logging_dictation(transport, caplog):
    spoken = "Only investigate private_job.py and do not change it. "
    candidate = '```\n"private_job.py"\n```'
    transport["reply"] = _answer(candidate)
    refiner = _refiner(min_words=1)
    with caplog.at_level(logging.DEBUG):
        assert refiner.refine(spoken) == spoken
    assert refiner.last_result.outcome == OUTCOME_REJECTED
    assert "private_job" not in caplog.text
    assert candidate not in caplog.text
    assert spoken not in caplog.text


def test_cancellation_keeps_the_reply_from_delivery(transport):
    transport["reply"] = _answer(EDITED)
    refiner = _refiner()
    assert refiner.refine(SPOKEN, cancelled=lambda: True) == SPOKEN
    assert transport["calls"] == []


@pytest.mark.parametrize("failure", ["transport", "parsing"])
def test_technical_failures_preserve_transcript_privately(transport, caplog, failure):
    if failure == "transport":
        transport["raise"] = RefineTransportError("connection failed")
    else:
        transport["reply"] = b'{"message":{"content":null}}'
    refiner = _refiner()
    with caplog.at_level(logging.DEBUG):
        assert refiner.refine(SPOKEN) == SPOKEN
    assert refiner.last_result.outcome == OUTCOME_FAILED
    assert SPOKEN not in caplog.text


@pytest.mark.parametrize(
    ("output", "reason"),
    [("", "empty"), (" \n ", "empty"), (f"\"'{EDITED}'\"", "wrapped")],
)
def test_empty_and_double_wrapped_outputs_are_rejected(output, reason):
    with pytest.raises(RefineRejectedError, match=reason):
        refined_text(_answer(output), SPOKEN)


def test_truncated_reply_is_never_deliverable():
    payload = json.dumps({"done_reason": "length", "message": {"content": EDITED}})
    with pytest.raises(RefineRejectedError, match="truncated"):
        refined_text(payload, SPOKEN)


@pytest.mark.parametrize(
    "payload",
    ["not JSON", "null", "[]", "42", "{}", '{"message":null}', '{"message":{"content":[]}}'],
)
def test_wrong_response_shapes_have_private_fixed_errors(payload):
    with pytest.raises(RefineResponseError) as caught:
        refined_text(payload, SPOKEN)
    assert SPOKEN not in str(caught.value)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "é # ? % & ; +\n__proto__ constructor toString "
        "hasOwnProperty prototype .. %2e%2e%2f /tmp/demo",
        "word " * 10000,
    ],
    ids=["empty", "whitespace", "special-text", "long-text-50000"],
)
def test_arbitrary_user_text_is_data_in_the_request(text):
    from stenographer.lib.refine.request import build_messages

    messages = build_messages(text)
    assert messages[-1] == {"role": "user", "content": text}


@pytest.mark.parametrize(
    "wrapper", ['"{}"', "'{}'", "\u201c{}\u201d", "\u2018{}\u2019", "```text\n{}\n```"]
)
def test_one_wrapper_can_wrap_a_reply(wrapper):
    output = wrapper.format(EDITED)
    assert (
        refined_text(
            _answer(output),
            SPOKEN,
        )
        == EDITED
    )
