import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from hippo import paths
from hippo.errors import HippoError
from hippo.fsutil import project_write_lock, publish_text_exclusive

PROJECT = "5f34c37c-6efd-4844-8498-7fb6f1f37ad9"
OTHER_PROJECT = "d459fdaa-2331-4121-8b7b-7cbfe3e8e78d"
SRC = Path(__file__).parent.parent / "src"


def child_env(home):
    return {"HOME": str(home), "PYTHONPATH": str(SRC), "PATH": os.defpath}


@contextmanager
def lock_holder(home):
    child = subprocess.Popen(
        [sys.executable, "-c", """
import sys
from hippo.fsutil import project_write_lock
with project_write_lock(sys.argv[1]):
    print('locked', flush=True)
    sys.stdin.readline()
""", PROJECT],
        env=child_env(home), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    try:
        assert child.stdout.readline().strip() == "locked"
        yield child
    finally:
        if child.poll() is None:
            child.communicate("release\n", timeout=5)
        else:
            child.communicate()


def lock_path():
    return paths.root() / "state" / "locks" / f"{PROJECT}.lock"


def test_project_lock_contends_between_processes_and_releases(home):
    with lock_holder(home):
        inode = lock_path().stat().st_ino
        start = time.monotonic()
        with pytest.raises(HippoError, match="retry shortly") as error:
            with project_write_lock(PROJECT, timeout=0.05):
                pytest.fail("same-project writer entered while another process held the lock")
        assert 0.04 <= time.monotonic() - start < 2
        assert error.value.next_steps
        # Different projects do not block one another.
        with project_write_lock(OTHER_PROJECT, timeout=0):
            pass
    with project_write_lock(PROJECT, timeout=0):
        assert lock_path().stat().st_ino == inode
    assert lock_path().exists()


def test_project_lock_is_released_when_holder_is_killed(home):
    with lock_holder(home) as child:
        inode = lock_path().stat().st_ino
        child.kill()
        child.wait(timeout=5)
        with project_write_lock(PROJECT, timeout=0):
            assert lock_path().stat().st_ino == inode


def test_project_lock_is_released_after_body_failure():
    with pytest.raises(RuntimeError, match="capture failed"):
        with project_write_lock(PROJECT):
            raise RuntimeError("capture failed")
    with project_write_lock(PROJECT, timeout=0):
        pass


def test_project_lock_waiter_acquires_after_release(home):
    with lock_holder(home) as holder:
        waiter = subprocess.Popen(
            [sys.executable, "-c", """
import sys
from hippo.fsutil import project_write_lock
print('waiting', flush=True)
with project_write_lock(sys.argv[1], timeout=3):
    print('acquired', flush=True)
""", PROJECT],
            env=child_env(home), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            assert waiter.stdout.readline().strip() == "waiting"
            holder.communicate("release\n", timeout=5)
            stdout, stderr = waiter.communicate(timeout=5)
            assert waiter.returncode == 0, stderr
            assert stdout.strip() == "acquired"
        finally:
            if waiter.poll() is None:
                waiter.kill()
                waiter.communicate(timeout=5)


@pytest.mark.parametrize("component", ["state", "state/locks", f"state/locks/{PROJECT}.lock"])
def test_project_lock_rejects_symlinks(component, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = paths.root() / component
    link.parent.mkdir(parents=True, exist_ok=True)
    target = outside / "existing" if component.endswith(".lock") else outside
    if component.endswith(".lock"):
        target.write_text("keep this")
    link.symlink_to(target)
    with pytest.raises(HippoError, match="symlink"):
        with project_write_lock(PROJECT):
            pass
    assert sorted(f.name for f in outside.iterdir()) == (["existing"] if component.endswith(".lock") else [])
    if target.is_file():
        assert target.read_text() == "keep this"


def test_project_lock_rejects_invalid_identity():
    with pytest.raises(HippoError, match="uuid"):
        with project_write_lock("../elsewhere"):
            pass
    assert not (paths.root() / "state").exists()


def test_capture_helpers_support_relocating_the_entire_memory_root(tmp_path):
    relocated = tmp_path / "relocated memory"
    relocated.mkdir()
    paths.root().symlink_to(relocated, target_is_directory=True)
    target = paths.project_dir(PROJECT) / "patches" / "note.md"
    with project_write_lock(PROJECT):
        publish_text_exclusive(target, "complete note\n")
    assert (relocated / "state" / "locks" / f"{PROJECT}.lock").is_file()
    assert (relocated / "projects" / PROJECT / "patches" / "note.md").read_text() == "complete note\n"


def test_exclusive_publish_never_replaces_existing_note():
    target = paths.project_dir(PROJECT) / "patches" / "note.md"
    publish_text_exclusive(target, "first complete note\n")
    inode = target.stat().st_ino
    with pytest.raises(FileExistsError):
        publish_text_exclusive(target, "second note\n")
    assert target.read_text() == "first complete note\n"
    assert target.stat().st_ino == inode
    assert list(target.parent.iterdir()) == [target]


def test_concurrent_publishers_expose_one_complete_note(home):
    target = paths.project_dir(PROJECT) / "patches" / "note.md"
    publishers = []
    code = """
import sys
from pathlib import Path
from hippo.fsutil import publish_text_exclusive
print('ready', flush=True)
sys.stdin.readline()
try:
    publish_text_exclusive(Path(sys.argv[1]), sys.argv[2] * 262144)
except FileExistsError:
    print('exists', flush=True)
else:
    print('published', flush=True)
"""
    try:
        for letter in ("A", "B"):
            child = subprocess.Popen(
                [sys.executable, "-c", code, str(target), letter], env=child_env(home),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            publishers.append(child)
            assert child.stdout.readline().strip() == "ready"
        for child in publishers:
            child.stdin.write("publish\n")
            child.stdin.flush()
        # Any visible destination must already contain an entire winning note.
        deadline = time.monotonic() + 5
        while not target.exists() and time.monotonic() < deadline:
            time.sleep(0.001)
        assert target.read_text() in ("A" * 262144, "B" * 262144)
        outcomes = []
        for child in publishers:
            stdout, stderr = child.communicate(timeout=5)
            assert child.returncode == 0, stderr
            outcomes.append(stdout.strip())
        assert sorted(outcomes) == ["exists", "published"]
        assert list(target.parent.iterdir()) == [target]
    finally:
        for child in publishers:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)


@pytest.mark.parametrize("failure", ["write", "publish"])
def test_failed_publication_cleans_temporary_file(failure, monkeypatch):
    target = paths.project_dir(PROJECT) / "patches" / "note.md"
    if failure == "publish":
        def fail_link(*args, **kwargs):
            raise OSError("publication failed")
        monkeypatch.setattr(os, "link", fail_link)
        text = "complete note\n"
        error = OSError
    else:
        text = "cannot encode a lone surrogate: \ud800"
        error = UnicodeEncodeError
    with pytest.raises(error):
        publish_text_exclusive(target, text)
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


@pytest.mark.parametrize("parent_link", [False, True])
def test_exclusive_publish_rejects_symlink_redirection(parent_link, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = paths.project_dir(PROJECT) / "patches" / "note.md"
    if parent_link:
        target.parent.parent.mkdir(parents=True)
        target.parent.symlink_to(outside)
    else:
        target.parent.mkdir(parents=True)
        (outside / "note.md").write_text("keep this")
        target.symlink_to(outside / "note.md")
    with pytest.raises(HippoError, match="symlink"):
        publish_text_exclusive(target, "new note")
    assert sorted(f.name for f in outside.iterdir()) == ([] if parent_link else ["note.md"])
    if not parent_link:
        assert (outside / "note.md").read_text() == "keep this"
