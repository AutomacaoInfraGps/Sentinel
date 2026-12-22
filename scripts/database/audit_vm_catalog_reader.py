"""Inspect VM registration readiness without exporting identities or querying hypervisors."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import vm_catalog_reader as reader


def _primary_audit(check_database):
    from scripts.database.audit_readers import summarize_vm_primary_status
    from services import vm_storage
    report = {
        'modo': 'auditoria_persistencia_sql_primaria_vms',
        'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
        'base_conferencia': 'conteudo_sql_e_marcador',
        'postgresql_acessado': False, 'cadastro_json_lido': False,
        'hipervisores_consultados': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
        'credenciais_decifradas': False,
    }
    try:
        status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
        report.update(summarize_vm_primary_status(status, now=datetime.now(timezone.utc),
                                                   max_age=reader.SNAPSHOT_TTL_SECONDS))
    except (OSError, ValueError, KeyError, TypeError):
        report.update(telemetria_disponivel=False, prontidao_confirmada=False)
    if check_database:
        from scripts.database.migrate_vm_runtime import inspect
        try:
            report['postgresql_acessado'] = True
            report.update(inspect(vm_storage.repository()))
            report['estado_sql_confirmado'] = True
        except Exception:
            report.update(estado_sql_confirmado=False, diagnostico='falha_na_leitura')
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0 if (report.get('estado_sql_confirmado') if check_database else report['prontidao_confirmada']) else 1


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
                'por_superficie': safe, 'contagens_sao_projecoes_nao_vms_unicas': True}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    from services import vm_storage
    try:
        if vm_storage.enabled():
            return _primary_audit(args.check_database)
    except Exception:
        print(json.dumps({'modo': 'auditoria_persistencia_vms', 'configuracao_confirmada': False,
                          'fallback_local_permitido': False}))
        return 1
    active = reader.enabled()
    report = {'modo': 'auditoria_preparacao_leitor_cadastro_vms',
              'leitura_postgresql_habilitada': active, 'integracao_telas_ativada': active,
              'worker_instalado': True, 'superficies_preparadas': list(reader.READ_SURFACES),
              'escopo': 'somente_cadastro_vms_rj_revisado', 'base_conferencia': 'campos_cadastrais_locais_e_sql',
              'observacoes_e_credenciais_nao_projetadas': True, 'hash_integral_regional_nao_exigido': True,
              'escrita_e_coleta_preservadas': True, 'fallback_local_preservado': True,
              'postgresql_acessado': False, 'hipervisores_consultados': False,
              'arquivos_modificados': False, 'identidades_ips_e_credenciais_exportados': False}
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            report.update(postgresql_acessado=True, cadastro_sql_confere=True, vms_confirmadas=len(snapshot))
        except Exception as exc:
            diagnostic = exc.code if isinstance(exc, reader.VMReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'cadastro_sql_confere': False, 'diagnostico': diagnostic,
                              'erro': 'Cadastro SQL nao confirmado; fonte local preservada.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
