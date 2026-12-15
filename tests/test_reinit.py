import json
import os
import subprocess
import sys
from datetime import datetime

import pytest

from hippo import deps, init_agent, recovery, sync
from hippo.cli import main
from hippo.project import Project
from tests.test_init import (agent_calls, agent_does, docs, feature_set, initialised,
                             installed, repo)  # noqa: F401


def generated_memory(mem):
    found = {str(path.relative_to(mem)): path.read_bytes()
             for path in (mem / "features").rglob("*") if path.is_file()}
    index = mem / "index.md"
    if index.exists():
        found["index.md"] = index.read_bytes()
    return found


@pytest.fixture
def ready(initialised, monkeypatch):
    monkeypatch.setattr(deps, "is_interactive", lambda: False)
    # Recovery should retain the exact prior index, not only regenerate its text.
    index = initialised / "index.md"
    index.write_text(index.read_text() + "\nExisting editorial annotation.\n")
    (initialised / "features/auth/decisions.json").write_text(json.dumps([{
        "id": "auth-001", "status": "active", "decision": "Use opaque sessions.",
        "why": "Allow server-side revocation.",
    }]))
    return initialised


@pytest.mark.parametrize("failure", ["provider", "missing-docs", "no-features"])
def test_failed_reinit_restores_usable_memory(ready, home, agent_does, monkeypatch, capsys, failure):
    before = generated_memory(ready)
    if failure == "provider":
        agent_does(feature_set(home, "login"), *docs("login"))
        monkeypatch.setenv("FAKE_CLAUDE_EXIT", "1")
    elif failure == "missing-docs":
        agent_does(feature_set(home, "login"))
    else:
        agent_does()
    assert main(["link", "--reinit"]) == 1
    assert generated_memory(ready) == before
    assert not (ready / recovery.FILE).exists()
    assert len(list((ready / "archive").glob("features-before-reinit-*"))) == 1
    output = capsys.readouterr()
    assert "restored" in output.out and "previous feature docs, index, and recorded decisions" in output.out
    assert "Partial results" not in output.out
    assert main(["open", "--feature", "auth", "--decisions"]) == 0
    assert "auth-001" in capsys.readouterr().out


def test_exception_after_partial_reinit_restores_memory(ready, monkeypatch, capsys):
    before = generated_memory(ready)

    def fail_after_write(p, **kwargs):
        assert recovery.read(p)["kind"] == "reinit"
        directory = p.dir / "features" / "partial"
        directory.mkdir()
        (directory / "overview.md").write_text("Partial output")
        raise RuntimeError("synthetic provider exception")

    monkeypatch.setattr(init_agent, "run", fail_after_write)
    assert main(["link", "--reinit"]) == 1
    assert generated_memory(ready) == before
    assert not (ready / recovery.FILE).exists()
    assert "synthetic provider exception" in capsys.readouterr().err


def test_reinit_rejects_decision_changes_and_restores_them(ready, home, agent_does, capsys):
    before = generated_memory(ready)
    agent_does(feature_set(home, "login"), *docs("login"),
               {"write": "features/auth/decisions.json", "content": "[]"})
    assert main(["link", "--reinit"]) == 1
    assert generated_memory(ready) == before
    assert json.loads((ready / "needs-review.json").read_text()) == []
    assert "changed recorded decisions" in capsys.readouterr().err


def test_changed_feature_split_keeps_decisions_discoverable_without_remapping(ready, home, agent_does, capsys):
    decision_bytes = (ready / "features/auth/decisions.json").read_bytes()
    agent_does(feature_set(home, "login"), *docs("login"))
    assert main(["link", "--reinit"]) == 0
    assert (ready / "features/auth/decisions.json").read_bytes() == decision_bytes
    assert not (ready / "features/auth/feature.json").exists()
    assert not (ready / "features/login/decisions.json").exists()
    [backup] = (ready / "archive").glob("features-before-reinit-*")
    assert (backup / "auth/decisions.json").read_bytes() == decision_bytes
    assert (backup / "auth/feature.json").exists()
    [finding] = json.loads((ready / "needs-review.json").read_text())
    assert finding["status"] == "open"
    assert "features/auth/decisions.json" in finding["detail"]
    assert f"{backup.relative_to(ready)}/auth/" in finding["detail"]
    assert "deciding which feature" in finding["detail"]
    assert "hippo open --review" in capsys.readouterr().out
    assert main(["open", "--review"]) == 0
    assert "features/auth/decisions.json" in capsys.readouterr().out
    assert main(["open", "--feature", "login", "--decisions"]) == 0
    assert "No decisions recorded" in capsys.readouterr().out


def test_unchanged_feature_keeps_decisions_without_an_orphan_review(ready, home, agent_does):
    decision_bytes = (ready / "features/auth/decisions.json").read_bytes()
    agent_does(feature_set(home), *docs())
    assert main(["link", "--reinit"]) == 0
    assert (ready / "features/auth/decisions.json").read_bytes() == decision_bytes
    assert json.loads((ready / "needs-review.json").read_text()) == []


def test_repeated_reinit_keeps_the_original_decision_recovery_pointer(ready, home, agent_does):
    agent_does(feature_set(home, "login"), *docs("login"))
    assert main(["link", "--reinit"]) == 0
    [first_backup] = (ready / "archive").glob("features-before-reinit-*")
    [first_finding] = json.loads((ready / "needs-review.json").read_text())
    assert main(["link", "--reinit"]) == 0
    assert json.loads((ready / "needs-review.json").read_text()) == [first_finding]
    assert f"{first_backup.relative_to(ready)}/auth/" in first_finding["detail"]
    assert (first_backup / "auth/feature.json").exists()
    assert len(list((ready / "archive").glob("features-before-reinit-*"))) == 2


def test_empty_decision_file_does_not_need_reassociation_review(ready, home, agent_does):
    (ready / "features/auth/decisions.json").write_text("[]\n")
    agent_does(feature_set(home, "login"), *docs("login"))
    assert main(["link", "--reinit"]) == 0
    assert json.loads((ready / "needs-review.json").read_text()) == []


def test_legacy_orphan_decisions_have_explicit_guidance_when_prior_docs_are_missing(ready, home, agent_does):
    for filename in ("feature.json", "overview.md", "technical.md"):
        (ready / "features/auth" / filename).unlink()
    agent_does(feature_set(home, "login"), *docs("login"))
    assert main(["link", "--reinit"]) == 0
    [finding] = json.loads((ready / "needs-review.json").read_text())
    assert "features/auth/decisions.json" in finding["detail"]
    assert "Prior feature docs were not found" in finding["detail"]
    assert (ready / "features/auth/decisions.json").exists()


def test_backup_is_copy_only_and_uses_unique_names(ready, repo, monkeypatch):
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 10, 17, 14, 30, 12)

    monkeypatch.setattr(init_agent, "datetime", Frozen)
    p = Project(ready.name, repo)
    before = generated_memory(ready)
    first = init_agent.backup_existing(p)
    second = init_agent.backup_existing(p)
    assert first != second
    assert generated_memory(ready) == before
    for backup in (first, second):
        assert (backup / "auth/overview.md").read_bytes() == before["features/auth/overview.md"]
        assert (backup / "auth/decisions.json").read_bytes() == before["features/auth/decisions.json"]


def test_backup_failure_keeps_existing_memory_untouched(ready, monkeypatch, capsys):
    before = generated_memory(ready)

    def fail_copy(*args, **kwargs):
        raise OSError("synthetic backup failure")

    monkeypatch.setattr(init_agent.shutil, "copytree", fail_copy)
    assert main(["link", "--reinit"]) == 1
    assert generated_memory(ready) == before
    assert not (ready / recovery.FILE).exists()
    assert not list((ready / "archive").glob("features-before-reinit-*"))
    assert "existing memory was kept" in capsys.readouterr().err


def test_reinit_respects_the_sync_lock(ready, capsys):
    before = generated_memory(ready)
    with sync.Lock():
        assert main(["link", "--reinit"]) == 1
    assert generated_memory(ready) == before
    assert not list((ready / "archive").glob("features-before-reinit-*"))
    assert "already running" in capsys.readouterr().err


def test_failed_reinit_keeps_concurrent_review_dismissal(ready, monkeypatch):
    item = {"id": "r-001", "created": "2026-10-17", "kind": "agent", "feature": "auth",
            "detail": "Existing user question", "status": "open"}
    review_file = ready / "needs-review.json"
    review_file.write_text(json.dumps([item]))

    def fail_after_dismissal(p, **kwargs):
        changed = {**item, "status": "dismissed", "closed": "2026-10-18"}
        review_file.write_text(json.dumps([changed]))
        return False

    monkeypatch.setattr(init_agent, "run", fail_after_dismissal)
    assert main(["link", "--reinit"]) == 1
    assert json.loads(review_file.read_text())[0]["status"] == "dismissed"


def test_restoration_failure_keeps_backup_and_explicit_recovery_path(ready, monkeypatch, capsys):
    before = generated_memory(ready)
    original_restore = sync.restore
    monkeypatch.setattr(init_agent, "run", lambda p, **kwargs: False)

    def fail_restore(*args):
        raise OSError("synthetic restoration failure")

    monkeypatch.setattr(sync, "restore", fail_restore)
    assert main(["link", "--reinit"]) == 1
    assert (ready / recovery.FILE).exists()
    error = capsys.readouterr().err
    assert "automatic restoration failed" in error and "hippo sync --recover" in error
    monkeypatch.setattr(sync, "restore", original_restore)
    assert main(["sync", "--recover"]) == 0
    assert generated_memory(ready) == before
    assert not (ready / recovery.FILE).exists()


def test_hard_exit_requires_explicit_recovery_without_rerunning_agent(
        ready, repo, home, installed, agent_does, capsys):
    before = generated_memory(ready)
    env = {key: os.environ[key] for key in ("HOME", "PATH", "PYTHONPATH", "FAKE_CLAUDE_LOG")}
    child = subprocess.run([sys.executable, "-c", """
import os
from hippo import init_agent
from hippo.cli import main
def interrupted(p, **kwargs):
    d = p.dir / 'features' / 'partial'
    d.mkdir()
    (d / 'overview.md').write_text('partial output')
    os._exit(77)
init_agent.run = interrupted
main(['link', '--reinit'])
"""], cwd=repo, env=env, capture_output=True, text=True, timeout=10)
    assert child.returncode == 77, child.stderr
    p = Project(ready.name, repo)
    assert recovery.read(p)["kind"] == "reinit"
    assert generated_memory(ready) != before
    calls = len(agent_calls(installed))
    assert main(["link", "--reinit"]) == 1
    assert "unfinished reinit" in capsys.readouterr().err
    assert len(agent_calls(installed)) == calls
    assert main(["sync", "--recover"]) == 0
    assert generated_memory(ready) == before
    assert not (ready / recovery.FILE).exists()
    assert len(agent_calls(installed)) == calls
    agent_does(feature_set(home), *docs())
    assert main(["link", "--reinit"]) == 0
    assert len(agent_calls(installed)) == calls + 2  # mapping + one feature run


def test_init_agent_cannot_edit_its_recovery_record(ready, repo):
    p = Project(ready.name, repo)
    _, deny = init_agent.sandbox(p)
    assert f"Edit(/{ready}/{recovery.FILE})" in deny
