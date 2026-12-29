# SPDX-License-Identifier: GPL-3.0-or-later
"""JSON and CSV export to standard output or a real file."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from types import SimpleNamespace

import pytest

from stenographer.cli.stats.handler import _export as run
from stenographer.cli.stats.handler import cmd_stats
from stenographer.lib.analytics.filters import Filters

from .conftest import checkpoint


def test_json_export_to_stdout_carries_the_matching_records(seed, capsys):
    store = seed(
        checkpoint("hotkey-1", source="hotkey", recognized_words=5),
        checkpoint("file-1", source="file", recognized_words=7),
    )

    assert run(SimpleNamespace(format="json", output=None), store, Filters()) == 0

    out = capsys.readouterr().out
    assert out.endswith("\n")
    payload = json.loads(out)
    assert [record["id"] for record in payload["records"]] == ["hotkey-1"]
    assert payload["records"][0]["metrics"]["recognized_words"] == 5


def test_csv_export_to_stdout_is_a_single_trailing_newline_document(seed, capsys):
    store = seed(checkpoint("hotkey-1", source="hotkey", recognized_words=5))

    assert run(SimpleNamespace(format="csv", output=None), store, Filters()) == 0

    out = capsys.readouterr().out
    # export_csv already ends in a newline; print must not add a second one.
    assert not out.endswith("\n\n")
    rows = list(csv.DictReader(io.StringIO(out)))
    assert len(rows) == 1
    assert rows[0]["id"] == "hotkey-1"
    assert rows[0]["recognized_words"] == "5"
    assert rows[0]["context.model"] == "medium.en"


def _record_with_format_ms(seed, analytics_home):
    """A history record from a version that still measured ``format_ms``."""
    store = seed(checkpoint("old-1", source="hotkey", recognized_words=5))
    with sqlite3.connect(analytics_home) as db:
        db.execute(
            "UPDATE utterances SET metrics=?",
            (json.dumps({"recognized_words": 5, "format_ms": 1.5}),),
        )
    db.close()
    return store


@pytest.mark.parametrize("export_format", ["json", "csv"])
def test_an_old_record_with_format_ms_still_exports(export_format, seed, analytics_home, capsys):
    store = _record_with_format_ms(seed, analytics_home)

    assert run(SimpleNamespace(format=export_format, output=None), store, Filters()) == 0

    out = capsys.readouterr().out
    if export_format == "json":
        [record] = json.loads(out)["records"]
        assert record["metrics"] == {"recognized_words": 5, "format_ms": 1.5}
    else:
        [row] = csv.DictReader(io.StringIO(out))
        assert (row["recognized_words"], row["format_ms"]) == ("5", "1.5")


def test_an_old_record_with_format_ms_still_summarizes(stats_args, seed, analytics_home, capsys):
    _record_with_format_ms(seed, analytics_home)

    assert cmd_stats(stats_args("summary")) == 0

    out = capsys.readouterr().out
    assert "Recognized words: 5" in out
    assert "format_ms" not in out


def test_export_to_a_file_writes_there_and_confirms_destination(seed, tmp_path, capsys):
    store = seed(checkpoint("hotkey-1", source="hotkey", recognized_words=5))
    target = tmp_path / "export" / "analytics.json"
    target.parent.mkdir()

    assert run(SimpleNamespace(format="json", output=str(target)), store, Filters()) == 0

    assert capsys.readouterr().out == f"Exported statistics to {target}\n"
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert [record["id"] for record in payload["records"]] == ["hotkey-1"]
