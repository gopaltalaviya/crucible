"""Judge a spec in a process of its own, because judging runs the target's scoring code.

The process has a time limit, a memory limit, an empty folder to work in and only the environment variables Python needs, and it
cannot start a second one (on Linux that limit does not bind root). What it answers is checked: it can only name findings that
this spec could have on this target.

These are limits, not a sandbox: the code can still read files that the user can read and use the network. A person still
has to read a target before a validator runs it, and the validator should not keep a coldkey on that machine."""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

from ..scenario import ScenarioError
from .judge import MAX_RATIO, Unjudged, judge
from .score import finding_key
from .spec import SpecError
from .targets import Target, load_target

SECONDS = 120.0      # far above what the slowest honest spec takes, so a slower machine does not change a verdict
MEMORY = 2 << 30     # bytes
MAX_ANSWER = 1 << 16
REFUSED = (MemoryError, OSError, RuntimeError)     # what scoring code raises when it runs into a limit, or the machine fails
KEEP = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "LD_LIBRARY_PATH")    # what Python itself needs to start


def checked(raw, target: Target, spec: dict) -> list:
    """The answer, if every finding in it is one that this spec could have on this target."""
    kinds = {g["kind"] for g in spec["groups"]}
    keys = {finding_key(target.id, k) for k in kinds}
    try:
        for key, severity, helpers in raw:
            if (key not in keys or type(severity) not in (int, float) or not math.isfinite(severity)
                    or not 0 < severity <= MAX_RATIO + 1 or type(helpers) is not list or not kinds.issuperset(helpers)):
                raise ValueError
        if type(raw) is not list or len({r[0] for r in raw}) != len(raw):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        raise Unjudged("not findings this spec can have on this target") from None
    return raw


def isolated(target: Target, spec: dict, seeds: tuple[int, ...], seconds: float = SECONDS, memory: int = MEMORY) -> list:
    """The findings of one spec, as `findings_of` gives them. Unjudged when the process fails or runs out of time or memory."""
    try:
        return checked(_answer(target, spec, seeds, seconds, memory), target, spec)
    except OSError as e:
        raise Unjudged(f"the judging process could not run: {e}") from e


def _answer(target: Target, spec: dict, seeds: tuple[int, ...], seconds: float, memory: int):
    job = {"folder": str(target.path.parent.resolve()), "name": target.name, "spec": spec, "seeds": list(seeds),
           "memory": memory}
    env = {k: v for k, v in os.environ.items() if k.upper() in KEEP}
    # -S leaves out every folder of installed packages, so numpy is named here: it may be installed for this user only
    path = os.pathsep.join(str(Path(f).resolve().parents[n]) for f, n in ((__file__, 2), (np.__file__, 1)))
    env.update({"PYTHONPATH": path, "PYTHONDONTWRITEBYTECODE": "1", "OPENBLAS_NUM_THREADS": "1",
                "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"})
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as empty, tempfile.TemporaryFile() as answer:
        p = subprocess.Popen([sys.executable, "-S", "-c", "from crucible.subnet.isolate import child; child()"], cwd=empty, env=env,
                             stdin=subprocess.PIPE, stdout=answer, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            p.communicate(json.dumps(job).encode(), timeout=seconds)
        except subprocess.TimeoutExpired:
            raise Unjudged(f"judging took more than {seconds:g} s") from None
        finally:
            _stop(p)
        answer.seek(0)
        data = answer.read(MAX_ANSWER + 1)
    if p.returncode != 0 or len(data) > MAX_ANSWER:
        raise Unjudged(f"the judging process failed (exit code {p.returncode})")
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise Unjudged("the judging process gave no answer") from None


def _stop(p: subprocess.Popen) -> None:
    if p.poll() is None:
        if sys.platform == "win32":
            p.kill()
        else:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def answer_of(target: Target, spec: dict, seeds: tuple[int, ...]) -> list | None:
    """The findings, or None when a limit or the machine stopped the judging. Any other error is the spec's: its miner's loss, as
    when judged in place."""
    try:
        return [[f.key, round(f.severity, 6), list(f.helpers)] for f in judge(target, spec, seeds)]
    except Exception as e:
        cause = e.__cause__ if isinstance(e, (ScenarioError, SpecError)) else e
        return None if isinstance(cause, REFUSED) and not isinstance(cause, RecursionError) else []


def child() -> None:
    """Runs in the new process: read the job, take the limits on, judge, answer."""
    out = os.dup(1)
    os.dup2(2, 1)      # what the scoring code prints goes nowhere
    job = json.loads(sys.stdin.buffer.read())
    _limit(job["memory"])
    target = load_target(job["folder"], job["name"])
    if target.id != job["spec"]["target"]:
        sys.exit(3)    # the files changed since the spec was accepted
    found = answer_of(target, job["spec"], tuple(job["seeds"]))
    if found is None:
        sys.exit(4)
    os.write(out, json.dumps(found).encode())


def _limit(memory: int) -> None:
    if sys.platform == "win32":
        _limit_windows(memory)
        return
    import resource
    for what, most in ((resource.RLIMIT_AS, memory), (resource.RLIMIT_FSIZE, MAX_ANSWER), (resource.RLIMIT_CORE, 0),
                       (resource.RLIMIT_NPROC, 0)):
        resource.setrlimit(what, (most, most))


def _limit_windows(memory: int) -> None:
    """A job object that holds this process alone."""
    if sys.platform != "win32":      # also tells the type check on Linux to skip the rest
        raise OSError("job objects are Windows only")
    import ctypes
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", w.DWORD), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t),
                    ("processes", w.DWORD), ("e", ctypes.c_size_t), ("f", w.DWORD), ("g", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                    ("h", ctypes.c_size_t), ("i", ctypes.c_size_t)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = kernel.GetCurrentProcess.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    limits = Extended()
    limits.basic.flags = 0x100 | 0x8     # memory per process, number of processes
    limits.basic.processes, limits.process_memory = 1, memory
    job = kernel.CreateJobObjectW(None, None)
    if not (job and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, kernel.GetCurrentProcess())):
        raise OSError(ctypes.get_last_error(), "cannot limit the judging process")
    kernel.CloseHandle(job)      # the limits stay, and the scoring code finds no handle to change them with
