"""Audit RF reader preparation; SQL is accessed only with --check-database."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.capture_ap_radio_catalog import METRICS
from services import ap_radio_reader as reader


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    report = {'modo': 'auditoria_preparacao_leitor_radios_unifi_nativos',
              'leitura_postgresql_habilitada': reader.enabled(), 'integracao_telas_ativada': False,
              'worker_instalado': False, 'superficies_preparadas': [],
              'escopo': 'somente_evidencia_rf_nativa', 'interferencia_derivada_nao_validada': True,
              'fallback_local_preservado': True, 'postgresql_acessado': False,
              'coletor_executado': False, 'controladora_consultada': False,
              'arquivos_modificados': False, 'identidades_ips_e_credenciais_exportados': False}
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
