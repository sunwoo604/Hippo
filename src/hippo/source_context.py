"""Internal source selection for agents working from an exported Git snapshot.

The project remains bound to its linked checkout. Only feature key-file checks
use this context, and only in a Hippo agent launched with an explicit snapshot.
"""

import os
from pathlib import Path

from hippo import paths, project
from hippo.errors import HippoError
from hippo.project import Project

ROOT_ENV = "HIPPO_SOURCE_ROOT"
PROJECT_ENV = "HIPPO_SOURCE_PROJECT"


def validate_root(p: Project, source_root: Path) -> Path:
    """An existing, unredirected snapshot directory belonging to this project."""
    source_root = Path(source_root)
    if not source_root.is_absolute() or "\0" in str(source_root):
        raise HippoError("snapshot source root must be an absolute path")
    try:
        source_root = paths.validate_managed(source_root)
        snapshots = paths.validate_managed(paths.root() / "tmp")
    except HippoError as e:
        raise HippoError(f"invalid snapshot source root: {e}") from e
    prefix = f"{p.uuid}-"
    if (source_root.parent.resolve() != snapshots.resolve()
            or not source_root.name.startswith(prefix) or source_root.name == prefix):
        raise HippoError(f"snapshot source root does not belong to project {p.uuid}: {source_root}")
    if not source_root.is_dir():
        raise HippoError(f"snapshot source root is missing or is not a directory: {source_root}")
    return source_root.resolve()


def root_for(p: Project) -> Path:
    """Select the checkout normally, or validate every part of an agent override."""
    if not os.environ.get("HIPPO_AGENT"):
        return p.repo
    present = ROOT_ENV in os.environ or PROJECT_ENV in os.environ
    if not present:
        return p.repo
    root, uuid = os.environ.get(ROOT_ENV), os.environ.get(PROJECT_ENV)
    if not root or not uuid:
        raise HippoError("incomplete internal snapshot source context")
    if paths.validate_uuid(uuid) != p.uuid:
        raise HippoError(f"snapshot source context belongs to another project: {uuid}")
    return validate_root(p, Path(root))


def agent_environment(cwd: Path, source_root: Path | None,
                      source_project_uuid: str | None) -> dict[str, str]:
    """Remove inherited overrides; install only the explicitly requested context."""
    env = dict(os.environ)
    env.pop(ROOT_ENV, None)
    env.pop(PROJECT_ENV, None)
    if source_root is not None or source_project_uuid is not None:
        if source_root is None or source_project_uuid is None:
            raise HippoError("source_root and source_project_uuid must be provided together")
        p = project.resolve(cwd)
        if paths.validate_uuid(source_project_uuid) != p.uuid:
            raise HippoError("agent source project does not match its working directory")
        env[ROOT_ENV] = str(validate_root(p, source_root))
        env[PROJECT_ENV] = p.uuid
    env.update(HIPPO_AGENT="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
    return env
