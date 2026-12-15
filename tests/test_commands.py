import json
import os
import re
import shlex
import subprocess
import textwrap

import pytest

from hippo import agent, commands, hooks, init_agent, paths, safety, sync
from hippo.errors import HippoError
from hippo.project import Project


@pytest.mark.parametrize("arguments", [
    ["auth", "--name", "User login"],
    ["auth", "--summary", "$HIPPO_TEST_SECRET", "--name", "Alice's auth"],
    ["auth", "--key-file", "src/[auth]/*.py", "literal `text`; &, | and >"],
    ["auth", "--name", r"A \ directory", "--summary", ""],
])
def test_rendered_commands_preserve_arguments_through_a_real_shell(tmp_path, arguments):
    launcher = tmp_path / "Jane Doe's home" / "hippo"
    launcher.parent.mkdir()
    launcher.write_text('#!/bin/sh\nprintf "%s\\0" "$@"\n')
    launcher.chmod(0o755)
    prefix = (str(launcher), "feature", "set")
    argv = (*prefix, *arguments)
    command = commands.shell(argv)
    assert commands.literal_argv(command) == list(argv)
    assert agent.check_bash(command, [prefix]) is None
    out = subprocess.run(
        ["/bin/sh", "-c", command], capture_output=True, text=True, check=True,
        env={"PATH": os.defpath, "HIPPO_TEST_SECRET": "synthetic-secret-must-stay-private"},
    )
    assert out.stdout.split("\0")[:-1] == list(argv[1:])
    assert "synthetic-secret-must-stay-private" not in out.stdout


@pytest.mark.parametrize("text,expected", [
    (r'hippo feature set auth --name "\$VALUE"', ["hippo", "feature", "set", "auth", "--name", "$VALUE"]),
    (r'hippo feature set auth --name "\q"', ["hippo", "feature", "set", "auth", "--name", r"\q"]),
    (r"hippo feature set auth --name one\ two", ["hippo", "feature", "set", "auth", "--name", "one two"]),
    ("hippo feature set auth --name 'one'\"two\"", ["hippo", "feature", "set", "auth", "--name", "onetwo"]),
])
def test_literal_parser_follows_posix_quotes_and_escapes(text, expected):
    assert commands.literal_argv(text) == expected


def test_bash_rule_keeps_the_wildcard_outside_shell_quoting():
    prefix = ("/Users/Jane Doe/agent-memory/bin/hippo", "feature", "set")
    assert commands.bash_rule(prefix) == "Bash('/Users/Jane Doe/agent-memory/bin/hippo' feature set *)"
    assert commands.bash_rule(prefix)[5:-3] == commands.shell(prefix)


@pytest.mark.parametrize("path", ["/tmp/star*/hippo", "/tmp/line\nbreak/hippo", "/tmp/null\0/hippo"])
def test_bash_rule_does_not_broaden_fixed_prefix(path):
    with pytest.raises(HippoError):
        commands.bash_rule((path, "feature", "set"))


def test_guard_settings_round_trip_prefix_arguments(monkeypatch, tmp_path):
    launcher = tmp_path / "Jane Doe's home" / "hippo"
    monkeypatch.setattr("hippo.paths.launcher", lambda: launcher)
    prefix = commands.hippo("feature", "set")
    settings = agent.settings([commands.bash_rule(prefix)], [], [prefix])
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    argv = shlex.split(hook)
    assert argv == [str(launcher), "_guard-bash", "--allow", commands.shell(prefix)]
    assert agent.check_bash(commands.shell((*prefix, "auth")), [argv[-1]]) is None


@pytest.fixture
def special_launcher(tmp_path, monkeypatch):
    launcher = tmp_path / "Jane Doe's $HIPPO_TEST_SECRET home" / "hippo"
    launcher.parent.mkdir()
    launcher.write_text('#!/bin/sh\nprintf "%s\\0" "$@"\n')
    launcher.chmod(0o755)
    monkeypatch.setattr(paths, "launcher", lambda: launcher)
    return launcher


@pytest.mark.parametrize("phase", ["init", "consolidate", "catch-up"])
def test_generated_agent_commands_match_permissions_and_guard(phase, special_launcher, tmp_path):
    p = Project("c1e3bde9-6cec-4c52-b7ca-1d0a63cc532e", tmp_path / "Jane's $repo path")
    if phase == "init":
        prompt = init_agent.build_prompt(p)
        prefixes = init_agent.bash_prefixes()
        allow, _ = init_agent.sandbox(p)
    elif phase == "consolidate":
        prompt = sync.build_prompt(p, [])
        prefixes = sync.bash_prefixes()
        allow, _ = sync.sandbox(p)
    else:
        snap = tmp_path / "Jane's $snapshot path"
        prompt = safety.build_prompt(p, [], [], "main", "a" * 40, snap)
        prefixes = safety.bash_prefixes()
        allow, _ = safety.sandbox(p, snap)

    # Exercise the command in the rendered prompt, including its continuation
    # lines. The model would replace the same placeholders with actual values.
    blocks = re.findall(r"(?ms)^( *)```\n(.*?)^\1```", prompt)
    block = next(body for _, body in blocks if " feature set " in body)
    command = re.sub(r"<[^>]+>", "example", textwrap.dedent(block))
    command = command.rstrip("\n")
    expected = commands.literal_argv(command)
    assert expected[:3] == [str(special_launcher), "feature", "set"]
    assert all(isinstance(prefix, tuple) for prefix in prefixes)
    assert agent.check_bash(command, prefixes) is None
    assert commands.bash_rule(tuple(expected[:3])) in allow
    result = subprocess.run(
        ["/bin/sh", "-c", command], capture_output=True, text=True, check=True,
        env={"HIPPO_TEST_SECRET": "synthetic-value-that-must-not-expand"},
    )
    assert result.stdout.split("\0")[:-1] == expected[1:]


def test_generated_session_commands_preserve_special_launcher(special_launcher, git_repo):
    p = Project("c1e3bde9-6cec-4c52-b7ca-1d0a63cc532e", git_repo)
    state = hooks.new_state(p)
    context = hooks.context(p)
    inline = re.search(r"`([^`]+ patch new)`", context).group(1)
    assert commands.literal_argv(inline) == [str(special_launcher), "patch", "new"]

    request = hooks.note_request(p, state)
    command = request.split("\n\n", 1)[1].split("\nEOF", 1)[0] + "\nEOF"
    command = command.replace("--feature <slug>", "--feature auth")
    result = subprocess.run(
        ["/bin/sh", "-c", command], capture_output=True, text=True, check=True,
        env={"HIPPO_TEST_SECRET": "synthetic-value-that-must-not-expand"},
    )
    assert result.stdout.split("\0")[:-1] == ["patch", "new", "--file", "<documented-file>",
                                              "--feature", "auth"]


def test_generated_note_command_treats_loaded_feature_values_as_literal(special_launcher, git_repo):
    p = Project("c1e3bde9-6cec-4c52-b7ca-1d0a63cc532e", git_repo)
    state = hooks.new_state(p)
    # Existing memory may have been imported or manually edited. It must not
    # turn a stored value into executable shell syntax in the suggested command.
    slug = "Legacy '$HIPPO_TEST_SECRET'; $(printf substitution)"
    feature_file = p.dir / "features" / "legacy" / "feature.json"
    feature_file.parent.mkdir(parents=True)
    feature_file.write_text(json.dumps({
        "slug": slug, "name": "Legacy", "summary": "Imported feature", "keywords": [],
        "key_files": [{"path": "README.md", "role": "Documentation"}],
    }))
    (git_repo / "README.md").write_text("Changed documentation\n")
    request = hooks.note_request(p, state)
    command = request.split("\n\n", 1)[1].split("\nEOF", 1)[0] + "\nEOF"
    result = subprocess.run(
        ["/bin/sh", "-c", command], capture_output=True, text=True, check=True,
        env={"HIPPO_TEST_SECRET": "synthetic-value-that-must-not-expand"},
    )
    assert result.stdout.split("\0")[:-1] == ["patch", "new", "--feature", slug,
                                              "--file", "<documented-file>"]


def test_session_identity_survives_shell_rendering(special_launcher, git_repo):
    p = Project("c1e3bde9-6cec-4c52-b7ca-1d0a63cc532e", git_repo)
    state = hooks.new_state(p)
    sid = "-session 'literal$'"
    request = hooks.note_request(p, state, sid, {})
    command = request.split("\n\n", 1)[1].split("\nEOF", 1)[0] + "\nEOF"
    command = command.replace("--feature <slug>", "--feature auth")
    result = subprocess.run(["/bin/sh", "-c", command], capture_output=True, text=True, check=True)
    args = result.stdout.split("\0")[:-1]
    assert f"--session={sid}" in args
    assert f"--session-run={state['capture_id']}" in args
    context = hooks.context(p, sid, state["capture_id"])
    assert commands.shell((f"--session={sid}",)) in context
