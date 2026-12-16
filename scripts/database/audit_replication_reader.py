"""Read sanitized replication reader status, or explicitly check SQL without AD calls."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import replication_reader as reader


def inspect_primary(*, check_database=False):
    from services import replication_report_storage
    from services.replication_report_repository import ReplicationReportError
    report = {'modo': 'auditoria_persistencia_primaria_relatorio_replicacao',
              'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
              'cadastro_json_lido': False, 'arquivos_modificados': False,
              'equipamentos_consultados': False, 'coletor_executado': False,
              'identidades_e_erros_brutos_exportados': False, 'repadmin_executado': False,
              'ad_consultado': False,
              'postgresql_acesso_tentado': False, 'postgresql_acessado': False,
              'estado_sql_confirmado': False, 'prontidao_confirmada': False}
    try:
        if not replication_report_storage.enabled():
            raise ReplicationReportError('conflito')
        report['configuracao_confirmada'] = True
    except ReplicationReportError:
        report['configuracao_confirmada'] = False
        return report
    try:
        from scripts.database.audit_readers import summarize_replication_primary_status
        status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
        report.update(summarize_replication_primary_status(status, now=datetime.now(timezone.utc),
                                                          max_age=reader.SNAPSHOT_TTL_SECONDS))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        report['telemetria_disponivel'] = False
    if check_database:
        report.update(postgresql_acesso_tentado=True, postgresql_acessado=None)
        try:
            snapshot = replication_report_storage.read()
            report.update(postgresql_acessado=True, estado_sql_confirmado=True, revisao=snapshot.revision,
                          registros_por_fonte=replication_report_storage.primary_counts(snapshot.payload))
        except Exception:
            report['diagnostico'] = 'falha_na_leitura'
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
                'por_superficie': safe, 'escopo': 'replicacao_ad_declarada',
                'publicacao_nao_comprova_coleta_ad': True, 'contagens_sao_payloads_nao_controladores': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    from services import replication_report_storage as storage
    from services.replication_report_repository import ReplicationReportError
    try:
        primary = storage.enabled()
    except ReplicationReportError:
        primary = True
    if primary:
        report = inspect_primary(check_database=args.check_database)
        print(json.dumps(report, indent=2, ensure_ascii=True))
        ready = report['estado_sql_confirmado'] if args.check_database else report['prontidao_confirmada']
        return 0 if ready else 1
    active = reader.enabled()
    report = {'modo': 'auditoria_preparacao_leitor_replicacao_ad_declarada',
              'leitura_postgresql_habilitada': active, 'integracao_telas_ativada': active,
              'worker_instalado': True, 'superficies_preparadas': list(reader.READ_SURFACES),
              'escopo': 'replicacao_ad_declarada', 'base_conferencia': 'conteudo_sql_e_marcador',
              'equivalencia_com_cache_da_tela_validada_por_payload': True,
              'idade_maxima_sincronizacao_segundos': reader.SYNC_TTL_SECONDS,
              'publicacao_nao_comprova_coleta_ad': True, 'ultima_replicacao_nao_comprova_sucesso': True,
              'fallback_local_preservado': True, 'postgresql_acessado': False,
              'coletor_executado': False, 'repadmin_executado': False, 'ad_consultado': False,
              'arquivos_modificados': False, 'identidades_ips_e_credenciais_exportados': False,
              'mensagens_operacionais_exportadas': False}
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            catalog = reader.fetch_snapshot()
            report.update(postgresql_acessado=True, conteudo_sql_e_marcador_conferem=True,
                          registros_confirmados=len(catalog.rows),
                          controladores_distintos=len({row[2] for row in catalog.rows}),
                          erros_operacionais_presentes=len(catalog.errors))
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, reader.ReplicationReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'conteudo_sql_e_marcador_conferem': False, 'diagnostico': diagnostic,
                              'erro': 'Evidencia SQL nao confirmada; cache local preservado.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
