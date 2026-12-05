import json
import subprocess
import sys

import pytest

from hippo.agent import check_bash
from hippo import commands

ALLOWED = "/home/u/agent-memory/bin/hippo feature set"


@pytest.mark.parametrize("cmd", [
    f"{ALLOWED} auth --name Auth",
    f'{ALLOWED} auth --name "A && B; C | D"',
    f"{ALLOWED} auth --key-file 'src/x (old).ts' 'role'",
    f"{ALLOWED} auth \\\n  --name Auth \\\n  --keyword a",
])
def test_allowed(cmd):
    assert check_bash(cmd, [ALLOWED]) is None


@pytest.mark.parametrize("cmd,why", [
    ("grep -r SECRET .", "only shell commands allowed"),
    ("ls -la", "only shell commands allowed"),
    (f"cd /repo && {ALLOWED} auth", "no chaining"),
    (f"{ALLOWED} auth; cat .env", "no chaining"),
    (f"{ALLOWED} auth | tee x", "no chaining"),
    (f"{ALLOWED} auth > out", "no chaining"),
    (f'{ALLOWED} auth --name "$(cat .env)"', "no substitution"),
    (f"{ALLOWED} auth --name `cat .env`", "no substitution"),
    (f"{ALLOWED} auth\ncat .env", "no substitution"),
    (f"X=1 {ALLOWED} auth", "only shell commands allowed"),
    ("/other/hippo feature set auth", "only shell commands allowed"),
    (f"{ALLOWED.rsplit(' ', 1)[0]} featurex", "only shell commands allowed"),
    (f'{ALLOWED} "unclosed', "could not parse"),
])
def test_blocked(cmd, why):
    assert why in check_bash(cmd, [ALLOWED])


def run_guard(command):
    return subprocess.run(
        [sys.executable, "-m", "hippo", "_guard-bash", "--allow", ALLOWED],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}),
        capture_output=True, text=True,
    )


def test_hook_exit_codes():
    assert run_guard(f"{ALLOWED} auth").returncode == 0
    blocked = run_guard("grep -r x .")
    assert blocked.returncode == 2
    assert "Blocked by Hippo" in blocked.stderr


def test_guard_not_listed_in_help():
    out = subprocess.run([sys.executable, "-m", "hippo", "--help"], capture_output=True, text=True).stdout
    assert "_guard-bash" not in out


@pytest.mark.parametrize("value", [
    "'$HIPPO_TEST_SECRET'",
    r'"\$HIPPO_TEST_SECRET"',
    "'`literal backticks`'",
    r'"\`literal backticks\`"',
    "';'", '"&&"', "'src/*/[ab]?.py'", "'~/{literal,#text}'", '""',
])
def test_literal_special_characters_are_allowed(value):
    assert check_bash(f"{ALLOWED} auth --name {value}", [ALLOWED]) is None


@pytest.mark.parametrize("value", [
    "$HIPPO_TEST_SECRET", '"$HIPPO_TEST_SECRET"', '"${HIPPO_TEST_SECRET}"',
    '"$?"', '"$1"', "$'ansi quoting'", '$"locale quoting"',
    "src/*.py", "src/[ab].py", "src/?.py", "{one,two}", "~/file", "# comment",
])
def test_active_expansions_and_unsupported_shell_syntax_are_blocked(value):
    assert check_bash(f"{ALLOWED} auth --name {value}", [ALLOWED]) is not None


def test_quoted_executable_and_prefix_identity(tmp_path):
    prefix = (str(tmp_path / "Jane Doe's home" / "hippo"), "feature", "set")
    command = commands.shell((*prefix, "auth", "--name", "User login"))
    assert check_bash(command, [prefix]) is None
    assert check_bash(command, [commands.shell(prefix)]) is None
    assert check_bash(command.replace("feature set", "feature set-other"), [prefix]) is not None


def test_line_continuation_matches_shell_word_joining():
    command = ALLOWED.replace("set", "se\\\nt") + " auth"
    assert check_bash(command, [ALLOWED]) is None


def test_empty_or_invalid_allowed_prefix_never_authorizes():
    assert check_bash("anything", ["", ()]) is not None
    assert check_bash("anything", ['"broken']) is not None


@pytest.mark.parametrize("event", [[], {"tool_input": []}, {"tool_input": {"command": []}}])
def test_malformed_hook_shapes_fail_closed(event):
    out = subprocess.run(
        [sys.executable, "-m", "hippo", "_guard-bash", "--allow", ALLOWED],
        input=json.dumps(event), capture_output=True, text=True,
    )
    assert out.returncode == 2
    assert "Blocked by Hippo" in out.stderr
    assert "Traceback" not in out.stderr
