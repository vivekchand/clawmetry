"""Process evidence must not turn saved records or helpers into live agents."""
from types import SimpleNamespace

import pytest

from clawmetry import runtime_presence as rp


@pytest.mark.parametrize('exe,argv,want', [
    ('/usr/bin/codex', ['codex', '-a', 'never'], ('codex', 'cli')),
    (r'C:\tools\CODEX.EXE', ['codex.exe', 'app-server'], ('codex', 'service')),
    ('/Applications/Devin.app/Contents/MacOS/Devin', ['Devin'], ('devin', 'app')),
    (r'C:\Apps\Cursor\Cursor.exe', ['Cursor.exe'], ('cursor', 'app')),
    ('/usr/bin/claude', ['claude', '-p', 'hello'], ('claude_code', 'cli')),
    ('/home/user/.local/share/claude/versions/2.1.211', ['claude'], ('claude_code', 'cli')),
    ('/usr/bin/devin', ['devin'], ('devin', None)),
    ('/usr/bin/node', ['openclaw-gateway'], ('openclaw', 'service')),
    ('/usr/bin/node', ['node', '--max-old-space-size=8192', '/opt/node_modules/openclaw/dist/index.js', 'gateway'], ('openclaw', 'service')),
    (r'C:\Node\node.exe', ['node', r'C:\node_modules\@anthropic-ai\claude-code\cli.js'], ('claude_code', 'cli')),
    ('/usr/bin/node', ['node', '/node_modules/@openai/codex/bin/codex.js'], ('codex', 'cli')),
    ('/usr/bin/codex', ['codex', 'sandbox', '--', 'echo'], None),
    ('/usr/bin/codex-code-mode-host', ['codex-code-mode-host'], None),
    ('/System/CursorUIViewService', ['CursorUIViewService'], None),
    ('/Applications/Claude.app/Contents/MacOS/Claude', ['Claude'], None),
    (r'C:\Apps\AnthropicClaude\Claude.exe', ['Claude.exe'], None),
    (r'C:\Program Files\Claude\Claude.exe', ['Claude.exe'], None),
    ('/Applications/Devin.app/Contents/MacOS/Devin', ['Devin', '--type=renderer'], None),
    ('/usr/bin/python', ['python', '-c', 'codex openclaw claude'], None),
    ('/usr/bin/node', ['node', '--eval', '/node_modules/openclaw/dist/index.js gateway'], None),
    ('/usr/bin/node', ['node', '--require', '/node_modules/openclaw/dist/index.js', 'gateway'], None),
    ('/usr/bin/node', ['node', '/tmp/other.js', '/node_modules/openclaw/dist/index.js', 'gateway'], None),
])
def test_executed_identity_only(exe, argv, want):
    assert rp.identify(exe, argv) == want


def test_node_script_symlink_resolves_to_executed_package(monkeypatch):
    monkeypatch.setattr(rp.os.path, 'realpath', lambda value: '/opt/lib/node_modules/openclaw/openclaw.mjs')
    assert rp.identify('/usr/bin/node', ['node', '/opt/bin/openclaw', 'gateway']) == ('openclaw', 'service')


def _process(exe='/usr/bin/codex', argv=None, **changes):
    info = {'pid': 42, 'exe': exe, 'cmdline': argv or [exe],
            'status': 'sleeping', 'uids': SimpleNamespace(real=1000)}
    info.update(changes)
    return SimpleNamespace(info=info)


@pytest.fixture
def scan(monkeypatch):
    import psutil
    monkeypatch.setattr(rp, '_cache', None)
    monkeypatch.setattr(rp.os, 'getuid', lambda: 1000, raising=False)
    def run(processes):
        def iterate(**kwargs):
            return iter(processes)
        iterate.cache_clear = lambda: None
        monkeypatch.setattr(psutil, 'process_iter', iterate)
        rp._cache = None
        return rp.observed()
    return run


def test_positive_does_not_count_work_and_redacts_identity(scan):
    result = scan([_process(), _process(argv=['codex', 'app-server'])])
    assert result['codex']['state'] == 'present'
    assert result['codex']['roles'] == ['cli', 'service']
    assert set(result['codex']) == {'state', 'roles', 'observed_at'}
    assert result['claude_code']['state'] == 'not_observed'
    assert '42' not in str({k: v for k, v in result['codex'].items() if k != 'observed_at'})


def test_incomplete_walk_never_declares_absence(scan):
    result = scan([_process(), _process(exe=None, cmdline=None)])
    assert result['codex']['state'] == 'present'
    assert result['claude_code']['state'] == 'unknown'


def test_other_users_and_dead_processes_do_not_establish_presence(scan):
    result = scan([_process(uids=SimpleNamespace(real=2000)), _process(status='zombie')])
    assert result['codex']['state'] == 'not_observed'


def test_scan_budget_exhaustion_preserves_positive_evidence(scan, monkeypatch):
    monkeypatch.setattr(rp, 'MAX_PROCESSES', 1)
    result = scan([_process(), _process(exe='/usr/bin/claude')])
    assert result['codex']['state'] == 'present'
    assert result['claude_code']['state'] == 'unknown'


def test_failed_walk_is_unknown(monkeypatch):
    import psutil
    monkeypatch.setattr(rp, '_cache', None)
    def denied(**kwargs):
        raise psutil.AccessDenied(42)
    monkeypatch.setattr(psutil, 'process_iter', denied)
    assert all(v['state'] == 'unknown' for v in rp.observed().values())
    assert rp.for_runtime('goose')['state'] == 'unknown'


def test_shared_cache_is_bounded_and_not_mutable(monkeypatch):
    calls = []
    clock = [100.0]
    monkeypatch.setattr(rp, '_cache', None)
    monkeypatch.setattr(rp.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(rp, '_scan', lambda: (calls.append(True) or {'codex': {'cli'}}, True))
    first = rp.observed();first['codex']['state'] = 'fake'
    assert rp.observed()['codex']['state'] == 'present'
    assert len(calls) == 1
    clock[0] += 31
    rp.observed()
    assert len(calls) == 2


def test_same_pid_changed_executable_does_not_keep_old_presence(monkeypatch):
    import psutil
    process = _process()
    current = ['/usr/bin/codex']
    clock = [100.0]
    clears = []
    def iterate(**kwargs):
        return iter([process])
    def clear():
        clears.append(True)
        process.info['exe'] = current[0]
        process.info['cmdline'] = [current[0]]
    iterate.cache_clear = clear
    monkeypatch.setattr(psutil, 'process_iter', iterate)
    monkeypatch.setattr(rp.os, 'getuid', lambda: 1000, raising=False)
    monkeypatch.setattr(rp.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(rp, '_cache', None)
    assert rp.observed()['codex']['state'] == 'present'
    current[0] = '/usr/bin/python'
    clock[0] += 31
    assert rp.observed()['codex']['state'] == 'not_observed'
    assert len(clears) == 2


def test_publication_does_not_trust_adapter_default_false(monkeypatch):
    from clawmetry import sync
    monkeypatch.setattr(rp, 'observed', lambda: {'codex': {'state': 'present', 'roles': ['cli'], 'observed_at': 1}})
    monkeypatch.setattr(sync, '_family_adapter_classes', lambda: [lambda: SimpleNamespace(detect=lambda: SimpleNamespace(
        name='codex', display_name='Codex', detected=True, running=False, session_count=2, workspace='/private'))])
    row = sync._detect_family_runtimes()[0]
    assert row['running'] is True and row['runningKnown'] is True
    assert row['sessionCount'] == 2


def test_current_process_without_history_is_published(monkeypatch):
    from clawmetry import sync
    p = {'state': 'present', 'roles': ['service'], 'observed_at': 1}
    monkeypatch.setattr(rp, 'observed', lambda: {'openclaw': p})
    monkeypatch.setattr(sync, '_family_adapter_classes', lambda: [])
    monkeypatch.setattr(sync, '_detect_runtimes_lite', lambda: [])
    row = sync._detect_runtimes_for_heartbeat()[0]
    assert row['id'] == 'openclaw' and row['sessions'] == 0
    assert row['presence'] == p


def test_record_only_probe_unknown_does_not_publish_false_liveness(monkeypatch):
    from clawmetry import sync
    monkeypatch.setattr(rp, 'observed', lambda: {})
    monkeypatch.setattr(sync, '_family_adapter_classes', lambda: [lambda: SimpleNamespace(detect=lambda: SimpleNamespace(
        name='goose', display_name='Goose', detected=True, running=False, session_count=2, workspace='/private'))])
    row = sync._detect_family_runtimes()[0]
    assert row['running'] is None and row['runningKnown'] is False
