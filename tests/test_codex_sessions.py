import io
import json

from hippo import claude_settings, codex_settings, config, hooks, paths, project, sessions, sync
from hippo.cli import main


def test_codex_settings_preserve_unrelated_hooks(git_repo):
    f = codex_settings.settings_file(git_repo)
    f.parent.mkdir()
    original = {'hooks': {'Stop': [{'hooks': [{'type':'command','command':'echo user'}]}]}}
    f.write_text(json.dumps(original))
    codex_settings.ensure(git_repo)
    once=f.read_bytes()
    codex_settings.ensure(git_repo)
    assert f.read_bytes()==once
    assert json.loads(once)['hooks']['SessionEnd'][0]['hooks'][0]['timeout']==3
    codex_settings.remove(git_repo)
    assert json.loads(f.read_text())==original


def test_codex_session_identity_and_end_receipt(fake_claude, git_repo, monkeypatch, capsys):
    assert main(['install','--no-schedule'])==0
    monkeypatch.chdir(git_repo)
    assert main(['link','--no-init'])==0
    p=project.current(git_repo)
    event={'session_id':'same-id','cwd':str(git_repo),'source':'startup'}
    monkeypatch.setattr('sys.stdin',io.StringIO(json.dumps(event)))
    hooks.main('session-start','codex')
    assert sessions.load_state(p,'codex-same-id')
    assert sessions.load_state(p,'same-id') is None
    monkeypatch.setattr('sys.stdin',io.StringIO(json.dumps(event)))
    hooks.main('session-end','codex')
    assert sessions.load_state(p,'codex-same-id')['ended_at']
    assert sessions.active_states(p)==[]
    assert sync.clean_stale_sessions()==1
    assert sessions.load_state(p,'codex-same-id') is None


def test_second_integration_refreshes_existing_repo(fake_claude, git_repo, monkeypatch):
    assert main(['install','--no-schedule'])==0
    monkeypatch.chdir(git_repo)
    assert main(['link','--no-init'])==0
    monkeypatch.setenv('HIPPO_INSTALL_HOST','codex')
    assert main(['install','--no-schedule'])==0
    assert config.agent()=='claude'
    assert codex_settings.settings_file(git_repo).exists()
    assert claude_settings.settings_file(git_repo).exists()
    assert '.codex/hooks.json' in (git_repo/'.gitignore').read_text()
    assert main(['unlink','--yes'])==0
    assert not codex_settings.settings_file(git_repo).exists()
