"""One linked project: its `.hippo` dot file and its memory directory."""

import json
from dataclasses import dataclass
from pathlib import Path

from hippo import git, paths
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text

SUBDIRS = ("features", "patches", "archive")


@dataclass
class Project:
    uuid: str
    repo: Path

    def __post_init__(self) -> None:
        self.uuid = paths.validate_uuid(self.uuid)
        self.repo = Path(self.repo)

    @property
    def dir(self) -> Path:
        return paths.project_dir(self.uuid)

    @property
    def meta_file(self) -> Path:
        return paths.validate_managed(self.dir / "meta.json")

    def meta(self, *, check_binding: bool = True) -> dict:
        try:
            meta = json.loads(self.meta_file.read_text())
        except (OSError, json.JSONDecodeError) as e:
            raise HippoError(f"cannot read project metadata {self.meta_file}: {e}") from None
        self._validate_meta(meta, check_binding=check_binding)
        return meta

    def _validate_meta(self, meta: dict, *, check_binding: bool = True) -> None:
        if not isinstance(meta, dict):
            raise HippoError(f"invalid project metadata: {self.meta_file}")
        if paths.validate_uuid(meta.get("uuid")) != self.uuid:
            raise HippoError(f"metadata uuid does not match its project folder: {self.meta_file}")
        repo_path = meta.get("repo_path")
        if not isinstance(repo_path, str) or not Path(repo_path).is_absolute():
            raise HippoError(f"invalid repo_path in {self.meta_file}; expected an absolute path.")
        if check_binding and Path(repo_path).resolve() != self.repo.resolve():
            raise HippoError(
                f"memory {self.uuid} belongs to {repo_path}, not {self.repo}.",
                next_steps=["Use `hippo link --reuse UUID` to explicitly reconnect existing memory."],
            )

    def validate_tree(self, *, check_binding: bool = True) -> None:
        """Preflight recursive/native-agent operations before any mutation."""
        paths.validate_managed(self.dir, recursive=True)
        if self.dir.exists():
            self.meta(check_binding=check_binding)

    def save_meta(self, meta: dict) -> None:
        self._validate_meta(meta)
        atomic_write_text(self.meta_file, json.dumps(meta, indent=2) + "\n")


def dot_file(repo: Path) -> Path:
    return repo / paths.DOT_FILE


def write_dot_file(repo: Path, uuid: str) -> None:
    paths.validate_uuid(uuid)
    if dot_file(repo).is_symlink():
        raise HippoError(f"project identity must not be a symlink: {dot_file(repo)}")
    atomic_write_text(dot_file(repo), json.dumps({"uuid": uuid}) + "\n")


def dot_uuid(repo: Path) -> str | None:
    """The uuid in the repo's `.hippo`, or None if it's missing or unreadable."""
    try:
        if dot_file(repo).is_symlink():
            return None
        return paths.validate_uuid(json.loads(dot_file(repo).read_text())["uuid"])
    except (OSError, json.JSONDecodeError, KeyError, TypeError, HippoError):
        return None


def current(cwd: Path) -> Project:
    """The linked project containing `cwd`, or a HippoError saying how to link it."""
    repo = git.toplevel(cwd)
    f = dot_file(repo)
    if f.is_symlink():
        raise HippoError(f"project identity must not be a symlink: {f}")
    if not f.exists():
        raise HippoError(
            f"this repo isn't linked to Hippo: {repo}",
            next_steps=[f"Run `hippo link` inside {repo} to link it."],
        )
    try:
        uuid = paths.validate_uuid(json.loads(f.read_text())["uuid"])
    except (OSError, json.JSONDecodeError, KeyError, TypeError):
        raise HippoError(f"{f} is not valid (expected {{\"uuid\": \"...\"}}).") from None
    project = Project(uuid, repo)
    if not project.dir.is_dir():
        raise HippoError(
            f"memory for this repo is missing: {project.dir}",
            next_steps=[f"Delete {f}, then run `hippo link` to start fresh."],
        )
    project.meta()  # A copied .hippo must not bind another repo to this memory.
    return project


def resolve(cwd: Path) -> Project:
    """The project for `cwd`: inside its memory dir (Hippo's own agents run
    there) or inside a linked repo (session agents)."""
    if paths.is_managed(cwd):
        paths.validate_managed(cwd)
    try:
        rel = cwd.resolve().relative_to(paths.projects_dir().resolve())
    except ValueError:
        return current(cwd)
    if not rel.parts:
        raise HippoError("run this inside a project's memory folder or a linked repo.")
    uuid = paths.validate_uuid(rel.parts[0])
    meta_file = paths.validate_managed(paths.project_dir(uuid) / "meta.json")
    if not meta_file.exists():
        raise HippoError(f"no meta.json for this memory folder: {meta_file.parent}")
    p = Project(uuid, Path("/"))
    meta = p.meta(check_binding=False)
    p.repo = Path(meta["repo_path"])
    return p


def find_by_remote(remote: str) -> list[Project]:
    """Existing memory whose meta.json has the same remote (any URL spelling)."""
    wanted = git.normalize_remote(remote)
    found = []
    if not paths.projects_dir().is_dir():
        return found
    for meta_file in sorted(paths.projects_dir().glob("*/meta.json")):
        p = Project(meta_file.parent.name, Path("/"))
        meta = p.meta(check_binding=False)
        if meta.get("remote_url") and git.normalize_remote(meta["remote_url"]) == wanted:
            p.repo = Path(meta["repo_path"])
            found.append(p)
    return found
