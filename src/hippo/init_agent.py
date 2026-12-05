"""Run the init agent: read a linked repo, write its first feature docs."""

import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from hippo import agent, commands, features, paths, prompts, recovery, ui
from hippo.agent import abs_rule
from hippo.errors import HippoError
from hippo.project import Project

TOOLS = ["Read", "Glob", "Grep", "Write", "Edit", "Bash"]
DOC_FILES = ("overview.md", "technical.md")
# Files the init agent may not write directly: Hippo owns them.
HIPPO_OWNED = ("index.md", "meta.json", "needs-review.json", "noted-files.json", recovery.FILE,
               "features/*/feature.json",
               "features/*/decisions.json", "patches/**", "archive/**")


def bash_prefixes() -> list[commands.Command]:
    return [commands.hippo("feature", "set")]


def sandbox(p: Project) -> tuple[list[str], list[str]]:
    allow = ["Read", "Glob", "Grep", abs_rule("Edit", p.dir, "/**")]
    allow += [commands.bash_rule(prefix) for prefix in bash_prefixes()]
    deny = agent.secret_denies(p.repo)
    deny += [abs_rule("Edit", p.dir, f"/{f}") for f in HIPPO_OWNED]
    deny.append(abs_rule("Edit", p.repo, "/**"))  # belt and braces: never the repo
    return allow, deny


def build_prompt(p: Project) -> str:
    return prompts.render("init.md", repo_path=str(p.repo),
                          memory_dir=str(p.dir), hippo=commands.shell(commands.hippo()))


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
    generated = [f for f in fdir.glob("*/*") if f.name in ("feature.json", *DOC_FILES)]
    for f in generated:
        f.unlink()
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
    ui.say("saved", f"previous feature docs in {ui.tilde(saved)}/")
    orphaned = []
    try:
        decisions = _decision_files(saved)
        clear_generated(p)
        if not run(p, show_next_steps=False):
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


def run(p: Project, *, show_next_steps: bool = True) -> bool:
    p.validate_tree()
    print("\nRunning the init agent. It reads the codebase with Claude (this uses your")
    print("plan's usage) and usually takes a few minutes.\n")
    allow, deny = sandbox(p)
    result = agent.run(build_prompt(p), cwd=p.dir, add_dirs=[p.repo], tools=TOOLS,
                       allow=allow, deny=deny, bash_prefixes=bash_prefixes(),
                       on_start=lambda pid: recovery.attach_agent(p, pid),
                       on_tool=agent.progress(p.dir, p.repo))
    agent.record("init", p.repo.name, p.uuid, result)
    p.validate_tree()
    features.write_index(p.dir)  # always consistent, even after a partial run

    found, problems = features.load_all(p.dir)
    missing = [f"features/{f.slug}/{doc}" for f in found for doc in DOC_FILES
               if not (p.dir / "features" / f.slug / doc).exists()]
    stats = agent.stats(result)
    print()
    if not result.ok:
        ui.say("failed", f"init agent: {result.error}{stats}")
    elif not found:
        ui.say("failed", f"init agent finished but recorded no features{stats}")
    else:
        ui.say("created", f"{len(found)} features{stats}")
    for line in problems + [f"missing {m}" for m in missing]:
        ui.say("", f"! {line}")

    ok = result.ok and bool(found) and not problems and not missing
    if ok and show_next_steps:
        ui.next_steps([
            "Review the feature split now: run `hippo open`, then `hippo open --feature <name>`.",
            f"Fix any doc directly in {ui.tilde(p.dir / 'features')}/ (every later update builds on it).",
            "To regenerate from scratch instead, run:  hippo link --reinit",
        ])
    elif show_next_steps:
        ui.next_steps(["Run `hippo link --reinit` to try again.",
                       f"Partial results (if any) are in {ui.tilde(p.dir)}/"])
    return ok
