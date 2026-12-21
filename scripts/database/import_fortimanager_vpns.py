"""Carga inicial FM separada das VPNs SSH; simulacao por padrao, sem coletor."""

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.capture_fortimanager_vpns import CaptureError, SOURCE, aware, summary, validate
from scripts.database.import_firewall_cache import DatabaseProgress, ImportErrorSafe, _database_error


SOURCE_COLUMNS = ('id', 'versao', 'dispositivo_namespace', 'dispositivo_nome', 'vdom', 'capturado_em',
                  'estado_operacional_sha256', 'catalogo_regionais_sha256', 'projecao_sha256',
                  'digest_carga', 'snapshot_atomico', 'quantidade_vpns')
VPN_COLUMNS = ('fonte_id', 'dispositivo_namespace', 'dispositivo_nome', 'vdom', 'tunel',
               'codigo_regional', 'regional_origem', 'vinculo_regional', 'interface', 'status',
               'coletado_em', 'hora_verificacao_legada', 'via_coleta', 'vdom_origem', 'capturado_em')
TABLE_COLUMNS = {'fontes_vpns_fortimanager': SOURCE_COLUMNS, 'vpns_fortimanager': VPN_COLUMNS}
LOCK = (0x464D4750, 31)


@dataclass(frozen=True, repr=False)
class VPNCatalog:
    payload: dict = field(repr=False)
    rows: dict = field(repr=False)

    @property
    def digest(self):
        return self.payload['digest_carga']


def build_catalog(raw):
    payload = validate(json.loads(raw.decode('utf-8-sig')))
    if type(payload['version']) is not int:
        raise CaptureError('Versao de captura invalida.')
    captured = datetime.fromisoformat(aware(payload['capturado_em']))
    first = payload['vpns'][0]
    source = (SOURCE, 1, first['device_namespace'], first['device'], first['vdom'], captured,
              payload['sha256_estado_operacional'], payload['sha256_catalogo_regionais'],
              payload['sha256_projecao'], payload['digest_carga'], False, len(payload['vpns']))
    records = []
    for row in payload['vpns']:
        collected = datetime.fromisoformat(aware(row['coletado_em']))
        if collected > captured:
            raise CaptureError('Coleta posterior a captura; nenhuma data sera ajustada.')
        legacy = row['ultima_verificacao']
        if legacy and datetime.strptime(legacy, '%H:%M:%S').strftime('%H:%M:%S') != legacy:
            raise CaptureError('Hora legada exige formato HH:MM:SS; nao sera convertida em data.')
        records.append((SOURCE, row['device_namespace'], row['device'], row['vdom'], row['tunel'],
                        row['codigo_regional'], row['regional'], row['vinculo_regional'], row['interface'],
                        row['status'], collected, legacy, 'fortimanager_proxy', 'consulta_fortimanager', captured))
    return VPNCatalog(payload, {'fontes_vpns_fortimanager': (source,), 'vpns_fortimanager': tuple(sorted(records))})


def _identity(cursor):
    from services.operational_postgres import _identity as check_identity
    check_identity(cursor)


def _destination(cursor, catalog):
    cursor.execute('SELECT codigo FROM operacional.regionais WHERE presente_no_cadastro')
    present = {row[0] for row in cursor.fetchall()}
    catalog_codes = set(catalog.payload['regionais_no_catalogo'])
    bound = {row['codigo_regional'] for row in catalog.payload['vpns'] if row['codigo_regional'] is not None}
    pending = {row['regional'] for row in catalog.payload['vpns']
               if row['codigo_regional'] is None and row['regional'] not in (None, 'SEM_REGIONAL')}
    missing = len(catalog_codes - present)
    outside = len(present - catalog_codes)
    bound_missing = len(bound - present)
    pending_now_present = len(pending & present)
    cursor.execute('SELECT to_regclass(%s)', ('operacional.vpns',))
    legacy_present = cursor.fetchone()[0] is not None
    legacy_count = None
    if legacy_present:
        cursor.execute('SELECT count(*) FROM operacional.vpns')
        legacy_count = cursor.fetchone()[0]
    return {
        'regionais_da_captura_ausentes_ou_inativas_no_banco': missing,
        'regionais_ativas_no_banco_fora_da_captura': outside,
        'regionais_vinculadas_ausentes_ou_inativas': bound_missing,
        'pendencias_que_exigem_revisao_de_vinculo': pending_now_present,
        'destino_compativel': not any((missing, outside, bound_missing, pending_now_present)),
        'tabela_ssh_existente': legacy_present, 'vpns_ssh_existentes': legacy_count,
        'tabelas_ssh_modificadas': False, 'vinculos_existentes_modificados': False,
    }


def _table_presence(cursor):
    result = {}
    for table in TABLE_COLUMNS:
        cursor.execute('SELECT to_regclass(%s)', ('operacional.' + table,))
        result[table] = cursor.fetchone()[0] is not None
    return result


def _counts(cursor):
    result = {}
    for table in TABLE_COLUMNS:
        cursor.execute('SELECT count(*) FROM operacional.' + table)
        result[table] = cursor.fetchone()[0]
    return result


def _matches(cursor, catalog):
    result = True
    for table, columns in TABLE_COLUMNS.items():
        cursor.execute('SELECT ' + ','.join(columns) + ' FROM operacional.' + table)
        result = tuple(sorted(cursor.fetchall())) == catalog.rows[table] and result
    return result


def inspect_catalog(connection, catalog):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        destination = _destination(cursor, catalog)
        presence = _table_presence(cursor)
        prepared = all(presence.values())
        counts = _counts(cursor) if prepared else None
        return {**destination, 'tabelas_fortimanager_presentes': presence,
                'tabelas_fortimanager_preparadas': prepared, 'contagens_fortimanager': counts,
                'tabelas_fortimanager_vazias': not any(counts.values()) if prepared else None,
                'conteudo_confere_com_captura': _matches(cursor, catalog) if prepared else False}


def write_catalog(connection, catalog, *, progress=None):
    progress = progress or DatabaseProgress()
    with connection.cursor() as cursor:
        progress.phase = 'validacao_destino'
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        cursor.execute("SET LOCAL lock_timeout='5s'")
        cursor.execute("SET LOCAL statement_timeout='30s'")
        _identity(cursor)
        from services.vpn_observation_write_guard import require_legacy_vpn_writer
        require_legacy_vpn_writer(cursor)
        cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', LOCK)
        if cursor.fetchone() != (True,):
            raise ImportErrorSafe('Outra carga FortiManager em andamento.')
        cursor.execute('LOCK TABLE operacional.regionais IN ACCESS SHARE MODE')
        if not all(_table_presence(cursor).values()):
            raise ImportErrorSafe('Tabelas FortiManager ainda nao preparadas. Nenhuma carga executada.')
        for table in TABLE_COLUMNS:
            cursor.execute('LOCK TABLE operacional.' + table + ' IN ROW EXCLUSIVE MODE')
        if not _destination(cursor, catalog)['destino_compativel']:
            raise ImportErrorSafe('Destino divergente. Nenhum vinculo sera alterado.')
        if any(_counts(cursor).values()):
            raise ImportErrorSafe('Tabelas FortiManager ja possuem dados. Nao repetir carga inicial.')
        if datetime.fromisoformat(aware(catalog.payload['capturado_em'])) > datetime.now(timezone.utc):
            raise ImportErrorSafe('Captura com horario futuro. Carga bloqueada.')
        progress.phase = 'insercao_vpns_fortimanager'
        for table, columns in TABLE_COLUMNS.items():
            sql = ('INSERT INTO operacional.' + table + ' (' + ','.join(columns)
                   + ') VALUES (' + ','.join(['%s'] * len(columns)) + ')')
            for row in catalog.rows[table]:
                cursor.execute(sql, row)
        progress.phase = 'conferencia_final'
        if (not _matches(cursor, catalog)
                or not _destination(cursor, catalog)['destino_compativel']):
            raise ImportErrorSafe('Conferencia final divergente. Transacao cancelada.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='Captura congelada do FortiManager.')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-database', action='store_true', help='Conferencia somente leitura, mesmo antes da migracao.')
    mode.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    progress = DatabaseProgress(phase='leitura_captura')
    try:
        raw = args.source.read_bytes()
        catalog = build_catalog(raw)
        if args.source.read_bytes() != raw:
            raise CaptureError('Captura mudou durante a leitura. Nenhuma conexao iniciada.')
        result = {'modo': 'simulacao_sem_postgresql', **summary(catalog.payload)}
        if args.apply or args.check_database:
            if os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL':
                raise CaptureError('Execute a operacao SQL somente no Rigel.')
            if args.apply and args.expected_digest != catalog.digest:
                raise CaptureError('Gravacao exige o digest exato da captura revisada.')
            from services.operational_postgres import connect_collector
            progress.phase = 'conexao'
            with connect_collector(read_only=not args.apply) as connection:
                if args.apply:
                    write_catalog(connection, catalog, progress=progress)
                    result['modo'] = 'carga_inicial_vpns_fortimanager_confirmada'
                else:
                    result['banco'] = inspect_catalog(connection, catalog)
                    result['modo'] = 'conferencia_destino_somente_leitura'
                progress.phase = 'finalizacao_transacao'
            result['postgresql_acessado'] = True
            result['vinculos_sql_conferidos'] = True
        print(json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False))
        return 0
    except (CaptureError, ImportErrorSafe) as error:
        print(str(error), file=sys.stderr)
    except Exception as error:
        if progress.phase == 'leitura_captura':
            print('Falha na leitura da captura. Valores e caminhos omitidos.', file=sys.stderr)
        else:
            print(str(_database_error(progress.phase, error)), file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
