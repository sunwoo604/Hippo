"""Filesystem locations used by Hippo.

Everything is derived from the user's home directory at call time, so tests
can redirect the whole tool by setting HOME.
"""

import os
from pathlib import Path
from uuid import UUID

from hippo.errors import HippoError

DOT_FILE = ".hippo"


def root() -> Path:
    return Path.home() / "agent-memory"


def validate_uuid(value: object) -> str:
    """Only the canonical UUID spelling is a project directory component."""
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError):
        raise HippoError(f"invalid project uuid {value!r}; expected a canonical UUID.") from None
    return value


def _roots() -> tuple[Path, Path]:
    logical = root().absolute()
    try:
        return logical, logical.resolve()
    except (OSError, RuntimeError) as e:
        raise HippoError(f"cannot resolve Hippo's memory root: {e}") from None


def is_managed(path: Path) -> bool:
    """Whether a path names, or resolves into, Hippo's managed memory."""
    logical, physical = _roots()
    path = Path(path).absolute()
    if path.is_relative_to(logical) or path.is_relative_to(physical):
        return True
    try:
        return path.resolve().is_relative_to(physical)
    except (OSError, RuntimeError):
        return False


def validate_managed(path: Path, *, recursive: bool = False) -> Path:
    """Reject redirection beneath the memory root before a managed operation.

    Relocating the entire agent-memory root with a symlink is supported. Links
    below that root are not: even inward links can alias another project's data.
    This is a preflight check, not protection from concurrent hostile mutation.
    """
    logical, physical = _roots()
    path = Path(path).absolute()
    if ".." in path.parts:
        raise HippoError(f"managed memory path must not contain '..': {path}")
    base = logical if path.is_relative_to(logical) else physical
    if not path.is_relative_to(base):
        raise HippoError(f"path is outside Hippo's memory root: {path}")
    current = base
    for part in path.relative_to(base).parts:
        current /= part
        if current.is_symlink():
            raise HippoError(f"symlink inside Hippo's memory is not supported: {current}")
    try:
        if not path.resolve().is_relative_to(physical):
            raise HippoError(f"memory path resolves outside Hippo's memory root: {path}")
        if recursive and path.is_dir():
            def failed(error):
                raise error
            for folder, dirs, files in os.walk(path, followlinks=False, onerror=failed):
                for name in dirs + files:
                    child = Path(folder) / name
                    if child.is_symlink():
                        raise HippoError(f"symlink inside Hippo's memory is not supported: {child}")
    except (OSError, RuntimeError) as e:
        raise HippoError(f"cannot inspect memory path {path}: {e}") from None
    return path


def legacy_prompts_dir() -> Path:
    """Where versions before 2026-10-06 copied the prompts. No longer read."""
    return validate_managed(root() / "prompts")


def bin_dir() -> Path:
    return validate_managed(root() / "bin")


def lib_dir() -> Path:
    """Snapshot of the engine for the plugin route (the plugin's own dir moves on update)."""
    return validate_managed(root() / "lib")


def backups_dir() -> Path:
    return validate_managed(root() / "backups")


def logs_dir() -> Path:
    return validate_managed(root() / "logs")


def projects_dir() -> Path:
    return validate_managed(root() / "projects")


def archived_projects_dir() -> Path:
    return validate_managed(root() / "archived-projects")


def registry_file() -> Path:
    return validate_managed(root() / "projects.json")


def config_file() -> Path:
    return validate_managed(root() / "config.json")


def lock_file() -> Path:
    return validate_managed(root() / ".lock")


def project_dir(uuid: str) -> Path:
    return validate_managed(projects_dir() / validate_uuid(uuid))


def launcher() -> Path:
    """Stable `hippo` entry point for the terminal and the daily job."""
    return validate_managed(bin_dir() / "hippo")


def local_bin_link() -> Path:
    return Path.home() / ".local" / "bin" / "hippo"
