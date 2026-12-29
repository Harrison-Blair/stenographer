# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the file engine that the hub services own."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace


class FakeJob:
    def __init__(self, path: Path):
        self.id = f"file-{path.stem}"
        self.state = "queued"

    def cancel(self):
        self.state = "cancelled"
        return True


class FakeFilesEngine:
    def __init__(self):
        self.jobs = []
        self.submitted = []
        self.closed = False

    def submit(self, path: Path, **options):
        job = FakeJob(path)
        self.jobs.append(job)
        self.submitted.append((path, options))
        return job

    def close(self):
        self.closed = True


def test_hub_services_create_the_file_engine_lazily_and_close_it(tmp_path):
    from stenographer.cli.hub.services import HubServices
    from stenographer.lib.config.models import Config

    engines = []

    def make_engine(_config, *, platform):
        assert platform.data_dir({}, Path.home()) == tmp_path
        engine = FakeFilesEngine()
        engines.append(engine)
        return engine

    platform = SimpleNamespace(data_dir=lambda _env, _home: tmp_path)
    services = HubServices(Config.defaults(), platform, files_engine_factory=make_engine)

    assert services.files_jobs == ()
    assert not services.files_running
    job = services.submit_file(tmp_path / "voice.wav", diarize=False)
    assert len(engines) == 1
    assert services.files_jobs == (job,)
    assert services.files_running
    assert engines[0].submitted == [(tmp_path / "voice.wav", {"diarize": False})]

    assert services.cancel_file(job)
    assert not services.files_running
    services.close_files()
    assert engines[0].closed
    assert services.files_jobs == ()


def test_a_file_job_after_a_save_uses_the_new_cleanup_server_and_a_queued_job_the_old(tmp_path):
    from stenographer.cli.hub.services import HubServices
    from stenographer.lib.config.models import Config
    from stenographer.lib.files.engine import FilesEngine
    from tests.lib.files.test_engine import (
        FakeFilesPlatform,
        FakeSegmenter,
        _audio,
        _file_asr_process,
        _wait_for,
    )

    used = []

    class Refiner:
        def will_refine(self, _text):
            return False

    def make_refiner(config):
        used.append((config.refine.host, config.refine.model))
        return Refiner()

    def make_engine(config, *, platform):
        return FilesEngine(
            config,
            platform=platform,
            segmenter_factory=FakeSegmenter,
            refiner_factory=make_refiner,
        )

    decoding, release = threading.Event(), threading.Event()
    platform = FakeFilesPlatform(
        tmp_path / "data", _file_asr_process(started=decoding, release=release)
    )
    before = Config.defaults()
    refine = replace(before.refine, host="http://10.0.0.5:11434", model="new-model")
    services = HubServices(before, platform, files_engine_factory=make_engine)
    try:
        running = services.submit_file(_audio(tmp_path / "a.wav"), diarize=False, refine=True)
        assert decoding.wait(5)
        queued = services.submit_file(_audio(tmp_path / "b.wav"), diarize=False, refine=True)
        services.update_config(replace(before, refine=refine))
        after = services.submit_file(_audio(tmp_path / "c.wav"), diarize=False, refine=True)
        release.set()
        for job in (running, queued, after):
            _wait_for(job, "completed")
    finally:
        release.set()
        services.close_files()
    old = (before.refine.host, before.refine.model)
    assert used == [old, old, ("http://10.0.0.5:11434", "new-model")]
