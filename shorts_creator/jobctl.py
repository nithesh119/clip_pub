"""Cancel support for web jobs: a per-thread CancelToken that kills every child process (whole tree).

A job thread runs inside ``with use(token):``. Code that starts processes (utils.run, the yt-dlp
download, ffmpeg readers) registers them with ``track()``; ``token.cancel()`` (called from the
Cancel button's request thread) then kills them at once, including grandchildren:
  * Windows: ``taskkill /PID <pid> /T /F`` (yt-dlp -> ffmpeg trees), then Popen.kill() as a fallback
  * Linux / macOS: children of a job start in their own process group, killed with SIGKILL
Python code checks ``check()`` / ``sleep()`` between steps. Without a token (CLI runs) nothing changes.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager

IS_WINDOWS = os.name == "nt"


class Cancelled(BaseException):
    """Raised inside a cancelled job. BaseException so a broad ``except Exception`` can't swallow it."""


class CancelToken:
    def __init__(self):
        self.event = threading.Event()
        self._procs: set = set()
        self._lock = threading.Lock()
        self.killed: list[int] = []      # pids killed by cancel() (tests, log)

    @property
    def cancelled(self) -> bool:
        return self.event.is_set()

    def check(self):
        if self.event.is_set():
            raise Cancelled()

    def wait(self, seconds: float) -> bool:
        """Sleep up to `seconds`; True when cancelled meanwhile."""
        return self.event.wait(max(0.0, seconds))

    def add(self, proc):
        with self._lock:
            self._procs.add(proc)
        if self.event.is_set():          # cancelled while the process was starting
            kill_tree(proc)

    def discard(self, proc):
        with self._lock:
            self._procs.discard(proc)

    def cancel(self):
        self.event.set()
        with self._lock:
            procs = list(self._procs)
        for p in procs:
            if p.poll() is None:
                self.killed.append(p.pid)
            kill_tree(p)


_local = threading.local()


def current() -> CancelToken | None:
    return getattr(_local, "token", None)


@contextmanager
def use(token: CancelToken | None):
    old = current()
    _local.token = token
    try:
        yield token
    finally:
        _local.token = old


def check():
    t = current()
    if t:
        t.check()


def sleep(seconds: float):
    """time.sleep that ends early (raising Cancelled) when the job is cancelled."""
    t = current()
    if t is None:
        time.sleep(seconds)
    elif t.wait(seconds):
        raise Cancelled()


def popen_group_kwargs() -> dict:
    """Extra Popen kwargs so a job's child can be killed with its own children."""
    if current() is None:
        return {}
    if IS_WINDOWS:
        return {}                         # taskkill /T walks the tree; CREATE_NO_WINDOW comes from popen_kwargs
    return {"start_new_session": True}


def kill_tree(proc):
    """Kill a Popen and everything it started. Safe to call twice / on a finished process."""
    try:
        if proc.poll() is not None:
            return
    except Exception:   # noqa: BLE001
        return
    pid = proc.pid
    if IS_WINDOWS:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:   # noqa: BLE001
            pass
    else:
        try:
            if os.getpgid(pid) == pid:    # own process group (started by popen_group_kwargs)
                os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        import psutil   # optional: also catches children that left the group
        for c in psutil.Process(pid).children(recursive=True):
            c.kill()
    except Exception:   # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:   # noqa: BLE001
        pass


@contextmanager
def track(proc):
    """Register a running Popen with the current job's token (kill on cancel)."""
    t = current()
    if t is None:
        yield proc
        return
    t.add(proc)
    try:
        yield proc
    finally:
        t.discard(proc)
