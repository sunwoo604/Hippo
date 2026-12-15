"""Structured flows (`hippo flow set`), staged init, start-here docs and empty repos."""

import json
import shlex

import pytest

from hippo import deps, init_agent
from hippo.cli import main
from hippo.ui import NEXT_STEPS_HEADING
from tests.conftest import git
from tests.test_init import (SYSTEM, agent_calls, feature_set, installed, memory,  # noqa: F401
                             repo, system)


def hippo(home, *args):
    return {"bash": shlex.join([str(home / "agent-memory/bin/hippo"), *args])}


def draft(slug, flows):
    return {"write": f"drafts/{slug}.json", "content": json.dumps(flows)}


def docs(slug):
    return [{"write": f"features/{slug}/overview.md", "content": f"# {slug}\nWhat it's for.\n"},
            {"write": f"features/{slug}/technical.md", "content": f"# {slug}\nInternals.\n"}]


LOGIN = {
    "name": "sign-in", "title": "Sign in", "trigger": "A person submits the login form",
    "steps": [
        {"action": "LoginForm posts the credentials", "where": "src/auth/login.ts:submit"},
        {"action": "Checks the password with the identity provider",
         "boundary": {"gate": "POST /oauth/token", "kind": "http", "via": "HTTPS, client secret",
                      "counterpart": "Auth0 (outside this repo)",
                      "expected": ["200 with tokens", "401 wrong password"]}},
        {"action": "Creates the session", "feature": "sessions", "flow": "sessions/create"},
    ],
    "result": "The person lands on the dashboard",
    "failures": ["401: shows 'wrong password'"],
}
SESSION = {"name": "create", "title": "Create a session", "trigger": "The auth feature calls it",
           "steps": [{"action": "Stores the session row", "where": "src/auth/session.ts",
                      "boundary": {"gate": "sessions table", "kind": "database",
                                   "counterpart": "Postgres (outside this repo)",
                                   "expected": ["the new row's id"]}}],
           "result": "A session id"}


@pytest.fixture
def linked(installed, repo, monkeypatch, home, capsys):
    monkeypatch.chdir(repo)
    assert main(["link", "--no-init"]) == 0
    mem = memory(repo, home)
    monkeypatch.setenv("HIPPO_AGENT", "1")
    monkeypatch.chdir(mem)
    for slug, kind in (("auth", "journey"), ("sessions", "component")):
        args = shlex.split(feature_set(home, slug, kind)["bash"])[1:]
        assert main(args) == 0
    (mem / "drafts").mkdir()
    capsys.readouterr()
    return mem


def flow_set(mem, slug, flows, *extra):
    (mem / "drafts" / f"{slug}.json").write_text(json.dumps(flows))
    return main(["flow", "set", slug, "--from", f"drafts/{slug}.json", *extra])


# --- hippo flow set -----------------------------------------------------------------------

def test_flow_set_saves_renders_and_keeps_flows_on_feature_set(linked, home, capsys):
    assert flow_set(linked, "sessions", SESSION) == 0
    assert flow_set(linked, "auth", [LOGIN]) == 0
    out = capsys.readouterr().out
    assert "saved     features/auth: 1 flow(s) (sign-in); flows.md rebuilt" in out
    assert (linked / "drafts/auth.json").exists()  # kept so the agent can amend and re-run

    data = json.loads((linked / "features/auth/feature.json").read_text())
    assert data["kind"] == "journey" and data["flows"][0]["name"] == "sign-in"
    md = (linked / "features/auth/flows.md").read_text()
    assert "## Sign in (`sign-in`)" in md and "**Trigger:** A person submits the login form" in md
    assert "1. LoginForm posts the credentials (`src/auth/login.ts:submit`)" in md
    assert "2. ⇄ **POST /oauth/token** (http; HTTPS, client secret) → Auth0 (outside this repo)" in md
    assert "   Expected: 200 with tokens · 401 wrong password" in md
    assert "3. **[sessions]** Creates the session → see flow `sessions/create`" in md
    assert "**Failure paths:**\n- 401: shows 'wrong password'" in md
    assert "Flows: sign-in." in (linked / "index.md").read_text()

    # Re-registering the feature keeps its flows and kind.
    args = shlex.split(feature_set(home, "auth", "journey")["bash"])[1:]
    args.remove("--kind"), args.remove("journey")
    assert main(args) == 0
    data = json.loads((linked / "features/auth/feature.json").read_text())
    assert data["kind"] == "journey" and len(data["flows"]) == 1


def test_flow_set_rejects_a_sloppy_flow_with_every_problem(linked, capsys):
    bad = {"name": "Sign In", "title": "Sign in", "trigger": "",
           "steps": [{"action": "x", "where": "src/nope.ts"},
                     {"action": "y", "feature": "billing"},
                     {"action": "z", "boundary": {"gate": "POST /x", "kind": "rest",
                                                  "counterpart": "api"}},
                     {"action": "w", "notes": "extra"}],
           "result": "ok"}
    assert flow_set(linked, "auth", bad) == 1
    err = capsys.readouterr().err
    for problem in ("'name' must be lowercase kebab-case", "'trigger' is required",
                    "'where' path 'src/nope.ts' does not exist", "feature 'billing' isn't registered",
                    "boundary 'kind' must be one of", "boundary 'expected' must list at least one",
                    "unknown field 'notes'"):
        assert problem in err
    assert json.loads((linked / "features/auth/feature.json").read_text()).get("flows", []) == []
    assert (linked / "drafts/auth.json").exists()  # kept, so the agent can fix it


def test_flow_set_only_reads_drafts_and_needs_a_registered_feature(linked, tmp_path, capsys):
    (tmp_path / "x.json").write_text(json.dumps(SESSION))
    assert main(["flow", "set", "sessions", "--from", str(tmp_path / "x.json")]) == 1
    assert "must be a file in" in capsys.readouterr().err
    assert flow_set(linked, "billing", SESSION) == 1
    assert "isn't registered yet" in capsys.readouterr().err


def test_remove_and_replace_keep_order(linked, capsys):
    second = dict(SESSION, name="expire", title="Expire sessions", trigger="A nightly job")
    assert flow_set(linked, "sessions", [SESSION, second]) == 0
    assert flow_set(linked, "sessions", dict(SESSION, result="A new session id")) == 0
    flows = json.loads((linked / "features/sessions/feature.json").read_text())["flows"]
    assert [f["name"] for f in flows] == ["create", "expire"] and flows[0]["result"] == "A new session id"
    assert main(["flow", "set", "sessions", "--remove", "expire"]) == 0
    assert "Expire" not in (linked / "features/sessions/flows.md").read_text()


def test_dangling_reference_is_a_note_not_an_error(linked, capsys):
    assert flow_set(linked, "auth", LOGIN) == 0
    assert "points to flow 'sessions/create', which doesn't exist yet" in capsys.readouterr().out


def test_flow_set_is_for_agents_only_via_the_guard(linked, home):
    from hippo import agent
    prefixes = init_agent.bash_prefixes("feature")
    cmd = shlex.join([str(home / "agent-memory/bin/hippo"), "flow", "set", "auth", "--from",
                      "drafts/auth.json"])
    assert agent.check_bash(cmd, prefixes) is None
    assert agent.check_bash(cmd + " && cat .env", prefixes) is not None
    assert agent.check_bash(cmd.replace("flow set", "feature set"),
                            init_agent.bash_prefixes("fix")) is not None


# --- staged init ---------------------------------------------------------------------------

def stage(when, *actions):
    return {"when": when, "actions": list(actions)}


@pytest.fixture
def script(tmp_path, monkeypatch):
    def run(*stages):
        f = tmp_path / "actions.json"
        f.write_text(json.dumps({"by_prompt": list(stages)}))
        monkeypatch.setenv("FAKE_CLAUDE_ACTIONS", str(f))
    return run


def mapping(home):
    return stage("Hippo mapping agent", system(), feature_set(home, "auth", "journey"),
                 feature_set(home, "sessions", "component"))


def test_staged_init_maps_then_documents_each_feature(installed, repo, monkeypatch, home,
                                                      script, capsys):
    (repo / "README.md").write_text("# Demo\nThe web app talks to the auth API.\n")
    monkeypatch.setattr(init_agent, "SMALL_BATCH", 1)
    script(mapping(home),
           stage("these: sessions.", draft("sessions", [SESSION]),
                 hippo(home, "flow", "set", "sessions", "--from", "drafts/sessions.json"),
                 *docs("sessions")),
           stage("these: auth.", draft("auth", [LOGIN]),
                 hippo(home, "flow", "set", "auth", "--from", "drafts/auth.json"), *docs("auth")))
    monkeypatch.chdir(repo)
    assert main(["link"]) == 0
    mem = memory(repo, home)
    out = capsys.readouterr().out
    assert "mapped    2 features (1 journeys, 1 components)" in out
    assert out.index("Documenting sessions (1/2)") < out.index("Documenting auth (2/2)")
    assert "save    flows of auth" in out
    assert "created   2 features (3 agent runs" in out
    assert "Sign in" in (mem / "features/auth/flows.md").read_text()
    assert not (mem / "drafts").exists()

    map_call, sessions_call, auth_call = agent_calls(installed)
    assert "The web app talks to the auth API." in map_call["stdin"]  # README pasted in
    assert "README.md" in map_call["stdin"] and "files. Folders (file counts)" in map_call["stdin"]
    assert "## Journeys" in auth_call["stdin"] and "- one CLI" in auth_call["stdin"]  # system.md
    assert "- sessions (Auth) [component]" in auth_call["stdin"]  # every feature
    assert "The web app talks to the auth API." in auth_call["stdin"]
    assert '"slug": "auth"' in auth_call["stdin"] and '"slug": "sessions"' not in auth_call["stdin"]
    for call in agent_calls(installed):
        assert "{{" not in call["stdin"]


def test_checks_send_problems_to_one_fix_up_run(installed, repo, monkeypatch, home, script, capsys):
    script(mapping(home),
           stage("Hippo feature agent", *docs("auth"), *docs("sessions")),  # forgot auth's flows
           stage("Hippo fix-up agent", draft("auth", [dict(LOGIN, steps=LOGIN["steps"][:2])]),
                 hippo(home, "flow", "set", "auth", "--from", "drafts/auth.json")))
    monkeypatch.chdir(repo)
    assert main(["link"]) == 0
    out = capsys.readouterr().out
    assert "retry     sessions, auth: [auth] is a journey feature but has no flows" in out
    assert "Fixing 1 problem(s)" in out
    fix = agent_calls(installed)[-1]
    assert "- [auth] is a journey feature but has no flows" in fix["stdin"]
    assert "created   2 features" in out


def test_problems_left_after_fix_up_become_review_items(installed, repo, monkeypatch, home,
                                                        script, capsys):
    script(mapping(home),
           stage("Hippo feature agent", draft("auth", [LOGIN]),
                 hippo(home, "flow", "set", "auth", "--from", "drafts/auth.json"),
                 *docs("auth"), *docs("sessions")))  # sessions/create never written
    monkeypatch.chdir(repo)
    assert main(["link"]) == 0
    mem = memory(repo, home)
    [item] = json.loads((mem / "needs-review.json").read_text())
    assert item["feature"] == "auth" and "sessions/create" in item["detail"]
    assert "! [auth] flow 'sign-in' step 3 points to flow 'sessions/create'" in capsys.readouterr().out


# --- start-here docs ----------------------------------------------------------------------

def test_read_docs_are_stored_and_pasted_first(installed, repo, monkeypatch, home, script, capsys):
    (repo / "docs").mkdir()
    (repo / "docs/architecture.md").write_text("# Architecture\nweb -> gateway -> api\n")
    (repo / "README.md").write_text("# Not this one\n")
    script(mapping(home))
    monkeypatch.chdir(repo)
    main(["link", "--read", "docs/architecture.md"])
    mem = memory(repo, home)
    assert json.loads((mem / "meta.json").read_text())["read"] == ["docs/architecture.md"]
    out = capsys.readouterr().out
    assert "start-here docs: docs/architecture.md" in out and "start     from docs/architecture.md" in out
    prompt = agent_calls(installed)[0]["stdin"]
    assert "The user pointed Hippo to these documents" in prompt
    assert "### docs/architecture.md\n\n# Architecture\nweb -> gateway -> api" in prompt
    assert "Not this one" not in prompt
    assert prompt.index("web -> gateway -> api") < prompt.index("## The repository at a glance")


def test_reinit_read_replaces_the_list(installed, repo, monkeypatch, home, script):
    (repo / "NOTES.md").write_text("notes\n")
    monkeypatch.chdir(repo)
    assert main(["link", "--no-init", "--read", "README.md"]) == 0
    monkeypatch.setattr(deps, "is_interactive", lambda: False)
    script(mapping(home))
    main(["link", "--reinit", "--read", "NOTES.md"])
    assert json.loads((memory(repo, home) / "meta.json").read_text())["read"] == ["NOTES.md"]


@pytest.mark.parametrize("path, error", [(".env", "secrets file"), ("nope.md", "no such file"),
                                         ("/etc/hosts", "inside this repo")])
def test_unsafe_read_paths_are_refused_before_anything_changes(installed, repo, monkeypatch,
                                                                capsys, path, error):
    monkeypatch.chdir(repo)
    assert main(["link", "--read", path]) == 1
    assert error in capsys.readouterr().err
    assert not (repo / ".hippo").exists()


# --- empty repo ------------------------------------------------------------------------------

def test_empty_repo_links_without_init(installed, git_repo, monkeypatch, home, capsys):
    (git_repo / "docs").mkdir()
    (git_repo / "docs/plan.md").write_text("ideas\n")  # docs alone aren't code
    monkeypatch.chdir(git_repo)
    assert main(["link"]) == 0
    out = capsys.readouterr().out
    assert "skipped   init: this repo has no code yet" in out
    assert "patch notes" in out.split(NEXT_STEPS_HEADING)[1]
    assert agent_calls(installed) == []
    assert main(["link", "--reinit"]) == 1
    assert "no code yet" in capsys.readouterr().err


def test_new_files_count_as_code_before_the_first_commit(installed, git_repo, monkeypatch, home,
                                                          script):
    (git_repo / "app.py").write_text("print('hi')\n")  # not committed yet
    script(mapping(home))
    monkeypatch.chdir(git_repo)
    main(["link"])
    assert len(agent_calls(installed)) >= 1


# --- viewing ----------------------------------------------------------------------------------

def test_open_shows_system_and_flows(linked, repo, monkeypatch, capsys):
    (linked / "system.md").write_text(SYSTEM)
    assert flow_set(linked, "sessions", SESSION) == 0
    monkeypatch.delenv("HIPPO_AGENT")
    monkeypatch.chdir(repo)
    capsys.readouterr()
    assert main(["open", "--system"]) == 0
    assert "## Connections" in capsys.readouterr().out
    assert main(["open", "--feature", "sessions"]) == 0
    out = capsys.readouterr().out
    assert "sessions · Auth · component" in out
    assert "Flows (1)" in out and "⇄ **sessions table** (database)" in out
    assert main(["open"]) == 0
    out = capsys.readouterr().out
    assert "[journey]" in out and "hippo open --system" in out


def test_many_expected_outcomes_render_as_a_list(linked):
    many = dict(SESSION, steps=[dict(SESSION["steps"][0], boundary=dict(
        SESSION["steps"][0]["boundary"], expected=["the row id", "unique violation: 409", "timeout"]))])
    assert flow_set(linked, "sessions", many) == 0
    md = (linked / "features/sessions/flows.md").read_text()
    assert "   Expected:\n   - the row id\n   - unique violation: 409\n   - timeout" in md


def test_progress_shows_a_command_the_guard_refused(tmp_path, capsys):
    from hippo import agent
    on_tool = agent.progress(tmp_path, tmp_path)
    on_tool("Bash", {"command": "cat > drafts/x.json <<'EOF'\n{}\nEOF"})
    assert "run     cat > drafts/x.json <<'EOF' {} EOF" in capsys.readouterr().out


@pytest.mark.parametrize("where", ["src/auth/session.ts:12", "src/auth/session.ts#L12",
                                   "src/auth/session.ts:12-20"])
def test_line_numbers_are_refused_in_favour_of_symbols(linked, capsys, where):
    step = dict(SESSION["steps"][0], where=where)
    assert flow_set(linked, "sessions", dict(SESSION, steps=[step])) == 1
    assert "uses a line number" in capsys.readouterr().err


def test_a_feature_is_not_its_own_counterpart(linked, capsys):
    step = dict(SESSION["steps"][0],
                boundary=dict(SESSION["steps"][0]["boundary"], counterpart="feature:sessions"))
    assert flow_set(linked, "sessions", dict(SESSION, steps=[step])) == 1
    assert "is this feature itself" in capsys.readouterr().err
    step["boundary"]["counterpart"] = "sessions table (owned by this feature)"
    assert flow_set(linked, "sessions", dict(SESSION, steps=[step])) == 0


def test_reinit_tells_the_mapper_to_keep_existing_names(installed, repo, monkeypatch, home, script):
    script(mapping(home), stage("Hippo feature agent", *docs("auth"), *docs("sessions"),
                                draft("auth", [dict(LOGIN, steps=LOGIN["steps"][:2])]),
                                hippo(home, "flow", "set", "auth", "--from", "drafts/auth.json")))
    monkeypatch.chdir(repo)
    assert main(["link"]) == 0
    assert "previous map" not in agent_calls(installed)[0]["stdin"]
    monkeypatch.setattr(deps, "is_interactive", lambda: False)
    assert main(["link", "--reinit"]) == 0
    prompt = [c for c in agent_calls(installed) if "Hippo mapping agent" in c["stdin"]][-1]["stdin"]
    assert "## Features from the previous map (this is a re-init)" in prompt
    assert "- auth [journey]: Lets users sign in." in prompt
    assert "- sessions [component]: Lets users sign in." in prompt
    assert "{{" not in prompt


def test_a_named_anchor_is_still_a_valid_location(linked):
    step = dict(SESSION["steps"][0], where="README.md#sessions")
    (linked / "README.md").write_text("# x\n")
    assert flow_set(linked, "sessions", dict(SESSION, steps=[step])) == 0
