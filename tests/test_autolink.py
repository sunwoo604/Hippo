"""Phase 9, part 2b: auto-link asks once in unlinked git repos (plugin hook)."""

import io
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from hippo import autolink
from hippo.cli import main

REPO = Path(__file__).parent.parent


@pytest.fixture
def installed(fake_claude, home, capsys):
    assert main(["install"]) == 0
    capsys.readouterr()
    return home / "agent-memory"


def fire(monkeypatch, capsys, cwd):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s1", "cwd": str(cwd),
                                                             "source": "startup"})))
    assert main(["_hook", "auto-link"]) == 0
    out = capsys.readouterr().out.strip()
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else None


def states(installed):
    f = installed / "auto-link.json"
    return json.loads(f.read_text()) if f.exists() else {}


# --- when it asks ------------------------------------------------------------------------

def test_asks_in_an_unlinked_repo(installed, git_repo, monkeypatch, capsys):
    (git_repo / "docs").mkdir()
    (git_repo / "docs/design.md").write_text("# Design\n")
    (git_repo / "src").mkdir()
    note = fire(monkeypatch, capsys, git_repo / "src")  # from a subfolder too
    assert f"this repository ({git_repo.resolve()}) isn't linked" in note
    assert "Handle the user's request first" in note
    assert "start from README.md" in note and "docs/design.md" in note
    launcher = installed / "bin/hippo"
    assert f"`{launcher} link --later`" in note and f"`{launcher} link --decline`" in note
    assert "Never run `hippo link` yourself" in note
    assert "{{" not in note


def test_no_docs_means_work_from_the_code(installed, git_repo, monkeypatch, capsys):
    (git_repo / "README.md").unlink()
    assert "no README or architecture doc" in fire(monkeypatch, capsys, git_repo)


def test_silent_when_hippo_is_not_installed(home, git_repo, monkeypatch, capsys):
    assert fire(monkeypatch, capsys, git_repo) is None


def test_silent_outside_git(installed, tmp_path, monkeypatch, capsys):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert fire(monkeypatch, capsys, plain) is None


def test_silent_in_a_linked_repo(installed, git_repo, monkeypatch, capsys):
    monkeypatch.chdir(git_repo)
    assert main(["link", "--no-init"]) == 0
    capsys.readouterr()
    assert fire(monkeypatch, capsys, git_repo) is None


def test_silent_in_hippos_own_folder_and_for_its_agents(installed, monkeypatch, capsys, git_repo):
    import subprocess as sp
    sp.run(["git", "init", "-q"], cwd=installed, check=True)
    assert fire(monkeypatch, capsys, installed) is None
    monkeypatch.setenv("HIPPO_AGENT", "1")
    assert fire(monkeypatch, capsys, git_repo) is None


def test_switched_off_in_install(installed, git_repo, monkeypatch, capsys):
    assert main(["install", "--no-auto-link"]) == 0
    assert "auto-link is off" in capsys.readouterr().out
    assert fire(monkeypatch, capsys, git_repo) is None
    assert main(["install", "--auto-link"]) == 0
    capsys.readouterr()
    assert fire(monkeypatch, capsys, git_repo) is not None


# --- the answers ---------------------------------------------------------------------------

def test_decline_is_remembered_and_link_clears_it(installed, git_repo, monkeypatch, capsys):
    monkeypatch.chdir(git_repo)
    assert main(["link", "--decline"]) == 0
    assert "won't ask to link" in capsys.readouterr().out
    assert states(installed)[str(git_repo.resolve())]["state"] == "declined"
    assert not (git_repo / ".hippo").exists() and not (git_repo / ".claude").exists()
    assert fire(monkeypatch, capsys, git_repo) is None
    assert main(["link", "--no-init"]) == 0
    assert states(installed) == {}


def test_later_snoozes_for_seven_days(installed, git_repo, monkeypatch, capsys):
    monkeypatch.chdir(git_repo)
    assert main(["link", "--later"]) == 0
    capsys.readouterr()
    entry = states(installed)[str(git_repo.resolve())]
    until = datetime.fromisoformat(entry["until"])
    assert entry["state"] == "snoozed"
    assert timedelta(days=6, hours=23) < until - datetime.now() <= timedelta(days=7)
    assert fire(monkeypatch, capsys, git_repo) is None
    entry["until"] = (datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds")
    (installed / "auto-link.json").write_text(json.dumps({str(git_repo.resolve()): entry}))
    assert fire(monkeypatch, capsys, git_repo) is not None  # the snooze ran out


def test_answers_refused_in_a_linked_repo_and_with_other_options(installed, git_repo, monkeypatch, capsys):
    monkeypatch.chdir(git_repo)
    assert main(["link", "--decline", "--read", "README.md"]) != 0
    assert main(["link", "--no-init"]) == 0
    assert main(["link", "--decline"]) != 0
    assert "already linked" in capsys.readouterr().err


def test_unlink_stops_auto_link_asking(installed, git_repo, monkeypatch, capsys):
    monkeypatch.chdir(git_repo)
    assert main(["link", "--no-init"]) == 0
    assert main(["unlink", "--yes"]) == 0
    assert "Claude won't offer to link it" in capsys.readouterr().out
    assert states(installed)[str(git_repo.resolve())]["state"] == "declined"
    assert fire(monkeypatch, capsys, git_repo) is None


def test_broken_state_file_means_ask(installed, git_repo, monkeypatch, capsys):
    (installed / "auto-link.json").write_text("{not json")
    assert fire(monkeypatch, capsys, git_repo) is not None
    assert autolink.answer(git_repo) is None


# --- the plugin wiring ---------------------------------------------------------------------

def test_plugin_hook_file_runs_the_bundled_hippo():
    data = json.loads((REPO / "hooks/hooks.json").read_text())
    [entry] = data["hooks"]["SessionStart"]
    assert entry["matcher"] == "startup"
    [hook] = entry["hooks"]
    assert hook["command"] == '"${CLAUDE_PLUGIN_ROOT}/bin/hippo" _hook auto-link'
    assert list(data["hooks"]) == ["SessionStart"]  # sessions in linked repos use per-repo hooks


def test_plugin_hook_end_to_end(installed, git_repo):
    """What Claude Code runs: the plugin's bin/hippo, the event JSON on stdin."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["CLAUDE_PLUGIN_ROOT"] = str(REPO)
    command = json.loads((REPO / "hooks/hooks.json").read_text())["hooks"]["SessionStart"][0]["hooks"][0]
    r = subprocess.run(command["command"], shell=True, input=json.dumps({"cwd": str(git_repo)}),
                       capture_output=True, text=True, env=env, timeout=command["timeout"])
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "SessionStart" and "isn't linked" in out["additionalContext"]


def test_each_doc_is_suggested_once_on_a_case_insensitive_disk(installed, git_repo, monkeypatch, capsys):
    (git_repo / "docs").mkdir()
    (git_repo / "docs/architecture.md").write_text("# A\n")
    note = fire(monkeypatch, capsys, git_repo)
    assert "start from README.md, docs/architecture.md." in note
    assert "ARCHITECTURE" not in note
