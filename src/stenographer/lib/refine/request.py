# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the one Ollama chat request the refine stage makes. PURE: no I/O.

Separated from the refiner so the whole wire body can be asserted in a unit
test without a server, and so swapping a benchmark constant in
:mod:`stenographer.lib.refine.prompt` cannot silently change request *shape*.

``stream`` is false because the stage needs the whole reply before the output
guard can accept it, and ``temperature`` is zero because this is an edit, not a
generation.

``think`` is false unconditionally, and that is load-bearing rather than
tidiness: the benchmark measured a 2.1 s utterance become 8.5 s with thinking
on, and one model spent its entire token budget deliberating and returned an
empty answer. It is sent even to models that cannot think, which accept the
field without complaint.
"""

from __future__ import annotations

import json

from stenographer.lib.refine.prompt import (
    FEW_SHOT_EXAMPLES,
    NUM_PREDICT_BASE,
    NUM_PREDICT_MAX,
    NUM_PREDICT_PER_WORD,
    SYSTEM_PROMPT,
)

USER_AGENT = "stenographer-refine"

#: Leads the one extra system turn a non-empty ``refine.vocabulary`` adds; the
#: terms follow, one per line. Lives here, not in the benchmark prompts.
VOCABULARY_INSTRUCTION = (
    "When any of these terms occurs in the transcript, spell it exactly as written here:"
)


def num_predict_for(words: int) -> int:
    """Cap the reply length relative to the input; cleanup never expands much.

    Scales with the utterance and then stops: a long dictation still needs a
    bounded worst case, since a model that starts looping otherwise spends the
    whole time budget doing it.
    """

    return min(NUM_PREDICT_MAX, NUM_PREDICT_BASE + NUM_PREDICT_PER_WORD * words)


def build_messages(
    text: str,
    *,
    vocabulary: tuple[str, ...] = (),
) -> list[dict[str, str]]:
    """The system turn, the few-shot turns, and the utterance to clean.

    A non-empty *vocabulary* adds one system turn after the benchmark prompt;
    an empty one leaves the messages exactly as they were before it existed.
    """

    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if vocabulary:
        terms = "\n".join(f"- {term}" for term in vocabulary)
        messages.append({"role": "system", "content": f"{VOCABULARY_INSTRUCTION}\n{terms}"})
    for spoken, cleaned in FEW_SHOT_EXAMPLES:
        messages.append({"role": "user", "content": spoken})
        messages.append({"role": "assistant", "content": cleaned})
    messages.append({"role": "user", "content": text})
    return messages


def build_chat_body(
    text: str,
    *,
    model: str,
    words: int,
    keep_alive: int,
    vocabulary: tuple[str, ...] = (),
) -> dict[str, object]:
    """The complete ``/api/chat`` body for one utterance."""

    return {
        "model": model,
        "messages": build_messages(text, vocabulary=vocabulary),
        "stream": False,
        "think": False,
        "keep_alive": keep_alive,
        "options": {"temperature": 0, "num_predict": num_predict_for(words)},
    }


def build_warm_body(*, model: str, keep_alive: int) -> dict[str, object]:
    """A no-token ``/api/generate`` that only resides the model in memory."""

    return {
        "model": model,
        "prompt": "",
        "stream": False,
        "think": False,
        "keep_alive": keep_alive,
        "options": {"num_predict": 0},
    }


def build_unload_body(*, model: str) -> dict[str, object]:
    """``keep_alive = 0`` asks Ollama to release the model immediately."""

    return {"model": model, "prompt": "", "stream": False, "keep_alive": 0}


def encode(body: dict[str, object]) -> bytes:
    """Serialize a request body exactly as it goes on the wire."""

    return json.dumps(body).encode("utf-8")
