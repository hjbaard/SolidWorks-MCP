"""Unit tests for attach.py: which SolidWorks the server attaches to.

The Running Object Table, processes and windows are faked: no SolidWorks needed.
"""

import json
import types

import pytest

from solidworks_mcp import attach
from solidworks_mcp.errors import SolidWorksError
from solidworks_mcp.session import SolidWorksSession


def _sw(revision):
    return types.SimpleNamespace(revision=revision)


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """A fake PC: `procs` {pid: fake SolidWorks} in the ROT, `created` {pid: start
    time}, window titles, and a record of started processes."""
    state = types.SimpleNamespace(procs={}, created={}, titles={}, started=[], next_pid=9000,
                                  start_revision="31.5.0", exits=False)
    monkeypatch.setenv(attach.ENV_STATE_DIR, str(tmp_path))
    monkeypatch.setenv(attach.ENV_EXE, str(tmp_path / "SLDWORKS.exe"))
    (tmp_path / "SLDWORKS.exe").write_text("")
    for name in (attach.ENV_VERSION, attach.ENV_INSTANCE, attach.ENV_ALLOW_SHARED):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(attach, "running", lambda: dict(state.procs))
    monkeypatch.setattr(attach, "revision_of", lambda d: d.revision)
    monkeypatch.setattr(attach, "window_titles", lambda: dict(state.titles))
    monkeypatch.setattr(attach, "started_at", lambda pid: state.created.get(pid))
    monkeypatch.setattr(attach.time, "sleep", lambda s: None)

    class _Process:
        def __init__(self, args, **kwargs):
            self.pid = state.next_pid
            state.next_pid += 1
            state.started.append(args)
            self.returncode = 1
            if not state.exits:
                state.procs[self.pid] = _sw(state.start_revision)
                state.created[self.pid] = 1000 + self.pid

        def poll(self):
            return self.returncode if state.exits else None

    monkeypatch.setattr(attach.subprocess, "Popen", _Process)
    monkeypatch.setattr(attach, "_target", None)
    return state


def _own_state(tmp_path, major, pid, created):
    (tmp_path / f"own_solidworks_{major}.json").write_text(json.dumps({"pid": pid, "started_at": created}))


@pytest.mark.parametrize("text, major", [("2023", 31), ("2026", 34), ("31", 31), (" 33 ", 33),
                                         ("", None), (None, None)])
def test_a_version_is_a_year_or_a_revision_major(text, major):
    assert attach.parse_version(text) == major


@pytest.mark.parametrize("text", ["abc", "1999", "2023 SP5", "100"])
def test_an_unknown_version_is_refused(text):
    with pytest.raises(SolidWorksError, match="not understood"):
        attach.parse_version(text)


def test_the_default_is_any_running_solidworks(machine):
    target = attach.current()
    assert (target.instance, target.major, target.allow_shared) == ("shared", None, True)


def test_settings_come_from_the_environment(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_INSTANCE, "OWN")
    monkeypatch.setenv(attach.ENV_VERSION, "2023")
    target = attach.Target.from_environment()
    assert (target.instance, target.major, target.allow_shared) == ("own", 31, False)
    monkeypatch.setenv(attach.ENV_ALLOW_SHARED, "1")
    assert attach.Target.from_environment().allow_shared is True


def test_an_unknown_instance_is_refused(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_INSTANCE, "mine")
    with pytest.raises(SolidWorksError, match="'shared' or 'own'"):
        attach.Target.from_environment()


def test_without_a_version_the_registered_solidworks_is_used(machine, monkeypatch):
    asked = []
    monkeypatch.setattr(attach.win32com.client, "GetActiveObject",
                        lambda progid: asked.append(progid) or "the default one")
    assert attach.find() == "the default one"
    assert asked == ["SldWorks.Application"]


def test_a_version_picks_that_release_among_several(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_VERSION, "2023")
    machine.procs = {100: _sw("33.1.0"), 200: _sw("31.5.0")}
    assert attach.find() is machine.procs[200]
    assert attach.current().pid == 200


def test_no_running_release_is_a_readable_error_listing_what_runs(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_VERSION, "2023")
    machine.procs = {100: _sw("33.1.0")}
    machine.titles = {100: "SOLIDWORKS Premium 2025"}
    with pytest.raises(SolidWorksError, match=r"No running SOLIDWORKS 2023.*pid 100 SOLIDWORKS 2025.*Premium 2025"):
        attach.find()


def test_two_running_of_the_release_are_not_guessed_between(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_VERSION, "31")
    machine.procs = {100: _sw("31.5.0"), 200: _sw("31.5.0")}
    with pytest.raises(SolidWorksError, match="2 SOLIDWORKS 2023 .* are running"):
        attach.find()


def test_shared_never_picks_the_servers_own_solidworks(machine, monkeypatch, tmp_path):
    monkeypatch.setenv(attach.ENV_VERSION, "2023")
    machine.procs = {100: _sw("31.5.0"), 200: _sw("31.5.0")}
    machine.created = {200: 5}
    _own_state(tmp_path, 31, 200, 5)
    assert attach.find() is machine.procs[100]


def test_own_reuses_the_solidworks_it_started(machine, monkeypatch, tmp_path):
    monkeypatch.setenv(attach.ENV_INSTANCE, "own")
    monkeypatch.setenv(attach.ENV_VERSION, "2023")
    machine.procs = {100: _sw("31.5.0"), 200: _sw("31.5.0")}
    machine.created = {200: 5}
    _own_state(tmp_path, 31, 200, 5)
    assert attach.find() is machine.procs[200]
    assert machine.started == []


def test_own_starts_one_and_remembers_it(machine, monkeypatch, tmp_path):
    monkeypatch.setenv(attach.ENV_INSTANCE, "own")
    monkeypatch.setenv(attach.ENV_VERSION, "2023")
    machine.procs = {100: _sw("31.5.0")}  # a person's: never used
    dispatch = attach.find()
    assert machine.started and dispatch is machine.procs[9000]
    saved = json.loads((tmp_path / "own_solidworks_31.json").read_text())
    assert saved == {"pid": 9000, "started_at": machine.created[9000]}
    attach.restore(None)
    assert attach.find() is dispatch and len(machine.started) == 1, "a restarted server reuses it"


def test_own_does_not_take_a_later_process_that_got_the_same_pid(machine, monkeypatch, tmp_path):
    """After a reboot a person's SolidWorks can get the pid the file names."""
    monkeypatch.setenv(attach.ENV_INSTANCE, "own")
    machine.procs = {200: _sw("31.5.0")}
    machine.created = {200: 77}
    _own_state(tmp_path, "any", 200, 5)
    assert attach.find() is not machine.procs[200]
    assert machine.started


def test_own_refuses_an_exe_of_another_release(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_INSTANCE, "own")
    monkeypatch.setenv(attach.ENV_VERSION, "2023")
    machine.start_revision = "33.1.0"
    with pytest.raises(SolidWorksError, match="not SOLIDWORKS 2023"):
        attach.find()


def test_a_solidworks_that_exits_at_start_says_so(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_INSTANCE, "own")
    machine.exits = True
    with pytest.raises(SolidWorksError, match="exited at once"):
        attach.find()


def test_a_server_started_own_does_not_switch_to_a_shared_solidworks(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_INSTANCE, "own")
    with pytest.raises(SolidWorksError, match="ALLOW_SHARED=1"):
        attach.choose("shared")
    assert attach.current().instance == "own"
    new, previous = attach.choose("own", "2025")
    assert (new.instance, new.major, previous.major) == ("own", 33, None)


def test_allowed_it_switches_both_ways(machine, monkeypatch):
    monkeypatch.setenv(attach.ENV_INSTANCE, "own")
    monkeypatch.setenv(attach.ENV_ALLOW_SHARED, "1")
    new, _ = attach.choose("shared", "2023")
    assert (new.instance, new.major, new.allow_shared) == ("shared", 31, True)


def test_a_failed_switch_keeps_the_previous_target_and_link(machine, monkeypatch):
    session = SolidWorksSession()
    session._sw, session._model = "old link", "old part"

    def refuse():
        raise SolidWorksError("No running SOLIDWORKS 2025 found")

    monkeypatch.setattr(session, "connect", refuse)
    with pytest.raises(SolidWorksError, match="2025"):
        session.set_solidworks_target("shared", "2025")
    assert attach.current().major is None
    assert (session._sw, session._model) == ("old link", "old part")


def test_executable_comes_from_the_setting(machine, tmp_path):
    assert attach.executable(31) == str(tmp_path / "SLDWORKS.exe")
