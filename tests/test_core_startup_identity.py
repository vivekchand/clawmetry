"""Startup SDK identity is pinned to actual loaded core, never late metadata.

AC-PROM-004.1: compatibility prerequisite for durable adapter handoff.
This does not qualify native runtime paging, controls or released artifacts.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def owned_environment(root, source):
    environment = {key: value for key, value in os.environ.items()
                   if key in {"PATH", "SYSTEMROOT", "WINDIR", "TMPDIR", "TMP", "TEMP", "LANG"}}
    environment.update(HOME=str(root), USERPROFILE=str(root), CLAWMETRY_HOME=str(root / "owned-home"),
                       CLAWMETRY_NO_CLOUD="1", PYTHONPATH=str(source))
    return environment


@pytest.mark.parametrize("scenario", ["fresh", "reload", "late-helper", "stampless-reload",
                                      "cached-dashboard", "cached-sync", "external-wrapper",
                                      "initializer", "old-initializer", "oversized-source",
                                      "unknown-version", "malformed-receipt", "future-contract",
                                      "missing-helper"])
def test_actual_package_import_preserves_startup_identity(tmp_path, scenario):
    repository = Path(__file__).resolve().parents[1]
    package = tmp_path / "clawmetry"
    package.mkdir()
    current = (repository / "clawmetry/__init__.py").read_text()
    (package / "__init__.py").write_text(current)
    (package / "core_identity.py").write_bytes((repository / "clawmetry/core_identity.py").read_bytes())
    (tmp_path / "dashboard.py").write_text('__version__ = "0.12.961"\n')
    (tmp_path / "sync.py").write_text("# owned unrelated file\n")
    program = r'''
import importlib,json,sys,types
from pathlib import Path
root=Path.cwd();package=root/'clawmetry';scenario=sys.argv[1]
current=(package/'__init__.py').read_text()
old='__version__="0.12.961"\n'  # Inert legacy parent lacking the new startup path.
if scenario in ('late-helper','stampless-reload'):
    (package/'__init__.py').write_text(old)
    import clawmetry
    assert '_CORE_STARTUP_IDENTITY' not in vars(clawmetry)
    if scenario=='stampless-reload':
        (package/'__init__.py').write_text(current)
        importlib.invalidate_caches();importlib.reload(clawmetry)
elif scenario in ('cached-dashboard','cached-sync','external-wrapper'):
    name='clawmetry.sync' if scenario=='cached-sync' else 'dashboard'
    cached=types.ModuleType(name)
    cached.__file__=str(root/'external/dashboard.py' if scenario=='external-wrapper' else
                        package/'sync.py' if scenario=='cached-sync' else root/'dashboard.py')
    cached.__version__='0.12.961'
    sys.modules[name]=cached
elif scenario in ('initializer','old-initializer'):
    source='__version__="0.12.961"\nimport clawmetry\n'
    script=root/'dashboard.py';script.write_text(source)
    code=compile(source,str(script),'exec',dont_inherit=True,optimize=sys.flags.optimize)
    if scenario=='old-initializer':
        script.write_text(source.replace('0.12.961','0.12.962'))
    active=types.ModuleType('dashboard');active.__file__=str(script)
    sys.modules['dashboard']=active
    exec(code,vars(active))
elif scenario=='oversized-source':
    (root/'dashboard.py').write_text('__version__="0.12.961"\n'+('#'* (8*1024*1024)))
elif scenario=='unknown-version':
    (root/'dashboard.py').write_text('# no released version\n')
elif scenario=='missing-helper':
    (package/'core_identity.py').unlink()
import clawmetry
if scenario=='missing-helper':
    assert clawmetry.__version__=='0.12.961'
    assert clawmetry._CORE_STARTUP_IDENTITY[3]=='restart_required'
    print(json.dumps({'scenario':scenario,'ready':False}));raise SystemExit(0)
from clawmetry.core_identity import loaded_core_identity
if scenario in ('malformed-receipt','future-contract'):
    receipt=clawmetry._CORE_STARTUP_IDENTITY
    clawmetry._CORE_STARTUP_IDENTITY=(True,)+receipt[1:] if scenario=='malformed-receipt' else (
        receipt[0],receipt[1],('core-startup/1','unreleased-paging/1'),receipt[3],receipt[4])
    importlib.reload(clawmetry)
if scenario=='reload':
    receipt=clawmetry._CORE_STARTUP_IDENTITY
    assert loaded_core_identity()['ready']
    (root/'dashboard.py').write_text('__version__="0.12.962"\n')
    importlib.reload(clawmetry)
    assert clawmetry._CORE_STARTUP_IDENTITY is receipt
    assert receipt[1]=='0.12.961'
    assert clawmetry.__version__=='0.12.962'
result=loaded_core_identity()
expected=scenario in ('fresh','external-wrapper','initializer')
assert result['ready'] is expected,(scenario,result)
assert not expected or result['contracts']==('core-startup/1',)
if scenario=='late-helper':assert '_CORE_STARTUP_IDENTITY' not in vars(clawmetry)
if scenario=='old-initializer':assert clawmetry.__version__=='0.12.962'
print(json.dumps({'scenario':scenario,'ready':result['ready']}))
'''
    result = subprocess.run([sys.executable, "-c", program, scenario], cwd=tmp_path,
                            env=owned_environment(tmp_path, tmp_path), capture_output=True,
                            text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1])["scenario"] == scenario


@pytest.mark.parametrize("start", ["import-dashboard", "console", "direct-dashboard", "module-daemon", "direct-daemon"])
def test_supported_dashboard_initialization_paths_are_usable(tmp_path, start):
    repository = Path(__file__).resolve().parents[1]
    # Observe the actual receipt at exit without importing core before the
    # real script. Own daemon probes stop at function entry before its body.
    (tmp_path / "sitecustomize.py").write_text(r'''
import atexit,json,os,sys,time
try:import resource
except ImportError:resource=None
started=time.perf_counter();compiles=0;daemon_stopped=False
def audit(event,args):
    global compiles
    if event=='compile':
        try:frame=sys._getframe(1)
        except ValueError:return
        if frame.f_code.co_name=='_active_source_matches' and frame.f_code.co_filename.endswith('/clawmetry/core_identity.py'):
            compiles+=1
sys.addaudithook(audit)
def report():
    helper=sys.modules.get('clawmetry.core_identity')
    result=helper.loaded_core_identity() if helper else {'ready':False}
    usage=resource.getrusage(resource.RUSAGE_SELF) if resource else None
    result.update(compiles=compiles,daemon_stopped=daemon_stopped,wall=time.perf_counter()-started,
                  cpu=usage.ru_utime+usage.ru_stime if usage else None,peak_rss=usage.ru_maxrss if usage else None)
    print('OWNED_SDK_EXIT='+json.dumps(result))
atexit.register(report)
if os.environ.get('OWNED_SDK_STOP_DAEMON')=='1':
    def stop_before_daemon_body(frame,event,arg):
        global daemon_stopped
        if (event=='call' and frame.f_code.co_name=='run_daemon'
                and os.path.realpath(frame.f_code.co_filename)==os.environ['OWNED_SDK_DAEMON_PATH']):
            daemon_stopped=True
            sys.setprofile(None)
            raise SystemExit(0)
    sys.setprofile(stop_before_daemon_body)
''')
    if start == "direct-dashboard":
        command = [sys.executable, str(repository / "dashboard.py"), "--version"]
    elif start == "module-daemon":
        command = [sys.executable, "-m", "clawmetry.sync"]
    elif start == "direct-daemon":
        command = [sys.executable, str(repository / "clawmetry/sync.py")]
    else:
        program = ("import dashboard\n" if start == "import-dashboard" else
                   "import sys,clawmetry\nsys.argv=['clawmetry','--version']\n"
                   "try:clawmetry.main()\nexcept SystemExit as error:assert error.code in (0,None)\n")
        program += ("from clawmetry.core_identity import loaded_core_identity\n"
                    "assert loaded_core_identity()['ready'],loaded_core_identity()\nprint('owned-sdk-ready')\n")
        command = [sys.executable, "-c", program]
    environment = owned_environment(tmp_path, repository)
    environment["PYTHONPATH"] = str(tmp_path) + os.pathsep + str(repository)
    if start in ("module-daemon", "direct-daemon"):
        environment["OWNED_SDK_STOP_DAEMON"] = "1"
        environment["OWNED_SDK_DAEMON_PATH"] = str((repository / "clawmetry/sync.py").resolve())
    result = subprocess.run(command, cwd=tmp_path, env=environment,
                            capture_output=True, text=True, timeout=45, check=False)
    assert result.returncode == 0, result.stderr
    proof = next(line for line in result.stdout.splitlines() if line.startswith("OWNED_SDK_EXIT="))
    receipt = json.loads(proof.split("=", 1)[1])
    assert receipt["ready"] is True
    assert receipt["compiles"] == (1 if start in ("import-dashboard", "direct-dashboard", "direct-daemon") else 0)
    assert receipt["daemon_stopped"] is (start in ("module-daemon", "direct-daemon"))
