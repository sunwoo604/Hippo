"""Init: read a newly linked repo and write its first memory, in stages.

1. Mapping run (init-map.md): works out the parts of the system and how they
   talk, writes system.md, and registers every feature with its kind and key
   files. It reads structure, not every file.
2. Feature runs (init-feature.md): a fresh agent per feature (or per few small
   features), so each gets full attention however big the repo is. Each writes
   its features' flows (via `hippo flow set`), overview.md and technical.md.
3. Checks: references across features and missing docs. One fix-up run
   (init-fix.md) gets the problems; anything left becomes a review item.

The docs the user named with `hippo link --read` (or the repo's README and
architecture docs) are pasted into every prompt, so they are always read first.
A repo with no code yet gets no init: features come from session notes.
"""

import json
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from hippo import agent, commands, features, flows, paths, prompts, recovery, review, survey, ui
from hippo.agent import abs_rule
from hippo.errors import HippoError
from hippo.project import Project

TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "Bash"]
DOC_FILES = ("overview.md", "technical.md")
SYSTEM_FILE = "system.md"
SYSTEM_SECTIONS = ("## Parts", "## Connections", "## Journeys")
DOC_LIMIT = 20_000  # characters of system.md pasted into each feature run
SMALL_REPO_FILES = 300  # code files; below this, small features share a run
SMALL_BATCH = 3
# Files the init agents may not write directly: Hippo owns them.
HIPPO_OWNED = ("index.md", "meta.json", "needs-review.json", "noted-files.json", recovery.FILE,
               "features/*/feature.json", "features/*/flows.md",
               "features/*/decisions.json", "patches/**", "archive/**")
STAGES = ("map", "feature", "fix")


def bash_prefixes(stage: str = "map") -> list[commands.Command]:
    allowed = {"map": (("feature", "set"), ("review", "add")),
               "feature": (("flow", "set"), ("feature", "set"), ("review", "add")),
               "fix": (("flow", "set"),)}[stage]
    return [commands.hippo(*args) for args in allowed]


def sandbox(p: Project, stage: str = "map") -> tuple[list[str], list[str]]:
    allow = ["Read", "Glob", "Grep", abs_rule("Edit", p.dir, "/**")]
    allow += [commands.bash_rule(prefix) for prefix in bash_prefixes(stage)]
    deny = agent.secret_denies(p.repo)
    owned = HIPPO_OWNED + ((SYSTEM_FILE,) if stage != "map" else ())
    deny += [abs_rule("Edit", p.dir, f"/{f}") for f in owned]
    deny.append(abs_rule("Edit", p.repo, "/**"))  # belt and braces: never the repo
    return allow, deny


def _common(p: Project) -> dict:
    return {"repo_path": str(p.repo), "memory_dir": str(p.dir),
            "hippo": commands.shell(commands.hippo())}


def _read_list(p: Project) -> list[str]:
    try:
        return list(p.meta().get("read") or [])
    except HippoError:
        return []


def _start_here(p: Project) -> str:
    return survey.start_here(p, _read_list(p))[0]


def _previous_section(previous: list[features.Feature]) -> str:
    if not previous:
        return ""
    lines = "\n".join(f"- {f.slug}" + (f" [{f.kind}]" if f.kind else "") + f": {f.summary}"
                      for f in previous)
    return ("## Features from the previous map (this is a re-init)\n"
            "Patch notes, review items and decisions refer to these names. Keep a feature's "
            "slug while the code it describes still exists, even if you'd name it differently "
            "today; change kind, summary and key files freely. Rename, merge or split a feature "
            "only when the code itself changed that way, and drop one only when its code is gone.\n\n"
            + lines + "\n")


def build_prompt(p: Project, previous: list[features.Feature] = ()) -> str:
    """The mapping run's prompt; `previous`: the features before a re-init."""
    return prompts.render("init-map.md", start_here=_start_here(p),
                          outline=survey.outline(p.repo), previous=_previous_section(list(previous)),
                          **_common(p))


def _feature_list(p: Project) -> str:
    feats = features.load_all(p.dir)[0]
    return "\n".join(features.index_line(f) for f in feats) or "None."


def _system_text(p: Project) -> str:
    f = p.dir / SYSTEM_FILE
    text = f.read_text().strip() if f.is_file() else "(missing)"
    return text if len(text) <= DOC_LIMIT else text[:DOC_LIMIT] + "\n... (cut; Read system.md)"


def build_feature_prompt(p: Project, batch: list[features.Feature], start_here: str) -> str:
    details = "\n\n".join(f"### features/{f.slug}/feature.json\n\n{f.to_json().strip()}"
                           for f in batch)
    return prompts.render("init-feature.md", start_here=start_here, system=_system_text(p),
                          features=_feature_list(p), assigned=", ".join(f.slug for f in batch),
                          assigned_details=details, **_common(p))


def build_fix_prompt(p: Project, problems: list[str]) -> str:
    return prompts.render("init-fix.md", problems="\n".join(f"- {x}" for x in problems),
                          features=_feature_list(p), **_common(p))


def backup_existing(p: Project) -> Path:
    """Copy features before reinit; do not clear anything before recovery begins."""
    p.validate_tree()
    fdir = p.dir / "features"
    archive = paths.validate_managed(p.dir / "archive")
    archive.mkdir(parents=True, exist_ok=True)
    dest = Path(tempfile.mkdtemp(
        prefix=f"features-before-reinit-{datetime.now():%Y-%m-%dT%H%M%S}-", dir=archive,
    ))
    try:
        if fdir.exists():
            shutil.copytree(fdir, dest, dirs_exist_ok=True)
    except BaseException:
        shutil.rmtree(dest)
        raise
    return dest


def clear_generated(p: Project) -> None:
    """Keep user decisions in place while regenerating structured data and prose."""
    p.validate_tree()
    fdir = p.dir / "features"
    generated = [f for f in fdir.glob("*/*") if f.name in ("feature.json", "flows.md", *DOC_FILES)]
    for f in generated:
        f.unlink()
    for f in (p.dir / SYSTEM_FILE, p.dir / "index.md"):
        f.unlink(missing_ok=True)
    shutil.rmtree(paths.validate_managed(p.dir / "drafts"), ignore_errors=True)
    for d in fdir.iterdir() if fdir.exists() else ():
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()


def _decision_files(folder: Path) -> dict[str, bytes]:
    return {str(f.relative_to(folder)): f.read_bytes() for f in folder.glob("*/decisions.json")}


def _previous_feature_docs(p: Project, saved: Path, slug: str) -> Path | None:
    if (saved / slug / "feature.json").is_file():
        return saved / slug
    # A prior reinit may already have removed this feature. Its next backup
    # contains only decisions, so retain a pointer to the last actual docs.
    candidates = [folder / slug for folder in (p.dir / "archive").glob("features-before-reinit-*")
                  if (folder / slug / "feature.json").is_file()]
    return max(candidates, key=lambda d: d.stat().st_mtime) if candidates else None


def reinit(p: Project) -> bool:
    """Restore handled failures; leave a durable recovery record after interruption.

    The caller holds the same long lock as sync. Decisions retain their original
    identities even if the regenerated feature split changes.
    """
    from hippo.sync import restore

    try:
        saved = backup_existing(p)
        recovery.begin(p, saved, kind="reinit")
    except OSError as e:
        raise HippoError(f"could not prepare reinit; existing memory was kept: {e}") from e
    system_saved = saved.with_name(saved.name.replace("features-before-", "system-before-") + ".md")
    if (p.dir / SYSTEM_FILE).is_file():
        shutil.copy2(p.dir / SYSTEM_FILE, system_saved)
    ui.say("saved", f"previous feature docs in {ui.tilde(saved)}/")
    orphaned = []
    try:
        decisions = _decision_files(saved)
        previous = [f for f in (features.load_one(x) for x in sorted(saved.glob("*/feature.json"))) if f]
        clear_generated(p)
        if not run(p, show_next_steps=False, allow_empty=False, previous=previous):
            raise HippoError("regeneration did not produce complete feature docs")
        if _decision_files(p.dir / "features") != decisions:
            raise HippoError("the init agent changed recorded decisions")
        generated = {f.slug for f in features.load_all(p.dir)[0]}
        for filename, content in decisions.items():
            slug = Path(filename).parts[0]
            if slug in generated or content.strip() in (b"", b"[]"):
                continue
            previous = _previous_feature_docs(p, saved, slug)
            guidance = (f"Compare prior docs at {previous.relative_to(p.dir)}/ "
                        "before deciding which feature should own them." if previous else
                        "Prior feature docs were not found in reinit backups. "
                        "Review these decisions before choosing their feature.")
            detail = (f"Reinit no longer lists '{slug}'. Recorded decisions remain at "
                      f"features/{filename}. {guidance}")
            if not recovery.queue_review(p, None, detail):
                raise HippoError("reinit recovery record disappeared before decisions review")
            orphaned.append(slug)
        recovery.complete(p)
    except (Exception, KeyboardInterrupt) as e:
        try:
            recovery.rollback(p, restore)
            (p.dir / SYSTEM_FILE).unlink(missing_ok=True)
            if system_saved.is_file():
                shutil.copy2(system_saved, p.dir / SYSTEM_FILE)
        except Exception as rollback_error:
            raise HippoError(
                f"reinit did not finish and automatic restoration failed: {rollback_error}; "
                f"the backup is kept at {saved}",
                next_steps=["Run `hippo sync --recover` in this repo before retrying reinit."],
            ) from e
        ui.say("restored", "previous feature docs, index, and recorded decisions")
        if isinstance(e, KeyboardInterrupt):
            raise
        raise HippoError(f"reinit failed; previous memory restored: {e}",
                         next_steps=["Fix the reported problem, then run `hippo link --reinit` again."]) from e

    if orphaned:
        ui.say("review", "recorded decisions kept under previous feature names: " + ", ".join(orphaned))
    steps = ["Review the feature split: run `hippo open`, then `hippo open --feature <name>`."]
    if orphaned:
        steps.append("Run `hippo open --review` for preserved decision locations and prior feature docs.")
    ui.next_steps(steps)
    return True


def _run_agent(p: Project, prompt: str, stage: str, kind: str, **size) -> agent.AgentResult:
    allow, deny = sandbox(p, stage)
    result = agent.run(prompt, cwd=p.dir, add_dirs=[p.repo], tools=TOOLS,
                       allow=allow, deny=deny, bash_prefixes=bash_prefixes(stage),
                       on_start=lambda pid: recovery.attach_agent(p, pid),
                       on_tool=agent.progress(p.dir, p.repo))
    agent.record(kind, p.repo.name, p.uuid, result, **size)
    p.validate_tree()
    return result


def _system_problems(p: Project) -> list[str]:
    f = p.dir / SYSTEM_FILE
    if not f.is_file():
        return [f"{SYSTEM_FILE} was not written"]
    text = f.read_text()
    return [f"{SYSTEM_FILE} has no '{s}' section" for s in SYSTEM_SECTIONS
            if not re.search(rf"(?m)^{re.escape(s)}\s*$", text)]


def _incomplete(p: Project, batch: list[features.Feature]) -> list[str]:
    missing = []
    for f in batch:
        missing += [f"features/{f.slug}/{doc} is missing" for doc in DOC_FILES
                    if not (p.dir / "features" / f.slug / doc).is_file()]
        current = features.load_one(features.feature_file(p.dir, f.slug))
        if current and current.kind == "journey" and not current.flows:
            missing.append(f"[{f.slug}] is a journey feature but has no flows")
    return missing


def batches(p: Project, feats: list[features.Feature]) -> list[list[features.Feature]]:
    """Components first (journeys point to their flows); small features share a run."""
    ordered = sorted(feats, key=lambda f: (f.kind != "component", f.slug))
    size = SMALL_BATCH if len(survey.code_files(p.repo)) <= SMALL_REPO_FILES else 1
    return [ordered[i:i + size] for i in range(0, len(ordered), size)]


def _total(results: list[agent.AgentResult]) -> str:
    turns = sum(r.turns or 0 for r in results)
    cost = sum(r.cost_usd or 0 for r in results)
    if any(r.turns is None or r.cost_usd is None for r in results):
        return f" ({len(results)} agent runs; turn/cost totals unavailable)"
    return f" ({len(results)} agent runs, {turns} turns, ~${cost:.2f} API-equivalent)"


def run(p: Project, *, show_next_steps: bool = True, allow_empty: bool = True,
        previous: list[features.Feature] = ()) -> bool:
    p.validate_tree()
    if not survey.code_files(p.repo):
        ui.say("skipped", "init: this repo has no code yet, so there is nothing to document")
        if show_next_steps:
            ui.next_steps(["Just start working: features are added from your sessions' patch "
                           "notes at the next sync.",
                           "Once there is real code, run `hippo link --reinit` for a full map."])
        return True

    start_here, used = survey.start_here(p, _read_list(p))
    print("\nRunning Hippo's init agents. They read the codebase with Claude (this uses your")
    print("plan's usage): one maps the repo, then one documents each feature or few features.\n")
    if used:
        ui.say("start", "from " + ", ".join(used))
    results = []

    # 1. Map the system and register the features.
    print("Mapping the repo")
    result = _run_agent(p, build_prompt(p, previous), "map", "init-map")
    results.append(result)
    features.write_index(p.dir)
    feats, problems = features.load_all(p.dir)
    problems += _system_problems(p)
    if not result.ok or problems:
        ui.say("failed", f"mapping: {result.error or problems[0]}{agent.stats(result)}")
        for line in problems[1 if result.ok else 0:]:
            ui.say("", f"! {line}")
        return _finish(p, False, show_next_steps)
    if not feats and not allow_empty:  # reinit: an empty map would wipe working docs
        ui.say("failed", f"mapping recorded no features{agent.stats(result)}")
        return _finish(p, False, show_next_steps)
    if not feats:
        ui.say("mapped", f"no features: the repo looks like a scaffold{agent.stats(result)}")
        ui.say("", "features will be added from your sessions' patch notes")
        return _finish(p, True, show_next_steps, empty=True)
    kinds = sum(f.kind == "journey" for f in feats)
    ui.say("mapped", f"{len(feats)} features ({kinds} journeys, {len(feats) - kinds} components)"
                     f"{agent.stats(result)}")

    # 2. Document each feature (or a few small ones) with a fresh agent.
    groups = batches(p, feats)
    for i, batch in enumerate(groups, 1):
        names = ", ".join(f.slug for f in batch)
        print(f"\nDocumenting {names} ({i}/{len(groups)})")
        for attempt in (1, 2):
            result = _run_agent(p, build_feature_prompt(p, batch, start_here), "feature",
                                "init-feature", features=len(batch))
            results.append(result)
            missing = _incomplete(p, batch)
            if result.ok and not missing:
                ui.say("done", f"{names}{agent.stats(result)}")
                break
            reason = result.error if not result.ok else missing[0]
            ui.say("retry" if attempt == 1 else "failed", f"{names}: {reason}{agent.stats(result)}")

    # 3. Check across features; one fix-up run for what's wrong.
    flows.write_all_md(p.dir)
    features.write_index(p.dir)
    problems = _all_problems(p)
    if problems:
        print(f"\nFixing {len(problems)} problem(s) found by Hippo's checks")
        result = _run_agent(p, build_fix_prompt(p, problems), "fix", "init-fix",
                            problems=len(problems))
        results.append(result)
        flows.write_all_md(p.dir)
        features.write_index(p.dir)
        problems = _all_problems(p)

    feats, unreadable = features.load_all(p.dir)
    missing = [x for x in problems if x.endswith(" is missing")] + unreadable
    for line in problems:
        if line in missing:
            continue
        slug = line[1:line.index("]")] if line.startswith("[") and "]" in line else None
        review.add_from_hippo(p, slug, f"Init check: {line}")
    print()
    ui.say("created" if not missing else "partial", f"{len(feats)} features{_total(results)}")
    for line in problems:
        ui.say("", f"! {line}")
    return _finish(p, not missing, show_next_steps)


def _all_problems(p: Project) -> list[str]:
    feats = features.load_all(p.dir)[0]
    return [x for x in _incomplete(p, feats) if x.endswith(" is missing")] + flows.check(p.dir)


def _finish(p: Project, ok: bool, show_next_steps: bool, empty: bool = False) -> bool:
    shutil.rmtree(paths.validate_managed(p.dir / "drafts"), ignore_errors=True)
    features.write_index(p.dir)
    if not show_next_steps:
        return ok
    if ok and empty:
        ui.next_steps(["Just start working: features are added from your sessions' patch "
                       "notes at the next sync.",
                       "Once there is real code, run `hippo link --reinit` for a full map."])
    elif ok:
        ui.next_steps([
            "Review the result: run `hippo open --system`, then `hippo open --feature <name>`.",
            f"Fix any doc directly in {ui.tilde(p.dir)}/ (every later update builds on it).",
            "To regenerate from scratch instead, run:  hippo link --reinit",
        ])
    else:
        ui.next_steps(["Run `hippo link --reinit` to try again.",
                       f"Partial results (if any) are in {ui.tilde(p.dir)}/"])
    return ok
