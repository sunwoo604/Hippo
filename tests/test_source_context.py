import json
from pathlib import Path
from uuid import uuid4

import pytest

from hippo import agent, commands, paths, source_context
from hippo.cli import main
from hippo.errors import HippoError
from hippo.project import Project
from tests.test_features import linked  # noqa: F401


def feature_command(path, slug="source"):
    return ["feature", "set", slug, "--name", "Source", "--summary", "Describe source.",
            "--keyword", "source", "--keyword", "files", "--keyword", "context",
            "--key-file", path, "implementation"]


@pytest.fixture
def snapshot(linked, git_repo):
    root = paths.root() / "tmp" / f"{linked.name}-snapshot"
    (root / "snapshot-dir").mkdir(parents=True)
    (root / "snapshot-only.py").write_text("snapshot version\n")
    (root / "snapshot-dir" / "module.py").write_text("snapshot module\n")
    (git_repo / "checkout-only.py").write_text("checkout version\n")
    return root


def use_snapshot(monkeypatch, linked, snapshot):
    monkeypatch.setenv("HIPPO_AGENT", "1")
    monkeypatch.setenv(source_context.ROOT_ENV, str(snapshot))
    monkeypatch.setenv(source_context.PROJECT_ENV, linked.name)
    monkeypatch.chdir(linked)


def run_agent(cwd, **kwargs):
    return agent.run("test source context", cwd=cwd, add_dirs=[], tools=[],
                     allow=[], deny=[], **kwargs)


def test_feature_validation_uses_snapshot_without_rebinding_project(linked, git_repo, snapshot, monkeypatch, capsys):
    before = (linked / "meta.json").read_bytes()
    use_snapshot(monkeypatch, linked, snapshot)
    assert main(feature_command("snapshot-only.py")) == 0
    saved = linked / "features" / "source" / "feature.json"
    assert json.loads(saved.read_text())["key_files"][0]["path"] == "snapshot-only.py"
    previous = saved.read_bytes()
    assert main(feature_command("checkout-only.py")) == 1
    assert "does not exist" in capsys.readouterr().err
    assert saved.read_bytes() == previous
    assert (linked / "meta.json").read_bytes() == before
    assert Project(linked.name, git_repo).meta()["repo_path"] == str(git_repo)


def test_snapshot_validation_keeps_existing_glob_rules(linked, snapshot, monkeypatch):
    use_snapshot(monkeypatch, linked, snapshot)
    assert main(feature_command("snapshot-dir/**")) == 0


def test_snapshot_context_supports_a_relocated_memory_root(linked, snapshot, tmp_path, monkeypatch):
    root = paths.root()
    relocated = tmp_path / "relocated memory"
    root.rename(relocated)
    root.symlink_to(relocated, target_is_directory=True)
    use_snapshot(monkeypatch, linked, snapshot)
    assert main(feature_command("snapshot-only.py")) == 0
    assert (relocated / "projects" / linked.name / "features" / "source" / "feature.json").exists()


def test_ordinary_feature_call_ignores_stale_internal_override(linked, git_repo, snapshot, monkeypatch):
    monkeypatch.delenv("HIPPO_AGENT", raising=False)
    monkeypatch.setenv(source_context.ROOT_ENV, str(snapshot))
    monkeypatch.setenv(source_context.PROJECT_ENV, str(uuid4()))
    monkeypatch.chdir(linked)
    assert main(feature_command("checkout-only.py")) == 0
    assert main(feature_command("snapshot-only.py", "other")) == 1
    assert not (linked / "features" / "other").exists()


@pytest.mark.parametrize("invalid", [
    "missing-root", "missing-project", "empty-root", "bad-project", "other-project",
    "missing-directory", "outside-memory", "other-snapshot", "relative-root", "file-root",
    "symlink-root", "nested-directory",
])
def test_invalid_agent_context_never_falls_back_to_checkout(
        linked, snapshot, git_repo, tmp_path, monkeypatch, capsys, invalid):
    use_snapshot(monkeypatch, linked, snapshot)
    if invalid == "missing-root":
        monkeypatch.delenv(source_context.ROOT_ENV)
    elif invalid == "missing-project":
        monkeypatch.delenv(source_context.PROJECT_ENV)
    elif invalid == "empty-root":
        monkeypatch.setenv(source_context.ROOT_ENV, "")
    elif invalid == "bad-project":
        monkeypatch.setenv(source_context.PROJECT_ENV, "not-a-uuid")
    elif invalid == "other-project":
        monkeypatch.setenv(source_context.PROJECT_ENV, str(uuid4()))
    else:
        root = snapshot
        if invalid == "missing-directory":
            root = snapshot.with_name(f"{linked.name}-missing")
        elif invalid == "outside-memory":
            root = git_repo
        elif invalid == "other-snapshot":
            root = snapshot.with_name(f"{uuid4()}-snapshot")
            root.mkdir()
        elif invalid == "relative-root":
            root = Path("relative-snapshot")
        elif invalid == "file-root":
            root = snapshot.with_name(f"{linked.name}-file")
            root.write_text("not a directory\n")
        elif invalid == "symlink-root":
            root = snapshot.with_name(f"{linked.name}-link")
            root.symlink_to(snapshot, target_is_directory=True)
        elif invalid == "nested-directory":
            root = snapshot / f"{linked.name}-nested"
            root.mkdir()
        monkeypatch.setenv(source_context.ROOT_ENV, str(root))
    assert main(feature_command("checkout-only.py")) == 1
    assert capsys.readouterr().err
    assert not (linked / "features" / "source").exists()


def test_agent_without_override_keeps_checkout_validation(linked, snapshot, monkeypatch):
    monkeypatch.setenv("HIPPO_AGENT", "1")
    monkeypatch.delenv(source_context.ROOT_ENV, raising=False)
    monkeypatch.delenv(source_context.PROJECT_ENV, raising=False)
    assert main(feature_command("checkout-only.py")) == 0


def test_agent_run_scrubs_inherited_source_context(linked, fake_claude, monkeypatch):
    monkeypatch.setenv(source_context.ROOT_ENV, "/stale/snapshot")
    monkeypatch.setenv(source_context.PROJECT_ENV, "invalid-stale-identity")
    original, seen = agent.subprocess.Popen, []

    def observe(*args, **kwargs):
        seen.append(kwargs["env"])
        return original(*args, **kwargs)

    monkeypatch.setattr(agent.subprocess, "Popen", observe)
    assert run_agent(linked).ok
    assert source_context.ROOT_ENV not in seen[0]
    assert source_context.PROJECT_ENV not in seen[0]
    assert seen[0]["HIPPO_AGENT"] == "1"
    # Scrubbing applies to the child, not the caller's environment.
    assert source_context.ROOT_ENV in agent.os.environ


def test_agent_run_exports_context_to_feature_command(
        linked, snapshot, fake_claude, tmp_path, monkeypatch):
    actions = tmp_path / "source-actions.json"
    actions.write_text(json.dumps([{"bash": commands.shell(commands.hippo(
        *feature_command("snapshot-only.py")))}]))
    monkeypatch.setenv("FAKE_CLAUDE_ACTIONS", str(actions))
    monkeypatch.setenv(source_context.ROOT_ENV, "/stale/snapshot")
    monkeypatch.setenv(source_context.PROJECT_ENV, "stale-project")
    before = (linked / "meta.json").read_bytes()
    result = agent.run("validate snapshot source", cwd=linked, add_dirs=[snapshot],
                       tools=["Bash"], allow=[], deny=[], source_root=snapshot,
                       source_project_uuid=linked.name)
    assert result.ok
    assert (linked / "features" / "source" / "feature.json").exists()
    assert (linked / "meta.json").read_bytes() == before


@pytest.mark.parametrize("invalid", ["no-root", "no-project", "wrong-project", "missing-root"])
def test_agent_run_rejects_bad_explicit_context_before_launch(
        linked, snapshot, fake_claude, invalid):
    kwargs = {"source_root": snapshot, "source_project_uuid": linked.name}
    if invalid == "no-root":
        kwargs.pop("source_root")
    elif invalid == "no-project":
        kwargs.pop("source_project_uuid")
    elif invalid == "wrong-project":
        kwargs["source_project_uuid"] = str(uuid4())
    else:
        kwargs["source_root"] = snapshot.with_name(f"{linked.name}-missing")
    before = len(fake_claude.calls())
    with pytest.raises(HippoError):
        run_agent(linked, **kwargs)
    assert len(fake_claude.calls()) == before
