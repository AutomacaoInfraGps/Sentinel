"""Manutenção diária: migração confirmada e retenção física/lógica apenas das manuais."""
from datetime import datetime, timezone
from contextlib import closing, nullcontext
import json
import logging
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from uuid import UUID
from filelock import FileLock, Timeout
from .settings import DATA_ROOT
from .storage import inside, manifests, document_directory
from services import access_review_history_storage as history_storage
from services.access_review_history_repository import AccessReviewHistoryError

LOG = logging.getLogger(__name__)
MANUAL_DAYS = 45
_threads, _mutex = {}, threading.Lock()


def epoch(value):
    if isinstance(value, (float, int)):
        return float(value)
    return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()


def _delete_tree(root, path):
    path = inside(root, path)
    if not path.exists():
        return
    # Valida também junctions/links internos antes de qualquer remoção recursiva Windows.
    for entry in path.rglob('*'):
        inside(path, entry)
    shutil.rmtree(path)


def _jobs(root):
    from .persistence import JobStore
    store = JobStore(root)
    with store.connect() as db:
        return {_identifier(identifier):json.loads(payload) for identifier,payload in db.execute('SELECT id,payload FROM jobs')}


def _identifier(value):
    try:
        return str(UUID(str(value)))
    except ValueError:
        return value


def _audits(root, sql):
    if sql:
        with closing(history_storage.connect(root)) as db:
            return {_identifier(identifier): json.loads(payload) for identifier, payload in
                    db.execute('SELECT execution_id,payload_json FROM audit_execution')}
    path = inside(root, root / 'executions.sqlite3')
    if path.is_file():
        with closing(sqlite3.connect(path)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='audit_execution'").fetchone():
                return {_identifier(identifier): json.loads(payload) for identifier, payload in
                        db.execute('SELECT execution_id,payload_json FROM audit_execution')}
    return {}


def _remove_artifacts(root, runtime, identifier, context):
    paths = [root/'dados/documentos/RevisoesManuais'/identifier,
             root/'dados/recuperacao'/identifier, root/'runtime/regeneracao'/identifier,
             root/'outputs'/identifier, root/'packages'/identifier,
             root/'runtime/c'/UUID(identifier).hex,root/'runtime/e'/UUID(identifier).hex,
             root/'runtime/g'/UUID(identifier).hex,root/'runtime/r'/identifier]
    # Nunca remove uma pasta anual, mesmo se houver metadados conflitantes.
    if (any((year/identifier).exists() for year in (root/'dados/documentos').glob('[0-9][0-9][0-9][0-9]'))
            or any(path.parent.name == identifier and '.execucoes' in path.parts for path in manifests(root))):
        raise ValueError('Origem conflitante com pasta mensal.')
    legacy = root/'dados/documentos'/identifier
    if legacy.exists():
        record = json.loads((legacy/'manifest.json').read_text(encoding='utf-8'))
        if (record.get('attribution') or context).get('trigger') != 'manual':
            raise ValueError('Origem antiga não confirmada.')
        paths.append(legacy)
    index=document_directory(root,identifier)
    registry=index/'manifest.json'
    # Validate every tree before unlinking the public ZIP or any other artifact.
    for candidate in paths:
        candidate=inside(root,candidate)
        if candidate.exists():
            for entry in candidate.rglob('*'):
                inside(candidate,entry)
    if registry.is_file():
        record=json.loads(registry.read_text(encoding='utf-8'))
        if str(UUID(record['id'])) != identifier:
            raise ValueError('Identidade do índice divergente.')
        if (record.get('attribution') or context).get('trigger') != 'manual':
            raise ValueError('Índice pertence a revisão mensal.')
        if record.get('layout') == 'flat-v2':
            from .storage import manual_archive_path
            archive=manual_archive_path(root,record)
            archive.unlink(missing_ok=True)
            archive.with_suffix('.zip.tmp').unlink(missing_ok=True)
    # Also collect an exact-ID ZIP left by a failure before the manifest commit.
    archives=[]
    for candidate in (root/'dados/documentos/RevisoesManuais').glob(identifier+'_*.zip*'):
        suffix='.zip.tmp' if candidate.name.endswith('.zip.tmp') else '.zip'
        if not candidate.name.endswith(suffix):
            continue
        try:
            datetime.strptime(candidate.name[len(identifier)+1:-len(suffix)],'%Y%m%d_%H%M')
        except ValueError:
            continue
        archives.append(inside(root,candidate))
    for archive in archives:
        archive.unlink(missing_ok=True)
    for path in paths:
        _delete_tree(root,path)
    # Arquivos operacionais têm UUID exato, não um curinga de usuário/servidor.
    names = [f'automate-{identifier}.log',f'watchdog-{identifier}.json',f'watchdog-{identifier}.log',
             f'watchdog-{identifier}.ready.json',f'watchdog-{identifier}.lock',
             f'cancel-{UUID(identifier).hex}.flag']
    for name in names:
        path = inside(root,runtime/name)
        path.unlink(missing_ok=True)
    for path in runtime.glob(identifier+'-*'):
        inside(root,path)
        if path.is_file():
            path.unlink()
    # Relatórios de teste ficam fora da instância, mas só são removidos na raiz do projeto real.
    if root == DATA_ROOT.resolve():
        project = root.parents[1]
        for name in ('front-'+identifier,'integrado-'+identifier):
            _delete_tree(project,project/'resultados-teste'/name)


def run(root=DATA_ROOT, *, now=None, force=False):
    from .persistence import JobStore
    root = Path(root).resolve()
    current = time.time() if now is None else now
    runtime = inside(root, root / 'runtime')
    runtime.mkdir(parents=True, exist_ok=True)
    marker = runtime / 'retention-last.json'
    report = {'at':current, 'removed':[], 'migrated':[], 'errors':[]}
    try:
        with FileLock(str(runtime / 'retention.lock')).acquire(timeout=0), \
             FileLock(str(runtime / 'admission.lock')).acquire(timeout=0), \
             FileLock(str(root / 'execution.lock')).acquire(timeout=0):
            try:
                previous = json.loads(marker.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                previous = {}
            if not force and current - previous.get('at',0) < 86400:
                return {'code':'NOT_DUE'}
            store = JobStore(root)
            sql = history_storage.enabled(root)
            if store.active():
                return {'code':'REVIEW_BUSY'}
            jobs = _jobs(root)
            audit_path = inside(root, root / 'executions.sqlite3')
            audits = _audits(root, sql)
            known = {}
            for identifier,job in jobs.items():
                if job['status'] not in ('completed','failed'):
                    continue
                context = job.get('meta',{}).get('attribution')
                if context:
                    known[identifier] = (context, epoch(job.get('meta',{}).get('execution_finished_at') or job.get('updated_at') or job['created_at']))
            for identifier,audit in audits.items():
                summary = audit.get('resumo') or {}
                if identifier not in known and summary.get('attribution'):
                    known[identifier] = (summary['attribution'],max((epoch(row['fim']) for row in summary.get('auditorias',[])), default=epoch(audit['data'])))
            # Migra somente documentos com origem comprovada; o restante continua legível.
            for manifest in list(manifests(root)):
                identifier = str(UUID(manifest.parent.name))
                try:
                    item = json.loads(manifest.read_text(encoding='utf-8'))
                    if str(UUID(item['id'])) != identifier:
                        raise ValueError('Identidade do índice divergente.')
                    context = item.get('attribution') or known.get(identifier,(None,None))[0]
                    if not context:
                        continue
                    ended = known.get(identifier,(None,None))[1] or item.get('closed_at')
                    if ended is not None:
                        item['closed_at'] = epoch(ended)
                        known.setdefault(identifier,(context,epoch(ended)))
                    original_directory = manifest.parent
                    archive_base=root/'dados/documentos'
                    if context['trigger']=='manual' and original_directory.is_relative_to(archive_base):
                        first=original_directory.relative_to(archive_base).parts[0]
                        if len(first)==4 and first.isdigit():
                            raise ValueError('Origem manual conflitante com pasta anual.')
                    if identifier in jobs:
                        job = jobs[identifier]
                        previous_home = job.get('meta',{}).get('collection_home')
                        if previous_home:
                            previous_path = inside(root,root/previous_home)
                            if previous_path.exists() and previous_path.is_relative_to(original_directory):
                                updated=inside(root,root/'runtime/c'/UUID(identifier).hex)
                                if updated.exists():
                                    raise ValueError('Área de trabalho de destino já existe.')
                                for entry in previous_path.rglob('*'):
                                    inside(previous_path,entry)
                                updated.parent.mkdir(parents=True,exist_ok=True)
                                # SQL may fail before or after committing the new
                                # pointer. Keep the old collection until its new
                                # location has been saved; both locations remain
                                # usable when the outcome is uncertain.
                                shutil.copytree(previous_path,updated,copy_function=shutil.copy2)
                                job['meta']['collection_home'] = updated.relative_to(root).as_posix()
                                store.save(job)
                                _delete_tree(root,previous_path)
                    item['attribution'] = context
                    if item.get('layout') != 'flat-v2':
                        from .storage import migrate_documents
                        target=migrate_documents(root,manifest.parent,item)
                        manifest=target/'manifest.json'
                        report['migrated'].append(identifier)
                    from .storage import write_manifest
                    write_manifest(root,manifest.parent,item)
                except (OSError,ValueError,KeyError,TypeError,AccessReviewHistoryError) as exc:
                    report['errors'].append({'id':identifier,'code':'RETENTION_MIGRATION_FAILED','exception_type':type(exc).__name__})
            for identifier,(context,ended) in known.items():
                if context.get('trigger') != 'manual' or current - ended < MANUAL_DAYS*86400:
                    continue
                try:
                    identifier = str(UUID(identifier))
                    if jobs.get(identifier,{}).get('status') in ('queued','running'):
                        continue
                    cleanup = (history_storage.cleanup_transaction(root, identifier, jobs.get(identifier), audits.get(identifier))
                               if sql else nullcontext())
                    with cleanup:
                        _remove_artifacts(root, runtime, identifier, context)
                        if not sql:
                            if audit_path.is_file():
                                with closing(sqlite3.connect(audit_path)) as db, db:
                                    if db.execute("SELECT 1 FROM sqlite_master WHERE name='audit_execution'").fetchone():
                                        db.execute('DELETE FROM audit_execution WHERE execution_id IN (?,?)',(identifier,UUID(identifier).hex))
                            with store.connect() as db:
                                db.execute("DELETE FROM jobs WHERE id IN (?,?) AND state IN ('completed','failed')",(identifier,UUID(identifier).hex))
                    report['removed'].append(identifier)
                except (OSError,ValueError,KeyError,TypeError,sqlite3.Error,AccessReviewHistoryError) as exc:
                    report['errors'].append({'id':identifier,'code':'RETENTION_CLEANUP_FAILED','exception_type':type(exc).__name__})
            marker.write_text(json.dumps(report),encoding='utf-8')
            LOG.info('retention manual_days=45 removed=%s migrated=%s errors=%s',len(report['removed']),len(report['migrated']),len(report['errors']))
            for error in report['errors']:
                LOG.warning('retention code=%s execution=%s exception_type=%s',error['code'],error['id'],error['exception_type'])
            return report
    except Timeout:
        return {'code':'REVIEW_BUSY'}


def start_maintenance(root=DATA_ROOT):
    root = Path(root).resolve()
    with _mutex:
        if root in _threads and _threads[root].is_alive():
            return
        def work():
            while True:
                try:
                    run(root)
                except Exception as exc:
                    LOG.warning('code=RETENTION_CLEANUP_FAILED exception_type=%s',type(exc).__name__)
                time.sleep(60)
        worker = threading.Thread(target=work,name='revisao-acessos-retencao',daemon=True)
        _threads[root] = worker
        try:
            worker.start()
        except (RuntimeError,OSError) as exc:
            _threads.pop(root,None)
            LOG.warning('code=RETENTION_CLEANUP_FAILED exception_type=%s',type(exc).__name__)
