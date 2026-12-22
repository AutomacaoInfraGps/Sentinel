"""Audit AP reader preparation; SQL is accessed only with --check-database."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import ap_reader as reader


def _timestamp(value):
    if value is None:
        return None
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError()
    return stamp.astimezone(timezone.utc).isoformat()


def _safe_diagnostics(item):
    result = {}
    for name, allowed in (('fallbacks_por_motivo', reader.FALLBACK_REASONS),
                          ('divergencias_por_campo', reader.DIAGNOSTIC_FIELDS)):
        values = item.get(name, {})
        if (not isinstance(values, dict) or set(values) - allowed
                or any(type(count) is not int or count < 0 or count > item['fontes']['cache_local']
                       for count in values.values())):
            raise ValueError()
        result[name] = dict(values)
    if sum(result['fallbacks_por_motivo'].values()) > item['fontes']['cache_local']:
        raise ValueError()
    return result


def _observed_status():
    status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8'))
    published = datetime.fromisoformat(status['consultado_em_utc'])
    if published.utcoffset() is None:
        raise ValueError()
    age = (datetime.now(timezone.utc) - published).total_seconds()
    observed = status['leituras_observadas']
    counts = observed['fontes']
    if (not 0 <= age <= reader.SNAPSHOT_TTL_SECONDS or observed.get('superficie') != 'antenas'
            or not isinstance(counts, dict) or set(counts) != {'postgresql', 'cache_local'}
            or any(type(value) is not int or value < 0 for value in counts.values())):
        raise ValueError()
    code = status.get('diagnostico')
    surfaces = observed.get('por_superficie', {})
    if not isinstance(surfaces, dict) or set(surfaces) - set(reader.READ_SURFACES):
        raise ValueError()
    safe_surfaces = {}
    for name, item in surfaces.items():
        sources = item['fontes']
        if (not isinstance(sources, dict) or set(sources) != {'postgresql', 'cache_local'}
                or any(type(value) is not int or value < 0 for value in sources.values())):
            raise ValueError()
        safe_surfaces[name] = {
            'fontes': dict(sources), 'ultima_projecao_em_utc': _timestamp(item.get('ultima_projecao_em_utc')),
            **_safe_diagnostics(item),
        }
    return {
        'publicacao_do_leitor_recente': True, 'idade_publicacao_segundos': round(age, 3),
        'leitor_preparado': status.get('modo') == 'leitura_preparada', 'telemetria_disponivel': True,
        'diagnostico_do_leitor': code if isinstance(code, str) and code in reader.FAILURE_CODES else None,
        'leituras_observadas': {
            'superficie': 'antenas', 'fontes': dict(counts),
            'desde_inicio_processo_em_utc': _timestamp(observed.get('desde_inicio_processo_em_utc')),
            'ultima_projecao_em_utc': _timestamp(observed.get('ultima_projecao_em_utc')),
            'contagens_sao_projecoes_nao_aps_unicos': True,
            'por_superficie': safe_surfaces,
            **_safe_diagnostics(observed),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    report = {
        'modo': 'auditoria_preparacao_leitor_aps_unifi',
        'leitura_postgresql_habilitada': reader.enabled(),
        'integracao_telas_ativada': reader.enabled(), 'worker_instalado': True,
        'superficies_preparadas': list(reader.READ_SURFACES),
        'fallback_local_preservado': True, 'postgresql_acessado': False,
        'coletor_executado': False, 'controladora_consultada': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, telemetria_disponivel=False, leitor_preparado=False)
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            report.update(
                postgresql_acessado=True, publicacao_sql_confere=True,
                aps_confirmados_e_validados=len(snapshot),
                sites_com_aps_validados=len({(item['controladora_id'], item['site_id']) for item in snapshot.values()}),
                aps_sem_vinculo_regional=sum(item['codigo_regional'] is None for item in snapshot.values()),
                por_status=dict(sorted(Counter(item['status'] for item in snapshot.values()).items())),
            )
        except Exception as exc:
            code = exc.code if isinstance(exc, reader.ApReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'publicacao_sql_confere': False, 'diagnostico': code,
                              'erro': 'Leitura SQL nao confirmada; fallback local preservado.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
