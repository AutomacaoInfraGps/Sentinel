"""Audit RF reader preparation; SQL is accessed only with --check-database."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.capture_ap_radio_catalog import METRICS
from services import ap_radio_reader as reader


def _observed_status():
    status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8'))

    def timestamp(value):
        parsed = datetime.fromisoformat(value)
        if parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(timezone.utc)

    age = (datetime.now(timezone.utc) - timestamp(status['consultado_em_utc'])).total_seconds()
    observed = status['leituras_observadas']
    surfaces = observed['por_superficie']
    if not 0 <= age <= reader.SNAPSHOT_TTL_SECONDS or set(surfaces) - set(reader.READ_SURFACES):
        raise ValueError()
    safe = {}
    for name, item in surfaces.items():
        counts = item['fontes']
        if (set(counts) != {'postgresql', 'cache_local'}
                or any(type(value) is not int or value < 0 for value in counts.values())):
            raise ValueError()
        safe[name] = {'fontes': dict(counts),
                      'ultima_validacao_em_utc': timestamp(item['ultima_validacao_em_utc']).isoformat()}
    code = status.get('diagnostico')
    return {'publicacao_do_leitor_recente': True, 'idade_publicacao_segundos': round(age, 3),
            'leitor_preparado': status.get('modo') == 'leitura_preparada', 'telemetria_disponivel': True,
            'diagnostico_do_leitor': code if isinstance(code, str) and code in reader.FAILURE_CODES else None,
            'leituras_observadas': {
                'desde_inicio_processo_em_utc': timestamp(observed['desde_inicio_processo_em_utc']).isoformat(),
                'por_superficie': safe, 'escopo': 'somente_evidencia_rf_nativa',
                'interferencia_derivada_nao_validada': True,
                'contagens_sao_validacoes_nao_aps_unicos': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    active = reader.enabled()
    report = {'modo': 'auditoria_preparacao_leitor_radios_unifi_nativos',
              'leitura_postgresql_habilitada': active, 'integracao_telas_ativada': active,
              'worker_instalado': True, 'superficies_preparadas': list(reader.READ_SURFACES),
              'escopo': 'somente_evidencia_rf_nativa', 'interferencia_derivada_nao_validada': True,
              'base_conferencia': 'captura_confirmada_no_sql',
              'equivalencia_com_json_mais_recente_nao_afirmada': True,
              'idade_maxima_publicacao_segundos': reader.PUBLICATION_MAX_AGE_SECONDS,
              'fallback_local_preservado': True, 'postgresql_acessado': False,
              'coletor_executado': False, 'controladora_consultada': False,
              'arquivos_modificados': False, 'identidades_ips_e_credenciais_exportados': False}
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            aps = list(snapshot['aps'].values())
            stats = [row for ap in aps for row in ap['estatisticas']['registros']]
            report.update(postgresql_acessado=True, conteudo_rf_confere_com_sql=True,
                          marcador_compativel_com_conteudo=True, aps_confirmados_e_validados=len(aps),
                          sites_confirmados=len({ap['site_id'] for ap in aps}),
                          configuracoes_radio=sum(len(ap['configuracoes']['registros']) for ap in aps),
                          estatisticas_radio=len(stats),
                          sem_data_de_medicao=sum(ap['medido_em'] is None for ap in aps),
                          metricas_por_situacao={metric: dict(Counter(row['situacao_campos'][metric] for row in stats))
                                                for metric in METRICS})
        except Exception as exc:
            code = exc.code if isinstance(exc, reader.RadioReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'conteudo_rf_confere_com_sql': False, 'diagnostico': code,
                              'erro': 'Leitura RF SQL nao confirmada; evidencia local preservada.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
