"""Rollback cannot race a failed agent or its still-running tool process."""

import os
import signal
import sys
import time

import pytest

from hippo import agent


@pytest.fixture
def running_agent(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    changed = tmp_path / "late-change"
    ready = tmp_path / "child-ready"
    script = bin_dir / "claude"
    child = ("from pathlib import Path; import time; "
             f"Path({str(ready)!r}).touch(); time.sleep(0.5); "
             f"Path({str(changed)!r}).write_text('late agent mutation'); time.sleep(20)")
    script.write_text(f"#!{sys.executable}\n" + "\n".join([
        "import json, subprocess, sys, time",
        "from pathlib import Path",
        "sys.stdin.read()",
        f"child = subprocess.Popen([sys.executable, '-c', {child!r}])",
        f"while not Path({str(ready)!r}).exists(): time.sleep(0.005)",
        "print(json.dumps({'type':'assistant', 'message': {'content': "
        "[{'type':'tool_use', 'name':'Edit', 'input':{}}]}}), flush=True)",
        "time.sleep(20)",
    ]) + "\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    real_popen, started = agent.subprocess.Popen, []

    def observe(*args, **kwargs):
        proc = real_popen(*args, **kwargs)
        started.append((proc, kwargs["start_new_session"], kwargs["env"]))
        return proc

    monkeypatch.setattr(agent.subprocess, "Popen", observe)
    yield changed, started
    # Keep the regression test itself safe when run against the old behavior.
    for proc, _, _ in started:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


@pytest.mark.parametrize("error", [RuntimeError("callback failed"), KeyboardInterrupt()])
def test_agent_callback_exception_stops_child_and_tool_before_return(
        running_agent, tmp_path, error):
    changed, started = running_agent

    def fail(*args):
        raise error

    with pytest.raises(type(error)):
        agent.run("test", cwd=tmp_path, add_dirs=[], tools=[], allow=[], deny=[], on_tool=fail)
    proc, own_session, _ = started[0]
    assert own_session
    assert proc.returncode is not None  # waited for before propagating
    time.sleep(0.6)
    assert not changed.exists()  # the tool child was stopped as well


def test_agent_timeout_stops_the_tool_process(running_agent, tmp_path):
    changed, started = running_agent
    result = agent.run("test", cwd=tmp_path, add_dirs=[], tools=[], allow=[], deny=[], timeout=0.2)
    assert not result.ok and "timed out" in result.error
    assert started[0][0].returncode is not None
    time.sleep(0.6)
    assert not changed.exists()


def test_failed_process_registration_stops_agent_before_sending_work(running_agent, tmp_path):
    changed, started = running_agent
    registered = []

    def fail(pid):
        registered.append(pid)
        raise OSError("could not record agent ownership")

    with pytest.raises(OSError, match="record agent ownership"):
        agent.run("test", cwd=tmp_path, add_dirs=[], tools=[], allow=[], deny=[], on_start=fail)
    assert registered == [started[0][0].pid]
    assert started[0][0].returncode is not None
    time.sleep(0.6)
    assert not changed.exists()
