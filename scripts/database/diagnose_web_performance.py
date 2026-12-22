"""Read-only local SQL and projection timing; never imports the web application."""

import cProfile
from datetime import datetime, timezone
import json
from pathlib import Path
import pstats
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def windows_load():
    script = r'''
$ErrorActionPreference='Stop'
$cpu=Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
$os=Get-CimInstance Win32_OperatingSystem
$cores=[int](Get-CimInstance Win32_ComputerSystem).NumberOfLogicalProcessors
$all=@(Get-CimInstance Win32_PerfFormattedData_PerfProc_Process)
$groups=@()
foreach($prefix in @('python','postgres','MsMpEng','MsSense')) {
    $selected=@($all | Where-Object {$_.Name -match ('^'+$prefix+'(?:#\d+)?$')})
    $sum=($selected | Measure-Object PercentProcessorTime -Sum).Sum
    $groups+=@{processo=$prefix;quantidade=$selected.Count;cpu_maquina_pct=if($cores -gt 0){[math]::Round($sum/$cores,2)}else{$null}}
}
@{cpu_pct=[int]$cpu.PercentProcessorTime;processadores_logicos=$cores;
  memoria_livre_mb=[math]::Round($os.FreePhysicalMemory/1024,1);
  memoria_total_mb=[math]::Round($os.TotalVisibleMemorySize/1024,1);processos=$groups}|ConvertTo-Json -Compress -Depth 4
'''
    result = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],
                            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20)
    if result.returncode != 0:
        raise RuntimeError('Local counters unavailable')
    return json.loads(result.stdout.lstrip('\ufeff'))


def sql_samples():
    import psycopg
    from services.operational_postgres_credentials import read_collector_password
    from services.operational_postgres import _identity
    result = []
    for _ in range(3):
        started = perf_counter()
        password = read_collector_password()
        credential_ms = (perf_counter()-started)*1000
        try:
            started = perf_counter()
            connection = psycopg.connect(host='127.0.0.1', port=5433, dbname='sentinel',
                user='sentinel_collector', password=password, connect_timeout=5,
                application_name='sentinel_readonly_performance_probe',
                options='-c search_path=pg_catalog -c default_transaction_read_only=on -c statement_timeout=5000')
            connection_ms = (perf_counter()-started)*1000
        finally:
            password = None
        try:
            started = perf_counter()
            with connection.cursor() as cursor:
                _identity(cursor)
                cursor.execute('SELECT 1')
                if cursor.fetchone() != (1,):
                    raise RuntimeError('Unexpected SQL result')
            query_ms = (perf_counter()-started)*1000
        finally:
            try:
                connection.rollback()
            finally:
                connection.close()
        result.append({'cofre_ms':round(credential_ms,1), 'conexao_ms':round(connection_ms,1),
                       'consulta_ms':round(query_ms,1)})
    return result


def profile_call(action):
    profiler = cProfile.Profile()
    started = perf_counter()
    count = profiler.runcall(action)
    elapsed = (perf_counter()-started)*1000
    entries = pstats.Stats(profiler).stats
    rows = []
    # Exclusive times identify the expensive operations without double-counting
    # every parent call. Function names only: no arguments, locals or SQL text.
    for (filename, line, function), (_, calls, own, cumulative, _) in sorted(
            entries.items(), key=lambda item:item[1][2], reverse=True)[:12]:
        rows.append({'arquivo':Path(filename).name, 'linha':line, 'funcao':function[:120],
                     'chamadas':calls, 'proprio_ms':round(own*1000,1),
                     'acumulado_ms':round(cumulative*1000,1)})
    return {'registros':count, 'total_ms':round(elapsed,1), 'funcoes_por_tempo_proprio':rows}


def server_projection():
    from flask import Flask
    from services import server_observation_storage as storage
    from services import server_connectivity
    from services.server_observation_repository import ServerObservationRepository
    if not storage.enabled():
        raise RuntimeError('Primary server storage required')
    _, _, targets = ServerObservationRepository().read_bound()
    records = [{'regional':code, 'id':identifier, 'ip':address} for code,identifier,address in targets]
    with Flask('readonly-server-probe').test_request_context('/api/notifications'):
        return profile_call(lambda:len(server_connectivity.project_many(records, audit_surface='notificacoes')))


def ap_projection():
    from flask import Flask
    from services import unifi_observation_storage as storage
    from services import ap_reader
    from services.unifi_observation_repository import UniFiObservationRepository
    if not storage.enabled():
        raise RuntimeError('Primary AP storage required')
    snapshot, bindings = UniFiObservationRepository().read_projection()
    grouped = {}
    for record in snapshot.payload['aps']:
        grouped.setdefault(bindings[record['site_id']], []).append(record)
    def project():
        return sum(len(ap_reader.project_records(records, controller=snapshot.payload['controller'],
            regional=code, audit_surface='notificacoes', maintenance_overlay=True))
                   for code, records in grouped.items())
    with Flask('readonly-ap-probe').test_request_context('/api/notifications'):
        return profile_call(project)


def main():
    from scripts.database.postgresql_backup import runtime_guard
    from scripts.database.rehearse_regional_access_consumers import diagnostic
    try:
        runtime_guard()
    except Exception as error:
        print(json.dumps({'modo':'diagnostico_nao_executado','diagnostico':diagnostic(error)}))
        return 1
    report = {'modo':'diagnostico_desempenho_somente_leitura',
              'em_utc':datetime.now(timezone.utc).isoformat(),
              'gravacoes_sql_executadas':False,'aplicativo_web_importado':False,
              'coletas_remotas_executadas':False,'identidades_ips_e_credenciais_exportados':False}
    for name, action in (('windows_antes',windows_load), ('sql',sql_samples),
                         ('projecao_servidores',server_projection), ('projecao_aps',ap_projection),
                         ('windows_depois',windows_load)):
        try:
            report[name] = {'confirmado':True,'resultado':action()}
        except Exception as error:
            report[name] = {'confirmado':False,'diagnostico':diagnostic(error)}
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
