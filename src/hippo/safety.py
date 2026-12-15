"""The git safety net: the second pass of `hippo sync`, after the patch notes.

Finds commits that reached the default branch since `last_synced_commit` with no
session note explaining them (work done outside Claude, or a skipped note), and
has an agent bring the feature docs up to date from their diffs.

In code, not by the model:
  - the range: last_synced_commit .. tip of the default branch (local or
    origin's copy, whichever is ahead; never fetches)
  - which file versions are explained: exact path/blob evidence in a scoped
    note (unmerged or archived); naming a commit never covers all its files
  - which features a commit touches (their key files), and review items for
    files no feature claims and key files missing from the branch
  - diffs without secret files, lockfiles or build output, within size caps
  - a read-only snapshot of the branch (git archive) instead of the working
    copy, so the agent sees what is on main and nothing uncommitted
  - the check afterwards: no feature created or removed, no decision changed
The agent only rewrites prose (and may fix an existing feature's key files).
`last_synced_commit` advances through each successful bounded batch; later work
remains pending for another run.
"""

import fnmatch
import hashlib
import json
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path, PurePosixPath

from hippo import agent, capture, commands, features, flows, git, paths, prompts, recovery, review, source_context
from hippo.errors import HippoError
from hippo.fsutil import atomic_write_text, project_write_lock
from hippo.agent import SECRET_DIRS, SECRET_PATTERNS, abs_rule
from hippo.memory import Memory
from hippo.patches import owners
from hippo.project import Project

BATCH = 30
MAX_BATCHES = 3
DIFF_LINES = 300          # per commit
BATCH_DIFF_CHARS = 40_000  # after this, later commits in the batch show only their file list
TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "Bash"]
# Review kinds Hippo re-checks every run: open items no longer found are closed.
CHECKABLE = {"unclaimed", "missing-key-file", "stale-flow", "flow-check"}
HIPPO_OWNED = ("index.md", "meta.json", "needs-review.json", "noted-files.json",
               "features/*/feature.json", "features/*/decisions.json", "features/*/flows.md",
               "patches/**", "archive/**", "unnoted/**", recovery.FILE)

# Never documented and never shown to the agent: noise, not features.
NOISE_PATTERNS = (
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "*.lock",
    "go.sum", "*.min.js", "*.min.css", "*.map", "*.pyc", ".DS_Store",
)
NOISE_DIRS = ("node_modules", "dist", "build", "__pycache__", ".venv", "venv")


# --- which files count ------------------------------------------------------------

def _matches(path: str, patterns, dirs) -> bool:
    parts = PurePosixPath(path).parts
    return any(fnmatch.fnmatch(parts[-1], p) for p in patterns) or any(d in parts[:-1] for d in dirs)


def is_secret(path: str) -> bool:
    return _matches(path, SECRET_PATTERNS, SECRET_DIRS)


def is_noise(path: str) -> bool:
    return is_secret(path) or _matches(path, NOISE_PATTERNS, NOISE_DIRS)


def excludes() -> list[str]:
    """Pathspecs that keep secret and noise files out of every diff Hippo shows."""
    specs = [f":(exclude,glob)**/{p}" for p in SECRET_PATTERNS + NOISE_PATTERNS]
    specs += [f":(exclude,glob)**/{d}/**" for d in SECRET_DIRS + NOISE_DIRS]
    return specs


# --- the range of commits -------------------------------------------------------------

def commit_range(p: Project, tip: str) -> tuple[list[str], str | None]:
    """Oldest first-parent transitions after the checkpoint, including merges.

    A checkpoint is a prefix of this chain. After a rewrite, replay the chain
    instead of using note timestamps or commit dates to guess what was covered.
    The caller processes a bounded prefix and leaves the rest for later runs.
    """
    meta = p.meta()
    start = meta.get("last_synced_commit")
    base = ["rev-list", "--reverse", "--first-parent"]
    if start and git.commit_of(p.repo, start) is not None and git.is_ancestor(p.repo, start, tip):
        return git.lines(p.repo, *base, f"{start}..{tip}"), None
    commits = git.lines(p.repo, *base, tip)
    warning = (f"last synced commit {start[:7]} is no longer on the branch (rebased or "
               "force-pushed?); replaying branch history in bounded batches") if start else None
    return commits, warning


def note_evidence(records: list[dict]) -> tuple[dict, dict]:
    """Latest current claims and exact-commit claims have different lifetimes."""
    latest, exact = {}, {}
    for record in records:
        sequence = record.get("sequence", 0)
        uncertain = set(record["uncertain_files"])
        for commit, blobs in record["commits"].items():
            for path, blob in blobs.items():
                # A historical commit claim must not revive an older current
                # claim for the same path. Only that exact SHA is explained.
                latest[path] = (sequence, None)
                if path not in uncertain:
                    exact.setdefault(commit, {}).setdefault(path, set()).add(blob)
        for path, blob in record["files"].items():
            latest[path] = (sequence, blob if path not in uncertain else None)
    return latest, exact


def note_sequences(meta: dict, latest: dict) -> dict[str, int]:
    """Claims already observed at a processed transition of their own file."""
    if "git_note_sequences" not in meta:
        # Old checkpoints lack this association. Recheck old claims once rather
        # than guessing their timing from note or Git timestamps.
        return {p: claim[0] for p, claim in latest.items()} if meta.get("last_synced_at") else {}
    seen = meta["git_note_sequences"]
    if not isinstance(seen, dict) or any(
            capture.file_path(path) != path or type(seq) is not int or seq < 0
            for path, seq in seen.items()):
        raise HippoError("invalid Git note-sequence checkpoint")
    return dict(seen)


def coverage_plan(p: Project, commits: list[str], latest: dict, exact: dict,
                  seen: dict[str, int]) -> tuple[list[tuple[str, list[str]]], dict[str, int]]:
    """Account transitions in order; an old note cannot cover a later reversal."""
    out, after = [], dict(seen)
    for c in commits:
        files = []
        for path, blob in git.commit_blobs(p.repo, c).items():
            if is_noise(path):
                continue
            sequence, claimed = latest.get(path, (-1, None))
            fresh_claim = sequence > after.get(path, -1) and claimed == blob
            if not fresh_claim and blob not in exact.get(c, {}).get(path, set()):
                files.append(path)
            if sequence >= 0:
                after[path] = max(after.get(path, -1), sequence)
        if files:
            out.append((c, sorted(files)))
    return out, after


def unexplained(p: Project, commits: list[str]) -> list[tuple[str, list[str]]]:
    """Uncovered paths, without treating any historical same-byte note as current."""
    if not commits:
        return []
    with project_write_lock(p.uuid):
        latest, exact = note_evidence(capture.records(p.dir))
        seen = note_sequences(p.meta(), latest)
    return coverage_plan(p, commits, latest, exact, seen)[0]


# --- review items found in code ---------------------------------------------------------

def _folder(path: str) -> str:
    parts = PurePosixPath(path).parts
    return "/".join(parts[:2]) + "/" if len(parts) > 2 else (parts[0] + "/" if len(parts) == 2 else "./")


def findings(p: Project, tip: str, branch: str, todo: list[tuple[str, list[str]]],
             feats: list[features.Feature]) -> list[dict]:
    on_branch = set(git.tree_files(p.repo, tip))
    found = []
    # Files no feature claims, one item per folder. Earlier items are re-checked too.
    groups: dict[str, dict] = {}
    for c, files in todo:
        for f in files:
            if f in on_branch and not owners(f, feats):
                g = groups.setdefault(_folder(f), {"files": set(), "commits": set()})
                g["files"].add(f)
                g["commits"].add(c[:7])
    for item in review.open_items(p.dir):
        if item.get("kind") == "unclaimed" and item["path"] not in groups:
            still = [f for f in item.get("files", []) if f in on_branch and not owners(f, feats)]
            if still:
                groups[item["path"]] = {"files": set(still), "commits": set(item.get("commits", []))}
    for folder, g in sorted(groups.items()):
        n = len(g["files"])
        found.append({"kind": "unclaimed", "path": folder, "files": sorted(g["files"]),
                      "commits": sorted(g["commits"]),
                      "detail": f"{n} file{'s' if n > 1 else ''} in {folder} changed without a "
                                f"session note and no feature lists {'them' if n > 1 else 'it'}"})
    # Key files that aren't on the branch.
    for feat in feats:
        for k in feat.key_files:
            if not any(f == k.path or fnmatch.fnmatch(f, k.path) for f in on_branch):
                found.append({"kind": "missing-key-file", "feature": feat.slug, "path": k.path,
                              "detail": f"[{feat.slug}] key file {k.path} isn't on {branch} "
                                        f"(deleted, renamed, or not merged yet)"})
    found += flow_findings(p, tip, branch, feats, on_branch)
    return found


def flow_findings(p: Project, tip: str, branch: str, feats: list[features.Feature],
                  on_branch: set[str]) -> list[dict]:
    """Flow steps pointing at code that isn't on the branch, and broken flow references.

    Checked against the branch tip like key files, so they open and close by themselves.
    """
    def read(path: str) -> str | None:
        try:
            return git.run(p.repo, "show", f"{tip}:{path}").stdout.decode("utf-8", errors="replace")
        except git.GitError:
            return None

    found: dict[tuple, dict] = {}
    for s in flows.stale(feats, lambda path: path in on_branch, read):
        item = found.setdefault((s["feature"], s["where"]), {
            "kind": "stale-flow", "feature": s["feature"], "path": s["where"], "detail": s["detail"]})
        if item["detail"] != s["detail"]:
            item["detail"] = f"[{s['feature']}] several flow steps point at `{s['where']}`, which isn't on {branch}"
    for problem in flows.check(p.dir):
        slug = problem[1:problem.index("]")] if problem.startswith("[") else None
        found[(slug, problem)] = {"kind": "flow-check", "feature": slug, "path": problem, "detail": problem}
    return list(found.values())


# --- what the agent gets ----------------------------------------------------------------

def describe(p: Project, todo: list[tuple[str, list[str]]], feats) -> str:
    blocks, used = [], 0
    for c, files in todo:
        files = sorted({path for path in files if not is_noise(path)})
        if not files:
            continue  # An exclusion-only pathspec would otherwise select the whole tree.
        head = git.lines(p.repo, "show", "-s", "--date=short", "--format=%h · %ad · %an — %s", c)
        owned = {f: sorted(owners(f, feats)) for f in files}
        by_feature: dict[str, list[str]] = {}
        for f, slugs in owned.items():
            for s in slugs:
                by_feature.setdefault(s, []).append(f)
        lines = [f"### {head[0] if head else c[:7]}"]
        for slug, fs in sorted(by_feature.items()):
            lines.append(f"- {slug}: {', '.join(fs)}")
        unclaimed = [f for f, slugs in owned.items() if not slugs]
        if unclaimed:
            lines.append(f"- no feature: {', '.join(unclaimed)}")
        # Keep covered files out of mixed commits, including filenames containing
        # wildcard characters or Git pathspec syntax. Disable rename pairing so a
        # covered source path cannot be reintroduced beside an uncovered target.
        selected = [f":(top,literal){path}" for path in files]
        stat = git.lines(p.repo, "show", "--format=", "--stat=120", "--no-renames", "--first-parent",
                         "--no-ext-diff", c, "--", *selected, *excludes())
        diff = git.lines(p.repo, "show", "--format=", "--no-color", "--no-renames", "--first-parent",
                         "--no-ext-diff", c, "--", *selected, *excludes())
        if used < BATCH_DIFF_CHARS and diff:
            shown = diff[:DIFF_LINES]
            if len(diff) > DIFF_LINES:
                shown.append(f"... ({len(diff) - DIFF_LINES} more lines; read the files in the snapshot)")
            text = "\n".join(shown)
            used += len(text)
            lines += ["", "````diff", text, "````"]
        else:
            lines += ["", "\n".join(stat), "(diff left out to keep this short; read the files in the snapshot)"]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def touched(todo, feats) -> list[str]:
    seen = []
    for _, files in todo:
        for f in files:
            for s in sorted(owners(f, feats)):
                if s not in seen:
                    seen.append(s)
    return seen


def build_prompt(p: Project, todo, feats, branch: str, tip: str, snap: Path) -> str:
    from hippo.sync import feature_docs, system_text  # shared with the notes pass
    index = [l for l in features.render_index(feats).splitlines() if l.startswith("- ")]
    return prompts.render("catch-up.md", memory_dir=str(p.dir), snapshot=str(snap), branch=branch,
                          tip=tip[:7], hippo=commands.shell(commands.hippo()), features="\n".join(index),
                          system=system_text(p), flow_problems=flows.problems_for_agent(p.dir, snap),
                          feature_docs=feature_docs(p, touched(todo, feats)),
                          commits=describe(p, todo, feats))


def bash_prefixes() -> list[commands.Command]:
    return [commands.hippo("feature", "set"), commands.hippo("flow", "set"), commands.hippo("review", "add")]


def sandbox(p: Project, snap: Path) -> tuple[list[str], list[str]]:
    from hippo.sync import writable  # same write rules as the notes pass
    allow = ["Read", "Glob", "Grep", *writable(p)]
    allow += [commands.bash_rule(prefix) for prefix in bash_prefixes()]
    deny = agent.secret_denies(p.repo) + agent.secret_denies(snap)
    deny += [abs_rule("Edit", p.dir, f"/{f}") for f in HIPPO_OWNED]
    deny += [abs_rule("Edit", p.repo, "/**"), abs_rule("Edit", snap, "/**")]
    return allow, deny


def snapshots_dir() -> Path:
    return paths.root() / "tmp"


@contextmanager
def snapshot(p: Project, tip: str):
    """The branch's files at `tip`, without secret files, in a folder deleted afterwards."""
    base = snapshots_dir()
    paths.validate_managed(base)
    base.mkdir(parents=True, exist_ok=True)
    d = Path(tempfile.mkdtemp(prefix=f"{p.uuid}-", dir=base))
    try:
        # Spool to disk so each process finishes and is checked independently.
        # A failed producer or extractor must never yield a partial source tree.
        with tempfile.TemporaryFile() as tarball:
            try:
                export = subprocess.run(
                    ["git", "archive", "--format=tar", tip], cwd=p.repo,
                    stdin=subprocess.DEVNULL, stdout=tarball, stderr=subprocess.PIPE,
                    timeout=git.TIMEOUT,
                )
                if export.returncode:
                    raise git.GitError(p.repo, ("archive",), returncode=export.returncode,
                                       stderr=export.stderr)
                tarball.seek(0)
                extract = subprocess.run(
                    ["tar", "-xf", "-", "-C", str(d)], stdin=tarball,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=git.TIMEOUT,
                )
                if extract.returncode:
                    detail = extract.stderr.decode("utf-8", errors="replace").strip()
                    raise HippoError(f"snapshot extraction failed: {detail or extract.returncode}")
            except (OSError, subprocess.TimeoutExpired) as e:
                raise HippoError(f"couldn't prepare the Git snapshot: {e}") from e
        for f in sorted(d.rglob("*"), reverse=True):
            rel = f.relative_to(d).as_posix()
            if f.is_dir() and not f.is_symlink() and f.name in SECRET_DIRS:
                shutil.rmtree(f, ignore_errors=True)
            elif (f.is_file() or f.is_symlink()) and is_secret(rel):
                f.unlink(missing_ok=True)
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


def clean_snapshots() -> None:
    """Leftovers from a sync that was killed."""
    shutil.rmtree(paths.validate_managed(snapshots_dir()), ignore_errors=True)


# --- checks afterwards -----------------------------------------------------------------

def state(p: Project) -> tuple[set[str], dict[str, str], dict[str, str]]:
    slugs = {f.parent.name for f in (p.dir / "features").glob("*/feature.json")}
    decisions = {f.parent.name: f.read_text() for f in (p.dir / "features").glob("*/decisions.json")}
    records = {f.parent.name: f.read_text() for f in (p.dir / "features").glob("*/feature.json")}
    return slugs, decisions, records


def verify(p: Project, before, source_root: Path | None = None) -> list[str]:
    problems = []
    slugs, decisions, records = state(p)
    found, unreadable = features.load_all(p.dir)
    problems += unreadable
    for s in sorted(slugs - before[0]):
        problems.append(f"feature '{s}' was created (only sessions declare new features)")
    for s in sorted(before[0] - slugs):
        problems.append(f"feature '{s}' was removed")
    if decisions != before[1]:
        problems.append("decisions changed (they only come from patch notes)")
    if source_root is not None:
        source_context.validate_root(p, source_root)
        for feature in found:
            # Existing stale paths remain review findings. Newly written feature
            # records must be valid against the exact source supplied to the agent.
            if records.get(feature.slug) != before[2].get(feature.slug):
                problems += features.validate(feature, source_root)
    for s in slugs:
        for doc in ("overview.md", "technical.md"):
            if not (p.dir / "features" / s / doc).exists():
                problems.append(f"features/{s}/{doc} is missing")
    return problems


# --- detected session gaps ------------------------------------------------------------

def reconcile_markers(p: Project, checkpoint: str | None, branch: str, feats) -> tuple[int, int]:
    """Retain unaccounted versions; archive recovered work without inventing why.

    The checkpoint has already completed. Git evidence is limited to that
    processed prefix, never the current working tree or an unprocessed branch tip.
    A per-marker review item also gives the user an explicit dismissal path.
    """
    with project_write_lock(p.uuid):
        meta = p.meta()
        snapshots = [(f, f.read_text()) for f in sorted(
                     paths.validate_managed(p.dir / "unnoted", recursive=True).glob("*.json"))]
        latest, _ = note_evidence(capture.records(p.dir)) if snapshots else ({}, {})
        sequences = note_sequences(meta, latest)
        noted = {path: blob for path, (sequence, blob) in latest.items()
                 if blob is not None and sequence > sequences.get(path, -1)}
        receipts = {}
        if snapshots:
            for saved in sorted(paths.validate_managed(
                    p.dir / "archive" / "unnoted", recursive=True).glob("*.json")):
                try:
                    evidence_map = json.loads(saved.read_text())["resolution"]["accounted_files"]
                except (ValueError, KeyError, TypeError):
                    continue  # unreadable old evidence cannot account for current work
                if not isinstance(evidence_map, dict):
                    continue
                for path, evidence in evidence_map.items():
                    if (isinstance(evidence, dict) and isinstance(evidence.get("blob"), str)
                            and evidence.get("via") in {"git", "note", "review", "excluded-file"}):
                        receipts.setdefault(path, {})[evidence["blob"]] = evidence
    if not snapshots:
        review.reconcile(p.dir, [], checkable={"unnoted"})
        return 0, 0
    commit_cache = {}
    found, archived = [], 0
    for marker, original in snapshots:
        try:
            data = json.loads(original)
        except (ValueError, TypeError):
            data = {"unreadable_marker": original}
        if not isinstance(data, dict):
            data = {"unreadable_marker": original}
        files = data.get("files", {})
        if not isinstance(files, dict) or not all(
                isinstance(k, str) and PurePosixPath(k).parts and not k.startswith("/")
                and ".." not in PurePosixPath(k).parts
                and isinstance(v, str) and len(v) in (40, 64) and set(v) <= set("0123456789abcdef")
                for k, v in files.items()):
            files = {}
        # Legacy markers carry paths but no trustworthy content versions. They
        # stay reviewable rather than being assigned today's bytes retroactively.
        prior = data.get("accounted_files", {})
        accounted = {path: evidence for path, evidence in prior.items()
                     if path in files and isinstance(evidence, dict)
                     and evidence.get("blob") == files[path]} if isinstance(prior, dict) else {}
        start = data.get("start_head")
        history = []
        interval_known = False
        if checkpoint and isinstance(start, str) and git.commit_of(p.repo, start):
            if git.is_ancestor(p.repo, start, checkpoint):
                interval_known = True
                # Markers normally precede catch-up. Keep restart inspection
                # bounded too; older unmatched evidence remains reviewable.
                history = git.lines(p.repo, "rev-list", "--first-parent",
                                    f"--max-count={BATCH * MAX_BATCHES}", f"{start}..{checkpoint}")
        elif checkpoint and "start_head" in data and start is None:
            interval_known = True  # the session began in an unborn repository
            history = git.lines(p.repo, "rev-list", "--first-parent",
                                f"--max-count={BATCH * MAX_BATCHES}", checkpoint)
        end = data.get("end_head")
        end_known = "end_head" in data and (end is None or (
            isinstance(end, str) and git.commit_of(p.repo, end) is not None))
        end_tree = git.tree_blobs(p.repo, end) if end_known and end else {}
        after_end = {path for path, blob in files.items()
                     if (end_known and blob != end_tree.get(path, git.DELETED))
                     or (path in latest and latest[path][0] > sequences.get(path, -1)
                         and latest[path][1] != blob)}
        ancestry = {}
        def later_than_end(commit, path):
            if not end_known:
                return False  # old/stale markers lack an observation boundary
            if path not in after_end or end is None:
                return True
            if commit not in ancestry:
                ancestry[commit] = commit != end and git.is_ancestor(p.repo, end, commit)
            return ancestry[commit]
        recovered = {}
        for commit in history:
            if commit not in commit_cache:
                commit_cache[commit] = git.commit_blobs(p.repo, commit)
            for path, blob in commit_cache[commit].items():
                if path in files and later_than_end(commit, path):
                    recovered.setdefault(path, {}).setdefault(blob, commit)
        reusable = {}
        for path, blob in files.items():
            old = receipts.get(path, {}).get(blob, {})
            commit = old.get("commit")
            if (interval_known and isinstance(commit, str) and commit != start
                    and git.commit_of(p.repo, commit) is not None
                    and git.is_ancestor(p.repo, commit, checkpoint)
                    and (not start or git.is_ancestor(p.repo, start, commit))
                    and later_than_end(commit, path)):
                reusable[path] = old
        with project_write_lock(p.uuid):
            p.meta()
            if not marker.exists() or marker.read_text() != original:
                if marker.exists():
                    found.append({"kind": "unnoted", "path": marker.name,
                                  "detail": "Session gap changed during sync; pending the next check."})
                continue  # a hook updated it; reconsider the new evidence next sync
            reviews = review.load(p.dir)
            dismissed = next((i for i in reviews if i.get("kind") == "unnoted"
                              and i.get("path") == marker.name and i.get("status") == "dismissed"), None)
            for path, blob in files.items():
                if path in accounted:
                    continue
                evidence = {"blob": blob}
                if is_noise(path):
                    evidence["via"] = "excluded-file"
                elif blob == noted.get(path):
                    evidence["via"] = "note"
                elif blob in recovered.get(path, {}):
                    evidence.update(via="git", commit=recovered[path][blob], checkpoint=checkpoint)
                    if not owners(path, feats):
                        item = next((i for i in reviews if i.get("kind") == "unclaimed"
                                     and i.get("status") == "open" and path in i.get("files", [])), None)
                        if item is None:
                            continue  # a broad earlier dismissal is not this version's dismissal
                        evidence.update(via="review", review_id=item["id"])
                else:
                    if path not in reusable:
                        continue
                    evidence = reusable[path]
                accounted[path] = evidence
            if dismissed or (files and len(accounted) == len(files)):
                digest = hashlib.sha256(original.encode()).hexdigest()
                resolution = {"at": datetime.now().isoformat(timespec="seconds"),
                              "source_sha256": digest, "accounted_files": accounted}
                if dismissed:
                    resolution.update(via="dismissed", review_id=dismissed["id"])
                dest = paths.validate_managed(p.dir / "archive" / "unnoted" / marker.name)
                if dest.exists():
                    saved = json.loads(dest.read_text())
                    if saved.get("resolution", {}).get("source_sha256") != digest:
                        raise HippoError(f"archived session gap already exists: {dest}; pending marker kept")
                else:
                    atomic_write_text(dest, json.dumps({**data, "resolution": resolution}, indent=2) + "\n")
                marker.unlink()
                archived += 1
                continue
            remaining = sorted(set(files) - accounted.keys())
            if not files:
                old_paths = data.get("changed_files", [])
                remaining = [f for f in old_paths if isinstance(f, str)] if isinstance(old_paths, list) else []
            if accounted != prior:
                data["accounted_files"] = accounted
                atomic_write_text(marker, json.dumps(data, indent=2) + "\n")
            detail = (f"Session work has {len(remaining)} file version(s) not yet accounted for on {branch}. "
                      "Commit it, record a scoped patch note, or dismiss this item if no follow-up is needed.")
            if not files:
                detail = ("An older session gap has no exact file versions. Inspect the retained marker "
                          "and dismiss this item if no follow-up is needed.")
            found.append({"kind": "unnoted", "path": marker.name, "files": remaining, "detail": detail})
    review.reconcile(p.dir, found, checkable={"unnoted"})
    return archived, len(found)


# --- the pass ---------------------------------------------------------------------------

def agent_options() -> dict:
    from hippo.sync import agent_options as shared  # same model and turn limit as the notes pass
    return shared()


def run(p: Project, backup, restore, log, say) -> bool:
    """Process a bounded prefix; each completed batch keeps its own checkpoint."""
    recovery.ensure_clear(p)
    name = p.repo.name
    branch = git.default_branch(p.repo)
    tip = git.branch_tip(p.repo, branch)
    feats = Memory(p.dir).features()[0]
    if tip is None:
        with project_write_lock(p.uuid):
            meta = p.meta()
            if "git_note_sequences" not in meta:
                latest, _ = note_evidence(capture.records(p.dir))
                meta["git_note_sequences"] = note_sequences(meta, latest)
                p.save_meta(meta)
        archived, pending = reconcile_markers(p, None, branch, feats)
        if pending:
            say("review", f"{name}: {pending} session gap(s) remain (hippo open --review)")
        return True
    commits, warning = commit_range(p, tip)
    if warning:
        say("warning", f"{name}: {warning}")
        log(name, p.uuid, f"warning: {warning}")
    selected = commits[:BATCH * MAX_BATCHES]
    remaining = len(commits) - len(selected)
    with project_write_lock(p.uuid):
        latest, exact = note_evidence(capture.records(p.dir))
        sequences = note_sequences(p.meta(), latest)
    if warning:
        # Replaying an old SHA after a reset is a new publication of that state;
        # its old note cannot prove the docs still describe it after newer work.
        exact = {}
    todo = []
    opened, feature_commits, archived, pending = [], 0, 0, 0
    for start in range(0, len(selected), BATCH):
        batch_commits = selected[start:start + BATCH]
        cutoff = batch_commits[-1]
        batch_todo, after_sequences = coverage_plan(p, batch_commits, latest, exact, sequences)
        todo += batch_todo
        with_features = [(c, fs) for c, fs in batch_todo if any(owners(f, feats) for f in fs)]
        if with_features:
            say("sync", f"{name}: {len(with_features)} commit(s) on {branch} without session notes; "
                        "updating the feature docs")
            saved, before = backup(p), state(p)
            recovery.begin(p, saved, kind="catch-up")
            try:
                # Later, unprocessed commits must not influence this batch's docs.
                with snapshot(p, cutoff) as snap:
                    allow, deny = sandbox(p, snap)
                    result = agent.run(build_prompt(p, with_features, feats, branch, cutoff, snap),
                                       cwd=p.dir, add_dirs=[snap], tools=TOOLS, allow=allow, deny=deny,
                                       bash_prefixes=bash_prefixes(), on_tool=agent.progress(p.dir, snap),
                                       on_start=lambda pid: recovery.attach_agent(p, pid),
                                       source_root=snap, source_project_uuid=p.uuid, **agent_options())
                    agent.record("catch-up", name, p.uuid, result, commits=len(with_features))
                    p.validate_tree()
                    problems = verify(p, before, snap) if result.ok else [f"catch-up agent: {result.error}"]
                from hippo.sync import clear_drafts
                clear_drafts(p)
                if problems:
                    recovery.rollback(p, restore)
                    say("failed", f"{name}: {problems[0]}{agent.stats(result)}")
                    for line in problems[1:]:
                        say("", f"! {line}")
                    say("", "feature docs restored; this batch is retried next time")
                    log(name, p.uuid, f"safety net failed: {'; '.join(problems)}")
                    return False
                features.write_index(p.dir)
                feats = Memory(p.dir).features()[0]
                opened += review.reconcile(p.dir, findings(p, cutoff, branch, batch_todo, feats),
                                           checkable=CHECKABLE)
                with project_write_lock(p.uuid):
                    meta = p.meta()
                    meta["last_synced_commit"] = cutoff
                    meta["git_note_sequences"] = after_sequences
                    p.save_meta(meta)
                recovery.complete(p)
            except Exception:
                from hippo.sync import clear_drafts
                clear_drafts(p)
                if recovery.read(p) is not None:
                    recovery.rollback(p, restore)
                raise
            feature_commits += len(with_features)
            say("updated", f"{name}: docs checked against {len(with_features)} commit(s){agent.stats(result)}")
        else:
            # Noise, exact note coverage, and visible unclaimed-file findings do
            # not need a model. Reconcile before acknowledging their checkpoint.
            opened += review.reconcile(p.dir, findings(p, cutoff, branch, batch_todo, feats),
                                       checkable=CHECKABLE)
            with project_write_lock(p.uuid):
                meta = p.meta()
                meta["last_synced_commit"] = cutoff
                meta["git_note_sequences"] = after_sequences
                p.save_meta(meta)
        sequences = after_sequences
        resolved, pending = reconcile_markers(p, cutoff, branch, feats)
        archived += resolved
    if not selected:
        with project_write_lock(p.uuid):
            meta = p.meta()
            if "git_note_sequences" not in meta:
                meta["git_note_sequences"] = sequences
                p.save_meta(meta)
        opened += review.reconcile(p.dir, findings(p, tip, branch, [], feats),
                                   checkable=CHECKABLE)
        archived, pending = reconcile_markers(p, tip, branch, feats)
    covered = len(selected) - len(todo)
    summary = f"{len(selected)} new commit(s) on {branch}: {covered} covered by notes or nothing to document"
    if todo:
        summary += f", {len(todo)} without notes ({feature_commits} touching features)"
    if remaining:
        summary += f"; {remaining} commit(s) remain for the next sync (hippo sync)"
    if archived:
        summary += f"; {archived} session gap(s) accounted for and archived"
    if pending:
        summary += f"; {pending} session gap(s) remain (hippo open --review)"
    if opened:
        summary += f"; {len(opened)} new review item(s) (hippo open --review)"
    if commits or opened or archived or pending:
        say("ok", f"{name}: {summary}")
    log(name, p.uuid, f"safety net: {summary}")
    return True
