import json
import shutil
import subprocess
import sys

import pytest

from hippo import agent, config, paths
from hippo.codex_tools import Tools
from tests.conftest import FAKES


@pytest.fixture
def worker(tmp_path):
    repo = tmp_path / 'source'; repo.mkdir()
    memory = tmp_path / 'memory'; memory.mkdir()
    policy = {'cwd': str(memory), 'read_roots': [str(repo)],
              'allow': [agent.abs_rule('Edit', memory, '/features/**')],
              'deny': [agent.abs_rule('Edit', memory, '/features/**/feature.json')],
              'prefixes': [], 'max_tool_calls': 20, 'receipt': str(tmp_path / 'receipt.json')}
    return Tools(policy), repo, memory


def test_worker_reads_source_but_never_writes_it(worker):
    tool, repo, memory = worker
    (repo / 'app.py').write_text('hello')
    assert tool.call({'action':'read', 'path':str(repo / 'app.py')}) == 'hello'
    with pytest.raises(ValueError):
        tool.call({'action':'write', 'path':str(repo / 'app.py'), 'content':'bad'})
    assert (repo / 'app.py').read_text() == 'hello'
    tool.call({'action':'write', 'path':'features/demo/overview.md', 'content':'docs'})
    assert (memory / 'features/demo/overview.md').read_text() == 'docs'
    with pytest.raises(ValueError):
        tool.call({'action':'write', 'path':'features/demo/feature.json', 'content':'{}'})


def test_worker_rejects_secrets_symlinks_and_shell(worker, tmp_path):
    tool, repo, memory = worker
    (repo / '.env').write_text('secret')
    (repo / 'link').symlink_to(repo / '.env')
    for p in (repo / '.env', repo / 'link', tmp_path / 'outside'):
        with pytest.raises(ValueError):
            tool.call({'action':'read', 'path':str(p)})
    assert '.env' not in tool.call({'action':'list', 'path':str(repo)})
    with pytest.raises(ValueError):
        tool.call({'action':'command', 'command':'echo hacked'})


def test_worker_budget_is_enforced(worker):
    tool, repo, memory = worker
    tool.policy['max_tool_calls'] = 1
    tool.call({'action':'list'})
    with pytest.raises(ValueError, match='limit'):
        tool.call({'action':'list'})


@pytest.fixture
def codex(tmp_path, monkeypatch):
    bin = tmp_path / 'bin'; bin.mkdir()
    shutil.copy(FAKES / 'codex', bin / 'codex'); (bin / 'codex').chmod(0o755)
    import os
    monkeypatch.setenv('PATH', str(bin) + os.pathsep + os.environ['PATH'])
    log = tmp_path / 'codex.log'; monkeypatch.setenv('FAKE_CODEX_LOG', str(log))
    config.save({'agent':'codex'})
    return log


def run(tmp_path):
    return agent.run('test', cwd=tmp_path, add_dirs=[], tools=[], allow=[], deny=[])


def test_runner_dispatch_and_restrictions(codex, tmp_path):
    result = run(tmp_path)
    assert result.ok and result.text == 'fake'
    assert result.cost_usd is None and result.max_turns is None
    call = json.loads(codex.read_text().splitlines()[-1])
    argv = call['argv']
    assert '--ignore-user-config' in argv and '--ignore-rules' in argv
    assert 'features.hooks=false' in argv
    assert 'features.shell_tool=false' in argv
    assert 'permissions.hippo.filesystem={":minimal"="read"}' in argv
    assert '--dangerously-bypass-hook-trust' not in argv
    assert call['hippo_agent'] == '1'


def test_runner_rejects_missing_completion(codex, tmp_path, monkeypatch):
    f = tmp_path / 'events.json'; f.write_text('[]')
    monkeypatch.setenv('FAKE_CODEX_EVENTS', str(f))
    assert not run(tmp_path).ok


def test_runner_rejects_failed_process(codex, tmp_path, monkeypatch):
    monkeypatch.setenv('FAKE_CODEX_EXIT','1')
    assert not run(tmp_path).ok


def test_codex_manifest_and_marketplace():
    from pathlib import Path
    root=Path(__file__).parent.parent
    manifest=json.loads((root/'plugin.json').read_text())
    catalog=json.loads((root/'.agents/plugins/marketplace.json').read_text())
    assert manifest['name']==catalog['plugins'][0]['name']=='hippo'
    assert catalog['plugins'][0]['source']['path']=='./'
    hooks=json.loads((root/'hooks/codex.json').read_text())
    assert '--host codex' in hooks['hooks']['SessionStart'][0]['hooks'][0]['command']


def test_private_mcp_protocol_runs_as_subprocess(worker, tmp_path):
    tool, repo, memory = worker
    (repo / 'app.py').write_text('hello')
    policy=tmp_path/'policy.json'; policy.write_text(json.dumps(tool.policy))
    requests=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2024-11-05'}},
              {'jsonrpc':'2.0','method':'notifications/initialized'},
              {'jsonrpc':'2.0','id':2,'method':'tools/list'},
              {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'memory','arguments':{'action':'read','path':str(repo/'app.py')}}}]
    result=subprocess.run([sys.executable,'-m','hippo.codex_tools',str(policy)],
                          input='\n'.join(map(json.dumps,requests))+'\n',
                          capture_output=True,text=True,timeout=10)
    assert result.returncode==0, result.stderr
    replies=list(map(json.loads,result.stdout.splitlines()))
    assert len(replies)==3
    assert replies[1]['result']['tools'][0]['name']=='memory'
    assert replies[2]['result']['content'][0]['text']=='hello'
