"""One local validation entrypoint. Synthetic data only; no Rigel, AD or Graph."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


ROOT=Path(__file__).resolve().parents[3]
V2=ROOT/'services/alertad_v2'


def javascript_runtime(explicit=None):
    candidate=explicit or shutil.which('node')
    if candidate:
        return str(candidate),{}
    # VS Code's own code.cmd uses exactly this Node execution mode. No GUI,
    # browser, extension or server is launched.
    for base in (Path(os.environ.get('LOCALAPPDATA',''))/'Programs',Path(os.environ.get('ProgramFiles','C:/Program Files'))):
        executable=base/'Microsoft VS Code/Code.exe'
        launcher=base/'Microsoft VS Code/bin/code.cmd'
        if executable.is_file() and launcher.is_file() and 'ELECTRON_RUN_AS_NODE=1' in launcher.read_text(errors='replace'):
            return str(executable),{'ELECTRON_RUN_AS_NODE':'1'}
    raise RuntimeError('Node runtime missing; frontend validation cannot be claimed')


def security_review():
    changed=subprocess.run(['git','diff','--name-only','--diff-filter=ACMR'],cwd=ROOT,capture_output=True,text=True,check=True).stdout.splitlines()
    others=subprocess.run(['git','ls-files','--others','--exclude-standard'],cwd=ROOT,capture_output=True,text=True,check=True).stdout.splitlines()
    forbidden={'.db','.sqlite','.sqlite3','.pfx','.p12','.pem','.key','.evtx','.zip','.xlsx'}
    issues=[]
    checked=0
    pattern=re.compile(r'''(?i)(?:client_secret|password|access_token|refresh_token|api_key|secret_key)["']?\s*[:=]\s*(['"])([^'"\r\n]{8,})\1''')
    for name in sorted(set(changed+others)):
        path=ROOT/name
        if not path.is_file():
            continue
        if path.suffix.lower() in forbidden:
            issues.append({'file':name,'reason':'forbidden_artifact'})
            continue
        if path.stat().st_size>8*1024**2:
            issues.append({'file':name,'reason':'large_file_requires_review'})
            continue
        try:
            source=path.read_text(encoding='utf-8')
        except UnicodeError:
            issues.append({'file':name,'reason':'binary_requires_review'})
            continue
        checked+=1
        if re.search(r'-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----',source):
            issues.append({'file':name,'reason':'private_key_marker'})
        for match in pattern.finditer(source):
            value=match.group(2).casefold()
            if not any(marker in value for marker in ('fake','synthetic','example','test','dummy','placeholder','redacted')):
                issues.append({'file':name,'reason':'possible_secret_literal'})
    return {'checked_files':checked,'issues':issues,'limitation':'Heuristic source review, not a guarantee against every sensitive value.'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node',help='optional path to an installed Node executable')
    args=parser.parse_args()
    results=[]
    def run(name,command,cwd,*,extra_env=None,timeout=240):
        started=time.monotonic()
        print('VALIDATING '+name,flush=True)
        environment=os.environ.copy()
        environment.update(extra_env or {})
        result=subprocess.run(command,cwd=cwd,env=environment,text=True,capture_output=True,timeout=timeout)
        # Test fixtures are synthetic. Never print environment or config files.
        summary={'stage':name,'passed':result.returncode==0,'seconds':round(time.monotonic()-started,2)}
        results.append(summary)
        print(json.dumps(summary),flush=True)
        if result.returncode:
            print(result.stdout[-6000:])
            print(result.stderr[-6000:])
            raise RuntimeError(name+' failed')

    unit="import sys,unittest;sys.path[:0]=['src','.',"+repr(str(ROOT))+"];r=unittest.TextTestRunner().run(unittest.defaultTestLoader.discover('tests',top_level_dir='.'));sys.exit(not r.wasSuccessful())"
    root_tests="import sys,unittest;sys.path.insert(0,'.');s=unittest.TestSuite();l=unittest.defaultTestLoader;[s.addTests(l.discover('tests/unit',pattern=p,top_level_dir='.')) for p in ['alertad_notifications_test.py','admin_monitoring_test.py','alertad_v2_integration_test.py','admin_monitor_fortinet_regression_test.py','alertad_auth_index_test.py']];r=unittest.TextTestRunner().run(s);sys.exit(not r.wasSuccessful())"
    try:
        run('V2 core and recovery',[sys.executable,'-B','-c',unit],V2)
        run('V1 regression',[sys.executable,'-B','-c',unit],ROOT/'services/alertad_v1')
        run('Sentinel integrated contracts and permissions',[sys.executable,'-B','-c',root_tests],ROOT)
        node,environment=javascript_runtime(args.node)
        code="const m=await import('./tests/unit/admin_monitor_frontend_test.mjs');for(const n of ['runOverviewRegression','runPasswordExpiryDisplayRegression','runAccountSortingRegression','runDetailPaginationRegression','runFortinetTabRefreshRegression','runGlobalRefreshRegression'])await m[n]();"
        run('Approved frontend and Fortinet',[node,'--input-type=module','-e',code],ROOT,extra_env=environment)
        run('Synthetic integrated volume',[sys.executable,'-B',str(V2/'scripts/benchmark_pipeline.py'),'--events','50000','--integrated'],ROOT)
        run('Tracked whitespace',['git','diff','--check'],ROOT)
        review=security_review()
        print(json.dumps({'stage':'Candidate source security','review':review}),flush=True)
        if review['issues']:
            raise RuntimeError('candidate files require security review')
        print(json.dumps({'status':'OK','stages':results,'external_messages':0,'corporate_queries':0,
                          'limits':['No real browser visual acceptance','No production readiness claim','No native Rigel load replay']},indent=2))
        return 0
    except (RuntimeError,OSError,subprocess.SubprocessError) as exc:
        print(json.dumps({'status':'FAILED','error_type':type(exc).__name__,'stages':results,'external_messages':0}))
        return 1


if __name__=='__main__':
    raise SystemExit(main())
