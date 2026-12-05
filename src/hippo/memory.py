"""Read-only view of one project's memory. The single reader every command uses.

  features/<slug>/feature.json     structured feature data (see features.py)
  features/<slug>/decisions.json   decisions agreed with the user (written by consolidation)
  features/<slug>/*.md             natural-language docs
  patches/<timestamp>.md           `---` frontmatter with `key: value` / `key: [a, b]`
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from hippo.features import Feature, load_all

BULLET = re.compile(r"^\s*[-*]\s+(?P<text>.+)$")


@dataclass
class Patch:
    path: Path
    meta: dict = field(default_factory=dict)

    @property
    def features(self) -> list[str]:
        f = self.meta.get("features", [])
        return f if isinstance(f, list) else [f]

    @property
    def created_at(self) -> str:
        return str(self.meta.get("created_at") or self.path.stem)

    @property
    def order(self) -> tuple:
        record = self.meta.get("capture")
        sequence = record.get("sequence") if isinstance(record, dict) else None
        if type(sequence) is int and sequence > 0:
            return (1, sequence, self.path.name)
        return (0, self.created_at, self.path.name)


def bullets(body: str) -> list[str]:
    return [m["text"].strip() for line in body.splitlines() if (m := BULLET.match(line))]


def frontmatter(text: str) -> dict:
    """Legacy scalar/list frontmatter plus JSON values for versioned note evidence."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return out
        key, sep, value = line.partition(":")
        if not sep:
            continue
        value = value.strip()
        # New writers use JSON for nested evidence and escaped strings/arrays.
        # Keep old unquoted lists such as [auth, billing] readable.
        if value.startswith(("{", "[", '"')):
            try:
                out[key.strip()] = json.loads(value)
                continue
            except json.JSONDecodeError:
                pass
        if value.startswith("[") and value.endswith("]"):
            out[key.strip()] = [v.strip().strip("'\"") for v in value[1:-1].split(",") if v.strip()]
        else:
            out[key.strip()] = value.strip("'\"")
    return {}  # no closing ---


def prose_note(text: str) -> str:
    """Omit machine capture evidence when inlining a note for consolidation."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return text
    for end in range(1, len(lines)):
        if lines[end].strip() == "---":
            return "".join([lines[0], *(line for line in lines[1:end]
                                        if not line.startswith("capture:")), *lines[end:]])
    return text


class Memory:
    def __init__(self, root: Path):
        self.root = root

    def features(self) -> tuple[list[Feature], list[str]]:
        """Features sorted by slug, plus a line for each unreadable feature.json."""
        return load_all(self.root)

    def doc(self, slug: str, name: str) -> str:
        f = self.root / "features" / slug / name
        return f.read_text() if f.exists() else ""

    def decisions(self, slug: str) -> list[dict]:
        f = self.root / "features" / slug / "decisions.json"
        return json.loads(f.read_text()) if f.exists() else []

    def patches(self) -> list[Patch]:
        """Unmerged patches, oldest first (filenames are sortable timestamps)."""
        d = self.root / "patches"
        if not d.is_dir():
            return []
        found = []
        for p in sorted(d.glob("*.md")):
            try:
                found.append(Patch(p, frontmatter(p.read_text())))
            except FileNotFoundError:
                continue  # a concurrent sync archived this pending note
        return sorted(found, key=lambda note: note.order)

    def needs_review(self) -> list[dict]:
        """Open items in needs-review.json (see review.py)."""
        from hippo.review import open_items
        return open_items(self.root)
