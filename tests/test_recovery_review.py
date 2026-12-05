"""Independent failure-path checks for the durable recovery record."""

import json

import pytest

from hippo import recovery, sync
from hippo.errors import HippoError
from hippo.project import current
from tests.test_sync import mem, note  # noqa: F401


@pytest.mark.parametrize("damage", [
    "wrong-backup", "missing-index", "bad-progress", "bad-queued-reviews", "bad-published-reviews",
])
def test_corrupt_recovery_record_is_rejected_before_any_restore(mem, git_repo, damage):
    source = mem / note(mem)
    p = current(git_repo)
    recovery.begin(p, sync.backup(p), kind="notes", notes=[source])
    archived = mem / "archive" / "patches" / source.name
    archived.parent.mkdir(parents=True, exist_ok=True)
    source.rename(archived)
    overview = mem / "features/auth/overview.md"
    overview.write_text("Changed before interruption.\n")
    f = mem / recovery.FILE
    record = json.loads(f.read_text())
    if damage == "wrong-backup":
        record["backup"] = "archive/patches"
    elif damage == "missing-index":
        record.pop("index")
    elif damage == "bad-progress":
        record["progress"]["last_synced_commit"] = ["invalid checkpoint"]
    elif damage == "bad-queued-reviews":
        record["review_additions"] = "invalid findings"
    elif damage == "bad-published-reviews":
        record["published_reviews"] = "invalid findings"
    f.write_text(json.dumps(record))

    with pytest.raises(HippoError):
        recovery.rollback(p, sync.restore)
    assert overview.read_text() == "Changed before interruption.\n"
    assert archived.exists() and not source.exists()
    assert f.exists()


@pytest.mark.parametrize("content", ["{broken JSON", '{"not": "a list"}', '["not an item"]'])
def test_review_publication_never_overwrites_corrupt_existing_review(mem, git_repo, content):
    p = current(git_repo)
    recovery.begin(p, sync.backup(p), kind="notes")
    review_file = mem / "needs-review.json"
    review_file.write_text(content)
    assert recovery.queue_review(p, "auth", "New finding")

    with pytest.raises(HippoError):
        recovery.complete(p)
    assert review_file.read_text() == content
    assert (mem / recovery.FILE).exists()
