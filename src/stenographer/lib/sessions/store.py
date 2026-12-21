# SPDX-License-Identifier: GPL-3.0-or-later
"""Read and manage saved live sessions."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from stenographer.lib.live.transcript_line import TranscriptLine, transcript_order
from stenographer.lib.sessions.errors import (
    SessionNotFoundError,
    SessionSourceError,
    SessionWriteCancelledError,
    StaleRevisionError,
)
from stenographer.lib.sessions.exporter import export_transcript, render_transcript
from stenographer.lib.sessions.models import SessionDetail, SessionSummary
from stenographer.lib.sessions.persistence import (
    DIARIZE_KEY,
    SPEAKER_PASS_FAILED_KEY,
    atomic_write_private,
    write_private_temporary,
    write_session_json,
)
from stenographer.lib.sessions.reader import (
    current_revision,
    list_session_ids,
    read_session,
    read_transcript,
    session_directory,
    session_metadata,
    session_started_at,
    session_title,
    source_file_path,
)

_SOURCE_SUFFIX = re.compile(r"[A-Za-z0-9]{1,8}\Z")
_RECORDED_SOURCES = ("mic.flac", "system.flac")
_LOCKS: dict[Path, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


def _session_lock(directory: Path) -> threading.RLock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(directory, threading.RLock())


def _folder_signature(directory: Path) -> frozenset[tuple[str, int, int, int, int, int]]:
    """Return what a read depends on; ``st_ctime_ns`` also moves on a permission change."""
    signature = set()
    with os.scandir(directory) as entries:
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                # An atomic write renamed its temporary file after the scan listed it, or the
                # folder cannot be searched. The read reports what this means for the session.
                continue
            signature.add(
                (
                    entry.name,
                    info.st_ino,
                    info.st_size,
                    info.st_mode,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )
            )
    return frozenset(signature)


class SessionStore:
    """Access session folders below an explicit sessions root."""

    def __init__(self, sessions_root: str | Path) -> None:
        self.root = Path(sessions_root).expanduser().resolve(strict=False)
        self._search_texts: dict[str, tuple[tuple, tuple[str, ...]]] = {}
        self._summaries: dict[str, tuple[frozenset, SessionSummary]] = {}

    def _directory(self, session_id: str) -> Path:
        directory = session_directory(self.root, session_id)
        if directory is None:
            raise SessionNotFoundError(f"session not found: {session_id}")
        return directory

    def list_sessions(self) -> tuple[SessionSummary, ...]:
        """Return session summaries, newest first.

        A summary stays in memory while the stat result of each file in its session folder stays
        the same, so a change by any process, also of permissions, reads the session again.
        """
        session_ids = list_session_ids(self.root)
        for gone in self._summaries.keys() - set(session_ids):
            del self._summaries[gone]
        summaries = []
        for session_id in session_ids:
            directory = session_directory(self.root, session_id)
            if directory is None:
                continue
            # Before the read: a write during the read then fails the next comparison.
            signature = _folder_signature(directory)
            cached = self._summaries.get(session_id)
            if cached is None or cached[0] != signature:
                summary = read_session(directory, session_id).summary
                cached = self._summaries[session_id] = (signature, summary)
            summaries.append(cached[1])
        return tuple(summaries)

    def search(self, query: str) -> tuple[str, ...]:
        """Return the IDs of sessions whose title or current transcript holds the query.

        The match ignores case, and the IDs come newest first. A blank query matches every
        session. The text of each current revision stays only in memory, keyed by session ID,
        revision file, and its ``mtime_ns``. An unreadable session is skipped.
        """
        session_ids = list_session_ids(self.root)
        for gone in self._search_texts.keys() - set(session_ids):
            del self._search_texts[gone]
        if not query.strip():
            return tuple(session_ids)
        needle = query.casefold()
        return tuple(
            session_id
            for session_id in session_ids
            if any(needle in text for text in self._searchable_texts(session_id))
        )

    def read(self, session_id: str) -> SessionDetail:
        """Read the transcript and derive the talk time of each speaker."""
        return read_session(self._directory(session_id), session_id)

    def write_revision(
        self,
        session_id: str,
        lines: Iterable[TranscriptLine],
        *,
        method: str,
        expected_revision: str,
        revision_name: str | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> str:
        """Save replacement lines as a new current revision when the read revision is current.

        The JSONL and Markdown files go to private temporary names first, then to their
        final names, and ``session.json`` is replaced last. An error or a cancel at any
        step removes each file that this call made.
        """
        directory = self._directory(session_id)
        revised = sorted(lines, key=transcript_order)
        with _session_lock(self.root / session_id):
            original = directory / "transcript.jsonl"
            if not original.is_file():
                raise FileNotFoundError(f"original transcript is missing: {original}")
            metadata = self._metadata_to_write(directory)
            current, _, _ = current_revision(directory)
            if current != expected_revision:
                raise StaleRevisionError(
                    f"session {session_id} changed since it was read: "
                    f"expected {expected_revision}, found {current}"
                )
            filename = self._next_revision_name(directory)
            if revision_name is not None and revision_name != filename:
                raise StaleRevisionError(
                    f"session {session_id} changed since it was read: "
                    f"expected next revision {revision_name}, found {filename}"
                )
            markdown_name = filename.removesuffix(".jsonl") + ".md"
            directory.chmod(0o700)
            jsonl = render_transcript(revised, "jsonl").encode("utf-8")
            markdown = render_transcript(revised, "md").encode("utf-8")
            metadata = {
                **metadata,
                "current_revision": filename,
                "method": method.strip(),
            }
            made: list[Path] = []
            try:
                made.append(write_private_temporary(directory, filename, jsonl))
                self._check_cancel(should_cancel)
                made.append(write_private_temporary(directory, markdown_name, markdown))
                self._check_cancel(should_cancel)
                os.replace(made[0], directory / filename)
                made[0] = directory / filename
                self._check_cancel(should_cancel)
                os.replace(made[1], directory / markdown_name)
                made[1] = directory / markdown_name
                self._check_cancel(should_cancel)
                write_session_json(directory, metadata)
            except BaseException:
                for path in made:
                    with contextlib.suppress(OSError):
                        path.unlink(missing_ok=True)
                raise
        return filename

    @staticmethod
    def _metadata_to_write(directory: Path) -> dict:
        """Return ``session.json`` to update; an absent file gives an empty object.

        A file that is not a regular file or not a JSON object raises, so a write never
        replaces metadata that it could not read.
        """
        metadata_path = directory / "session.json"
        try:
            metadata_mode = metadata_path.lstat().st_mode
        except FileNotFoundError:
            return {}
        if not stat.S_ISREG(metadata_mode):
            raise ValueError(f"session metadata is not a regular file: {metadata_path}")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            raise ValueError(f"session metadata is not an object: {metadata_path}")
        return metadata

    def set_title(
        self,
        session_id: str,
        title: str,
        *,
        source: str = "user",
        only_if: Callable[[str | None, str | None], bool] | None = None,
    ) -> bool:
        """Store the title and its source (``model`` or ``user``); a blank title removes both.

        ``only_if`` gets the stored title and source, read under the session lock; when it
        returns false, nothing is written. Return whether the title was written.
        """
        if source not in {"model", "user"}:
            raise ValueError(f"unknown title source: {source}")
        with _session_lock(self.root / session_id):
            # Inside the lock: a session deleted before the write raises SessionNotFoundError.
            directory = self._directory(session_id)
            metadata = self._metadata_to_write(directory)
            if only_if is not None:
                current = session_title(metadata)
                stored_source = metadata.get("title_source") if current is not None else None
                if not only_if(current, stored_source):
                    return False
            # A session without session.json reads its first transcript; keep that.
            metadata.setdefault("current_revision", "transcript.jsonl")
            cleaned = " ".join(title.split())
            if cleaned:
                metadata["title"] = cleaned
                metadata["title_source"] = source
            else:
                metadata.pop("title", None)
                metadata.pop("title_source", None)
            write_session_json(directory, metadata)
        return True

    def next_revision_name(self, session_id: str) -> str:
        """Return the file name that the next revision of this session gets."""
        directory = self._directory(session_id)
        with _session_lock(self.root / session_id):
            return self._next_revision_name(directory)

    def create_file_session(
        self,
        source: str | Path,
        *,
        started_at: datetime,
        duration_seconds: float,
        lines: Iterable[TranscriptLine],
        should_cancel: Callable[[], bool] | None = None,
        speaker_pass_failed: bool = False,
        diarize: bool | None = None,
    ) -> str:
        """Make a file session folder with a private copy of the source and its transcript.

        *diarize* records whether the job separated speakers. An error or a cancel
        removes the folder that this call made.
        """
        source = Path(source).expanduser()
        rows = tuple(lines)
        if started_at.tzinfo is None:
            started_at = started_at.replace(tzinfo=UTC)
        started_at = started_at.astimezone(UTC)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        while True:
            session_id = started_at.strftime("%Y%m%dT%H%M%SZ")
            directory = self.root / session_id
            try:
                directory.mkdir(mode=0o700)
                break
            except FileExistsError:
                started_at += timedelta(seconds=1)
        try:
            with _session_lock(self.root / session_id):
                directory.chmod(0o700)
                suffix = source.suffix[1:]
                extension = suffix.lower() if _SOURCE_SUFFIX.fullmatch(suffix) else "bin"
                source_file = f"source.{extension}"
                fd = os.open(directory / source_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as output, source.open("rb") as input_stream:
                    shutil.copyfileobj(input_stream, output)
                    output.flush()
                    os.fsync(output.fileno())
                (directory / source_file).chmod(0o600)
                self._check_cancel(should_cancel)
                atomic_write_private(
                    directory / "transcript.jsonl",
                    render_transcript(rows, "jsonl").encode("utf-8"),
                )
                self._check_cancel(should_cancel)
                atomic_write_private(
                    directory / "transcript.md", render_transcript(rows, "md").encode("utf-8")
                )
                self._check_cancel(should_cancel)
                metadata = {
                    "current_revision": "transcript.jsonl",
                    "duration_seconds": float(duration_seconds),
                    "kind": "file",
                    "source_file": source_file,
                    "source_name": source.name,
                }
                if speaker_pass_failed:
                    metadata[SPEAKER_PASS_FAILED_KEY] = True
                if diarize is not None:
                    metadata[DIARIZE_KEY] = diarize
                write_session_json(directory, metadata)
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        return session_id

    def source_audio(self, session_id: str) -> Path:
        """Return the validated copied source audio of a file session."""
        directory = self._directory(session_id)
        metadata = session_metadata(directory)
        if metadata.get("kind") != "file":
            raise SessionSourceError(f"session is not a file session: {session_id}")
        source = source_file_path(directory, metadata)
        if source is None:
            raise SessionSourceError(f"source audio is missing or invalid: {session_id}")
        return source

    def revision_target(self, path: str | Path) -> tuple[str, str] | None:
        """Return the session and source that a file job revises, or None for a new session.

        The source is ``mic`` or ``system`` for a recorded source directly in a session
        folder, or ``file`` for the copied source of a file session.
        """
        try:
            resolved = Path(path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        directory = resolved.parent
        if directory.parent != self.root:
            return None
        session_id = directory.name
        if session_directory(self.root, session_id) is None:
            return None
        if resolved.name in _RECORDED_SOURCES:
            return session_id, resolved.name.removesuffix(".flac")
        metadata = session_metadata(directory)
        if metadata.get("kind") == "file" and source_file_path(directory, metadata) == resolved:
            return session_id, "file"
        return None

    def export(self, session_id: str, output_folder: str | Path, format: str) -> Path:
        """Export the current transcript to the requested output folder."""
        detail = read_session(self._directory(session_id), session_id)
        return export_transcript(
            detail.lines,
            output_folder,
            format,
            filename=session_id,
        )

    def delete(self, session_id: str) -> None:
        """Delete one explicitly named session folder below the sessions root."""
        directory = self._directory(session_id)
        with _session_lock(self.root / session_id):
            shutil.rmtree(directory)

    def rename_speaker(self, session_id: str, speaker_id: str, name: str) -> str:
        """Save a new revision with the selected speaker's display name changed."""
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("speaker name must not be empty")
        with _session_lock(self.root / session_id):
            detail = read_session(self._directory(session_id), session_id)
            if not any(line.speaker_id == speaker_id for line in detail.lines):
                raise ValueError(f"speaker not found: {speaker_id}")
            renamed = tuple(
                replace(line, label=cleaned_name) if line.speaker_id == speaker_id else line
                for line in detail.lines
            )
            return self.write_revision(
                session_id, renamed, method="rename", expected_revision=detail.revision
            )

    def rename_label(self, session_id: str, speaker_id: str, name: str) -> str:
        """Save one new revision with each speaker that shares this speaker's name renamed."""
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("speaker name must not be empty")
        with _session_lock(self.root / session_id):
            detail = read_session(self._directory(session_id), session_id)
            labels = {line.speaker_id: line.label for line in detail.lines}
            if speaker_id not in labels:
                raise ValueError(f"speaker not found: {speaker_id}")
            renamed = tuple(
                replace(line, label=cleaned_name) if line.label == labels[speaker_id] else line
                for line in detail.lines
            )
            return self.write_revision(
                session_id, renamed, method="rename", expected_revision=detail.revision
            )

    def _searchable_texts(self, session_id: str) -> tuple[str, ...]:
        directory = session_directory(self.root, session_id)
        if directory is None:
            return ()
        try:
            revision, path, _ = current_revision(directory)
            key = (revision, path.lstat().st_mtime_ns, self._metadata_mtime(directory))
            path.open("rb").close()
        except OSError:
            self._search_texts.pop(session_id, None)
            return ()
        cached = self._search_texts.get(session_id)
        if cached is not None and cached[0] == key:
            return cached[1]
        metadata = session_metadata(directory)
        titles = (session_id, session_started_at(session_id).strftime("%Y-%m-%d %H:%M"))
        if metadata.get("kind") == "file":
            name = metadata.get("source_name")
            if isinstance(name, str):
                titles += (name,)
        else:
            titles += (session_started_at(session_id).astimezone().strftime("%d %b %H:%M"),)
        title = session_title(metadata)
        if title is not None:
            titles += (title,)
        lines, _ = read_transcript(path)
        texts = tuple(text.casefold() for text in (*titles, *(line.text for line in lines)))
        self._search_texts[session_id] = (key, texts)
        return texts

    @staticmethod
    def _metadata_mtime(directory: Path) -> int | None:
        """Return the ``mtime_ns`` of ``session.json``: a new title changes only that file."""
        try:
            return (directory / "session.json").lstat().st_mtime_ns
        except FileNotFoundError:
            return None

    @staticmethod
    def _next_revision_name(directory: Path) -> str:
        number = 2
        while any(
            (directory / f"transcript.r{number}.{suffix}").exists() for suffix in ("jsonl", "md")
        ):
            number += 1
        return f"transcript.r{number}.jsonl"

    @staticmethod
    def _check_cancel(should_cancel: Callable[[], bool] | None) -> None:
        if should_cancel is not None and should_cancel():
            raise SessionWriteCancelledError("session write was cancelled")
