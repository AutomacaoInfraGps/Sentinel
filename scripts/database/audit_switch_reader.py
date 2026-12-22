"""Audit switch reader preparation and observed sources; SQL requires an explicit option."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import switch_reader as reader


def inspect_primary(*, check_database=False):
    from services import switch_observation_storage
    from services.switch_observation_repository import SwitchObservationError
    report = {'modo': 'auditoria_persistencia_primaria_observacoes_switches',
              'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
              'cadastro_json_lido': False, 'arquivos_modificados': False,
              'equipamentos_consultados': False, 'coletor_executado': False,
              'identidades_ips_motivos_e_segredos_exportados': False,
              'postgresql_acesso_tentado': False, 'postgresql_acessado': False,
              'estado_sql_confirmado': False, 'prontidao_confirmada': False}
    try:
        if not switch_observation_storage.enabled():
            raise SwitchObservationError('conflito')
        report['configuracao_confirmada'] = True
    except SwitchObservationError:
        report['configuracao_confirmada'] = False
        return report
    try:
        from scripts.database.audit_readers import summarize_switch_primary_status
        status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
        report.update(summarize_switch_primary_status(status, now=datetime.now(timezone.utc),
                                                          max_age=reader.SNAPSHOT_TTL_SECONDS))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        report['telemetria_disponivel'] = False
    if check_database:
        report.update(postgresql_acesso_tentado=True, postgresql_acessado=None)
        try:
            snapshot = switch_observation_storage.read(switch_observation_storage.SOURCE_PATH)
            report.update(postgresql_acessado=True, estado_sql_confirmado=True, revisao=snapshot.revision,
                          registros_confirmados=len(snapshot.payload))
        except Exception:
            report.update(diagnostico='falha_na_leitura', prontidao_confirmada=False,
                          registros_confirmados=None, revisao=None)
    return report


def _timestamp(value):
    if value is None:
        return None
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError()
    return stamp.astimezone(timezone.utc).isoformat()


def _audit_counts(item):
    counts = item['fontes']
    protected = item['status_protegido_preservado']
    if (not isinstance(counts, dict) or set(counts) != {'postgresql', 'cache_local'}
            or any(type(value) is not int or value < 0 for value in counts.values())
            or type(protected) is not int or not 0 <= protected <= counts['cache_local']):
        raise ValueError()
    return {
        'fontes': dict(counts), 'status_protegido_preservado': protected,
        'ultima_projecao_em_utc': _timestamp(item.get('ultima_projecao_em_utc')),
    }


def _audit_surfaces(observed):
    surfaces = observed.get('por_superficie', {})
    if not isinstance(surfaces, dict) or set(surfaces) - set(reader.READ_SURFACES):
        raise ValueError()
    if any(not isinstance(item, dict) for item in surfaces.values()):
        raise ValueError()
    return {name: _audit_counts(item) for name, item in surfaces.items()}


def _observed_status():
    status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8'))
    published = datetime.fromisoformat(status['consultado_em_utc'])
    age = (datetime.now(timezone.utc) - published).total_seconds()
    observed = status['leituras_observadas']
    if not isinstance(observed, dict):
        raise ValueError()
    counts = observed['fontes']
    protected = observed['status_protegido_preservado']
    if (published.utcoffset() is None or not 0 <= age <= reader.SNAPSHOT_TTL_SECONDS
            or observed.get('superficie') != 'switches' or not isinstance(counts, dict)
            or set(counts) != {'postgresql', 'cache_local'}
            or any(type(value) is not int or value < 0 for value in counts.values())
            or type(protected) is not int or not 0 <= protected <= counts['cache_local']):
        raise ValueError()
    return {
        'publicacao_do_leitor_recente': True, 'idade_publicacao_segundos': round(age, 3),
        'leitor_preparado': status.get('modo') == 'leitura_preparada',
        'telemetria_disponivel': True,
        'diagnostico_do_leitor': reader.sanitize_diagnostic(status.get('diagnostico')),
        'leituras_observadas': {
            'superficie': 'switches', 'fontes': counts,
            'status_protegido_preservado': protected,
            'desde_inicio_processo_em_utc': _timestamp(observed.get('desde_inicio_processo_em_utc')),
            'ultima_projecao_em_utc': _timestamp(observed.get('ultima_projecao_em_utc')),
            'contagens_sao_projecoes_nao_switches_unicos': True,
            'por_superficie': _audit_surfaces(observed),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    from services import switch_observation_storage as storage
    from services.switch_observation_repository import SwitchObservationError
    try:
        primary = storage.enabled()
    except SwitchObservationError:
        primary = True
    if primary:
        result = inspect_primary(check_database=args.check_database)
        print(json.dumps(result, indent=2, ensure_ascii=True))
        ready = result['estado_sql_confirmado'] if args.check_database else result['prontidao_confirmada']
        return 0 if ready else 1
    result = {
        'modo': 'auditoria_preparacao_leitor_switches',
        'leitura_postgresql_habilitada': reader.enabled(),
        'integracao_telas_ativada': reader.enabled(), 'worker_instalado': True,
        'superficies_preparadas': list(reader.READ_SURFACES),
        'fallback_local_preservado': True, 'postgresql_acessado': False,
        'coletor_executado': False, 'zabbix_consultado': False,
        'jobs_executados': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    try:
        result.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError):
        result.update(publicacao_do_leitor_recente=False, telemetria_disponivel=False, leitor_preparado=False)
    if args.check_database:
        if not reader.allowed_runtime():
            print(json.dumps({**result, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
            return 1
        try:
            snapshot = reader.fetch_snapshot()
            result.update(
                postgresql_acessado=True, switches=len(snapshot),
                por_status=dict(Counter(item['status'] for item in snapshot.values())),
                sem_vinculo_regional=sum(item['codigo_regional'] is None for item in snapshot.values()),
                publicacao_sql_confere=True,
            )
        except Exception as exc:
            print(json.dumps({**result, 'publicacao_sql_confere': False,
                              'diagnostico_consulta': reader.failure_summary(exc),
                              'erro': 'Publicacao ou consulta SQL indisponivel; fallback local preservado.'}))
            return 1
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
