import json
import shutil

import pytest

from hippo import claude_settings, link, paths, project, registry
from hippo.cli import main
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text
from tests.conftest import git

OTHER_UUID = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def linked(git_repo, monkeypatch):
    p = link._create(git_repo, None, "main")
    registry.upsert(p.uuid, str(git_repo))
    project.write_dot_file(git_repo, p.uuid)
    paths.config_file().write_text("{}\n")
    claude_settings.ensure(git_repo)
    monkeypatch.chdir(git_repo)
    return p


@pytest.mark.parametrize("value", [None, 3, [], {}, "../outside", "/tmp/outside", "abc",
                                  "22222222222242228222222222222222",
                                  "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"])
def test_untrusted_identity_rejected_before_path_use(git_repo, value):
    (git_repo / ".hippo").write_text(json.dumps({"uuid": value}))
    with pytest.raises(HippoError, match="invalid project uuid"):
        project.current(git_repo)
    with pytest.raises(HippoError, match="invalid project uuid"):
        paths.project_dir(value)
    assert project.dot_uuid(git_repo) is None


@pytest.mark.parametrize("value", ["../outside", None, OTHER_UUID.upper().replace("2", "A")])
def test_registry_rejects_invalid_identifiers(home, value):
    paths.root().mkdir()
    paths.registry_file().write_text(json.dumps([{"uuid": value, "repo_path": "/repo"}]))
    with pytest.raises(HippoError, match="invalid project uuid"):
        registry.load()


def test_metadata_id_must_match_directory(linked):
    meta = linked.meta()
    meta["uuid"] = OTHER_UUID
    linked.meta_file.write_text(json.dumps(meta))
    with pytest.raises(HippoError, match="does not match"):
        project.current(linked.repo)
    with pytest.raises(HippoError, match="does not match"):
        project.resolve(linked.dir)


def test_copied_dotfile_cannot_rebind_memory(linked, tmp_path):
    other = tmp_path / "other-repo"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    project.write_dot_file(other, linked.uuid)
    with pytest.raises(HippoError, match="belongs to"):
        project.current(other)
    assert linked.meta()["repo_path"] == str(linked.repo)


def test_explicit_reuse_rebinds_and_invalidates_old_repo(linked, tmp_path, monkeypatch):
    other = tmp_path / "other-repo"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    monkeypatch.chdir(other)
    assert main(["link", "--no-init", "--reuse", linked.uuid]) == 0
    assert project.current(other).uuid == linked.uuid
    with pytest.raises(HippoError, match="belongs to"):
        project.current(linked.repo)


def test_bad_reuse_id_does_not_create_project_state(linked, tmp_path, monkeypatch):
    other = tmp_path / "other-repo"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    monkeypatch.chdir(other)
    before = paths.registry_file().read_bytes()
    assert main(["link", "--no-init", "--reuse", "../outside"]) == 1
    assert paths.registry_file().read_bytes() == before
    assert not (other / ".hippo").exists()


@pytest.mark.parametrize("relative", ["features", "patches", "archive", "meta.json"])
def test_project_tree_rejects_redirected_children(linked, tmp_path, relative):
    target = linked.dir / relative
    outside = tmp_path / "outside"
    if target.is_dir():
        target.rmdir()
        outside.mkdir()
    else:
        outside.write_bytes(target.read_bytes())
        target.unlink()
    target.symlink_to(outside)
    with pytest.raises(HippoError, match="symlink"):
        linked.validate_tree()


def test_inward_alias_and_cross_project_directory_are_rejected(linked):
    other = paths.project_dir(OTHER_UUID)
    other.mkdir()
    (linked.dir / "features" / "alias").symlink_to(other)
    with pytest.raises(HippoError, match="symlink"):
        linked.validate_tree()
    shutil.rmtree(linked.dir)
    (paths.projects_dir() / linked.uuid).symlink_to(other)
    with pytest.raises(HippoError, match="symlink"):
        project.current(linked.repo)


def test_managed_atomic_write_rejects_linked_file(linked, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("keep me")
    target = linked.dir / "features" / "overview.md"
    target.symlink_to(outside)
    with pytest.raises(HippoError, match="symlink"):
        atomic_write_text(target, "changed")
    assert outside.read_text() == "keep me"


def test_root_relocation_and_external_settings_symlinks_still_work(linked, tmp_path):
    original = paths.root()
    relocated = tmp_path / "relocated-memory"
    original.rename(relocated)
    original.symlink_to(relocated, target_is_directory=True)
    linked.validate_tree()
    atomic_write_text(linked.dir / "features" / "test.md", "memory")
    assert (relocated / "projects" / linked.uuid / "features" / "test.md").read_text() == "memory"
    assert project.resolve(linked.dir.resolve()).uuid == linked.uuid
    actual = tmp_path / "actual-settings.json"
    actual.write_text("{}")
    settings = tmp_path / "settings.json"
    settings.symlink_to(actual)
    atomic_write_text(settings, '{"model": "test"}')
    assert settings.is_symlink() and json.loads(actual.read_text()) == {"model": "test"}


@pytest.mark.parametrize("kind", ["state", "tmp", "archive", "log"])
def test_unlink_preflights_every_target_before_changing_repo(linked, tmp_path, kind):
    outside = tmp_path / "unrelated"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("keep")
    if kind == "state":
        target = paths.root() / "state" / linked.uuid
    elif kind == "tmp":
        target = paths.root() / "tmp" / f"{linked.uuid}-snapshot"
    elif kind == "archive":
        target = paths.archived_projects_dir()
    else:
        from datetime import datetime
        target = paths.logs_dir() / f"{datetime.now():%Y-%m-%d}.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(sentinel if kind == "log" else outside)
    dot_before = project.dot_file(linked.repo).read_bytes()
    hooks_before = claude_settings.settings_file(linked.repo).read_bytes()
    registry_before = paths.registry_file().read_bytes()
    assert main(["unlink", "--yes"]) == 1
    assert project.dot_file(linked.repo).read_bytes() == dot_before
    assert claude_settings.settings_file(linked.repo).read_bytes() == hooks_before
    assert paths.registry_file().read_bytes() == registry_before
    assert linked.dir.exists() and sentinel.read_text() == "keep"


def test_unlink_copied_dotfile_preserves_original_memory(linked, tmp_path, monkeypatch):
    other = tmp_path / "other-repo"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    project.write_dot_file(other, linked.uuid)
    monkeypatch.chdir(other)
    before = paths.registry_file().read_bytes()
    assert main(["unlink", "--yes"]) == 1
    assert linked.dir.exists() and paths.registry_file().read_bytes() == before
    assert (other / ".hippo").exists()


def test_unlink_checks_registry_binding_when_memory_is_missing(linked, tmp_path, monkeypatch):
    other = tmp_path / "other-repo"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    project.write_dot_file(other, linked.uuid)
    shutil.rmtree(linked.dir)
    monkeypatch.chdir(other)
    before = paths.registry_file().read_bytes()
    assert main(["unlink", "--yes"]) == 1
    assert paths.registry_file().read_bytes() == before
    assert (other / ".hippo").exists()


def test_unlink_deleted_repo_after_root_relocation(linked, tmp_path, monkeypatch):
    original = paths.root()
    relocated = tmp_path / "relocated-memory"
    original.rename(relocated)
    original.symlink_to(relocated, target_is_directory=True)
    shutil.rmtree(linked.repo)
    monkeypatch.chdir(tmp_path)
    assert main(["unlink", linked.uuid, "--yes"]) == 0
    assert registry.load() == []
    assert not linked.dir.exists()
    assert len(list(paths.archived_projects_dir().iterdir())) == 1


@pytest.mark.parametrize("name,nested", [("hippo", False), ("hippo.new", False),
                                        ("hippo", True), ("hippo.new", True)])
def test_engine_snapshot_preflights_destination_and_staging(home, tmp_path, name, nested):
    from hippo import launcher
    engine = paths.lib_dir() / "hippo"
    staging = paths.lib_dir() / "hippo.new"
    for folder in (engine, staging):
        folder.mkdir(parents=True)
        (folder / "keep.py").write_text("original")
    outside = tmp_path / "outside-engine"
    outside.mkdir()
    (outside / "keep.py").write_text("unrelated")
    target = paths.lib_dir() / name
    if nested:
        (target / "redirect.py").symlink_to(outside / "keep.py")
    else:
        shutil.rmtree(target)
        target.symlink_to(outside, target_is_directory=True)
    with pytest.raises(HippoError, match="symlink"):
        launcher._snapshot_engine()
    assert (outside / "keep.py").read_text() == "unrelated"
    for folder in (engine, staging):
        assert (folder / "keep.py").read_text() == ("unrelated" if folder.is_symlink() else "original")


def test_launcher_redirect_is_rejected_before_engine_refresh(home, tmp_path):
    from hippo import launcher
    engine = paths.lib_dir() / "hippo"
    engine.mkdir(parents=True)
    (engine / "keep.py").write_text("original")
    outside = tmp_path / "outside-launcher"
    outside.write_text("unrelated")
    target = paths.launcher()
    target.parent.mkdir(parents=True)
    target.symlink_to(outside)
    with pytest.raises(HippoError, match="symlink"):
        launcher.install("plugin")
    assert (engine / "keep.py").read_text() == "original"
    assert outside.read_text() == "unrelated"


@pytest.mark.parametrize("operation", ["backup_existing", "run"])
def test_init_preflights_before_backup_or_agent(linked, tmp_path, monkeypatch, operation):
    from hippo import agent, init_agent
    doc = linked.dir / "features" / "auth" / "overview.md"
    doc.parent.mkdir()
    doc.write_text("original overview")
    outside = tmp_path / "outside-archive"
    outside.mkdir()
    archive = linked.dir / "archive"
    archive.rmdir()
    archive.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(agent, "run", lambda *a, **k: pytest.fail("agent started before validation"))
    with pytest.raises(HippoError, match="symlink"):
        getattr(init_agent, operation)(linked)
    assert doc.read_text() == "original overview"
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("problem", ["metadata", "redirect"])
def test_status_reports_bad_memory_and_continues(linked, tmp_path, monkeypatch, capsys, problem):
    from hippo import status
    other_repo = tmp_path / "healthy-repo"
    other_repo.mkdir()
    git(other_repo, "init", "-q", "-b", "main")
    other = link._create(other_repo, None, "main")
    registry.upsert(other.uuid, str(other_repo))
    project.write_dot_file(other_repo, other.uuid)
    if problem == "metadata":
        meta = linked.meta()
        meta["uuid"] = OTHER_UUID
        linked.meta_file.write_text(json.dumps(meta))
    else:
        patches = linked.dir / "patches"
        patches.rmdir()
        patches.symlink_to(other.dir / "patches", target_is_directory=True)
    before = paths.registry_file().read_bytes()
    monkeypatch.setattr(status, "_machine", lambda: [])
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "memory unavailable" in out and "healthy-repo" in out
    assert ("does not match" if problem == "metadata" else "symlink") in out
    assert paths.registry_file().read_bytes() == before
