"""Which SolidWorks the server attaches to.

By default the server attaches to "the" running SolidWorks: whatever
GetActiveObject("SldWorks.Application") returns. With several releases installed
that is the release registered last, not necessarily the one you work in, and a
server working in the same SolidWorks as a person shares its window with them.
Two settings change that; both are read once, when the server starts:

SOLIDWORKS_MCP_VERSION   a release, as a year (2023) or a revision major (31).
                         Only a SolidWorks of that release is used.
SOLIDWORKS_MCP_INSTANCE  "shared" (default): a SolidWorks already running, the
                         one a person may be working in.
                         "own": a SolidWorks of the server's own, started by it
                         and reused after a server restart. It never attaches to
                         one it did not start.

set_solidworks_target() switches while the server runs. A server started with
"own" switches to a shared SolidWorks only when SOLIDWORKS_MCP_ALLOW_SHARED=1:
working in a person's window is their decision, not the agent's.

Other settings: SOLIDWORKS_MCP_EXE (the SLDWORKS.exe to start; default: the one
registered for the release), SOLIDWORKS_MCP_STATE_DIR (where the own instance's
process id is kept; default %LOCALAPPDATA%\\solidworks-mcp) and
SOLIDWORKS_MCP_START_TIMEOUT (seconds to wait for a started SolidWorks; 300).

Running SolidWorks processes are found in the Running Object Table, where each
registers as "SolidWorks_PID_<pid>". Must run on the COM thread.
"""

import json
import os
import re
import subprocess
import time
import winreg

import pythoncom
import win32api
import win32com.client
import win32con
import win32gui
import win32process

from .errors import SolidWorksError

ENV_VERSION = "SOLIDWORKS_MCP_VERSION"
ENV_INSTANCE = "SOLIDWORKS_MCP_INSTANCE"
ENV_ALLOW_SHARED = "SOLIDWORKS_MCP_ALLOW_SHARED"
ENV_EXE = "SOLIDWORKS_MCP_EXE"
ENV_STATE_DIR = "SOLIDWORKS_MCP_STATE_DIR"
ENV_START_TIMEOUT = "SOLIDWORKS_MCP_START_TIMEOUT"

INSTANCES = ("shared", "own")
_YEAR_TO_MAJOR = 1992  # SOLIDWORKS 2023 = revision 31, 2026 = 34
_MONIKER = re.compile(r"^!?SolidWorks_PID_(\d+)$", re.IGNORECASE)


def parse_version(text) -> int | None:
    """Revision major for '2023', '31' or ''/None (any release)."""
    value = str(text if text is not None else "").strip()
    if not value:
        return None
    if value.isdigit():
        number = int(value)
        if 2000 <= number <= 2100:
            return number - _YEAR_TO_MAJOR
        if 8 <= number <= 99:
            return number
    raise SolidWorksError(
        f"SolidWorks version '{value}' not understood: give a release year (2023) "
        "or a revision major (31), or leave it empty for any release.")


def release_name(major: int | None) -> str:
    return "any release" if major is None else f"SOLIDWORKS {major + _YEAR_TO_MAJOR} (revision {major})"


def _parse_instance(text) -> str:
    value = str(text or "shared").strip().lower()
    if value not in INSTANCES:
        raise SolidWorksError(f"SolidWorks instance '{text}' not understood: use 'shared' or 'own'.")
    return value


class Target:
    """The SolidWorks to attach to, and what was attached."""

    def __init__(self, instance="shared", major=None, allow_shared=True):
        self.instance = _parse_instance(instance)
        self.major = major
        self.allow_shared = allow_shared
        self.pid = None  # the process attached to, when known

    @classmethod
    def from_environment(cls, environ=None) -> "Target":
        env = os.environ if environ is None else environ
        instance = _parse_instance(env.get(ENV_INSTANCE, ""))
        allow = instance == "shared" or env.get(ENV_ALLOW_SHARED, "").strip() == "1"
        return cls(instance, parse_version(env.get(ENV_VERSION, "")), allow)

    def describe(self) -> dict:
        return {"instance": self.instance,
                "version": None if self.major is None else self.major + _YEAR_TO_MAJOR,
                "pid": self.pid,
                "shared_allowed": self.allow_shared}


_target = None


def current() -> Target:
    global _target
    if _target is None:
        _target = Target.from_environment()
    return _target


def choose(instance, version="") -> tuple[Target, Target]:
    """Make (instance, version) the target; returns (new, previous). Refused: a
    shared SolidWorks for a server started with "own" and no ENV_ALLOW_SHARED."""
    global _target
    previous = current()
    wanted = _parse_instance(instance)
    if wanted == "shared" and not previous.allow_shared:
        raise SolidWorksError(
            "This server was started to work in a SolidWorks of its own "
            f"({ENV_INSTANCE}=own); it does not switch to a shared one, which a person may "
            f"be working in. To allow it, start the server with {ENV_ALLOW_SHARED}=1.")
    _target = Target(wanted, parse_version(version), previous.allow_shared)
    return _target, previous


def restore(target: Target) -> None:
    global _target
    _target = target


# --- running SolidWorks processes --------------------------------------------------

def running() -> dict:
    """{pid: dispatch} for every SolidWorks registered in the Running Object Table."""
    found = {}
    rot = pythoncom.GetRunningObjectTable()
    ctx = pythoncom.CreateBindCtx(0)
    for moniker in rot:
        try:
            match = _MONIKER.match(moniker.GetDisplayName(ctx, None))
            if match:
                obj = rot.GetObject(moniker)
                found[int(match.group(1))] = win32com.client.Dispatch(
                    obj.QueryInterface(pythoncom.IID_IDispatch))
        except pythoncom.com_error:
            continue
    return found


def revision_of(dispatch) -> str | None:
    """The revision a SolidWorks reports ('31.5.0'), or None when it does not answer."""
    try:
        value = win32com.client.dynamic.DumbDispatch(dispatch._oleobj_).RevisionNumber
        return str(value() if callable(value) else value)
    except Exception:  # noqa: BLE001 - a dead or busy link of any kind
        return None


def _major(revision) -> int | None:
    head = str(revision or "").split(".")[0]
    return int(head) if head.isdigit() else None


def window_titles() -> dict:
    """{pid: main window title} of the visible top-level windows."""
    titles = {}

    def visit(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and not win32gui.GetWindow(hwnd, win32con.GW_OWNER):
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if title and (pid not in titles or "SOLIDWORKS" in title.upper()):
                titles[pid] = title
        return True

    win32gui.EnumWindows(visit, None)
    return titles


def started_at(pid) -> int | None:
    """The process's creation time (100 ns ticks), or None when it is gone. With
    the pid it tells a process from a later one that got the same pid."""
    try:
        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    except Exception:  # noqa: BLE001 - pywintypes.error: no such process, no access
        return None
    try:
        created = win32process.GetProcessTimes(handle)["CreationTime"]
        return int(created.timestamp() * 10_000_000) if hasattr(created, "timestamp") else int(created)
    except Exception:  # noqa: BLE001
        return None
    finally:
        handle.Close()


# --- the server's own SolidWorks ------------------------------------------------------

def _state_file(major) -> str:
    folder = os.environ.get(ENV_STATE_DIR) or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "solidworks-mcp")
    return os.path.join(folder, f"own_solidworks_{'any' if major is None else major}.json")


def read_own(major) -> int | None:
    """The pid of the own SolidWorks this server (or an earlier run) started, when
    that very process still runs."""
    try:
        with open(_state_file(major), encoding="utf-8") as f:
            state = json.load(f)
        pid, created = int(state["pid"]), int(state["started_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return pid if started_at(pid) == created else None


def write_own(major, pid) -> None:
    path = _state_file(major)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"pid": pid, "started_at": started_at(pid)}, f)


def executable(major) -> str:
    """SLDWORKS.exe of a release: ENV_EXE, else the one its COM class starts."""
    if os.environ.get(ENV_EXE):
        return os.environ[ENV_EXE]
    progid = "SldWorks.Application" if major is None else f"SldWorks.Application.{major}"
    try:
        clsid = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"{progid}\CLSID")
        server = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\LocalServer32")
    except OSError:
        raise SolidWorksError(
            f"{release_name(major)} is not installed ({progid} is not registered). "
            f"Set {ENV_EXE} to its SLDWORKS.exe.")
    match = re.match(r'\s*"?(.*?\.exe)', server, re.IGNORECASE)
    path = match.group(1) if match else server.strip()
    return win32api.GetLongPathName(path) if os.path.exists(path) else path


def _start_own(major):
    exe = executable(major)
    if not os.path.isfile(exe):
        raise SolidWorksError(f"SLDWORKS.exe not found: {exe}. Set {ENV_EXE}.")
    timeout = float(os.environ.get(ENV_START_TIMEOUT) or 300)
    process = subprocess.Popen([exe], close_fds=True)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if process.poll() is not None:
            raise SolidWorksError(f"The SolidWorks started for this server ({exe}) exited "
                                  f"at once (code {process.returncode}).")
        dispatch = running().get(process.pid)
        revision = revision_of(dispatch) if dispatch is not None else None
        if revision:
            if major is not None and _major(revision) != major:
                raise SolidWorksError(f"{exe} started SolidWorks {revision}, not "
                                      f"{release_name(major)}. Set {ENV_EXE}.")
            write_own(major, process.pid)
            return process.pid, dispatch
        time.sleep(2)
    raise SolidWorksError(f"The SolidWorks started for this server (pid {process.pid}) did not "
                          f"answer within {timeout:.0f} s.")


# --- attach ------------------------------------------------------------------------------

def _listing(processes, titles, own_pid) -> str:
    rows = []
    for pid in sorted(processes):
        revision = revision_of(processes[pid])
        release = release_name(_major(revision)) if revision else "(not answering)"
        own = " [this server's own]" if pid == own_pid else ""
        rows.append(f"pid {pid} {release} '{titles.get(pid, '(no window)')}'{own}")
    return "; ".join(rows) or "none running"


def find():
    """The SolidWorks to attach to, as a raw dispatch, by the current target."""
    target = current()
    target.pid = None
    if target.instance == "own":
        pid = read_own(target.major)
        dispatch = running().get(pid) if pid else None
        major = _major(revision_of(dispatch)) if dispatch is not None else None
        if major is None or (target.major is not None and major != target.major):
            pid, dispatch = _start_own(target.major)
        target.pid = pid
        return dispatch

    if target.major is None:
        try:
            return win32com.client.GetActiveObject("SldWorks.Application")
        except pythoncom.com_error as exc:
            raise SolidWorksError(
                f"No running SolidWorks found. Start SolidWorks and try again. (COM error: {exc})")

    own_pid = read_own(target.major)
    processes = running()
    matching = {pid: d for pid, d in processes.items()
                if pid != own_pid and _major(revision_of(d)) == target.major}
    if len(matching) == 1:
        (target.pid, dispatch), = matching.items()
        return dispatch
    titles = window_titles()
    if not matching:
        raise SolidWorksError(f"No running {release_name(target.major)} found to share. "
                              f"Running: {_listing(processes, titles, own_pid)}.")
    raise SolidWorksError(f"{len(matching)} {release_name(target.major)} are running; which one to "
                          f"share is unclear. Close all but one, or give the server its own "
                          f"({ENV_INSTANCE}=own). Running: {_listing(processes, titles, own_pid)}.")
