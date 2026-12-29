# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import json
import os
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from stenographer.lib.live.session_writer import SessionWriter
from stenographer.lib.live.transcript_line import TranscriptLine
from stenographer.lib.sessions import SessionNotFoundError, SessionStore, export_transcript
from tests.lib.sessions.helpers import write_unknown_length_flac


def _line(start: float, end: float, speaker_id: str, label: str, text: str) -> TranscriptLine:
    return TranscriptLine(
        start=start,
        end=end,
        wall="2026-03-02T04:05:07+00:00",
        source="system" if speaker_id != "you" else "mic",
        speaker_id=speaker_id,
        label=label,
        text=text,
    )


def _write_session(data_root, started_at, *, finish=True):
    writer = SessionWriter.open(data_root, started_at)
    writer.write_audio("mic", np.full(16000, 0.25, dtype=np.float32))
    writer.write_audio("system", np.zeros(32000, dtype=np.float32))
    writer.append_line(_line(0.0, 0.5, "speaker-1", "Speaker 1", "first placeholder"))
    writer.append_line(_line(1.0, 2.0, "speaker-1", "Speaker 1", "second placeholder"))
    writer.append_line(_line(0.5, 1.0, "you", "You", "third placeholder"))
    writer.relabel({"speaker-1": "Alice"})
    if finish:
        writer.close()
    return writer.path


def test_list_and_read_sessions_returns_metrics_renames_and_speakers(tmp_path):
    started = datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC)
    older = _write_session(tmp_path, started)
    newer = _write_session(tmp_path, started + timedelta(minutes=1))
    store = SessionStore(tmp_path / "sessions")

    sessions = store.list_sessions()

    assert [session.session_id for session in sessions] == [newer.name, older.name]
    summary = sessions[0]
    assert summary.started_at == started + timedelta(minutes=1)
    assert summary.duration_seconds == 2.0
    assert summary.speaker_count == 2
    assert summary.audio_size_bytes == sum(
        (newer / name).stat().st_size for name in ("mic.flac", "system.flac")
    )
    assert not summary.interrupted

    detail = store.read(newer.name)

    assert [line.label for line in detail.lines] == ["Alice", "You", "Alice"]
    assert detail.talk_time == {"Alice": 1.5, "You": 0.5}
    # The summary lists the speakers by talk time, most first.
    assert summary.speakers == ("Alice", "You")
    assert summary.title is None and summary.title_source is None


def test_meeting_order_matches_across_markdown_revisions_library_and_export(tmp_path):
    writer = SessionWriter.open(tmp_path, datetime(2026, 3, 2, tzinfo=UTC))
    arriving = [
        _line(9, 10, "speaker-1", "Speaker 1", "later"),
        _line(2, 3, "speaker-1", "Speaker 1", "system"),
        _line(2, 5, "you", "You", "long"),
        _line(2, 4, "you", "You", "first"),
        _line(2, 4, "you", "You", "second"),
    ]
    for line in arriving:
        writer.append_line(line)
    writer.relabel({"you": "Alice"})
    writer.close()
    folder = writer.path
    events = [json.loads(row) for row in (folder / "transcript.jsonl").read_text().splitlines()]
    assert [row["text"] for row in events[:-1]] == [line.text for line in arriving]
    assert events[-1]["type"] == "rename"
    store = SessionStore(folder.parent)
    expected = ["first", "second", "long", "system", "later"]
    assert [line.text for line in store.read(folder.name).lines] == expected
    revision = store.write_revision(
        folder.name, arriving, method="diarization", expected_revision="transcript.jsonl"
    )
    markdown = folder / "transcript.md"
    assert "**Alice:** first" in markdown.read_text()
    for path in [
        markdown,
        (folder / revision).with_suffix(".md"),
        store.export(folder.name, tmp_path / "exports", "txt"),
    ]:
        assert [
            row.split()[-1] for row in path.read_text().splitlines() if row.startswith("[")
        ] == expected


def test_revisions_preserve_originals_and_rename_current_lines(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    original_jsonl = (session / "transcript.jsonl").read_bytes()
    original_markdown = (session / "transcript.md").read_bytes()
    store = SessionStore(tmp_path / "sessions")
    lines = store.read(session.name).lines
    revised_lines = tuple(
        replace(line, text="revised placeholder") if line.speaker_id == "speaker-1" else line
        for line in lines
    )

    revision = store.write_revision(
        session.name, revised_lines, method="re-transcribe", expected_revision="transcript.jsonl"
    )

    assert revision == "transcript.r2.jsonl"
    assert (session / "transcript.jsonl").read_bytes() == original_jsonl
    assert (session / "transcript.md").read_bytes() == original_markdown
    assert json.loads((session / "session.json").read_text(encoding="utf-8")) == {
        "current_revision": "transcript.r2.jsonl",
        "kind": "rec",
        "method": "re-transcribe",
    }
    assert "revised placeholder" in (session / "transcript.r2.md").read_text(encoding="utf-8")
    assert store.read(session.name).revision == revision

    renamed_revision = store.rename_speaker(session.name, "speaker-1", "Bob")
    detail = store.read(session.name)

    assert renamed_revision == "transcript.r3.jsonl"
    assert [line.label for line in detail.lines] == ["Bob", "You", "Bob"]
    assert detail.revision == renamed_revision
    assert (session / "transcript.jsonl").read_bytes() == original_jsonl
    assert (session / "transcript.r2.jsonl").read_text(encoding="utf-8").count("Alice") == 2

    for _ in range(7):
        revision = store.write_revision(
            session.name,
            detail.lines,
            method="relabel",
            expected_revision=store.read(session.name).revision,
        )
    assert revision == "transcript.r10.jsonl"
    assert store.read(session.name).revision == revision


def test_session_and_shared_exporters_write_all_formats_privately(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    store = SessionStore(tmp_path / "sessions")
    output = tmp_path / "exports"

    formats = ("md", "jsonl", "srt", "txt")
    exported = {format: store.export(session.name, output, format) for format in formats}

    assert set(exported) == {"md", "jsonl", "srt", "txt"}
    assert all(path.parent == output and path.exists() for path in exported.values())
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in exported.values())
    assert "**Alice:**" in exported["md"].read_text(encoding="utf-8")
    json_lines = [
        json.loads(row) for row in exported["jsonl"].read_text(encoding="utf-8").splitlines()
    ]
    assert [row["label"] for row in json_lines] == ["Alice", "You", "Alice"]
    assert "00:00:00,000 --> 00:00:00,500" in exported["srt"].read_text(encoding="utf-8")
    assert "[00:00:00] Alice:" in exported["txt"].read_text(encoding="utf-8")

    direct = export_transcript(
        [
            TranscriptLine(
                start=0.0,
                end=0.5,
                wall="2026-03-02T04:05:07+00:00",
                source="mic",
                speaker_id="you",
                label="You",
                text="file placeholder",
            )
        ],
        output,
        "txt",
        filename="file-result",
    )
    assert direct.name == "file-result.txt"
    assert "You: file placeholder" in direct.read_text(encoding="utf-8")


def test_delete_requires_session_id_and_does_not_follow_external_links(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("preserve", encoding="utf-8")
    (session / "outside-link").symlink_to(outside, target_is_directory=True)
    store = SessionStore(tmp_path / "sessions")

    store.delete(session.name)

    assert not session.exists()
    assert sentinel.read_text(encoding="utf-8") == "preserve"
    try:
        store.delete("../outside")
    except SessionNotFoundError:
        pass
    else:
        raise AssertionError("a path outside the sessions root was accepted")
    assert sentinel.exists()


def test_revision_and_export_paths_keep_private_permissions(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    store = SessionStore(tmp_path / "sessions")

    revision = store.write_revision(
        session.name,
        store.read(session.name).lines,
        method="relabel",
        expected_revision="transcript.jsonl",
    )
    exported = store.export(session.name, tmp_path / "new-export-folder", "txt")

    assert session.stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "sessions").stat().st_mode & 0o777 == 0o700
    assert (session / revision).stat().st_mode & 0o777 == 0o600
    assert (session / revision.replace(".jsonl", ".md")).stat().st_mode & 0o777 == 0o600
    assert (session / "session.json").stat().st_mode & 0o777 == 0o600
    assert exported.parent.stat().st_mode & 0o777 == 0o700
    assert exported.stat().st_mode & 0o777 == 0o600


def test_partial_session_is_listed_and_read_without_crashing(tmp_path):
    session = tmp_path / "sessions" / "20260302T040506Z"
    session.mkdir(parents=True)
    transcript = session / "transcript.jsonl"
    transcript.write_bytes(
        (
            json.dumps(
                {
                    "start": 0.0,
                    "end": 0.5,
                    "wall": "2026-03-02T04:05:07+00:00",
                    "source": "mic",
                    "speaker_id": "you",
                    "label": "You",
                    "text": "placeholder",
                }
            )
            + "\n{truncated\n"
        ).encode("utf-8")
        + b"\xff"
    )
    (session / "mic.flac").write_bytes(b"partial audio")
    store = SessionStore(tmp_path / "sessions")

    sessions = store.list_sessions()
    detail = store.read(session.name)

    assert len(sessions) == 1
    assert sessions[0].interrupted
    assert detail.summary.interrupted
    assert len(detail.lines) == 1


def test_a_track_of_unknown_length_adds_no_duration_and_keeps_its_size(tmp_path):
    # system.flac has an unknown length.
    writer = SessionWriter.open(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    writer.write_audio("mic", np.full(48000, 0.25, dtype=np.float32))
    writer.append_line(_line(0.0, 2.0, "you", "You", "placeholder"))
    writer.close()
    write_unknown_length_flac(writer.path / "system.flac")
    store = SessionStore(tmp_path / "sessions")

    summary = store.read(writer.path.name).summary

    assert summary.duration_seconds == 3.0
    assert not summary.interrupted
    assert summary.audio_size_bytes == sum(
        (writer.path / name).stat().st_size for name in ("mic.flac", "system.flac")
    )


def test_a_session_with_the_old_mic_diarization_record_reads_and_renames(tmp_path):
    started = datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC)
    writer = SessionWriter.open(tmp_path, started)
    writer.write_audio("mic", np.full(16000, 0.25, dtype=np.float32))
    writer.append_line(
        replace(_line(0.0, 0.5, "room-1", "Room 1", "first placeholder"), source="mic")
    )
    writer.close()
    metadata = json.loads((writer.path / "session.json").read_text())
    (writer.path / "session.json").write_text(json.dumps({**metadata, "diarize_mic": True}))
    store = SessionStore(tmp_path / "sessions")

    assert not store.read(writer.path.name).summary.interrupted

    store.rename_speaker(writer.path.name, "room-1", "Dana")

    renamed = store.read(writer.path.name)
    assert renamed.revision == "transcript.r2.jsonl"
    assert [line.label for line in renamed.lines] == ["Dana"]


@pytest.mark.parametrize("content", [b"{truncated", b"[]", b"\xff"])
def test_revision_refuses_to_replace_invalid_metadata(tmp_path, content):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    metadata = session / "session.json"
    metadata.write_bytes(content)
    store = SessionStore(tmp_path / "sessions")

    with pytest.raises((ValueError, UnicodeError)):
        store.rename_speaker(session.name, "speaker-1", "Bob")

    assert metadata.read_bytes() == content
    assert not (session / "transcript.r2.jsonl").exists()
    assert not (session / "transcript.r2.md").exists()


def test_revision_allows_absent_legacy_metadata(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    (session / "session.json").unlink()
    store = SessionStore(tmp_path / "sessions")

    assert store.rename_speaker(session.name, "speaker-1", "Bob") == "transcript.r2.jsonl"
    assert store.read(session.name).lines[0].label == "Bob"


def test_list_sessions_reuses_a_summary_until_a_process_changes_the_session(tmp_path):
    started = datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC)
    path = _write_session(tmp_path, started)
    store = SessionStore(tmp_path / "sessions")
    other_process = SessionStore(tmp_path / "sessions")

    (first,) = store.list_sessions()
    assert store.list_sessions()[0] is first
    assert first.speaker_count == 2 and first.duration_seconds == 2.0

    with (path / "transcript.jsonl").open("a", encoding="utf-8") as transcript:
        record = asdict(_line(2.0, 9.0, "speaker-2", "Speaker 2", "added"))
        transcript.write(json.dumps(record) + "\n")
    (appended,) = store.list_sessions()
    assert appended.speaker_count == 3 and appended.duration_seconds == 9.0

    detail = other_process.read(path.name)
    other_process.write_revision(
        path.name, detail.lines, method="diarization", expected_revision=detail.revision
    )
    (revised,) = store.list_sessions()
    assert revised.label_state == "relabeled"

    (path / "system.flac").unlink()
    (damaged,) = store.list_sessions()
    assert damaged.audio_size_bytes == (path / "mic.flac").stat().st_size

    newer = _write_session(tmp_path, started + timedelta(minutes=1))
    assert [s.session_id for s in store.list_sessions()] == [newer.name, path.name]
    other_process.delete(newer.name)
    assert [s.session_id for s in store.list_sessions()] == [path.name]


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_list_sessions_sees_a_permission_change_on_a_session_file(tmp_path):
    path = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    store = SessionStore(tmp_path / "sessions")
    assert not store.list_sessions()[0].interrupted

    transcript = path / "transcript.jsonl"
    transcript.chmod(0o000)
    try:
        assert store.list_sessions()[0].interrupted
    finally:
        transcript.chmod(0o644)
    assert not store.list_sessions()[0].interrupted


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
def test_list_sessions_keeps_other_sessions_when_a_folder_cannot_be_searched(tmp_path):
    started = datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC)
    blocked = _write_session(tmp_path, started)
    other = _write_session(tmp_path, started + timedelta(minutes=1))
    store = SessionStore(tmp_path / "sessions")
    store.list_sessions()

    blocked.chmod(0o600)
    try:
        summaries = {summary.session_id: summary for summary in store.list_sessions()}
    finally:
        blocked.chmod(0o755)
    assert summaries[blocked.name].interrupted
    assert not summaries[other.name].interrupted


def _shared_name_session(tmp_path):
    started = datetime(2026, 11, 1, tzinfo=UTC)
    writer = SessionWriter.open(tmp_path, started)
    for index, (speaker_id, label) in enumerate(
        (("room-1", "Dana"), ("room-2", "Dana"), ("room-3", "Eve"))
    ):
        writer.append_line(_line(float(index), index + 1.0, speaker_id, label, "alpha bravo"))
    writer.close()
    return SessionStore(tmp_path / "sessions"), writer.path


def test_rename_label_changes_each_speaker_with_that_name_in_one_revision(tmp_path):
    store, path = _shared_name_session(tmp_path)
    before = len(list(path.glob("transcript*.jsonl")))

    store.rename_label(path.name, "room-2", " Diana ")

    labels = {line.speaker_id: line.label for line in store.read(path.name).lines}
    assert labels == {"room-1": "Diana", "room-2": "Diana", "room-3": "Eve"}
    assert len(list(path.glob("transcript*.jsonl"))) == before + 1


@pytest.mark.parametrize(
    ("speaker_id", "name", "message"),
    [("room-1", "  ", "must not be empty"), ("room-9", "Diana", "speaker not found")],
)
def test_rename_label_refuses_without_a_new_revision(tmp_path, speaker_id, name, message):
    store, path = _shared_name_session(tmp_path)
    revision = store.read(path.name).revision

    with pytest.raises(ValueError, match=message):
        store.rename_label(path.name, speaker_id, name)

    assert store.read(path.name).revision == revision


def test_set_title_stores_changes_and_removes_the_title_and_its_source(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    store = SessionStore(tmp_path / "sessions")
    before = json.loads((session / "session.json").read_text(encoding="utf-8"))
    assert "title" not in before

    store.set_title(session.name, "  Venue   booking call ")
    metadata = json.loads((session / "session.json").read_text(encoding="utf-8"))
    assert metadata == {**before, "title": "Venue booking call", "title_source": "user"}
    summary = store.list_sessions()[0]
    assert (summary.title, summary.title_source) == ("Venue booking call", "user")

    store.set_title(session.name, "Budget review", source="model")
    summary = store.read(session.name).summary
    assert (summary.title, summary.title_source) == ("Budget review", "model")

    store.set_title(session.name, "   ")
    metadata = json.loads((session / "session.json").read_text(encoding="utf-8"))
    assert metadata == before
    assert store.list_sessions()[0].title is None


def test_a_title_survives_a_revision_and_a_session_without_session_json_gets_one(tmp_path):
    started = datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC)
    session = _write_session(tmp_path, started)
    store = SessionStore(tmp_path / "sessions")
    store.set_title(session.name, "Kept title")
    detail = store.read(session.name)
    store.write_revision(
        session.name, detail.lines, method="rename", expected_revision=detail.revision
    )
    assert store.read(session.name).summary.title == "Kept title"

    old = _write_session(tmp_path, started + timedelta(minutes=1))
    (old / "session.json").unlink()
    assert not store.read(old.name).summary.interrupted
    store.set_title(old.name, "Old session")
    summary = store.read(old.name).summary
    assert summary.title == "Old session"
    # The new session.json keeps the first transcript current: the session is not damaged.
    assert not summary.interrupted
    assert store.read(old.name).revision == "transcript.jsonl"


def test_set_title_refuses_unreadable_metadata_and_keeps_it(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    store = SessionStore(tmp_path / "sessions")
    (session / "session.json").write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match="not an object"):
        store.set_title(session.name, "Lost")
    assert (session / "session.json").read_text(encoding="utf-8") == "[1, 2]"


def test_a_title_source_other_than_model_or_user_reads_as_none(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    metadata = json.loads((session / "session.json").read_text(encoding="utf-8"))
    metadata.update(title="Imported", title_source="robot")
    (session / "session.json").write_text(json.dumps(metadata), encoding="utf-8")
    summary = SessionStore(tmp_path / "sessions").list_sessions()[0]
    assert (summary.title, summary.title_source) == ("Imported", None)


def test_search_matches_a_new_title_at_once(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    store = SessionStore(tmp_path / "sessions")
    assert store.search("quarterly") == ()
    store.set_title(session.name, "Quarterly planning")
    assert store.search("QUARTERLY") == (session.name,)
    store.set_title(session.name, "")
    assert store.search("quarterly") == ()


def test_set_title_only_if_sees_the_stored_title_and_writes_only_when_it_allows(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    store = SessionStore(tmp_path / "sessions")
    seen = []

    def no_title(title, source):
        seen.append((title, source))
        return title is None

    assert store.set_title(session.name, "First", source="model", only_if=no_title)
    assert not store.set_title(session.name, "Second", source="model", only_if=no_title)
    assert seen == [(None, None), ("First", "model")]
    summary = store.read(session.name).summary
    assert (summary.title, summary.title_source) == ("First", "model")


def test_set_title_on_a_deleted_session_raises_and_makes_no_folder(tmp_path):
    session = _write_session(tmp_path, datetime(2026, 3, 2, 4, 5, 6, tzinfo=UTC))
    store = SessionStore(tmp_path / "sessions")
    store.delete(session.name)
    with pytest.raises(SessionNotFoundError):
        store.set_title(session.name, "Late title", source="model", only_if=lambda *_: True)
    assert not session.exists()
