"""Codex worker: native tools confined, mutations through private validated MCP."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from hippo import config, source_context
from hippo.errors import HippoError


def run(prompt, *, cwd, add_dirs, tools, allow, deny, bash_prefixes=(), on_tool=None,
        timeout=1800, model=None, max_turns=None, source_root=None,
        source_project_uuid=None, on_start=None):
    from hippo.agent import AgentResult, _kill_agent
    model = os.environ.get('HIPPO_MODEL') or model
    limit = config.get('max_tool_calls')
    if not isinstance(limit, int) or limit < 1:
        raise HippoError('max_tool_calls must be a positive integer')
    env = source_context.agent_environment(cwd, source_root, source_project_uuid)
    with tempfile.TemporaryDirectory(prefix='hippo-codex-') as temporary:
        root = Path(temporary)
        policy = root / 'policy.json'
        receipt = root / 'receipt.json'
        policy.write_text(json.dumps({'cwd': str(cwd), 'read_roots': list(map(str, add_dirs)),
                                     'allow': allow, 'deny': deny, 'prefixes': list(bash_prefixes),
                                     'max_tool_calls': limit, 'receipt': str(receipt)}))
        # Explicit module path works for pipx and the stable plugin engine copy.
        code = 'import sys; sys.path.insert(0, ' + repr(str(Path(__file__).resolve().parent.parent)) + '); from hippo.codex_tools import main; main()'
        settings = {
            'approval_policy': 'never', 'default_permissions': 'hippo',
            'permissions.hippo.filesystem': {':minimal': 'read'},
            'permissions.hippo.network.enabled': False,
            'features.shell_tool': False, 'features.hooks': False,
            'features.plugins': False, 'features.apps': False,
            'features.multi_agent': False, 'web_search': 'disabled',
            'project_doc_max_bytes': 0, 'skills.include_instructions': False,
            'skills.bundled.enabled': False,
            'mcp_servers': {'hippo': {'command': sys.executable, 'args': ['-c', code, str(policy)],
                                    'required': True, 'tool_timeout_sec': 90,
                                    'tools': {'memory': {'approval_mode': 'approve'}},
                                    'env': {k: v for k, v in env.items() if k.startswith('HIPPO_')}}},
        }
        def toml(value):
            if isinstance(value, dict):
                return '{' + ','.join(json.dumps(k) + '=' + toml(v) for k,v in value.items()) + '}'
            return json.dumps(value)
        cmd = ['codex', '--strict-config', 'exec', '--json', '--ephemeral', '--ignore-user-config', '--ignore-rules',
               '--skip-git-repo-check']
        for key, value in settings.items():
            cmd += ['-c', key + '=' + toml(value)]
        if model:
            cmd += ['--model', model]
        cmd += ['-']
        prompt += '\n\nCodex worker tool mapping: use the hippo MCP memory tool for ALL file operations and Hippo commands. Read/Glob/Grep correspond to read/list/search (literal search); Write/Edit correspond to write (complete content). Bash instructions mean action=command with a single literal Hippo command, never a shell. Paths in the task are absolute or relative to ' + str(cwd) + '. You may use at most ' + str(limit) + ' tool calls. Do not use native tools or other integrations.'
        try:
            # Empty cwd avoids loading project-local configuration or instructions.
            proc = subprocess.Popen(cmd, cwd=root, env=env, text=True, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        except OSError as e:
            raise HippoError(f'could not start Codex CLI: {e}', ['Install Codex CLI: `npm install -g @openai/codex@latest`.']) from e
        timed_out = False
        try:
            if on_start:
                on_start(proc.pid)
            try:
                output, error = proc.communicate(prompt, timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_agent(proc)
                output, error = proc.communicate()
        finally:
            if proc.poll() is None:
                _kill_agent(proc)
                proc.wait()
        count = json.loads(receipt.read_text()).get('tool_calls', 0) if receipt.exists() else 0
        info = dict(model=model or 'default', max_turns=None, tool_calls=count, max_tool_calls=limit)
        if timed_out:
            return AgentResult(False, error=f'timed out after {timeout // 60} minutes', **info)
        if count > limit:
            return AgentResult(False, error=f'stopped at the {limit}-tool-call limit', subtype='error_tool_limit', **info)
        completed, text, failure = False, '', ''
        for line in output.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get('type') == 'turn.completed':
                completed = True
            if event.get('type') in ('turn.failed', 'error'):
                failure = str(event.get('error') or event.get('message') or event)
            item = event.get('item', {})
            if event.get('type') == 'item.completed' and item.get('type') == 'agent_message':
                text = item.get('text', '')
        if proc.returncode or not completed or failure:
            return AgentResult(False, text=text, error=(failure or error[-2000:] or 'Codex exited without a completed turn') + '\nIf the CLI rejects an option or configuration, update it with `npm install -g @openai/codex@latest`.', **info)
        return AgentResult(True, text=text, **info)
