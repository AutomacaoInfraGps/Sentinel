"""Inspect per-user notification-state reads without exporting users or notification IDs."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import notification_state_reader as reader
from services import notification_state_primary as primary


def audit_primary(check_database):
    from scripts.database.audit_readers import summarize_primary_status
    report = {'modo': 'auditoria_persistencia_sql_exclusiva_sino', 'backend': 'postgresql_exclusivo',
              'leitura_postgresql_habilitada': True, 'integracao_telas_ativada': True,
              'fallback_local_preservado': False, 'escrita_json_preservada': False,
              'escopo': 'somente_marcas_do_usuario_exato', 'postgresql_acessado': False,
              'consulta_sql_solicitada': check_database,
              'coletor_executado': False, 'equipamentos_consultados': False, 'arquivos_modificados': False,
              'usuarios_ids_mensagens_e_credenciais_exportados': False,
              'prontidao_nao_comprova_interacao_no_navegador': True}
    try:
        status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
        report.update(summarize_primary_status(status, now=datetime.now(timezone.utc),
                                               max_age=reader.SNAPSHOT_TTL_SECONDS))
    except Exception:
        report.update(telemetria_disponivel=False, prontidao_confirmada=False)
    if check_database:
        try:
            report.update(primary.check_database(), conteudo_sql_validado=True, postgresql_acessado=True)
        except Exception:
            print(json.dumps({**report, 'conteudo_sql_validado': False,
                              'erro': 'Backend SQL do sino indisponivel; nenhum fallback local permitido.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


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
                'por_superficie': safe, 'contagens_sao_leituras_nao_usuarios_unicos': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    try:
        if primary.enabled():
            return audit_primary(args.check_database)
    except Exception:
        print(json.dumps({'erro': 'Configuracao do backend do sino invalida; fallback nao permitido.'}))
        return 1
    active = reader.enabled()
    report = {'modo': 'auditoria_preparacao_leitor_estado_notificacoes_usuario',
              'leitura_postgresql_habilitada': active, 'integracao_telas_ativada': active,
              'worker_instalado': True, 'superficies_preparadas': list(reader.READ_SURFACES),
              'escopo': 'somente_marcas_do_usuario_exato', 'base_conferencia': 'conteudo_sql_marcador_e_estado_local_do_usuario',
              'idade_maxima_sincronizacao_segundos': reader.SYNC_TTL_SECONDS,
              'escrita_json_e_alertas_persistentes_preservados': True, 'fallback_local_preservado': True,
              'postgresql_acessado': False, 'equipamentos_consultados': False,
              'coletor_executado': False, 'arquivos_modificados': False,
              'usuarios_ids_mensagens_e_credenciais_exportados': False}
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            report.update(postgresql_acessado=True, estado_sql_e_marcador_conferem=True,
                          usuarios_confirmados=len(snapshot),
                          marcas_vistas=sum(len(state.get('seen_ids', [])) for state in snapshot.values()),
                          marcas_dispensadas=sum(len(state.get('dismissed_ids', [])) for state in snapshot.values()))
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, reader.NotificationStateReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'estado_sql_e_marcador_conferem': False, 'diagnostico': diagnostic,
                              'erro': 'Estado SQL nao confirmado; estado local preservado.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
