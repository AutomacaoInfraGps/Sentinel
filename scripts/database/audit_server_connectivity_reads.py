"""Exibe contagens de fontes observadas pelo processo web, sem SQL ou coletas."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.server_connectivity_read_audit import SOURCES, SURFACES
from services.server_connectivity_reader import STATUS_PATH, enabled


def _stamp(value):
    try:
        stamp = datetime.fromisoformat(str(value or '').replace('Z', '+00:00'))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def build_report(status, now, reader_enabled):
    if not isinstance(status, dict):
        raise ValueError('Formato invalido.')
    queried = _stamp(status.get('consultado_em_utc'))
    age = (now - queried).total_seconds() if queried else None
    observed = status.get('leituras_observadas') or {}
    surfaces = observed.get('por_superficie') or {}
    rows = {}
    for surface in SURFACES:
        if surface not in surfaces:
            continue
        raw = surfaces[surface]
        counts = {name: raw['fontes'].get(name, 0) for name in SOURCES}
        protected = raw.get('status_protegido_preservado', 0)
        if any(type(value) is not int or value < 0 for value in (*counts.values(), protected)):
            raise ValueError('Contagem invalida.')
        latest = _stamp(raw.get('ultima_projecao_em_utc'))
        sql_latest = _stamp(raw.get('ultima_postgresql_em_utc'))
        rows[surface] = {
            'fontes': counts,
            'status_protegido_preservado': protected,
            'ultima_projecao_em_utc': latest.isoformat() if latest else None,
            'ultima_postgresql_em_utc': sql_latest.isoformat() if sql_latest else None,
        }
    started = _stamp(observed.get('desde_inicio_processo_em_utc'))
    recent = age is not None and 0 <= age <= 20
    return {
        'modo': 'auditoria_fontes_observadas_somente_leitura',
        'auditado_em_utc': now.isoformat(),
        'leitura_postgresql_habilitada': reader_enabled,
        'publicacao_do_leitor_recente': recent,
        'idade_publicacao_segundos': round(age, 3) if age is not None else None,
        'leitor_preparado': reader_enabled and recent and status.get('modo') == 'leitura_preparada',
        'telemetria_disponivel': isinstance(status.get('leituras_observadas'), dict),
        'desde_inicio_processo_em_utc': started.isoformat() if started else None,
        'contagens_sao_projecoes_nao_servidores_unicos': True,
        'por_superficie': rows,
        'auditoria_visual_realizada': False,
        'postgresql_consultado_por_este_script': False,
        'coletor_executado': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
    }


def main(argv=None):
    import argparse
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
        print('Execute somente no Rigel.', file=sys.stderr)
        return 1
    try:
        status = json.loads(STATUS_PATH.read_text(encoding='utf-8-sig'))
        report = build_report(status, datetime.now(timezone.utc), enabled())
        print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    except Exception:
        print('Telemetria indisponivel ou invalida. Confira o servico web e o status do leitor.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
