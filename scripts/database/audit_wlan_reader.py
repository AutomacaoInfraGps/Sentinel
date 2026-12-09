"""Audit configured-WLAN validation; default mode reads status only, never SQL."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import wlan_reader as reader


def _timestamp(value):
    if value is None:
        return None
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError()
    return stamp.astimezone(timezone.utc).isoformat()


def _observed_status():
    status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8'))
    published = datetime.fromisoformat(status['consultado_em_utc'])
    if published.utcoffset() is None:
        raise ValueError()
    age = (datetime.now(timezone.utc) - published).total_seconds()
    observed = status['leituras_observadas']
    surfaces = observed['por_superficie']
    if (not 0 <= age <= reader.SNAPSHOT_TTL_SECONDS or not isinstance(surfaces, dict)
            or set(surfaces) - set(reader.READ_SURFACES)):
        raise ValueError()
    safe = {}
    for name, item in surfaces.items():
        counts, reasons = item['fontes'], item['fallbacks_por_motivo']
        if (not isinstance(counts, dict) or set(counts) != {'postgresql', 'cache_local'}
                or any(type(count) is not int or count < 0 for count in counts.values())
                or not isinstance(reasons, dict) or set(reasons) - reader.FALLBACK_REASONS
                or any(type(count) is not int or count < 0 for count in reasons.values())
                or sum(reasons.values()) > counts['cache_local']):
            raise ValueError()
        safe[name] = {'fontes': dict(counts), 'fallbacks_por_motivo': dict(reasons),
                      'ultima_projecao_em_utc': _timestamp(item.get('ultima_projecao_em_utc'))}
    code = status.get('diagnostico')
    return {'publicacao_do_leitor_recente': True, 'idade_publicacao_segundos': round(age, 3),
            'leitor_preparado': status.get('modo') == 'leitura_preparada', 'telemetria_disponivel': True,
            'diagnostico_do_leitor': code if isinstance(code, str) and code in reader.FAILURE_CODES else None,
            'leituras_observadas': {
                'desde_inicio_processo_em_utc': _timestamp(observed.get('desde_inicio_processo_em_utc')),
                'por_superficie': safe, 'escopo': 'somente_catalogo_wlans_configuradas',
                'transmissao_e_lista_mesclada_nao_validadas': True,
                'contagens_sao_projecoes_nao_wlans_unicas': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    active = reader.enabled()
    report = {'modo': 'auditoria_preparacao_leitor_wlans_configuradas',
              'leitura_postgresql_habilitada': active, 'integracao_telas_ativada': active,
              'worker_instalado': True, 'superficies_preparadas': list(reader.READ_SURFACES),
              'escopo': 'somente_catalogo_wlans_configuradas',
              'transmissao_e_lista_mesclada_nao_validadas': True,
              'fallback_local_preservado': True, 'postgresql_acessado': False,
              'coletor_executado': False, 'controladora_consultada': False, 'arquivos_modificados': False,
              'identidades_ips_e_credenciais_exportados': False}
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            report.update(postgresql_acessado=True, publicacao_sql_confere=True,
                          wlans_confirmadas_e_validadas=len(snapshot['wlans']),
                          sites_confirmados=len(snapshot['sites']),
                          wlans_sem_regional=sum(snapshot['sites'][row[1]][2] is None
                                                 for row in snapshot['wlans'].values()))
        except Exception as exc:
            code = exc.code if isinstance(exc, reader.WlanReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'publicacao_sql_confere': False, 'diagnostico': code,
                              'erro': 'Configuracao SQL nao confirmada; fonte local preservada.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
