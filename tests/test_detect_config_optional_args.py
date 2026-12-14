"""Original claim C001: actual no-argument bootstrap in an owned fresh process."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("case", ["both", "workspace-only", "sessions-only", "neither",
                                  "partial", "full-cli", "env-auto", "env-auto-full", "cli-env-auto"])
def test_optional_config_initializes_real_routes_with_correct_precedence(tmp_path, case):
    root = Path(__file__).resolve().parents[1]
    # Do not inherit native runtime roots, credentials, or user configuration.
    environment = {key: value for key, value in os.environ.items()
                   if key in {"PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TMP", "TEMP", "LANG"}}
    environment.update(HOME=str(tmp_path), USERPROFILE=str(tmp_path),
                       CLAWMETRY_HOME=str(tmp_path / "cm-home"), CLAWMETRY_NO_CLOUD="1",
                       PYTHONPATH=str(root), CLAWMETRY_LOCAL_STORE_PATH=str(tmp_path / "events.duckdb"))
    program = r'''
import argparse,json,os
from pathlib import Path
from unittest.mock import patch
import dashboard as d
from clawmetry import sync
root=Path.cwd()
case=os.environ['BOOTSTRAP_CASE']
data=root/'native'
data.mkdir()
workspace=data/'workspace'
sessions=data/'agents/main/sessions'
if case not in ('sessions-only','neither'): workspace.mkdir()
if case not in ('workspace-only','neither'): sessions.mkdir(parents=True)
logs=root/'logs';logs.mkdir()
args=None
if case=='partial': args=argparse.Namespace(data_dir=str(data))
if case=='full-cli':
    args=argparse.Namespace(workspace=str(workspace),sessions_dir=str(sessions),
                            log_dir=str(logs),name='CLI user',data_dir=str(data),openclaw_dir=None)
expected_workspace=workspace if workspace.exists() else root
expected_sessions=sessions if sessions.exists() else root/'.openclaw/agents/main/sessions'
if case in ('env-auto','env-auto-full','cli-env-auto'):
    for key,folder in [('OPENCLAW_HOME','environment-workspace'),
                       ('OPENCLAW_SESSIONS_DIR','environment-sessions'),
                       ('OPENCLAW_LOG_DIR','environment-logs')]:
        value=root/folder;value.mkdir();os.environ[key]=str(value)
    os.environ['OPENCLAW_USER']='Environment user'
    expected_workspace=Path(os.environ['OPENCLAW_HOME'])
    expected_sessions=Path(os.environ['OPENCLAW_SESSIONS_DIR'])
if case=='env-auto-full':
    args=argparse.Namespace(workspace=None,sessions_dir=None,log_dir=None,name=None)
if case=='cli-env-auto':
    args=argparse.Namespace(workspace=str(workspace),sessions_dir=str(sessions),
                            log_dir=str(logs),name='CLI user')
    expected_workspace=workspace;expected_sessions=sessions
before=None if args is None else vars(args).copy()
d.WORKSPACE=None;d.WORKSPACE_EXPLICIT=False
with patch.object(d,'_auto_detect_data_dir',return_value=str(data)), \
     patch.object(d,'_detect_workspace_from_config',return_value=None), \
     patch.object(d,'_get_log_dirs',return_value=[str(logs)]), \
     patch.object(sync,'_family_adapter_classes',return_value=[]):
    d.detect_config(args)
assert d.WORKSPACE==str(expected_workspace),(case,d.WORKSPACE,expected_workspace)
assert d.SESSIONS_DIR==str(expected_sessions),(case,d.SESSIONS_DIR,expected_sessions)
assert d.MEMORY_DIR==str(expected_workspace/'memory')
expected_name='CLI user' if case in ('full-cli','cli-env-auto') else ('Environment user' if case in ('env-auto','env-auto-full') else 'You')
assert d.USER_NAME==expected_name
expected_logs=Path(os.environ['OPENCLAW_LOG_DIR']) if case in ('env-auto','env-auto-full') else logs
assert d.LOG_DIR==str(expected_logs)
assert (None if args is None else vars(args))==before,'Automatic detection mutated caller arguments'
rules={str(rule) for rule in d.app.url_map.iter_rules()}
assert '/api/bootstrap' in rules and '/api/cloud-status' in rules and len(rules)>100
with d.app.test_client() as client:
    response=client.get('/api/cloud-status')
    assert response.status_code==200,(response.status_code,response.get_json())
    assert response.get_json()['configured'] is False
print(json.dumps({'case':case,'registered_routes':len(rules),'status':response.status_code}))
'''
    environment["BOOTSTRAP_CASE"] = case
    result = subprocess.run([sys.executable, "-c", program], cwd=tmp_path, env=environment,
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    record = json.loads(result.stdout.splitlines()[-1])
    assert record["case"] == case and record["status"] == 200
