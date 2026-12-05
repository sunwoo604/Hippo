"""Failures at real batch boundaries, including explicit restart recovery."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hippo import agent, git, paths, recovery, review, sync
from hippo.cli import main
from hippo.project import Project, current
from tests.test_sync import mem, note, agent_does, assert_untouched, sync_now


def update(mem, text="Updated overview.\n"):
    (mem / "features/auth/overview.md").write_text(text)
    return agent.AgentResult(True)


def test_exception_restores_docs_and_discards_only_queued_reviews(mem, monkeypatch, git_repo):
    note(mem)
    old = {"id": "r-001", "kind": "agent", "detail": "Existing question", "status": "open"}
    review.save(mem, [old])

    def fail(*args, **kwargs):
        update(mem)
        p = current(git_repo)
        assert recovery.queue_review(p, "auth", "Incomplete new finding")
        assert review.load(mem) == [old]  # queued findings are not visible yet
        review._done(mem, ["r-001"])
        note(mem, name="2026-10-21T101010")  # independent capture during model call
        raise OSError("model stream disconnected")

    monkeypatch.setattr(agent, "run", fail)
    assert sync_now() == 1
    assert_untouched(mem)
    assert len(list((mem / "patches").glob("*.md"))) == 2
    assert review.load(mem)[0]["status"] == "dismissed"
    assert len(review.load(mem)) == 1
    assert not (mem / recovery.FILE).exists()


def test_archive_collision_is_checked_before_agent(mem, monkeypatch):
    source = note(mem)
    target = mem / "archive" / source
    target.parent.mkdir(parents=True)
    target.write_text("older note")
    monkeypatch.setattr(agent, "run", lambda *a, **kw: pytest.fail("agent must not run"))
    assert sync_now() == 1
    assert_untouched(mem)
    assert target.read_text() == "older note"


def test_partial_archival_io_failure_returns_entire_batch_to_pending(mem, monkeypatch):
    sources = [note(mem), note(mem, name="2026-10-21T101010")]
    monkeypatch.setattr(agent, "run", lambda *a, **kw: update(mem))
    rename = Path.rename

    def fail_second(path, target):
        if path == mem / sources[1]:
            raise OSError("archive unavailable")
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", fail_second)
    assert sync_now() == 1
    assert_untouched(mem)
    assert all((mem / source).exists() for source in sources)
    assert not list((mem / "archive/patches").glob("*.md"))
    assert not (mem / recovery.FILE).exists()


def test_metadata_write_failure_restores_already_archived_inputs(mem, monkeypatch):
    note(mem)
    monkeypatch.setattr(agent, "run", lambda *a, **kw: update(mem))
    save = Project.save_meta
    failed = False

    def fail_once(p, meta):
        nonlocal failed
        if meta.get("last_consolidated_at") and not failed:
            failed = True
            raise OSError("metadata write failed")
        save(p, meta)

    monkeypatch.setattr(Project, "save_meta", fail_once)
    assert sync_now() == 1
    assert failed
    assert_untouched(mem)
    assert not (mem / recovery.FILE).exists()


@pytest.mark.parametrize("during_archive", [False, True])
def test_interruption_requires_explicit_recovery_and_preserves_new_notes(
        mem, monkeypatch, capsys, during_archive):
    note(mem)
    note(mem, name="2026-10-21T101010")
    rename = Path.rename

    def interrupted_model(*args, **kwargs):
        update(mem)
        note(mem, name="2026-10-22T101010")
        if not during_archive:
            raise KeyboardInterrupt()
        return agent.AgentResult(True)

    def interrupted_move(path, target):
        result = rename(path, target)
        if during_archive and path.parent == mem / "patches":
            raise KeyboardInterrupt()
        return result

    monkeypatch.setattr(agent, "run", interrupted_model)
    monkeypatch.setattr(Path, "rename", interrupted_move)
    with pytest.raises(KeyboardInterrupt):
        sync_now()
    assert (mem / recovery.FILE).exists()
    monkeypatch.setattr(agent, "run", lambda *a, **kw: pytest.fail("unsafe blind replay"))
    assert sync_now() == 1
    assert "unfinished notes operation" in capsys.readouterr().err
    assert main(["status"]) == 0
    assert "interrupted" in capsys.readouterr().out
    assert sync_now("--recover") == 0
    assert_untouched(mem)
    assert len(list((mem / "patches").glob("*.md"))) == 3
    assert not (mem / recovery.FILE).exists()


def test_recovery_refuses_changed_inputs_before_restoring_memory(mem, monkeypatch, git_repo):
    source = note(mem)
    p = current(git_repo)
    recovery.begin(p, sync.backup(p), kind="notes", notes=[mem / source])
    update(mem)
    (mem / source).write_text("changed after interruption")
    assert sync_now("--recover") == 1
    assert (mem / "features/auth/overview.md").read_text() == "Updated overview.\n"
    assert (mem / recovery.FILE).exists()


def test_failed_rollback_keeps_record_and_can_be_retried(mem, monkeypatch):
    note(mem)
    restore = sync.restore

    def fail(*args, **kwargs):
        update(mem)
        raise OSError("agent failed")

    monkeypatch.setattr(agent, "run", fail)
    monkeypatch.setattr(sync, "restore", lambda *a: (_ for _ in ()).throw(OSError("disk unavailable")))
    assert sync_now() == 1
    assert (mem / recovery.FILE).exists()
    monkeypatch.setattr(sync, "restore", restore)
    assert sync_now("--recover") == 0
    assert_untouched(mem)


def test_successful_earlier_batch_survives_later_failure(mem, monkeypatch):
    first = note(mem)
    second = note(mem, name="2026-10-21T101010")
    monkeypatch.setattr(sync, "BATCH", 1)
    calls = 0

    def run(*args, **kwargs):
        nonlocal calls
        calls += 1
        update(mem, f"Batch {calls}\n")
        if calls == 2:
            raise OSError("second batch failed")
        return agent.AgentResult(True)

    monkeypatch.setattr(agent, "run", run)
    assert sync_now() == 1
    assert (mem / "archive" / first).exists()
    assert (mem / second).exists()
    assert (mem / "features/auth/overview.md").read_text() == "Batch 1\n"
    assert json.loads((mem / "meta.json").read_text())["last_consolidated_at"]


def test_review_publication_failure_rolls_back_without_losing_existing_dismissal(mem, monkeypatch, git_repo):
    note(mem)
    review.save(mem, [{"id": "r-001", "kind": "agent", "detail": "Old", "status": "open"}])

    def run(*a, **kw):
        recovery.queue_review(current(git_repo), "auth", "New question")
        review._done(mem, ["r-001"])
        return update(mem)

    unlink = Path.unlink
    failed = False

    def fail_once(path, *args, **kwargs):
        nonlocal failed
        if path == mem / recovery.FILE and not failed:
            failed = True
            raise OSError("could not finish operation")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(agent, "run", run)
    monkeypatch.setattr(Path, "unlink", fail_once)
    assert sync_now() == 1
    assert_untouched(mem)
    [existing] = review.load(mem)
    assert existing["id"] == "r-001" and existing["status"] == "dismissed"


def test_recovery_does_not_invoke_model_or_require_login(mem, monkeypatch, git_repo):
    note(mem)
    p = current(git_repo)
    recovery.begin(p, sync.backup(p), kind="notes", notes=list((mem / "patches").glob("*.md")))
    monkeypatch.setattr(agent, "run", lambda *a, **kw: pytest.fail("recovery must be local"))
    monkeypatch.setattr(sync.deps, "claude_logged_in", lambda: False)
    assert sync_now("--recover") == 0
    assert_untouched(mem)


def test_stale_session_preserves_last_observed_gap_without_claiming_later_edits(mem, git_repo):
    run = "00000000-0000-4000-8000-000000000123"
    source = git_repo / "src/auth.py"
    source.write_text("observed pending content\n")
    observed = git.blob_hashes(git_repo, ["src/auth.py"])
    folder = paths.root() / "state" / mem.name
    folder.mkdir(parents=True)
    state = folder / "closed-tab.json"
    state.write_text(json.dumps({"capture_id": run, "reminded_content": observed}))
    past = time.time() - sync.STALE_STATE_SECONDS - 60
    os.utime(state, (past, past))
    source.write_text("later unrelated edit\n")
    assert sync.clean_stale_sessions() == 1
    [marker] = (mem / "unnoted").glob("*.json")
    assert json.loads(marker.read_text())["files"] == observed
    assert not state.exists()


def test_automatic_review_changes_roll_back_but_user_dismissal_survives(mem, git_repo):
    p = current(git_repo)
    before = [
        {"id": "r-001", "kind": "missing-key-file", "feature": "auth", "path": "src/old.py",
         "status": "open", "detail": "Old path missing"},
        {"id": "r-002", "kind": "unclaimed", "path": "src/", "files": ["src/extra.py"],
         "status": "open", "detail": "Unknown feature"},
    ]
    review.save(mem, before)
    recovery.begin(p, sync.backup(p), kind="catch-up")
    review.reconcile(mem, [{"kind": "unclaimed", "path": "src/", "files": ["src/extra.py"],
                            "detail": "Updated finding"}], {"unclaimed", "missing-key-file"})
    review._done(mem, ["r-002"])
    recovery.rollback(p, sync.restore)
    after = {i["id"]: i for i in review.load(mem)}
    assert after["r-001"] == before[0]
    assert after["r-002"]["status"] == "dismissed"


def test_recovery_waits_for_original_agent_to_stop(mem, git_repo):
    p = current(git_repo)
    recovery.begin(p, sync.backup(p), kind="catch-up")
    update(mem)
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                            start_new_session=True)
    try:
        recovery.attach_agent(p, proc.pid)
        assert sync_now("--recover") == 1
        assert (mem / "features/auth/overview.md").read_text() == "Updated overview.\n"
        assert (mem / recovery.FILE).exists()
        assert proc.poll() is None  # never signal a potentially reused PID during recovery
    finally:
        proc.kill()
        proc.wait(timeout=5)
    assert sync_now("--recover") == 0
    assert (mem / "features/auth/overview.md").read_text() == "# Auth\nOriginal overview.\n"


def test_blind_retry_preserves_interrupted_agents_snapshot(mem, git_repo):
    p = current(git_repo)
    recovery.begin(p, sync.backup(p), kind="catch-up")
    source = paths.root() / "tmp" / f"{p.uuid}-snapshot"
    source.mkdir(parents=True)
    (source / "auth.py").write_text("agent may still be reading this")
    assert sync_now() == 1
    assert (source / "auth.py").read_text() == "agent may still be reading this"
