"""Phase 1 failures must not look like successful inspection or coverage."""

import io
import json
import subprocess
from datetime import datetime

import pytest

from hippo import claude_settings, git, hooks, paths, safety, schedule, sessions
from hippo.cli import main
from hippo.errors import HippoError
from hippo.project import Project
from tests.conftest import git as command
from tests.test_hooks import NOTE, fire
from tests.test_sync import agent_calls, mem, note


def fail_git(repo, operation):
    return git.GitError(repo, (operation,), returncode=128, stderr=b"injected Git read failure")


def fail_operation(monkeypatch, operation):
    original = git.run

    def run(repo, *args, **kwargs):
        if args[0] == operation:
            raise fail_git(repo, operation)
        return original(repo, *args, **kwargs)

    monkeypatch.setattr(git, "run", run)


def test_unusual_path_versions_change_with_content_and_survive_commit(git_repo):
    base = git.head(git_repo)
    p = Project("00000000-0000-4000-8000-000000000001", git_repo)
    path = git_repo / '日本語 \t"quote"\n.txt'
    path.write_text("first\n")
    first = sessions.changed_content(p, {"start_head": base})
    path.write_text("second\n")
    second = sessions.changed_content(p, {"start_head": base})
    assert first != second
    command(git_repo, "add", "--all", "--")
    command(git_repo, "commit", "-qm", "unusual filename")
    assert sessions.changed_content(p, {"start_head": base}) == second


@pytest.mark.parametrize("operation", ["diff", "hash-object"])
def test_patch_git_failure_leaves_note_and_coverage_unpublished(
        mem, git_repo, monkeypatch, capsys, operation):
    (git_repo / "src/auth.py").write_text("new content\n")
    meta = (mem / "meta.json").read_bytes()
    fail_operation(monkeypatch, operation)
    monkeypatch.setattr("sys.stdin", io.StringIO(NOTE))
    assert main(["patch", "new", "--feature", "auth", "--file", "src/auth.py"]) == 1
    assert "injected Git read failure" in capsys.readouterr().err
    assert list((mem / "patches").glob("*.md")) == []
    assert not (mem / "noted-files.json").exists()
    assert (mem / "meta.json").read_bytes() == meta


@pytest.mark.parametrize("event", ["stop", "session-end"])
@pytest.mark.parametrize("operation", ["diff", "rev-parse"])
def test_hook_git_failure_logs_without_acknowledging_changes(
        mem, git_repo, monkeypatch, capsys, home, event, operation):
    fire(monkeypatch, capsys, "session-start", git_repo)
    p = Project(mem.name, git_repo)
    state = hooks.state_file(p, "s1").read_bytes()
    (git_repo / "src/auth.py").write_text("new content\n")
    fail_operation(monkeypatch, operation)
    assert fire(monkeypatch, capsys, event, git_repo) is None
    assert hooks.state_file(p, "s1").read_bytes() == state
    assert not list((mem / "unnoted").glob("*.json"))
    assert "injected Git read failure" in (home / "agent-memory/logs/hooks.log").read_text()


@pytest.mark.parametrize("scheduled", [False, True])
def test_failed_history_read_does_not_advance_sync(
        mem, git_repo, fake_claude, monkeypatch, capsys, scheduled):
    (git_repo / "src/auth.py").write_text("new content\n")
    command(git_repo, "commit", "-qam", "change")
    meta = (mem / "meta.json").read_bytes()
    fail_operation(monkeypatch, "rev-list")
    if scheduled:
        schedule.marker_file().unlink(missing_ok=True)
    assert main(["sync", *(["--scheduled"] if scheduled else [])]) == 1
    assert (mem / "meta.json").read_bytes() == meta
    assert agent_calls(fake_claude) == []
    if scheduled:
        result = schedule.last_outcome()
        assert result["ok"] is False
        assert "injected Git read failure" in result["detail"]
    else:
        assert "injected Git read failure" in capsys.readouterr().err


def test_failed_archive_never_yields_a_snapshot(mem, git_repo):
    with pytest.raises(git.GitError):
        with safety.snapshot(Project(mem.name, git_repo), "not-a-commit"):
            pytest.fail("a failed archive must not yield a source tree")
    assert list(safety.snapshots_dir().iterdir()) == []


def test_failed_extraction_stops_before_agent_and_checkpoint(
        mem, git_repo, fake_claude, monkeypatch, capsys):
    (git_repo / "src/auth.py").write_text("new content\n")
    command(git_repo, "commit", "-qam", "change")
    meta = (mem / "meta.json").read_bytes()
    original = subprocess.run

    def run(argv, **kwargs):
        if argv[0] == "tar":
            return subprocess.CompletedProcess(argv, 2, b"", b"injected extraction failure")
        return original(argv, **kwargs)

    monkeypatch.setattr(safety.subprocess, "run", run)
    assert main(["sync"]) == 1
    assert "injected extraction failure" in capsys.readouterr().err
    assert (mem / "meta.json").read_bytes() == meta
    assert agent_calls(fake_claude) == []
    assert list(safety.snapshots_dir().iterdir()) == []


@pytest.mark.parametrize("session_id", ["../outside", "/outside", "a/b", "a\\b", "..", "", "a\n"])
def test_invalid_session_id_cannot_write_state(mem, git_repo, session_id):
    with pytest.raises(HippoError, match="session ID"):
        hooks.save_state(Project(mem.name, git_repo), session_id, {})
    assert not (paths.root() / "state" / mem.name).exists()


def test_symlinked_session_state_is_not_read_or_deleted(mem, git_repo, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text('{"keep": true}')
    p = Project(mem.name, git_repo)
    state = hooks.state_file(p, "s1")
    state.parent.mkdir(parents=True)
    state.symlink_to(outside)
    with pytest.raises(HippoError, match="symlink"):
        hooks.session_end({"session_id": "s1"}, p)
    assert state.is_symlink() and outside.read_text() == '{"keep": true}'


def test_sync_all_rejects_repo_identity_mismatch_before_processing(
        mem, git_repo, fake_claude, capsys):
    note(mem)
    (git_repo / ".hippo").write_text(json.dumps({"uuid": "00000000-0000-4000-8000-000000000001"}))
    meta = (mem / "meta.json").read_bytes()
    assert main(["sync", "--all"]) == 1
    assert "does not match memory" in capsys.readouterr().err
    assert (mem / "patches/2026-10-20T101010.md").exists()
    assert not list((mem / "archive").iterdir())
    assert (mem / "meta.json").read_bytes() == meta
    assert agent_calls(fake_claude) == []


def test_sync_rejects_redirected_archive_before_agent(
        mem, git_repo, fake_claude, tmp_path, capsys):
    note(mem)
    outside = tmp_path / "outside"
    outside.mkdir()
    (mem / "archive").rmdir()
    (mem / "archive").symlink_to(outside, target_is_directory=True)
    assert main(["sync"]) == 1
    assert "symlink" in capsys.readouterr().err
    assert (mem / "patches/2026-10-20T101010.md").exists()
    assert list(outside.iterdir()) == []
    assert agent_calls(fake_claude) == []


def test_managed_log_redirect_is_rejected(mem, tmp_path):
    outside = tmp_path / "outside.log"
    outside.write_text("keep\n")
    log = schedule.launchd_log()
    log.symlink_to(outside)
    with pytest.raises(HippoError, match="symlink"):
        schedule.trim_launchd_log()
    assert outside.read_text() == "keep\n"


def test_settings_backup_redirect_leaves_settings_and_external_file_untouched(
        mem, git_repo, monkeypatch, tmp_path):
    class FixedClock:
        @staticmethod
        def now():
            return datetime(2026, 1, 1, 12)

    monkeypatch.setattr(claude_settings, "datetime", FixedClock)
    settings = claude_settings.settings_file(git_repo)
    settings.write_text('{"model": "keep"}\n')
    outside = tmp_path / "outside.json"
    outside.write_text("keep\n")
    backup = paths.backups_dir() / f"{git_repo.name}-settings.local-2026-01-01T120000.json"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.symlink_to(outside)
    with pytest.raises(HippoError, match="symlink"):
        claude_settings.ensure(git_repo)
    assert settings.read_text() == '{"model": "keep"}\n'
    assert outside.read_text() == "keep\n"
