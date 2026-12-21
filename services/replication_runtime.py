"""Unified AD collection used by Sentinel's existing background worker."""

from copy import deepcopy
from datetime import datetime, timezone
import html
import os
from pathlib import Path
import socket
import tempfile
import threading
from zoneinfo import ZoneInfo

from core.secret_store import SecretStoreError, _InterprocessFileLock
from scripts.replicacao.collect_ad_health import collect, parse_args, publish
from services.replication_details import observed_time, read_report


ROOT = Path(__file__).resolve().parents[1]
INTERVAL_SECONDS = 300
_lock = threading.Lock()
_worker = None


def begin_publication():
    from services.replication_report_storage import begin
    return begin()


def allowed_runtime():
    return (os.name == 'nt' and socket.gethostname().split('.')[0].lower() == 'rigel'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def _write_html(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix='.replication-', suffix='.tmp')
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            stream.write(content)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def compatibility_payload(report):
    summary = (report.get('snapshot') or {}).get('summary') or {}
    payload = summary.get('value')
    if not isinstance(payload, dict) or not payload.get('servidores'):
        return None
    payload = deepcopy(payload)
    zone = ZoneInfo('America/Sao_Paulo')
    for record, field in [(payload, 'timestamp')] + [(row, 'ultima_replicacao') for row in payload['servidores']]:
        timestamp = observed_time(record.get(field))
        if timestamp:
            # Existing dashboard/public API interpret legacy timestamps as local time.
            record[field] = timestamp.astimezone(zone).replace(tzinfo=None).isoformat()
    return payload


def publish_compatibility(report, json_paths=None, html_paths=None, publication=None):
    payload = compatibility_payload(report)
    if payload is None:
        return {'state': 'skipped', 'reason': 'summary_unavailable'}
    if json_paths is None:
        from services import replication_report_storage as storage
        publication = publication if publication is not None else begin_publication()
        storage.publish({'local': payload, 'publica': payload}, publication)
        if publication.primary:
            return {'state': 'completed', 'backend': 'postgresql', 'errors': []}
        json_paths = []  # The storage boundary already published both legacy sources.
    if html_paths is None:
        public_path = publication.paths.get('publica') if publication is not None else None
        base = Path(public_path).parent.parent / 'output' if public_path else None
        html_paths = [base / 'replsummary.html', base / 'replsummary_fragment.html'] if base else []
    errors = []
    for path in {Path(path) for path in json_paths}:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            publish(path, payload)
        except OSError:
            errors.append('json_publication_failed')
    rows = []
    for row in payload['servidores']:
        values = [row['nome'], row.get('delta', ''), f"{row.get('falhas', '—')} / {row.get('parceiros', '—')}", row.get('falhas', '—')]
        rows.append('<tr>' + ''.join('<td>' + html.escape(str(value)) + '</td>' for value in values) + '</tr>')
    content = ('<p>Coleta: ' + html.escape(payload['timestamp']) + '</p><table><thead><tr>'
               '<th>Servidor</th><th>Maior delta</th><th>Falhas / total</th><th>Falhas</th>'
               '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table>'
               '<ul>' + ''.join('<li>' + html.escape(error) + '</li>' for error in payload['erros_operacionais']) + '</ul>')
    for path in {Path(path) for path in html_paths}:
        try:
            _write_html(path, content)
        except OSError:
            errors.append('html_publication_failed')
    return {'state': 'partial' if errors else 'completed', 'errors': errors}


def run_cycle():
    if not allowed_runtime():
        return {'state': 'unavailable', 'reason': 'rigel_production_required'}
    directory = ROOT / 'instance/replication-ad'
    directory.mkdir(parents=True, exist_ok=True)
    try:
        with _InterprocessFileLock(directory / 'cycle.lock', timeout=0):
            try:
                publication = begin_publication()
            except (OSError, ValueError, RuntimeError):
                previous = read_report(directory / 'report.json')
                now = datetime.now(timezone.utc).isoformat()
                publish(directory / 'report.json', {'version': 1,
                    'snapshot': previous['snapshot'] if previous else None,
                    'attempt': {'state': 'failed', 'reason': 'publication_failed',
                                'started_at': now, 'finished_at': now, 'deadline_at': now}})
                return {'state': 'failed', 'reason': 'publication_failed'}
            options = parse_args(['--domain', 'galaxia.local', '--include-diagnostics'])
            attempt = collect(options, directory)
            report = read_report(directory / 'report.json')
            if not report or report['attempt']['started_at'] != attempt['started_at']:
                return {'state': 'failed', 'reason': 'report_not_current'}
            try:
                published = publish_compatibility(report, publication=publication) if attempt['state'] != 'failed' else {'state': 'skipped'}
            except (OSError, ValueError, RuntimeError):
                # The collector's completed report is not evidence of a SQL
                # commit. Persist the publication failure for the web poller.
                report['attempt'].update(state='failed', reason='publication_failed')
                publish(directory / 'report.json', report)
                return {'state': 'failed', 'reason': 'publication_failed'}
            if attempt['state'] != 'failed' and published['state'] == 'skipped':
                report['attempt'].update(state='partial', reason='summary_publication_skipped')
                publish(directory / 'report.json', report)
                return {'state': 'partial', 'publication': published}
            return {'state': attempt['state'], 'publication': published}
    except SecretStoreError:
        return {'state': 'busy'}
    except (OSError, ValueError, RuntimeError):
        return {'state': 'failed', 'reason': 'collection_or_publication_failed'}


def publish_last_summary():
    """Dashboard compatibility refresh; performs no AD queries."""
    from services.replication_report_storage import legacy_allowed
    if not legacy_allowed():
        return {'state': 'skipped', 'reason': 'sql_authority'}
    directory = ROOT / 'instance/replication-ad'
    if not directory.exists():
        return {'state': 'skipped'}
    try:
        with _InterprocessFileLock(directory / 'cycle.lock', timeout=0):
            report = read_report(directory / 'report.json')
            return publish_compatibility(report) if report else {'state': 'skipped'}
    except SecretStoreError:
        return {'state': 'busy'}


def collection_status():
    report = read_report(ROOT / 'instance/replication-ad/report.json')
    attempt = report['attempt'] if report else {}
    running = (attempt.get('state') == 'running' and
               observed_time(attempt['deadline_at']) > datetime.now(timezone.utc))
    return {'active': bool((_worker and _worker.is_alive()) or running),
            'state': attempt.get('state', 'waiting'), 'started_at': attempt.get('started_at'),
            'finished_at': attempt.get('finished_at'), 'reason': attempt.get('reason')}


def request_cycle():
    global _worker
    if not allowed_runtime():
        return {'state': 'unavailable'}
    with _lock:
        if collection_status()['active']:
            return {'state': 'busy'}
        _worker = threading.Thread(target=run_cycle, name='replication-ad-manual', daemon=True)
        _worker.start()
    return {'state': 'queued'}
