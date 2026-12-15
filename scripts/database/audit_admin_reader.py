"""Inspect aggregate admin reader telemetry; SQL is accessed only on explicit request."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import admin_reader as reader


def inspect_primary(*, check_database=False):
    from services import admin_observation_storage
    from services.admin_observation_repository import AdminObservationError
    report = {'modo': 'auditoria_persistencia_primaria_observacoes_admins',
              'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
              'cadastro_json_lido': False, 'arquivos_modificados': False,
              'equipamentos_consultados': False, 'coletor_executado': False,
              'contas_motivos_e_eventos_brutos_exportados': False, 'baseline_acessada': False,
              'ad_consultado': False,
              'postgresql_acesso_tentado': False, 'postgresql_acessado': False,
              'estado_sql_confirmado': False, 'prontidao_confirmada': False}
    try:
        if not admin_observation_storage.enabled():
            raise AdminObservationError('conflito')
        report['configuracao_confirmada'] = True
    except AdminObservationError:
        report['configuracao_confirmada'] = False
        return report
    try:
        from scripts.database.audit_readers import summarize_admin_observation_primary_status
        status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
        report.update(summarize_admin_observation_primary_status(status, now=datetime.now(timezone.utc),
                                                          max_age=reader.SNAPSHOT_TTL_SECONDS))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        report['telemetria_disponivel'] = False
    if check_database:
        report.update(postgresql_acesso_tentado=True, postgresql_acessado=None)
        try:
            snapshot = admin_observation_storage.read(admin_observation_storage.SOURCE_PATH)
            report.update(postgresql_acessado=True, estado_sql_confirmado=True, revisao=snapshot.revision,
                          contagens_observadas=admin_observation_storage.primary_counts(snapshot.payload))
        except Exception:
            report.update(diagnostico='falha_na_leitura', prontidao_confirmada=False,
                          contagens_observadas=None, revisao=None)
    return report


def _time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError()
    return stamp.astimezone(timezone.utc)


def _observed_status():
    status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8'))
    age = (datetime.now(timezone.utc) - _time(status['consultado_em_utc'])).total_seconds()
    observed = status['leituras_observadas']
    surfaces = observed['por_superficie']
    if not 0 <= age <= reader.SNAPSHOT_TTL_SECONDS or set(surfaces) - set(reader.READ_SURFACES):
        raise ValueError()
    safe = {}
    for name, item in surfaces.items():
        counts, reasons = item['fontes'], item['fallbacks_por_motivo']
        if (set(counts) != {'postgresql', 'cache_local'} or set(reasons) - reader.FALLBACK_REASONS
                or any(type(count) is not int or count < 0 for count in (*counts.values(), *reasons.values()))
                or sum(reasons.values()) != counts['cache_local']):
            raise ValueError()
        safe[name] = {'fontes': dict(counts), 'fallbacks_por_motivo': dict(reasons),
                      'ultima_projecao_em_utc': _time(item['ultima_projecao_em_utc']).isoformat()}
    diagnostic = status.get('diagnostico')
    return {'publicacao_do_leitor_recente': True, 'idade_publicacao_segundos': round(age, 3),
            'leitor_preparado': status.get('modo') == 'leitura_preparada', 'telemetria_disponivel': True,
            'diagnostico_do_leitor': diagnostic if isinstance(diagnostic, str) and diagnostic in reader.FAILURE_CODES else None,
            'leituras_observadas': {
                'desde_inicio_processo_em_utc': _time(observed['desde_inicio_processo_em_utc']).isoformat(),
                'por_superficie': safe, 'escopo': 'evidencia_admins_e_baseline_separadas',
                'contagens_sao_payloads_nao_contas': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    from services import admin_observation_storage as storage
    from services.admin_observation_repository import AdminObservationError
    try:
        primary = storage.enabled()
    except AdminObservationError:
        primary = True
    if primary:
        report = inspect_primary(check_database=args.check_database)
        print(json.dumps(report, indent=2, ensure_ascii=True))
        ready = report['estado_sql_confirmado'] if args.check_database else report['prontidao_confirmada']
        return 0 if ready else 1
    active = reader.enabled()
    report = {'modo': 'auditoria_preparacao_leitor_admins',
              'leitura_postgresql_habilitada': active, 'integracao_telas_ativada': active,
              'worker_instalado': True, 'superficies_preparadas': list(reader.READ_SURFACES),
              'escopo': 'evidencia_admins_e_baseline_separadas',
              'base_conferencia': 'publicacao_local_conferida_no_sql',
              'idade_maxima_sincronizacao_segundos': reader.SYNC_TTL_SECONDS,
              'vinculos_regionais_e_resumos_derivados_nao_validados': True,
              'contas_anteriores_nao_acrescentadas_as_telas': True,
              'fallback_local_preservado': True, 'postgresql_acessado': False,
              'coletor_executado': False, 'equipamentos_consultados': False,
              'arquivos_modificados': False, 'baseline_modificada': False,
              'contas_aprovadas_automaticamente': False, 'contas_identidades_e_credenciais_exportadas': False}
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            catalog = reader.fetch_snapshot()
            report.update(postgresql_acessado=True, conteudo_sql_e_marcador_conferem=True,
                          dispositivos_confirmados=len(catalog.devices),
                          contas_observadas_da_publicacao=len(catalog.observed),
                          contas_baseline_aprovada=len(catalog.approved),
                          divergencias_declaradas=len(catalog.differences))
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, reader.AdminReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'conteudo_sql_e_marcador_conferem': False, 'diagnostico': diagnostic,
                              'erro': 'Evidencia administrativa SQL nao confirmada; cache local preservado.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
