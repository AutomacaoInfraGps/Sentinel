"""Read sanitized inventory status or explicitly validate SQL, without jobs or equipment."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import switch_firmware_reader as reader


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
                'por_superficie': safe, 'contagens_sao_projecoes_nao_switches_unicos': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    active = reader.enabled()
    report = {'modo': 'auditoria_preparacao_leitor_inventario_firmware_switches',
              'leitura_postgresql_habilitada': active, 'integracao_telas_ativada': active,
              'worker_instalado': True, 'superficies_preparadas': list(reader.READ_SURFACES),
              'escopo': 'somente_inventario_firmware_nativo', 'base_conferencia': 'captura_confirmada_no_sql',
              'idade_maxima_sincronizacao_segundos': reader.SYNC_TTL_SECONDS,
              'vinculos_com_switches_nao_validados': True, 'vinculos_aprovados_automaticamente': False,
              'agendamentos_e_execucao_preservados': True, 'fallback_local_preservado': True,
              'postgresql_acessado': False, 'equipamentos_consultados': False, 'jobs_executados': False,
              'arquivos_modificados': False, 'identidades_ips_e_credenciais_exportados': False}
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            catalog = reader.fetch_snapshot()
            report.update(postgresql_acessado=True, conteudo_sql_e_marcador_conferem=True,
                          registros_confirmados=len(catalog.rows),
                          por_diagnostico_vinculo=catalog.report['por_diagnostico_vinculo'])
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, reader.FirmwareReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'conteudo_sql_e_marcador_conferem': False, 'diagnostico': diagnostic,
                              'erro': 'Inventario SQL nao confirmado; fonte local preservada.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
