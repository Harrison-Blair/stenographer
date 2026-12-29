# SPDX-License-Identifier: GPL-3.0-or-later
"""The integration suite is opt-in: nothing marked runs without the flag.

`*_smoke.py` modules import at module scope what they exercise for real (evdev,
uinput, pty/termios, the ASR model, Xlib). Skipping those has to happen at
collection time so the imports never run in the unit suite; a marker-based skip
would already have imported the module. Integration tests in any other file are
collected and then skipped by :func:`pytest_runtest_setup`.

The unit suite is also fenced off from the user's own directories, from the
network and from the dictation service: see :func:`_isolate_host_directories`,
:func:`_block_outbound_connections` and :func:`refused_service_restarts`.
"""

from __future__ import annotations

import os
import pathlib
import socket
import subprocess

import pytest

#: XDG paths take precedence over the home directory, so redirecting them
#: moves every resolved path without touching ``HOME``. ``XDG_CACHE_HOME`` is
#: not read by this project; redirecting it keeps third-party caches out too.
_HOST_DIRECTORY_VARS = (
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR",
)


@pytest.fixture(autouse=True)
def _isolate_host_directories(request, tmp_path_factory):
    """Point every host directory at a fresh temporary tree for unit tests.

    A unit test that reaches a real code path — ``stenographer transcribe``
    opening an analytics session, ``doctor`` naming a log, anything resolving
    the configuration path — otherwise writes into the user's own
    ``~/.local/state/stenographer``, ``~/.config/stenographer`` and
    ``~/.local/share/stenographer``. That happened: file-sourced analytics rows
    from suite runs accumulated in the real database, and stub model files
    landed in the real data dir. Tests marked ``integration`` are exempt,
    because using the real host state is exactly what they are for.

    Each guard of this file has its own patch context, so that
    ``monkeypatch.undo()`` in a test lifts none of them.
    """

    if request.node.get_closest_marker("integration") is not None:
        yield
        return
    base = tmp_path_factory.mktemp("host")
    with pytest.MonkeyPatch.context() as patch:
        for name in _HOST_DIRECTORY_VARS:
            patch.setenv(name, str(base / name.casefold()))
        # An inherited override would defeat every redirect above.
        patch.delenv("STENOGRAPHER_CONFIG", raising=False)
        yield


#: The address families a unit test must never dial. Everything else is left
#: alone on purpose: ``AF_UNIX`` carries Wayland, X11, PulseAudio/PipeWire and
#: journald, and blocking it would break the overlay and platform suites.
_NETWORK_FAMILIES = frozenset({socket.AF_INET, socket.AF_INET6})

#: The real callables, captured before any test can replace them.
_REAL_CONNECT = socket.socket.connect
_REAL_CONNECT_EX = socket.socket.connect_ex


def _describe(address: object) -> str:
    """``host:port`` for the tuples both INET families use. PURE."""

    if isinstance(address, tuple) and len(address) >= 2:
        return f"{address[0]}:{address[1]}"
    return repr(address)


def _refuse(address: object) -> None:
    pytest.fail(
        f"a unit test tried to connect to {_describe(address)}. "
        "The unit suite is offline: it must not depend on a server, a model "
        "host or the internet being there. Stub the client. Marking the test "
        "`integration` is the other answer, but it costs more than it looks: "
        "an integration test also gives up the host-directory isolation in "
        "`tests/conftest.py`, "
        "CI never runs it (`-m 'not integration'`), and with "
        "`STENOGRAPHER_INTEGRATION=1` it runs with both fences down."
    )


def _guard(real):
    def connect(self, address, *args, **kwargs):
        if self.family in _NETWORK_FAMILIES:
            _refuse(address)
        return real(self, address, *args, **kwargs)

    return connect


_connect = _guard(_REAL_CONNECT)
_connect_ex = _guard(_REAL_CONNECT_EX)


def _create_connection(address, *args, **kwargs):
    # Always an INET connection by definition, and guarded here as well as at
    # ``connect`` so the failure names the address the caller asked for rather
    # than whichever resolved address was dialled first.
    _refuse(address)


@pytest.fixture(autouse=True)
def _block_outbound_connections(request):
    """Turn any outbound TCP connection from a unit test into a failure.

    A default ``Config`` now enables the Ollama-backed refine stage, so objects
    built from ``Config.defaults()`` began quietly POSTing to a real server on
    the developer's own machine; the transport error that came back was
    swallowed and nothing said a word. The guard sits at the socket layer
    rather than at ``urlopen`` so that it is proxy-proof — with ``http_proxy``
    set, one of those "loopback" requests left the machine entirely — and so
    that it catches anything bypassing urllib.

    ``pytest.fail`` raises a ``BaseException``, which matters: the code paths
    this catches are wrapped in ``except Exception`` handlers that would
    otherwise absorb it. Tests marked ``integration`` are exempt, because
    reaching a real host is exactly what they are for. ``socket.getaddrinfo``
    is left alone — resolving a name is not connecting to it, and blocking it
    reports the wrong problem.
    """

    if request.node.get_closest_marker("integration") is not None:
        yield
        return
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket.socket, "connect", _connect)
        patch.setattr(socket.socket, "connect_ex", _connect_ex)
        patch.setattr(socket, "create_connection", _create_connection)
        yield


#: The real start of a child process, captured before any test can replace it.
_REAL_POPEN_INIT = subprocess.Popen.__init__


def _restarts_a_service(command: object) -> bool:
    """Whether *command* is a ``systemctl ... restart``, as a list or as a shell line. PURE."""

    if isinstance(command, (str, bytes, os.PathLike)):
        words = os.fsdecode(command).split()
    else:
        words = [os.fsdecode(word) for word in command]
    return bool(words) and pathlib.PurePath(words[0]).name == "systemctl" and "restart" in words


@pytest.fixture(autouse=True)
def refused_service_restarts(request):
    """Fail a unit test that reaches the real restart of the dictation service.

    The hub restarts the service after a save, and the user of this machine may
    dictate while the suite runs. The guard sits at the start of the child
    process, so an imported alias of the restart does not pass it. The refusal
    is a ``BaseException``, but a hub worker can still keep it from the test, so
    the teardown fails the test too.
    Yields the list of refused restarts; only the test of this guard empties it.
    """

    refused: list[str] = []
    if request.node.get_closest_marker("integration") is not None:
        yield refused
        return

    message = (
        "a unit test reached the real restart of stenographer.service. "
        "Give the hub a fake service, as `tests/cli/hub/support.py` does."
    )

    def start(self, args, *rest, **kwargs):
        if _restarts_a_service(args):
            refused.append(message)
            pytest.fail(message)
        _REAL_POPEN_INIT(self, args, *rest, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(subprocess.Popen, "__init__", start)
        yield refused
    if refused:
        pytest.fail(message)


@pytest.fixture
def drain_analytics():
    def drain(session):
        # Verify persistence independently of the daemon's two-second shutdown
        # budget, allowing for slow CI disks while retaining a bounded failure.
        assert session.close(timeout=15)

    return drain


@pytest.fixture
def analytics_session(request, drain_analytics):
    from stenographer.lib.analytics.session import AnalyticsSession

    def create(path, **kwargs):
        session = AnalyticsSession(path, **kwargs)
        request.addfinalizer(lambda: drain_analytics(session))
        return session

    return create


@pytest.fixture
def ollama_wire(monkeypatch):
    """A fake Ollama behind the refine transport: every chat body it is sent, decoded.

    It lists no resident model, so a refiner warms the model first, and it
    answers every POST with an empty reply, which the refiner rejects and
    fails open on. Tests read ``chats`` for the exact JSON that went on the
    wire to ``/api/chat``.
    """

    import io
    import json

    from stenographer.lib.refine import client

    chats: list[dict] = []

    def urlopen(request, timeout=None):
        url = request.full_url
        if url.endswith("/api/ps"):
            return io.BytesIO(json.dumps({"models": []}).encode())
        body = json.loads(request.data)
        if url.endswith("/api/chat"):
            chats.append(body)
        return io.BytesIO(json.dumps({"message": {"content": ""}}).encode())

    monkeypatch.setattr(client, "_open", urlopen)
    return chats


def pytest_ignore_collect(collection_path: pathlib.Path) -> bool | None:
    if collection_path.name.endswith("_smoke.py"):
        return os.environ.get("STENOGRAPHER_INTEGRATION") != "1"
    return None


def pytest_runtest_setup(item: pytest.Item) -> None:
    if (
        item.get_closest_marker("integration") is not None
        and os.environ.get("STENOGRAPHER_INTEGRATION") != "1"
    ):
        pytest.skip("integration suite requires STENOGRAPHER_INTEGRATION=1")
