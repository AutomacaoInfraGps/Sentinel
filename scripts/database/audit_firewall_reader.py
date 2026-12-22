"""Audit firewall reader preparation; SQL requires --check-database and never enables it."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import firewall_reader as reader


def inspect_primary(*, check_database=False):
    from services import firewall_observation_storage
    from services.firewall_observation_repository import FirewallObservationError
    report = {'modo': 'auditoria_persistencia_primaria_observacoes_firewalls',
              'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
              'cadastro_json_lido': False, 'arquivos_modificados': False,
              'equipamentos_consultados': False, 'coletor_executado': False,
              'identidades_ips_motivos_e_segredos_exportados': False,
              'postgresql_acesso_tentado': False, 'postgresql_acessado': False,
              'estado_sql_confirmado': False, 'prontidao_confirmada': False}
    try:
        if not firewall_observation_storage.enabled():
            raise FirewallObservationError('conflito')
        report['configuracao_confirmada'] = True
    except FirewallObservationError:
        report['configuracao_confirmada'] = False
        return report
    try:
        from scripts.database.audit_readers import summarize_firewall_primary_status
        status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
        report.update(summarize_firewall_primary_status(status, now=datetime.now(timezone.utc),
                                                          max_age=reader.SNAPSHOT_TTL_SECONDS))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        report['telemetria_disponivel'] = False
    if check_database:
        report.update(postgresql_acesso_tentado=True, postgresql_acessado=None)
        try:
            snapshot = firewall_observation_storage.read(firewall_observation_storage.SOURCE_PATH)
            report.update(postgresql_acessado=True, estado_sql_confirmado=True, revisao=snapshot.revision,
                          registros_confirmados=firewall_observation_storage.primary_counts(snapshot.payload)['firewalls'],
                          licencas_confirmadas=firewall_observation_storage.primary_counts(snapshot.payload)['licencas'])
        except Exception:
            report.update(diagnostico='falha_na_leitura', prontidao_confirmada=False,
                          registros_confirmados=None, licencas_confirmadas=None, revisao=None)
    return report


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
    counts = observed['fontes']
    if (not 0 <= age <= reader.SNAPSHOT_TTL_SECONDS or observed.get('superficie') != 'firewalls'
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
        }
    return {
        'publicacao_do_leitor_recente': True, 'idade_publicacao_segundos': round(age, 3),
        'leitor_preparado': status.get('modo') == 'leitura_preparada', 'telemetria_disponivel': True,
        'diagnostico_do_leitor': code if isinstance(code, str) and code in reader.FAILURE_CODES else None,
        'leituras_observadas': {
            'superficie': 'firewalls', 'fontes': dict(counts),
            'desde_inicio_processo_em_utc': _timestamp(observed.get('desde_inicio_processo_em_utc')),
            'ultima_projecao_em_utc': _timestamp(observed.get('ultima_projecao_em_utc')),
            'contagens_sao_projecoes_nao_firewalls_unicos': True,
            'por_superficie': safe_surfaces,
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true')
    args = parser.parse_args(argv)
    from services import firewall_observation_storage as storage
    from services.firewall_observation_repository import FirewallObservationError
    try:
        primary = storage.enabled()
    except FirewallObservationError:
        primary = True
    if primary:
        report = inspect_primary(check_database=args.check_database)
        print(json.dumps(report, indent=2, ensure_ascii=True))
        ready = report['estado_sql_confirmado'] if args.check_database else report['prontidao_confirmada']
        return 0 if ready else 1
    report = {
        'modo': 'auditoria_preparacao_leitor_firewalls', 'leitura_postgresql_habilitada': reader.enabled(),
        'integracao_telas_ativada': reader.enabled(), 'worker_instalado': True,
        'superficies_preparadas': list(reader.READ_SURFACES),
        'fallback_local_preservado': True, 'postgresql_acessado': False, 'coletor_executado': False,
        'equipamentos_consultados': False, 'arquivos_modificados': False,
        'identidades_ips_e_credenciais_exportados': False,
    }
    try:
        report.update(_observed_status())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        report.update(publicacao_do_leitor_recente=False, leitor_preparado=False, telemetria_disponivel=False)
    if args.check_database:
        try:
            snapshot = reader.fetch_snapshot()
            licenses = [license for item in snapshot.values() for license in item['licencas']]
            report.update(
                postgresql_acessado=True, publicacao_sql_confere=True, firewalls=len(snapshot), licencas=len(licenses),
                firewalls_com_firmware=sum(item['firmware'] is not None for item in snapshot.values()),
                licencas_sem_vencimento_conhecido=sum(item['expiracao_em'] is None and item['expiracao_data'] is None for item in licenses),
                licencas_com_dados_anteriores=sum(item['dados_anteriores'] for item in licenses),
                licencas_sem_coleta_conhecida=sum(item['coletado_em'] is None for item in licenses),
            )
        except Exception as exc:
            code = exc.code if isinstance(exc, reader.FirewallReadError) else 'falha_na_leitura'
            print(json.dumps({**report, 'publicacao_sql_confere': False, 'diagnostico': code,
                              'erro': 'Leitura SQL nao confirmada; fallback local preservado.'}))
            return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
