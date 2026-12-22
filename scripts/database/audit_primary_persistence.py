"""Consolidated explicit SQL read-only audit of migrated authorities, excluding SLA Excel."""

import argparse
from datetime import datetime, timezone
from importlib import import_module
import json
import os
from pathlib import Path
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Fixed adapters only. Import audit helpers, never CLI main, collectors or web application.
# domain: storage module, migration suffix, repository class, required confirmation
DOMAINS = {
    'cadastro_regional_servidores_links': ('regional_structure_storage', 'regional_structure',
        'RegionalStructureRepository', 'cadastro_sql_confere'),
    'metadados_switches': ('switch_metadata_storage', 'switch_metadata',
        'SwitchMetadataRepository', 'autoridade_inicializada'),
    'baseline_admins': ('admin_baseline_storage', 'admin_baseline',
        'AdminBaselineRepository', 'autoridade_inicializada'),
    'certificados': ('certificate_report_storage', 'certificate_report',
        'CertificateReportRepository', 'autoridade_inicializada'),
    'replicacao_ad': ('replication_report_storage', 'replication_report',
        'ReplicationReportRepository', 'autoridade_inicializada'),
    'observacoes_admins': ('admin_observation_storage', 'admin_observation',
        'AdminObservationRepository', 'autoridade_inicializada'),
    'observacoes_firewalls': ('firewall_observation_storage', 'firewall_observation',
        'FirewallObservationRepository', 'autoridade_inicializada'),
    'observacoes_switches': ('switch_observation_storage', 'switch_observation',
        'SwitchObservationRepository', 'autoridade_inicializada'),
    'conectividade_servidores': ('server_observation_storage', 'server_observation',
        'ServerObservationRepository', 'autoridade_inicializada'),
    'vpns': ('vpn_observation_storage', 'vpn_observation',
        'VPNObservationRepository', 'autoridade_inicializada'),
    'unifi_aps_wlans_radios': ('unifi_observation_storage', 'unifi_observation',
        'UniFiObservationRepository', 'autoridade_inicializada'),
    'inventario_firmware_switches': ('switch_firmware_inventory_storage', 'switch_firmware_inventory',
        'FirmwareInventoryRepository', 'autoridade_inicializada'),
    'jobs_tentativas_rascunhos_firmware': ('switch_update_jobs_storage', 'switch_update_jobs',
        'SwitchUpdateJobsRepository', 'autoridade_inicializada'),
    'fila_historico_revisao_acessos': ('access_review_history_storage', 'access_review_history',
        'AccessReviewHistoryRepository', 'autoridade_inicializada'),
    'cadastro_vms': ('vm_storage', 'vm_runtime', 'VMRepository', 'marcador_sql_presente'),
    'marcas_notificacoes': ('notification_state_primary', None, None, None),
}
COUNTS = frozenset({
    'revisao', 'revisao_cadastro_sql', 'regionais', 'servidores', 'links_atuais_validados',
    'registros', 'registros_metadados', 'cores_declarados', 'dispositivos',
    'contas_aprovadas_por_dispositivo', 'switches', 'firewalls', 'licencas', 'vpns',
    'aps', 'sites', 'wlans_configuradas', 'configuracoes_radio', 'estatisticas_radio',
    'alvos_ativos', 'alvos_sem_observacao', 'arquivos_observacao', 'vms_confirmadas',
    'usuarios', 'marcas_vistas', 'marcas_dispensadas', 'vinculos_switches_conferidos',
    'agendamentos', 'tentativas', 'rascunhos', 'jobs', 'execucoes',
})
CHECKS = frozenset({
    'cadastro_sql_confere', 'autoridade_inicializada', 'relatorio_sql_validado',
    'projecao_normalizada_confere', 'projecao_normalizada_conferida',
    'projecoes_normalizadas_conferidas', 'validacao_completa_confirmada', 'marcador_sql_presente',
})
ERROR_CODES = frozenset({'indisponivel', 'conflito', 'dados_invalidos', 'nao_inicializado'})


def allowed_runtime():
    return (os.environ.get('COMPUTERNAME', '').upper() == 'RIGEL'
            and os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() == 'production')


def inspect_domain(name, spec):
    started = perf_counter()
    report = {'configuracao_confirmada': False, 'estado_sql_confirmado': False,
              'postgresql_acesso_tentado': False, 'postgresql_acessado': False}
    try:
        storage_name, migration_name, class_name, confirmation = spec
        storage = import_module('services.' + storage_name)
        if storage.enabled() is not True:
            report['diagnostico'] = 'backend_primario_nao_selecionado'
            return report
        report.update(configuracao_confirmada=True, backend='postgresql_exclusivo',
                      fallback_local_permitido=False)
        if migration_name is None:
            report.update(postgresql_acesso_tentado=True, postgresql_acessado=None)
            checked = storage.check_database()
            confirmed = True  # check_database validates the activation marker and every user state.
        else:
            migration = import_module('scripts.database.migrate_' + migration_name)
            repo = getattr(migration.repository, class_name)()
            report.update(postgresql_acesso_tentado=True, postgresql_acessado=None)
            if migration_name == 'vm_runtime':
                checked = migration.inspect(repo, check_credentials=False)
            elif migration_name in ('switch_update_jobs', 'access_review_history'):
                checked = migration.check(repo)
            elif migration_name == 'switch_observation':
                # Validate current membership in the same snapshot used for this report.
                snapshot, bindings = repo.read_projection()
                checked = {'autoridade_inicializada': True, 'revisao': snapshot.revision,
                           'switches': len(snapshot.payload), 'vinculos_switches_conferidos': len(bindings)}
            else:
                checked = migration.inspect_database(repo)
            confirmed = checked.get(confirmation) is True
        report['postgresql_acessado'] = True
        if any(key in checked and checked[key] is not True for key in CHECKS):
            confirmed = False
        safe_counts = {key: value for key, value in checked.items() if key in COUNTS}
        if any(type(value) is not int or value < 0 for value in safe_counts.values()):
            raise ValueError()
        report.update(estado_sql_confirmado=confirmed, contagens=safe_counts,
                      verificacoes={key: checked[key] for key in CHECKS if key in checked})
        if not confirmed:
            report['diagnostico'] = 'conferencia_nao_confirmada'
    except Exception as error:
        code = getattr(error, 'code', None)
        report.update(estado_sql_confirmado=False,
                      diagnostico=code if isinstance(code, str) and code in ERROR_CODES else 'indisponivel')
    finally:
        report['duracao_ms'] = round((perf_counter() - started) * 1000, 1)
    return report


def audit():
    # Guard before imports, configuration or database reads, including direct Python callers.
    if not allowed_runtime():
        raise ValueError('Execute somente no Rigel fora do perfil HML.')
    started = datetime.now(timezone.utc).isoformat()
    domains = {name: inspect_domain(name, spec) for name, spec in DOMAINS.items()}
    pending = [name for name, item in domains.items() if item['estado_sql_confirmado'] is not True]
    return {
        'modo': 'auditoria_consolidada_persistencias_primarias_somente_leitura',
        'iniciada_em_utc': started,
        'concluida_em_utc': datetime.now(timezone.utc).isoformat(),
        'dominios_conferidos': len(domains), 'dominios_confirmados': len(domains) - len(pending),
        'todos_dominios_do_escopo_confirmados': not pending,
        'dominios_a_verificar': pending, 'persistencias': domains,
        'excecoes_de_escopo': {
            'contatos_sla': {'fonte_principal': 'excel_compartilhado',
                            'migracao_para_autoridade_sql_prevista': False,
                            'planilha_consultada_nesta_auditoria': False,
                            'integracao_com_outro_projeto_validada_nesta_auditoria': False},
            'credenciais_e_referencias_dpapi': {'migradas_para_postgresql': False,
                                              'segredos_de_equipamentos_decifrados': False},
        },
        'pendencias_migracao_fora_dos_dominios_conferidos': {
            'artefatos_revisao_acessos_alertad_sofia_permissoes_e_demais_fluxos': {
                'levantamento_integral_pendente': True, 'uso_ativo_no_rigel_conferido': False},
        },
        'somente_sla_e_credenciais_sao_excecoes_autorizadas': True,
        'postgresql_acesso_tentado': any(item['postgresql_acesso_tentado'] for item in domains.values()),
        'postgresql_acessado': any(item['postgresql_acessado'] is True for item in domains.values()),
        'snapshot_atomico_entre_dominios': False,
        'coletas_e_uso_pelas_telas_comprovados': False,
        'restauracao_backup_e_reinicio_validados': False,
        'migracao_integral_do_sentinel_afirmada': False,
        'cadastros_json_e_planilha_lidos': False, 'gravacoes_executadas': False,
        'coletor_executado': False, 'equipamentos_consultados': False,
        'nomes_ips_contas_e_segredos_exportados': False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true', required=True,
                        help='Autoriza somente as consultas SQL de leitura dos dominios fixos.')
    parser.parse_args(argv)
    if not allowed_runtime():
        print(json.dumps({'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    report = audit()
    print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))
    return 0 if report['todos_dominios_do_escopo_confirmados'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
