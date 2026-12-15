"""Validate the PR batch with synthetic data, without the production application."""

import argparse
import importlib.util
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[2]


def snapshot_source(root, destination):
    """Read committed code only; never copy a live installation's runtime state."""
    revision = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'],
                              capture_output=True, check=True, timeout=30).stdout.decode('ascii').strip()
    if not re.fullmatch(r'[0-9a-f]{40,64}', revision):
        raise ValueError('Invalid source revision')
    result = subprocess.run(['git', '-C', str(root), 'archive', '--format=zip', revision],
                            capture_output=True, check=True, timeout=120)
    blocked_directories = {'.git', '.credentials', '.auth_cache', 'instance', 'data', 'output',
                           'logs', 'backups', 'recovered'}
    blocked_files = {'environment.json', 'estrutura_regionais.json', 'servidores.json',
                     'admin_baseline.json', 'zabbix_config.json', 'certificate_disk_report_acrab.json',
                     'conexoes.txt', '.env'}
    blocked_suffixes = {'.dump', '.db', '.sqlite', '.sqlite3', '.pem', '.key', '.pfx', '.p12'}
    destination = destination.resolve()
    with ZipFile(io.BytesIO(result.stdout)) as archive:
        entries = []
        for info in archive.infolist():
            path = PurePosixPath(info.filename)
            if (not path.parts or path.is_absolute() or '..' in path.parts or '\\' in info.orig_filename
                    or any(':' in part or '\\' in part for part in path.parts)
                    or stat.S_ISLNK(info.external_attr >> 16)):
                raise ValueError('Unsafe source archive')
            if (path.parts[0].casefold() in blocked_directories or path.as_posix().casefold() in blocked_files
                    or path.suffix.lower() in blocked_suffixes):
                continue
            entries.append((info, path))
        for info, path in entries:
            target = destination.joinpath(*path.parts)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open('xb') as output:
                    shutil.copyfileobj(source, output)
    (destination / 'output').mkdir(parents=True, exist_ok=True)
    return revision


UNIT = """
import sys, unittest
sys.path[:0] = ['src', '.']
suite = unittest.defaultTestLoader.discover('tests', top_level_dir='.')
result = unittest.TextTestRunner().run(suite)
sys.exit(not result.wasSuccessful())
"""
CONTRACTS = """
import pathlib, sys, types, unittest
config = types.ModuleType('config')
config.PROJECT_ROOT = pathlib.Path.cwd()
sys.modules['config'] = config
patterns = [
    'access_review*_test.py', 'alertad*_test.py', 'admin*_test.py',
    'fortinet_monitoring_test.py',
    'firewall_releases_test.py', 'secure_regional_consumers_test.py',
    'certificate*_test.py', 'operational_certificate*_test.py',
    'notification*_test.py', 'operational_notification*_test.py',
    'operational_readers_audit_test.py', 'vm*_test.py', 'operational_vm*_test.py',
    'navigation_performance_test.py', 'web_config_import_test.py', 'pr_batch_validation_test.py',
]
loader = unittest.defaultTestLoader
suite = unittest.TestSuite(loader.discover('tests/unit', pattern=p, top_level_dir='.') for p in patterns)
result = unittest.TextTestRunner().run(suite)
sys.exit(not result.wasSuccessful())
"""
FIREWALL = """
import os, pathlib, shutil, sys, tempfile, unittest
from unittest.mock import patch
root = pathlib.Path.cwd()
with tempfile.TemporaryDirectory(prefix='sentinel-pr-firewall-') as directory:
    sandbox = pathlib.Path(directory)
    (sandbox / 'templates').mkdir()
    shutil.copyfile(root / 'templates/firewalls.html', sandbox / 'templates/firewalls.html')
    os.environ['AUTOMACAO_PUBLIC_BASE'] = directory
    with patch('core.environment_loader.load_environment_file', return_value={}):
        import config
    config.PROJECT_ROOT = sandbox
    config.ENV_CONFIG = {}
    import services.access_review_v1.settings as settings
    settings.DATA_ROOT = sandbox / 'access_review'
    with patch('utils_paths.get_base_dir', return_value=sandbox), \
         patch('threading.Thread.start', side_effect=AssertionError('Unexpected worker')), \
         patch('socket.socket.connect', side_effect=AssertionError('Unexpected network')), \
         patch('subprocess.check_call', side_effect=AssertionError('Unexpected install')):
        import web_config
        suite = unittest.defaultTestLoader.loadTestsFromNames([
            'tests.unit.firewall_refresh_fallback_test', 'tests.unit.fortianalyzer_admin_visibility_test'])
        result = unittest.TextTestRunner().run(suite)
    sys.exit(not result.wasSuccessful())
"""


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node', help='Optional Node executable.')
    parser.add_argument('--stage', choices=('engines', 'contracts', 'firewall', 'frontend'),
                        action='append', help='Run only selected stages; omitted runs the complete batch.')
    args = parser.parse_args()
    stages = []

    def selected(name):
        return not args.stage or name in args.stage

    def run(name, command, cwd, env):
        print('VALIDATING ' + name, flush=True)
        result = subprocess.run(command, cwd=cwd, env=env, text=True, encoding='utf-8',
                                errors='replace', capture_output=True, timeout=600)
        stages.append({'stage': name, 'passed': result.returncode == 0})
        print(result.stdout[-2000:], end='')
        print(result.stderr[-8000:], end='')
        if result.returncode:
            raise RuntimeError(name)

    try:
        with tempfile.TemporaryDirectory(prefix='sentinel-pr-batch-') as directory:
            source_root = Path(directory) / 'source'
            revision = snapshot_source(ROOT, source_root)
            print(json.dumps({'source_commit': revision, 'runtime_state_copied': False}), flush=True)
            env = dict(os.environ, AUTOMACAO_PUBLIC_BASE=directory, PYTHONPATH=str(source_root), PYTHONDONTWRITEBYTECODE='1',
                       PYTHONIOENCODING='utf-8', SECRET_KEY='synthetic-pr-batch-only',
                       SENTINEL_SOFIA_ENABLED='false')
            if selected('engines'):
                for version in ('v2', 'v1'):
                    run('AlertAD ' + version, [sys.executable, '-B', '-c', UNIT],
                        source_root / ('services/alertad_' + version), env)
            if selected('contracts'):
                run('Integrated contracts and SQL protections', [sys.executable, '-B', '-c', CONTRACTS], source_root, env)
            if selected('firewall'):
                run('Isolated firewall refresh', [sys.executable, '-B', '-c', FIREWALL], source_root, env)
            spec = importlib.util.spec_from_file_location('pr_batch_runtime',
                                                        source_root / 'services/alertad_v2/scripts/validate_release.py')
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            node, overrides = module.javascript_runtime(args.node) if selected('frontend') else (None, {})
            js = """
const m = await import('./tests/unit/admin_monitor_frontend_test.mjs');
for (const name of ['runOverviewRegression', 'runPasswordExpiryDisplayRegression',
    'runAccountSortingRegression', 'runDetailPaginationRegression',
    'runFortinetTabRefreshRegression', 'runGlobalRefreshRegression']) await m[name]();
const bell = await import('./tests/unit/notification_state_primary_ui_test.mjs');
await bell.run();
console.log('Frontend: 7 regression scenarios OK');
"""
            if selected('frontend'):
                run('Frontend and SQL bell failures', [node, '--input-type=module', '-e', js], source_root,
                    dict(env, **overrides))
        print(json.dumps({'status': 'OK', 'stages': stages, 'synthetic_data_only': True,
                          'complete_batch': not args.stage,
                          'production_readiness_not_asserted': True}))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({'status': 'FAILED', 'error_type': type(exc).__name__, 'stages': stages}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
