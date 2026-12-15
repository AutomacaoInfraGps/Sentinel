"""Audit optional inventory reads; default mode reads sanitized status, not SQL."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import server_catalog_reader as reader


def _timestamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError()
    return stamp.astimezone(timezone.utc)


def _observed_status():
    status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8'))
    age = (datetime.now(timezone.utc) - _timestamp(status['consultado_em_utc'])).total_seconds()
    observed = status['leituras_observadas']
    surfaces = observed['por_superficie']
    if not 0 <= age <= reader.SNAPSHOT_TTL_SECONDS or set(surfaces) - set(reader.READ_SURFACES):
        raise ValueError()
    safe = {}
    for name, item in surfaces.items():
        counts = item['fontes']
        if (set(counts) != {'postgresql', 'cache_local'}
                or any(type(count) is not int or count < 0 for count in counts.values())):
            raise ValueError()
        safe[name] = {'fontes': dict(counts),
                      'ultima_projecao_em_utc': _timestamp(item['ultima_projecao_em_utc']).isoformat()}
    diagnostic = status.get('diagnostico')
    return {'publicacao_do_leitor_recente': True, 'idade_publicacao_segundos': round(age, 3),
            'leitor_preparado': status.get('modo') == 'leitura_preparada', 'telemetria_disponivel': True,
            'diagnostico_do_leitor': diagnostic if isinstance(diagnostic, str) and diagnostic in reader.FAILURE_CODES else None,
            'leituras_observadas': {
                'desde_inicio_processo_em_utc': _timestamp(observed['desde_inicio_processo_em_utc']).isoformat(),
                'por_superficie': safe, 'escopo': 'somente_cadastro_servidores',
                'observacoes_nao_projetadas': True, 'contagens_sao_projecoes_nao_servidores_unicos': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    active = reader.enabled()
    report = {'modo': 'auditoria_preparacao_leitor_cadastro_servidores',
              'leitura_postgresql_habilitada': active, 'integracao_telas_ativada': active,
              'worker_instalado': True, 'superficies_preparadas': list(reader.READ_SURFACES),
              'escopo': 'somente_cadastro_servidores', 'observacoes_nao_projetadas': True,
              'fallback_local_preservado': True, 'postgresql_acessado': False,
              'coletor_executado': False, 'equipamentos_consultados': False,
              'arquivos_modificados': False, 'identidades_ips_e_credenciais_exportados': False}
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            report.update(postgresql_acessado=True, cadastro_sql_confere=True,
                          servidores_confirmados_e_validados=len(snapshot),
                          regionais_com_servidores=len({key[0] for key in snapshot}),
                          servidores_sem_tipo_monitoramento=sum(row['tipo_monitoramento'] is None
                                                                 for row in snapshot.values()))
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, reader.CatalogReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'cadastro_sql_confere': False, 'diagnostico': diagnostic,
                              'erro': 'Cadastro SQL nao confirmado; fonte local preservada.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
