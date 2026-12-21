"""Local reader telemetry; optional explicit SQL audit, never collectors or writes."""

import argparse
from datetime import datetime, timezone
from importlib import import_module
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Explicit allowlist: no discovery/import of unrelated application modules.
READERS = {
    'firewalls': 'firewall_reader',
    'switches': 'switch_reader',
    'links': 'link_reader',
    'vpns_fortimanager': 'fortimanager_vpn_reader',
    'antenas': 'ap_reader',
    'wlans_configuradas': 'wlan_reader',
    'radios_nativos': 'ap_radio_reader',
    'cadastro_servidores': 'server_catalog_reader',
    'conectividade_servidores': 'server_connectivity_reader',
    'replicacao_declarada': 'replication_reader',
    'monitor_admins': 'admin_reader',
    'metadados_regionais': 'regional_metadata_reader',
    'inventario_firmware_switches': 'switch_firmware_reader',
    'contatos_sla': 'sla_contacts_reader',
    'cadastro_vms': 'vm_catalog_reader',
    'certificados_legados': 'certificate_reader',
    'estado_notificacoes_usuario': 'notification_state_reader',
}
SOURCES = frozenset({'postgresql', 'cache_local', 'cadastro'})


def _time(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError()
    return parsed.astimezone(timezone.utc)


def summarize_status(status, *, active, surfaces, max_age, now):
    if type(active) is not bool or now.utcoffset() is None:
        raise ValueError()
    age = (now - _time(status['consultado_em_utc'])).total_seconds()
    observed = status['leituras_observadas']
    start = _time(observed['desde_inicio_processo_em_utc'])
    if start > now:
        raise ValueError()
    raw_surfaces = observed.get('por_superficie', {})
    if not isinstance(raw_surfaces, dict) or set(raw_surfaces) - set(surfaces):
        raise ValueError()
    safe = {}
    for surface, item in raw_surfaces.items():
        counts = item['fontes']
        if (not isinstance(counts, dict) or set(counts) not in (
                {'postgresql', 'cache_local'}, set(SOURCES))
                or any(type(value) is not int or value < 0 for value in counts.values())):
            raise ValueError()
        # Do not add top-level totals: older readers repeat their primary surface there.
        total = sum(counts.values())
        safe[surface] = {'fontes': dict(counts), 'uso_observado': total > 0,
                         'sql_observado': counts['postgresql'] > 0}
    recent = 0 <= age <= max_age
    prepared = status.get('modo') == 'leitura_preparada'
    diagnostic = status.get('diagnostico') is not None
    ready = active and recent and prepared and not diagnostic
    return {'habilitado': active, 'telemetria_disponivel': True,
            'publicacao_recente': recent, 'idade_publicacao_segundos': round(age, 3),
            'leitor_preparado': prepared, 'diagnostico_presente': diagnostic,
            'prontidao_confirmada': ready,
            'situacao': 'pronto' if ready else 'desabilitado' if not active else 'requer_atencao',
            'desde_inicio_processo_em_utc': start.isoformat(),
            'por_superficie': safe,
            'superficies_sem_uso_observado': sorted(set(surfaces) - {
                name for name, item in safe.items() if item['uso_observado']})}


def inspect_reader(domain, module_name, now=None):
    active = None
    try:
        reader = import_module('services.' + module_name)
        if domain == 'switches':
            from services import switch_observation_storage
            if switch_observation_storage.enabled():
                active = True
                status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
                return summarize_switch_primary_status(status, now=now or datetime.now(timezone.utc),
                                                       max_age=reader.SNAPSHOT_TTL_SECONDS)
        if domain == 'firewalls':
            from services import firewall_observation_storage
            if firewall_observation_storage.enabled():
                active = True
                status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
                return summarize_firewall_primary_status(status, now=now or datetime.now(timezone.utc),
                                                         max_age=reader.SNAPSHOT_TTL_SECONDS)
        if domain == 'monitor_admins':
            from services import admin_observation_storage
            if admin_observation_storage.enabled():
                active = True
                status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
                return summarize_admin_observation_primary_status(
                    status, now=now or datetime.now(timezone.utc), max_age=reader.SNAPSHOT_TTL_SECONDS)
        if domain == 'replicacao_declarada':
            from services import replication_report_storage
            if replication_report_storage.enabled():
                active = True
                status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
                return summarize_replication_primary_status(status, now=now or datetime.now(timezone.utc),
                                                            max_age=reader.SNAPSHOT_TTL_SECONDS)
        if domain == 'certificados_legados':
            from services import certificate_report_storage
            if certificate_report_storage.enabled():
                active = True
                status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
                return summarize_certificate_primary_status(status, now=now or datetime.now(timezone.utc),
                                                            max_age=reader.SNAPSHOT_TTL_SECONDS)
        if domain == 'cadastro_vms':
            from services import vm_storage
            if vm_storage.enabled():
                active = True
                status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
                return summarize_vm_primary_status(status, now=now or datetime.now(timezone.utc),
                                                   max_age=reader.SNAPSHOT_TTL_SECONDS)
        if domain == 'estado_notificacoes_usuario':
            from services import notification_state_primary as primary
            if primary.enabled():
                active = True
                status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
                return summarize_primary_status(status, now=now or datetime.now(timezone.utc),
                                                max_age=reader.SNAPSHOT_TTL_SECONDS)
        if domain == 'conectividade_servidores':
            from services import server_observation_storage
            if server_observation_storage.enabled():
                return {'habilitado': True, 'backend': 'postgresql_exclusivo',
                        'fallback_local_permitido': False, 'telemetria_disponivel': False,
                        'leitura_direta_por_requisicao_ou_lote': True,
                        'prontidao_confirmada': False, 'situacao': 'conferencia_sql_explicita_necessaria'}
        active = reader.enabled()
        if domain == 'conectividade_servidores':
            from services.server_connectivity_read_audit import SURFACES
            surfaces, max_age = SURFACES, 20
        else:
            surfaces, max_age = reader.READ_SURFACES, reader.SNAPSHOT_TTL_SECONDS
        status = json.loads(reader.STATUS_PATH.read_text(encoding='utf-8-sig'))
        # A worker can publish while imports or earlier status reads are in progress.
        now = now or datetime.now(timezone.utc)
        return summarize_status(status, active=active, surfaces=surfaces, max_age=max_age, now=now)
    except Exception:
        return {'habilitado': active if type(active) is bool else None,
                'telemetria_disponivel': False, 'prontidao_confirmada': False,
                'situacao': 'telemetria_ausente_ou_invalida'}


def summarize_switch_primary_status(status, *, now, max_age):
    result = summarize_certificate_primary_status(status, now=now, max_age=max_age)
    result.pop('contagens_sao_registros_nao_certificados_unicos')
    return {**result, 'saude_real_dos_equipamentos_nao_validada': True}


def summarize_firewall_primary_status(status, *, now, max_age):
    prepared = status.get('modo') == 'persistencia_sql_preparada'
    licenses = status.get('licencas_confirmadas')
    if prepared and (type(licenses) is not int or licenses < 0):
        raise ValueError()
    result = summarize_certificate_primary_status(status, now=now, max_age=max_age)
    result.pop('contagens_sao_registros_nao_certificados_unicos')
    return {**result, 'licencas_confirmadas': licenses if prepared else None,
            'saude_real_dos_equipamentos_nao_validada': True}


def summarize_certificate_primary_status(status, *, now, max_age):
    if status.get('backend') != 'postgresql_exclusivo' or status.get('fallback_local_permitido') is not False:
        raise ValueError()
    prepared = status.get('modo') == 'persistencia_sql_preparada'
    count, revision = status.get('registros_confirmados'), status.get('revisao')
    if prepared:
        if type(count) is not int or count < 0 or type(revision) is not int or revision < 1:
            raise ValueError()
        if _time(status['relatorio_persistido_em']) > now:
            raise ValueError()
    normalized = dict(status)
    normalized['modo'] = 'leitura_preparada' if prepared else 'indisponivel'
    result = summarize_status(normalized, active=True, surfaces=(), max_age=max_age, now=now)
    return {**result, 'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'registros_confirmados': count if prepared else None, 'revisao': revision if prepared else None,
            'contagens_sao_registros_nao_certificados_unicos': True,
            'prontidao_nao_comprova_coleta_ou_uso_na_tela': True}


def summarize_admin_observation_primary_status(status, *, now, max_age):
    if status.get('backend') != 'postgresql_exclusivo' or status.get('fallback_local_permitido') is not False:
        raise ValueError()
    prepared = status.get('modo') == 'persistencia_sql_preparada'
    counts, revision = status.get('contagens_observadas'), status.get('revisao')
    if prepared:
        expected = {'dispositivos', 'contas_observadas', 'eventos', 'consultas_validas_declaradas',
                    'consultas_invalidas_declaradas', 'consultas_sem_confirmacao'}
        if (type(revision) is not int or revision < 1 or not isinstance(counts, dict)
                or set(counts) != expected or any(type(value) is not int or value < 0 for value in counts.values())
                or sum(counts[name] for name in ('consultas_validas_declaradas', 'consultas_invalidas_declaradas',
                                               'consultas_sem_confirmacao')) != counts['dispositivos']
                or _time(status['relatorio_persistido_em']) > now):
            raise ValueError()
    normalized = dict(status)
    normalized['modo'] = 'leitura_preparada' if prepared else 'indisponivel'
    result = summarize_status(normalized, active=True, surfaces=(), max_age=max_age, now=now)
    return {**result, 'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'contagens_observadas': counts if prepared else None, 'revisao': revision if prepared else None,
            'contagens_nao_sao_pessoas_unicas': True, 'baseline_aprovada_nao_consultada': True,
            'prontidao_nao_comprova_coleta_ou_uso_na_tela': True}


def summarize_replication_primary_status(status, *, now, max_age):
    if status.get('backend') != 'postgresql_exclusivo' or status.get('fallback_local_permitido') is not False:
        raise ValueError()
    prepared = status.get('modo') == 'persistencia_sql_preparada'
    count, revision, sources = status.get('registros_confirmados'), status.get('revisao'), status.get('registros_por_fonte')
    if prepared:
        if (type(count) is not int or count < 0 or type(revision) is not int or revision < 1
                or not isinstance(sources, dict) or set(sources) != {'local', 'publica'}
                or all(value is None for value in sources.values())
                or any(value is not None and (type(value) is not int or value < 0) for value in sources.values())
                or sum(value for value in sources.values() if value is not None) != count
                or _time(status['relatorio_persistido_em']) > now):
            raise ValueError()
    normalized = dict(status)
    normalized['modo'] = 'leitura_preparada' if prepared else 'indisponivel'
    result = summarize_status(normalized, active=True, surfaces=(), max_age=max_age, now=now)
    return {**result, 'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'registros_confirmados': count if prepared else None, 'registros_por_fonte': sources if prepared else None,
            'revisao': revision if prepared else None, 'contagens_nao_sao_controladores_unicos': True,
            'prontidao_nao_comprova_coleta_ou_uso_na_tela': True}


def summarize_vm_primary_status(status, *, now, max_age):
    if status.get('backend') != 'postgresql_exclusivo' or status.get('fallback_local_permitido') is not False:
        raise ValueError()
    count = status.get('vms_confirmadas')
    prepared = status.get('modo') == 'persistencia_sql_preparada'
    if prepared and (type(count) is not int or count < 0 or status.get('marcador_sql_presente') is not True):
        raise ValueError()
    normalized = dict(status)
    normalized['modo'] = 'leitura_preparada' if prepared else 'indisponivel'
    result = summarize_status(normalized, active=True, surfaces=(), max_age=max_age, now=now)
    return {**result, 'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'vms_confirmadas': count if prepared else None,
            'marcador_sql_presente': status.get('marcador_sql_presente') is True,
            'prontidao_nao_comprova_crud_pelo_navegador': True}


def summarize_primary_status(status, *, now, max_age):
    normalized = dict(status)
    normalized['modo'] = 'leitura_preparada' if status.get('modo') == 'persistencia_sql_preparada' else 'indisponivel'
    result = summarize_status(normalized, active=True, surfaces=(), max_age=max_age, now=now)
    operations = status['leituras_observadas']['operacoes_sql']
    if not isinstance(operations, dict) or set(operations) != {'leitura', 'vista', 'dispensa'}:
        raise ValueError()
    safe = {}
    for name, entry in operations.items():
        counts = {key: entry[key] for key in ('confirmadas', 'falhas')}
        if any(type(value) is not int or value < 0 for value in counts.values()):
            raise ValueError()
        last = entry['ultima_confirmacao_em_utc']
        if (last is None) != (counts['confirmadas'] == 0):
            raise ValueError()
        if last is not None:
            stamp = _time(last)
            if not _time(result['desde_inicio_processo_em_utc']) <= stamp <= now:
                raise ValueError()
        safe[name] = {**counts, 'ultima_confirmacao_em_utc': last}
    return {**result, 'backend': 'postgresql_exclusivo', 'fallback_local_permitido': False,
            'operacoes_sql': safe,
            'escrita_backend_observada': any(safe[name]['confirmadas'] > 0 for name in ('vista', 'dispensa')),
            'contagens_sao_operacoes_backend_nao_requisicoes_http': True,
            'prontidao_nao_comprova_interacao_no_navegador': True}


def audit_readers(now=None, *, check_switch_metadata=False, check_server_observation=False):
    started_at = now or datetime.now(timezone.utc)
    domains = {name: inspect_reader(name, module, now) for name, module in READERS.items()}
    server_primary = None
    if check_server_observation:
        from scripts.database.audit_server_observation import inspect_primary
        server_primary = inspect_primary(check_database=True)
        domains['conectividade_servidores'].update(
            estado_sql_confirmado=server_primary['estado_sql_confirmado'],
            prontidao_confirmada=server_primary['estado_sql_confirmado'],
            situacao='sql_conferido' if server_primary['estado_sql_confirmado'] else 'conferencia_sql_nao_confirmada')
    pending = [name for name, item in domains.items() if not item['prontidao_confirmada']]
    result = {'modo': 'auditoria_consolidada_telemetria_leitores_somente_leitura',
            'auditado_em_utc': started_at.isoformat(), 'leitores_verificados': len(domains),
            'leitores_prontos': len(domains) - len(pending),
            'todos_leitores_prontos': not pending, 'dominios_a_verificar': pending,
            'leitores': domains, 'postgresql_acessado': False, 'coletor_executado': False,
            'equipamentos_consultados': False, 'arquivos_modificados': False,
            'identidades_ips_e_credenciais_exportados': False,
            'prontidao_nao_comprova_equivalencia_atual_com_sql': True,
            'contagens_cumulativas_nao_sao_equipamentos_unicos': True,
            'fallback_observado_nao_e_classificado_como_falha': True,
            'ausencia_de_uso_nao_e_falha': True, 'captura_dos_status_nao_atomica': True,
            'migracao_integral_do_sentinel_nao_afirmada': True}
    if check_switch_metadata:
        from scripts.database.audit_switch_metadata import inspect_metadata
        primary = inspect_metadata(check_database=True)
        result.update(modo='auditoria_consolidada_telemetria_e_sql_somente_leitura',
                      persistencias_primarias={'metadados_switches': primary},
                      postgresql_acessado=primary['postgresql_acessado'],
                      postgresql_acesso_tentado=primary['postgresql_acesso_tentado'],
                      todos_dominios_conferidos=not pending and primary['estado_sql_confirmado'] is True)
    if server_primary is not None:
        result.setdefault('persistencias_primarias', {})['conectividade_servidores'] = server_primary
        result.update(modo='auditoria_consolidada_telemetria_e_sql_somente_leitura',
                      postgresql_acessado=result['postgresql_acessado'] or server_primary['postgresql_acessado'],
                      postgresql_acesso_tentado=True,
                      todos_dominios_conferidos=not pending and server_primary['estado_sql_confirmado'] is True
                        and result.get('todos_dominios_conferidos', True))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-switch-metadata', action='store_true',
                        help='Consulta SQL dos metadados primarios; demais leitores usam telemetria local.')
    parser.add_argument('--check-server-observation', action='store_true',
                        help='Confere a autoridade primaria e a projecao SQL de conectividade.')
    args = parser.parse_args(argv)
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    options = {}
    if args.check_switch_metadata:
        options['check_switch_metadata'] = True
    if args.check_server_observation:
        options['check_server_observation'] = True
    report = audit_readers(**options)
    print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))
    return 0 if report.get('todos_dominios_conferidos', report['todos_leitores_prontos']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
