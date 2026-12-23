"""Confere isolamento e resume as saídas do executor mensal fictício."""
import argparse
import json
from pathlib import Path
import sys
from uuid import UUID
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parent
DATA_ROOT = ROOT / 'instance/access_review'
sys.path.insert(0, str(ROOT))


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def validate_fixture():
    if ROOT.name != 'Sentinel-Prova-Executor-PAD' or not (ROOT / 'PROVA-EXECUTOR.txt').is_file():
        raise ValueError('PACOTE_DE_PROVA_AUSENTE')
    for candidate in ('instance', 'instance/access_review', 'instance/access_review/runtime',
                      'instance/access_review/config', 'instance/access_review/dados'):
        if (ROOT / candidate).resolve() != ROOT / candidate:
            raise ValueError('DIRETORIO_REDIRECIONADO')
    if any((ROOT / 'instance' / name).exists() for name in
           ('access-review-storage.json', 'access-review-sql-only.json',
            'access-review-configuration-storage.json', 'access-review-configuration-sql-only.json')):
        raise ValueError('SELETOR_SQL_INESPERADO')
    config = DATA_ROOT / 'config'
    if (read_json(config / 'auditorias.json')['areas'] != ['linux']
            or read_json(config / 'sharepoint.json') != {'enabled': False}):
        raise ValueError('ESCOPO_DA_PROVA_DIVERGENTE')


def summarize(identifier, executor_code):
    from services.access_review_v1.documents import published_document
    from services.access_review_v1.persistence import JobStore
    from services.access_review_v1.storage import document_directory, execution_home

    runtime = DATA_ROOT / 'runtime'
    result = {'execution_id': identifier, 'executor_exit_code': executor_code, 'success': False,
              'executor_log': (runtime / f'automate-{identifier}.log').is_file(),
              'collector': None, 'document': None}
    try:
        job = JobStore(DATA_ROOT).get(identifier) or {}
        result['status'] = job.get('status')
        result['outcome'] = job.get('meta', {}).get('outcome')
        result['executor_result_code'] = (job.get('result') or {}).get('code')
        collector = runtime / f'{identifier}-collector-linux-1.json'
        if collector.is_file():
            data = read_json(collector)
            result['collector'] = {key: data.get(key) for key in ('code', 'stage', 'returncode', 'exception_types')}
        if executor_code == 0 and result['outcome'] == 'success':
            registry = read_json(document_directory(DATA_ROOT, identifier) / 'manifest.json')
            names = [Path(name).name for name in registry['documents'] if name.startswith('Linux/')]
            (filename,) = names
            path = published_document(DATA_ROOT, identifier, 'linux', filename)
            home = execution_home(DATA_ROOT, identifier)
            users = read_json(home / 'dados/execucoes/Linux/Dados-AuditoriaLinux.json')
            counts = {system: len({row['Login'] for row in users[system]} &
                                  {f'{system.title()}-ficticio-{n:02d}' for n in range(1, 19)})
                      for system in ('zabbix', 'grafana')}
            with ZipFile(path) as document:
                images = sum(name.startswith('word/media/auditoria_linux_') for name in document.namelist())
                result['users_found_in_collection'] = counts
                result['document'] = {'images_found': images,
                                      'path': path.relative_to(DATA_ROOT).as_posix()}
                result['success'] = (all(count == 18 and len(users[system]) == 18 for system, count in counts.items())
                                     and images >= 2 and document.testzip() is None)
    except Exception as exc:
        result['verification_error'] = type(exc).__name__
    report = runtime / f'prova-executor-{identifier}.json'
    runtime.mkdir(exist_ok=True)
    report.write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(f'Relatorio: {report}')
    return 0 if result['success'] else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('validar', 'resultado'))
    parser.add_argument('execution_id', type=UUID)
    parser.add_argument('exit_code', nargs='?', type=int)
    args = parser.parse_args()
    validate_fixture()
    if args.action == 'resultado':
        raise SystemExit(summarize(str(args.execution_id), args.exit_code))
