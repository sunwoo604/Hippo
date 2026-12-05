"""Local plumbing of the work -> sync -> next-session memory journey."""

import json

from hippo import git, hooks, review
from hippo.cli import main
from hippo.project import current
from tests.conftest import git as run_git
from tests.test_sync import mem, agent_does, edit, note, sync_now


def test_saved_task_becomes_readable_memory_for_next_session(mem, git_repo, agent_does, capsys):
    source = note(mem)
    agent_does(edit("features/auth/overview.md", "# Auth\nSessions expire after 7 days.\n"))
    assert sync_now() == 0
    context = hooks.session_start({"session_id": "next-session", "source": "startup"}, current(git_repo))
    assert "auth (Auth)" in context["hookSpecificOutput"]["additionalContext"]
    assert not (mem / source).exists()
    assert (mem / "archive" / source).exists()
    capsys.readouterr()
    assert main(["open", "--feature", "auth"]) == 0
    output = capsys.readouterr().out
    assert "Sessions expire after 7 days." in output
    assert "Original overview" not in output


def test_git_recovery_updates_next_session_memory_without_extra_user_step(
        mem, git_repo, agent_does, capsys):
    p = current(git_repo)
    start = git.head(git_repo)
    (git_repo / "src/auth.py").write_text("SESSION_DAYS = 14\n")
    versions = git.blob_hashes(git_repo, ["src/auth.py"])
    marker = mem / "unnoted" / "closed-session.json"
    marker.parent.mkdir()
    marker.write_text(json.dumps({"session_id": "closed-session", "start_head": start, "end_head": start,
                                  "files": versions, "changed_files": list(versions)}))
    run_git(git_repo, "add", "src/auth.py")
    run_git(git_repo, "commit", "-qm", "Extend sessions")
    agent_does(edit("features/auth/overview.md", "# Auth\nSessions expire after 14 days.\n"))
    assert sync_now() == 0
    assert not marker.exists()
    assert (mem / "archive/unnoted/closed-session.json").exists()
    assert review.open_items(mem) == []
    hooks.session_start({"session_id": "next-session", "source": "startup"}, p)
    capsys.readouterr()
    assert main(["open", "--feature", "auth"]) == 0
    output = capsys.readouterr().out
    assert "Sessions expire after 14 days." in output
    assert "changed without session notes" not in output
