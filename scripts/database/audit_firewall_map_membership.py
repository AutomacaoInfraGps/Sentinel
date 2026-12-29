"""Compare primary firewall membership with the stored map, without collecting devices."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def compare(primary, cached, codes):
    regionals = {item['codigo']: item for item in cached.get('regionais', [])}
    report = {}
    for code in codes:
        current = primary.get(code, [])
        regional = regionals.get(code, {})
        previous = regional.get('firewalls') or []
        serials = {item.get('serial', '').casefold() for item in previous}
        report[code] = {
            'firewalls_sql': len(current),
            'offline_sql': sum(item.get('status_disponibilidade') == 'offline' for item in current),
            'regional_presente_cache': code in regionals,
            'firewalls_cache': len(previous),
            'publicados_ausentes_cache': sum(item['serial'].casefold() not in serials for item in current),
            'regional_em_manutencao_cache': regional.get('em_manutencao') is True,
            'regional_inativa_cache': regional.get('ativo') is False,
            'status_regional_cache': regional.get('status'),
            'alertas_firewall_cache': sum(item.get('quantidade', 0)
                                         for item in regional.get('alertas', [])
                                         if item.get('tipo') == 'firewalls'),
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--regional', action='append', required=True)
    args = parser.parse_args()
    try:
        from services import firewall_observation_storage as storage
        snapshot = storage.read(storage.SOURCE_PATH)
        path = ROOT / 'output/mapa_monitoramento_cache.json'
        cached = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
        report = compare(snapshot.payload['firewalls_por_regional'], cached, args.regional)
        print(json.dumps({'conferencia_confirmada': True, 'revisao_sql': snapshot.revision,
                          'regionais': report, 'cache_nao_equivale_a_resposta_http': True,
                          'manutencoes_atuais_nao_consultadas': True,
                          'snapshot_atomico_entre_sql_e_cache': False,
                          'gravacoes_executadas': False, 'equipamentos_consultados': False}))
        return 0
    except Exception as exc:
        print(json.dumps({'conferencia_confirmada': False,
                          'codigo': getattr(exc, 'code', 'nao_confirmado'),
                          'gravacoes_executadas': False, 'equipamentos_consultados': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
