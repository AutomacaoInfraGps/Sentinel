"""Simulate the complete native switch status cache, without SQL or collectors."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _time_kind, _unique_object

SOURCE_PATH = ROOT / 'output/switches_status_cache.json'
MAX_BYTES = 16_000_000
FIELDS = frozenset({'status', 'ultima_verificacao', 'regional', 'ip', 'hostid',
    'modelo', 'modelo_source', 'is_core', 'core_source', 'local', 'local_only',
    'zabbix_host', 'zabbix_name', 'status_reason', 'status_details', 'warning_problemas',
    'warning_resumo', 'em_manutencao', 'maintenance_status', 'maintenance_type',
    'maintenanceid', 'maintenance_scope'})
FLAGS = frozenset({'is_core', 'local_only', 'em_manutencao'})
NATIVE_IDS = frozenset({'hostid', 'maintenance_status', 'maintenance_type', 'maintenanceid'})
STATUSES = frozenset({'online', 'offline', 'warning', 'inativo', 'maintenance',
                     'erro', 'desconhecido', 'unknown', 'nao encontrado', 'não encontrado'})


def load(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_BYTES:
        raise ValueError()
    def invalid_constant(value):
        raise ValueError()
    payload = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object,
                         parse_constant=invalid_constant)
    if not isinstance(payload, dict):
        raise ValueError()
    return payload


def _text(value, *, required=False):
    if value is None and not required:
        return
    if (not isinstance(value, str) or len(value) > 16000 or '\x00' in value
            or (required and (not value.strip() or value != value.strip()))):
        raise ValueError()
    value.encode('utf-8')


def _identity(name, record):
    if record.get('local_only') is True:
        return ('local', name.casefold())
    value = record.get('hostid')
    identifier = str(value) if type(value) is int else value
    if not isinstance(identifier, str) or not re.fullmatch(r'[1-9][0-9]*', identifier):
        raise ValueError()
    return ('zabbix', identifier)


def summarize(payload):
    statuses, dates, origins = Counter(), Counter(), Counter()
    invalid = unknown = missing_identity = duplicate_identity = 0
    alerts = invalid_alerts = maintenance = without_regional = 0
    identities = set()
    for name, record in payload.items():
        if not isinstance(record, dict):
            invalid += 1
            continue
        unknown += len(set(record) - FIELDS)
        status = record.get('status')
        statuses[status if isinstance(status, str) and status in STATUSES else 'ausente_ou_outro'] += 1
        dates[_time_kind(record.get('ultima_verificacao'))] += 1
        maintenance += record.get('em_manutencao') is True
        without_regional += not isinstance(record.get('regional'), str) or not record['regional'].strip()
        origins['local' if record.get('local_only') is True else 'zabbix'] += 1
        warnings = record.get('warning_problemas')
        if isinstance(warnings, list):
            alerts += len(warnings)
            invalid_alerts += sum(not isinstance(item, str) for item in warnings)
        elif warnings is not None:
            invalid_alerts += 1
        try:
            identity = _identity(name, record)
            duplicate_identity += identity in identities
            identities.add(identity)
        except ValueError:
            missing_identity += 1
    return {'modo': 'simulacao_observacoes_switches_sem_banco', 'switches': len(payload),
            'registros_invalidos': invalid, 'campos_desconhecidos': unknown,
            'identidades_ausentes_ou_invalidas': missing_identity,
            'identidades_repetidas': duplicate_identity, 'por_origem': dict(origins),
            'por_status_declarado': dict(statuses), 'horarios_ultima_verificacao': dict(dates),
            'alertas_declarados': alerts, 'alertas_invalidos': invalid_alerts,
            'manutencoes_declaradas': maintenance, 'sem_rotulo_regional_preenchido': without_regional,
            'vinculos_regionais_validados': False, 'metadados_manuais_aplicados': False,
            'firmware_sqlite_acessado': False, 'datas_convertidas_ou_inferidas': False,
            'ordem_das_listas_preservada': True, 'identidades_normalizadas_ou_fundidas': False,
            'motivos_e_alertas_brutos_exportados': False,
            'nomes_ids_ips_e_segredos_exportados': False, 'postgresql_acessado': False,
            'cofre_acessado': False, 'aplicativo_importado': False,
            'coletor_executado': False, 'equipamentos_consultados': False,
            'arquivos_modificados': False, 'backend_alterado': False}


def simulate(raw, *, allow_empty=False):
    payload = load(raw)
    report = summarize(payload)
    if (not payload and not allow_empty) or any(report[key] for key in (
            'registros_invalidos', 'campos_desconhecidos', 'identidades_ausentes_ou_invalidas',
            'identidades_repetidas', 'alertas_invalidos')):
        raise ValueError()
    for name, record in payload.items():
        _text(name, required=True)
        for field, value in record.items():
            if field in FLAGS:
                if value is not None and type(value) is not bool:
                    raise ValueError()
            elif field == 'warning_problemas':
                if value is not None:
                    if not isinstance(value, list) or len(value) > 10000:
                        raise ValueError()
                    for item in value:
                        _text(item, required=True)
            elif field in NATIVE_IDS:
                if type(value) is int:
                    if not 0 <= value <= 2**63 - 1:
                        raise ValueError()
                else:
                    _text(value)
            else:
                _text(value)
            if (field == 'ultima_verificacao' and value not in (None, '')
                    and _time_kind(value) not in {'sem_fuso', 'com_fuso'}):
                raise ValueError()
    canonical = json.dumps(payload, ensure_ascii=True, allow_nan=False,
                           sort_keys=True, separators=(',', ':')).encode()
    return {**report, 'digest_carga': hashlib.sha256(canonical).hexdigest(),
            'validacao_completa_confirmada': True}


def _read(path):
    with path.open('rb') as stream:
        return stream.read(MAX_BYTES + 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE_PATH)
    parser.add_argument('--allow-empty', action='store_true')
    args = parser.parse_args(argv)
    stage, report = 'leitura_origem', {}
    try:
        raw = _read(args.source)
        stage = 'validacao_origem'
        report = summarize(load(raw))
        report = simulate(raw, allow_empty=args.allow_empty)
        stage = 'estabilidade_origem'
        if _read(args.source) != raw:
            raise ValueError()
    except Exception:
        report.pop('digest_carga', None)
        report.update(modo='simulacao_nao_confirmada', etapa=stage,
                      validacao_completa_confirmada=False, dados_sensiveis_exportados=False,
                      postgresql_acessado=False, arquivos_modificados=False, backend_alterado=False)
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
