import errno
import fcntl
import math
import os
import shutil
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from hippo import paths
from hippo.errors import HippoError


@contextmanager
def project_write_lock(uuid: str, *, timeout: float = 1.0):
    """Serialize short capture/state changes for one project across processes.

    This is independent of the long sync lock. Keep model calls outside it.
    The lock file is intentionally retained: unlinking it could let waiters
    and new callers acquire locks on different inodes. Closing the descriptor
    releases the lock even when the holder crashes.
    """
    paths.validate_uuid(uuid)
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("lock timeout must be finite and nonnegative")
    path = paths.validate_managed(paths.root() / "state" / "locks" / f"{uuid}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        raise HippoError(f"cannot open project write lock {path}: {e}") from e
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise HippoError(f"project write lock is not a regular file: {path}")
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EACCES, errno.EAGAIN):
                    raise HippoError(f"cannot acquire project write lock {path}: {e}") from e
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise HippoError(
                        "another Hippo operation is updating this project's notes or state; retry shortly.",
                        next_steps=["Retry the command once the current project update finishes."],
                    ) from None
                time.sleep(min(0.025, remaining))
        yield
    finally:
        os.close(fd)


def publish_text_exclusive(path: Path, text: str) -> None:
    """Publish a complete managed file without replacing an existing name.

    The caller can retry a new name after FileExistsError. Linking the completed
    same-directory temp file exposes all its contents at once; readers never
    observe the partially written note, and competing writers cannot replace it.
    """
    path = paths.validate_managed(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.link(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file + rename so readers never see a half-written file.

    External settings symlinks are followed. Managed memory rejects symlinks
    below its root so a write cannot be redirected into another project.
    """
    if paths.is_managed(path):
        paths.validate_managed(path)
    path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        if path.exists():
            shutil.copymode(path, tmp)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
