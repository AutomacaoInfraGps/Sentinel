"""VPN reader readiness/observed sources. SQL requires --check-database."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import fortimanager_vpn_reader as reader


def _audit_timestamp(value):
    if value is None:
        return None
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError()
    return stamp.astimezone(timezone.utc).isoformat()


def _audit_counts(counts):
    if (not isinstance(counts, dict)
            or set(counts) != {'postgresql', 'cache_local'}
            or any(type(value) is not int or value < 0 for value in counts.values())):
        raise ValueError()
    return dict(counts)


def _audit_surfaces(observed):
    surfaces = observed.get('por_superficie', {})
    if (not isinstance(surfaces, dict) or set(surfaces) - set(reader.READ_SURFACES)
            or any(not isinstance(item, dict) for item in surfaces.values())):
        raise ValueError()
    return {name: {
        'fontes': _audit_counts(item['fontes']),
        'ultima_projecao_em_utc': _audit_timestamp(item.get('ultima_projecao_em_utc')),
    } for name, item in surfaces.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    result = {
        'modo': 'auditoria_preparacao_leitor_vpns_fortimanager',
        'leitura_postgresql_habilitada': reader.enabled(),
        'integracao_telas_ativada': reader.enabled(), 'fallback_local_preservado': True,
        'superficies_preparadas': list(reader.READ_SURFACES),
        'postgresql_acessado': False, 'coletor_executado': False,
        'arquivos_modificados': False, 'identidades_ips_e_credenciais_exportados': False,
    }
    # This file is published by the web-process worker, not by this audit process.
    try:
        status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8'))
        published = datetime.fromisoformat(status['consultado_em_utc'])
        age = (datetime.now(timezone.utc) - published).total_seconds()
        observed = status['leituras_observadas']
        if not isinstance(observed, dict):
            raise ValueError()
        counts = _audit_counts(observed['fontes'])
        surfaces = _audit_surfaces(observed)
        if (published.utcoffset() is None or not 0 <= age <= reader.SNAPSHOT_TTL_SECONDS
                or observed.get('superficie') != 'vpns'):
            raise ValueError()
        result.update(
            publicacao_do_leitor_recente=True, idade_publicacao_segundos=round(age, 3),
            leitor_preparado=status.get('modo') == 'leitura_preparada',
            telemetria_disponivel=True,
            leituras_observadas={
                'superficie': 'vpns', 'fontes': counts,
                'desde_inicio_processo_em_utc': _audit_timestamp(observed.get('desde_inicio_processo_em_utc')),
                'ultima_projecao_em_utc': _audit_timestamp(observed.get('ultima_projecao_em_utc')),
                'contagens_sao_projecoes_nao_vpns_unicas': True,
                'por_superficie': surfaces,
            },
        )
    except (OSError, ValueError, KeyError, TypeError):
        result.update(publicacao_do_leitor_recente=False, telemetria_disponivel=False, leitor_preparado=False)
    if args.check_database:
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            print(json.dumps({**result, 'erro': 'Execute a consulta SQL somente no Rigel fora do perfil HML.'}))
            return 1
        result['postgresql_acessado'] = True
        try:
            snapshot = reader.fetch_snapshot()
            times = [datetime.fromisoformat(item['coletado_em']) for item in snapshot.values()]
            result.update(
                vpns=len(snapshot), por_status=dict(Counter(item['status'] for item in snapshot.values())),
                coletado_em_utc=min(times).isoformat(),
                idade_coleta_segundos=round((datetime.now(timezone.utc) - min(times)).total_seconds(), 3),
                publicacao_sql_confere=True,
            )
        except Exception:
            print(json.dumps({**result, 'publicacao_sql_confere': False,
                              'erro': 'Consulta ou validacao SQL indisponivel; nenhuma configuracao alterada.'}))
            return 1
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
