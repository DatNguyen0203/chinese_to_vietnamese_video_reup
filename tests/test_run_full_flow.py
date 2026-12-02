"""`alive()` must report *running* tasks only - zombies used to hang the batch."""
from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from spike import run_full_flow as rff


def test_alive_rejects_invalid_and_missing_pids():
    assert rff.alive(0) is False
    assert rff.alive(-7) is False
    assert rff.alive(999_999) is False


def test_alive_true_while_child_runs():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert rff.alive(proc.pid) is True
    finally:
        proc.kill()
        proc.wait()


def test_alive_treats_unreaped_child_as_dead():
    """The real bug: an exited flow stays a zombie, kill(pid, 0) still succeeds."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 10
        while rff.alive(proc.pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert rff.alive(proc.pid) is False
        # alive() reaped it, so a second wait must find nothing left to collect.
        with pytest.raises(ChildProcessError):
            os.waitpid(proc.pid, 0)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_alive_checks_state_for_foreign_pids(monkeypatch):
    monkeypatch.setattr(rff.os, "kill", lambda _pid, _sig: None)
    monkeypatch.setattr(rff.os, "waitpid",
                        lambda *_a, **_k: (_ for _ in ()).throw(ChildProcessError()))
    monkeypatch.setattr(rff, "_is_zombie", lambda _pid: True)
    assert rff.alive(4321) is False
    monkeypatch.setattr(rff, "_is_zombie", lambda _pid: False)
    assert rff.alive(4321) is True


def test_alive_false_when_kill_is_denied_for_dead_pid(monkeypatch):
    monkeypatch.setattr(rff.os, "kill",
                        lambda _pid, _sig: (_ for _ in ()).throw(ProcessLookupError()))
    assert rff.alive(4321) is False
