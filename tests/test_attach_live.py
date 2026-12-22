"""A SolidWorks of the server's own, on a real SolidWorks.

Starts one SolidWorks of the release given by SOLIDWORKS_MCP_TEST_VERSION
(default: the one SldWorks.Application starts), works
in it, and closes it again. It never looks for a shared SolidWorks, so a person's
window is never touched. Takes a minute or two: SolidWorks starts once.
"""

import os
import subprocess
import time
import types

import pytest

from solidworks_mcp import attach
from solidworks_mcp.errors import SolidWorksError
from solidworks_mcp.session import SolidWorksSession

pytestmark = pytest.mark.solidworks


def _solidworks_pids():
    out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq SLDWORKS.exe", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    return {int(cells[1]) for line in out.splitlines()
            if len(cells := [c.strip('"') for c in line.split('","')]) > 1 and cells[1].isdigit()}


@pytest.fixture(scope="module")
def own(tmp_path_factory):
    """A server session set to its own SolidWorks; that SolidWorks is closed afterwards."""
    patch = pytest.MonkeyPatch()
    patch.setenv(attach.ENV_STATE_DIR, str(tmp_path_factory.mktemp("own_state")))
    patch.setenv(attach.ENV_INSTANCE, "own")
    patch.setenv(attach.ENV_VERSION, os.environ.get("SOLIDWORKS_MCP_TEST_VERSION", ""))
    for name in (attach.ENV_ALLOW_SHARED, attach.ENV_EXE):
        patch.delenv(name, raising=False)
    patch.setattr(attach, "_target", None)
    before = _solidworks_pids()
    session = SolidWorksSession()
    try:
        session.connect()
    except SolidWorksError as exc:
        patch.undo()
        pytest.skip(f"no SolidWorks could be started: {exc}")
    pid = attach.current().pid
    yield types.SimpleNamespace(session=session, pid=pid, before=before)
    try:
        session._sw.CloseAllDocuments(True)
        session._sw.ExitApp()
    finally:
        deadline = time.time() + 60
        while pid in _solidworks_pids() and time.time() < deadline:
            time.sleep(2)
        if pid in _solidworks_pids() and pid not in before:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        patch.undo()


def test_own_starts_a_solidworks_of_its_own(own):
    assert own.pid is not None and own.pid not in own.before, (
        f"'own' attached to a SolidWorks that was already running (pid {own.pid}): it may be a person's")
    status = own.session.get_status()
    assert status["target"]["instance"] == "own" and status["target"]["pid"] == own.pid
    wanted = attach.current().major
    if wanted is not None:
        assert status["revision"].startswith(f"{wanted}.")


def test_it_works_in_it(own):
    own.session.new_part()
    try:
        box = own.session.add_box(40, 30, 10)
        assert box["mass_properties"]["volume_mm3"] == pytest.approx(12000, rel=1e-6)
    finally:
        own.session.close_part()


def test_a_restarted_server_reuses_it(own):
    count = len(_solidworks_pids())
    again = SolidWorksSession()
    attach.restore(None)
    again.connect()
    assert attach.current().pid == own.pid and len(_solidworks_pids()) == count, (
        "a second server started another SolidWorks instead of reusing its own")


def test_it_does_not_switch_to_a_shared_solidworks(own):
    link = own.session._sw
    with pytest.raises(SolidWorksError, match="ALLOW_SHARED"):
        own.session.set_solidworks_target("shared")
    assert attach.current().instance == "own" and own.session._sw is link
