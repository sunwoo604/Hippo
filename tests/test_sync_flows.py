"""Phase 9, part 2a: the nightly agents keep flows and system.md current."""

import json

from hippo import features, flows, prompts
from hippo.cli import main
from tests.test_safety import catch_up_calls, commit, items
from tests.test_sync import agent_calls, agent_does, edit, hippo, mem, note, sync_now  # noqa: F401

SYSTEM = "# System\n\n## Parts\n- cli\n\n## Connections\n- none\n\n## Journeys\n- sign in\n"


def sign_in(where="src/auth.py", **extra):
    return {"name": "sign-in", "title": "Sign in", "trigger": "The user runs login",
            "steps": [{"action": "Checks the password", "where": where}],
            "result": "A session", "failures": [], **extra}


def give_flow(mem, flow):
    (mem / "drafts").mkdir(exist_ok=True)
    (mem / "drafts/seed.json").write_text(json.dumps(flow))
    assert main(["flow", "set", "auth", "--from", str(mem / "drafts/seed.json")]) == 0
    (mem / "drafts/seed.json").unlink()
    (mem / "drafts").rmdir()


def draft(path, flow):
    return {"write": path, "content": json.dumps(flow)}


def saved_flows(mem):
    return json.loads((mem / "features/auth/feature.json").read_text())["flows"]


# --- the consolidation agent ----------------------------------------------------------

def test_consolidation_may_set_flows_and_edit_system_md(mem, fake_claude, agent_does, home):
    (mem / "system.md").write_text(SYSTEM)
    note(mem)
    agent_does()
    assert sync_now() == 0
    [call] = agent_calls(fake_claude)
    rules = call["settings"]["permissions"]
    assert f"Bash({home / 'agent-memory/bin/hippo'} flow set *)" in rules["allow"]
    assert f"Edit(/{mem}/drafts/**)" in rules["allow"]
    assert f"Edit(/{mem}/system.md)" in rules["allow"]
    assert f"Edit(/{mem}/features/*/flows.md)" in rules["deny"]
    prompt = call["stdin"]
    assert "## How the parts fit together (system.md)\n" + SYSTEM.strip() in prompt
    assert "## Flow format" in prompt and '"boundary"' in prompt  # the shared fragment
    assert "## Flow problems Hippo found" in prompt
    assert "{{" not in prompt


def test_consolidation_updates_a_flow_and_cleans_its_draft(mem, agent_does, home):
    give_flow(mem, sign_in())
    note(mem, changed="- [auth] Changed: sign-in flow now checks 2FA.")
    new = sign_in(steps=[{"action": "Checks the password", "where": "src/auth.py"},
                         {"action": "Checks the 2FA code", "where": "src/auth.py"}])
    agent_does(draft("drafts/auth.json", new),
               hippo(home, "flow", "set", "auth", "--from", "drafts/auth.json"),
               edit("features/auth/overview.md", "# Auth\nSign in with 2FA.\n"))
    assert sync_now() == 0
    assert [s["action"] for s in saved_flows(mem)[0]["steps"]] == ["Checks the password",
                                                                  "Checks the 2FA code"]
    assert "Checks the 2FA code" in (mem / "features/auth/flows.md").read_text()
    assert not (mem / "drafts").exists()
    assert not list((mem / "patches").glob("*.md"))


def test_failed_batch_restores_flows_and_system_md(mem, agent_does, home):
    (mem / "system.md").write_text(SYSTEM)
    give_flow(mem, sign_in())
    before = saved_flows(mem)
    flows_md = (mem / "features/auth/flows.md").read_text()
    # The note records a decision the agent never adds, so the batch fails.
    note(mem, decisions="- [auth] Opaque IDs. Why: revocation.")
    agent_does(draft("drafts/auth.json", sign_in(title="Changed title")),
               hippo(home, "flow", "set", "auth", "--from", "drafts/auth.json"),
               edit("system.md", "# broken\n"))
    assert sync_now() == 1
    assert saved_flows(mem) == before
    assert (mem / "features/auth/flows.md").read_text() == flows_md
    assert (mem / "system.md").read_text() == SYSTEM
    assert not (mem / "features/system.md").exists()
    assert not (mem / "drafts").exists()


# --- finding steps that point at moved code ---------------------------------------------

def test_stale_steps_found_on_disk(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/auth.py").write_text("class Session:\n    def refresh(self): ...\n")
    (tmp_path / "README.md").write_text("# x\n")
    f = features.Feature(slug="auth", name="Auth", summary="s", keywords=["a", "b", "c"],
                         key_files=[], flows=[{"name": "sign-in", "steps": [
                             {"action": "ok", "where": "src/auth.py:Session.refresh"},
                             {"action": "ok", "where": "README.md#sign-in"},
                             {"action": "gone", "where": "src/old.py:login"},
                             {"action": "renamed", "where": "src/auth.py:renew"},
                             {"action": "prefix only", "where": "src/auth.py:refres"},
                             {"action": "no where"}]}])
    found = flows.stale_on_disk([f], tmp_path)
    assert [s["where"] for s in found] == ["src/old.py:login", "src/auth.py:renew", "src/auth.py:refres"]
    assert "src/old.py no longer exists" in found[0]["detail"]
    assert "`renew` is no longer in src/auth.py" in found[1]["detail"]
    assert found[0]["detail"].startswith("[auth] flow 'sign-in' step 3 points at")


def test_prompt_lists_flow_problems_to_fix(mem, fake_claude, agent_does, git_repo):
    give_flow(mem, sign_in(where="src/auth.py"))
    flow = saved_flows(mem)
    flow[0]["steps"][0]["where"] = "src/auth.py:login"  # recorded before the code changed
    record = json.loads((mem / "features/auth/feature.json").read_text())
    record["flows"] = flow
    (mem / "features/auth/feature.json").write_text(json.dumps(record))
    note(mem)
    agent_does()
    sync_now()
    prompt = agent_calls(fake_claude)[0]["stdin"]
    section = prompt.split("## Flow problems Hippo found")[1].split("##")[0]
    assert "- [auth] flow 'sign-in' step 1 points at `src/auth.py:login`, but `login` is no " \
           "longer in src/auth.py" in section


def test_no_flow_problems_says_none(mem, fake_claude, agent_does):
    note(mem)
    agent_does()
    sync_now()
    section = agent_calls(fake_claude)[0]["stdin"].split("## Flow problems Hippo found")[1]
    assert section.split("##")[0].strip().endswith("None.")


# --- the catch-up agent and review items --------------------------------------------------

def test_catch_up_may_set_flows(mem, git_repo, fake_claude, agent_does, home):
    (mem / "system.md").write_text(SYSTEM)
    commit(git_repo, {"src/auth.py": "def login(): ...\n"})
    agent_does()
    assert sync_now() == 0
    [call] = catch_up_calls(fake_claude)
    rules = call["settings"]["permissions"]
    assert f"Bash({home / 'agent-memory/bin/hippo'} flow set *)" in rules["allow"]
    assert f"Edit(/{mem}/drafts/**)" in rules["allow"] and f"Edit(/{mem}/system.md)" in rules["allow"]
    assert "## Flow format" in call["stdin"] and SYSTEM.strip() in call["stdin"]
    assert "{{" not in call["stdin"]


def test_stale_flow_step_becomes_a_review_item_and_closes_itself(mem, git_repo, agent_does):
    commit(git_repo, {"src/auth.py": "def login(): ...\n"}, "login")
    agent_does()
    assert sync_now() == 0
    give_flow(mem, sign_in(where="src/auth.py:login"))
    commit(git_repo, {"src/auth.py": "def sign_in(): ...\n"}, "rename")
    assert sync_now() == 0  # the (fake) agent fixes nothing
    [item] = items(mem)
    assert item["kind"] == "stale-flow" and item["feature"] == "auth"
    assert item["path"] == "src/auth.py:login"
    assert "`login` is no longer in src/auth.py" in item["detail"]
    commit(git_repo, {"src/auth.py": "def login(): ...\ndef sign_in(): ...\n"}, "alias")
    assert sync_now() == 0
    assert items(mem) == [] and items(mem, "resolved")[0]["kind"] == "stale-flow"


def test_journey_without_flows_is_a_review_item(mem, agent_does):
    assert main(["feature", "set", "auth", "--kind", "journey", "--name", "Auth", "--summary", "Sign in.",
                 "--keyword", "a", "--keyword", "b", "--keyword", "c",
                 "--key-file", "src/auth.py", "login"]) == 0
    assert sync_now() == 0
    [item] = items(mem)
    assert item["kind"] == "flow-check" and item["feature"] == "auth"
    assert "journey feature but has no flows" in item["detail"]
    give_flow(mem, sign_in())
    assert sync_now() == 0
    assert items(mem) == []


def test_old_memory_without_flows_raises_nothing(mem, git_repo, agent_does):
    commit(git_repo, {"src/auth.py": "y\n"})
    agent_does()
    assert sync_now() == 0
    assert items(mem) == []
    assert not (mem / "features/auth/flows.md").exists()


# --- prompts --------------------------------------------------------------------------

def test_flow_format_is_shared_by_init_and_sync_prompts():
    fragment = prompts.template_text("flow-format.md").strip()
    for name in ("init-feature.md", "consolidate.md", "catch-up.md"):
        text = prompts.render(name)
        assert fragment in text and "{{>" not in text


def test_session_context_asks_to_name_changed_flows():
    assert "name that flow in a Changed line" in prompts.template_text("session-context.md")
