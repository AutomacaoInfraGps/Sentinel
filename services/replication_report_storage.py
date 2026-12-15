"""Opt-in report boundary; capture revision before collection, never SQL fallback."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

from services.replication_report_repository import ReplicationReportError, ReplicationReportRepository

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / 'data/replicacao.json'
CONFIG_PATH = ROOT / 'instance/replication-report-storage.json'
REQUIRED_PATH = ROOT / 'instance/replication-report-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReplicationReportError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise ReplicationReportError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise ReplicationReportError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise ReplicationReportError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise ReplicationReportError()
    except (OSError, ValueError):
        raise ReplicationReportError() from None
    return True


def source_paths():
    from scripts.database.audit_replication_sources import public_source_path
    return {'local': SOURCE_PATH.resolve(), 'publica': public_source_path()[0].resolve()}


def read():
    if not enabled():
        raise ReplicationReportError('conflito')
    return ReplicationReportRepository().read_published()


def primary_counts(payload):
    result = {}
    for source in ('local', 'publica'):
        document = payload[source]
        if document is None:
            result[source] = None
        else:
            rows = document['servidores'] if 'servidores' in document else document['detalhes']['controladores']
            result[source] = len(rows)
    return result


def selected_payload():
    from scripts.database.audit_replication_sources import predict_selection
    from copy import deepcopy
    payload = read().payload
    selected = predict_selection(payload['local'], payload['publica'])
    if selected not in ('local', 'publica'):
        raise ReplicationReportError('indisponivel')
    return deepcopy(payload[selected])


@dataclass(repr=False)
class Publication:
    primary: bool
    paths: dict
    revision: object = None
    payload: object = None
    consumed: bool = False


def begin():
    primary = enabled()
    paths = source_paths()
    if primary:
        snapshot = ReplicationReportRepository().read()
        return Publication(True, paths, snapshot.revision, snapshot.payload)
    return Publication(False, paths)


def _write_atomic(path, payload):
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                prefix='.' + path.name + '.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
        if enabled():
            raise ReplicationReportError('conflito')
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def publish(updates, publication):
    from copy import deepcopy
    from services.replication_report_repository import validate_report
    if not isinstance(publication, Publication) or publication.consumed:
        raise ReplicationReportError('conflito')
    publication.consumed = True
    if (not isinstance(updates, dict) or not updates or set(updates) - {'local', 'publica'}
            or any(value is None for value in updates.values())):
        raise ReplicationReportError('dados_invalidos')
    if enabled() != publication.primary or source_paths() != publication.paths:
        raise ReplicationReportError('conflito')
    if publication.primary:
        payload = deepcopy(publication.payload)
        payload.update(deepcopy(updates))
        return ReplicationReportRepository().save(validate_report(payload),
                                                    expected_revision=publication.revision)
    # Preserve the existing web publication: local is required, public is best effort.
    for source, payload in updates.items():
        try:
            _write_atomic(publication.paths[source], payload)
        except OSError:
            if source != 'publica':
                raise
    return None


def legacy_allowed():
    try:
        return not enabled()
    except ReplicationReportError:
        return False


def public_summary():
    from datetime import datetime
    from scripts.database.audit_replication_sources import _integer
    payload = selected_payload()
    native = 'servidores' in payload
    keys = ('total_servidores', 'servidores_saudaveis', 'servidores_problemas') if native else (
        'controladores', 'replicacao_ok', 'replicacao_erro')
    counts = [_integer(payload.get(key)) for key in keys]
    if any(value is None for value in counts):
        raise ReplicationReportError()
    errors = payload.get('erros_operacionais') if native else payload['detalhes'].get('erros_operacionais')
    if not isinstance(errors, list):
        raise ReplicationReportError()
    try:
        last = datetime.fromisoformat(payload.get('timestamp', '').replace('Z', '+00:00')).strftime('%H:%M')
    except (ValueError, TypeError, AttributeError):
        last = 'Nao informada'
    total, healthy, problems = counts
    return {'status': 'ok' if problems == 0 and not errors else 'erro',
            'controladores': total, 'erros': problems + len(errors), 'ultima_verificacao': last,
            'detalhes': {'servidores_saudaveis': healthy, 'servidores_problemas': problems,
                         'erros_operacionais': len(errors)}}
