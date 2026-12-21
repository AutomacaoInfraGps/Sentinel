"""Initial connectivity import from a reviewed capture; no ping or automatic sync."""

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

from scripts.database.capture_server_connectivity import CaptureError, SOURCE, destination_status, summary, validate_capture
from scripts.database.import_firewall_cache import DatabaseProgress, ImportErrorSafe, _database_error
from services.operational_postgres import _identity

SOURCE_COLUMNS = ('id', 'versao', 'capturado_em', 'cadastro_sha256', 'observacoes_origem_sha256',
                  'projecao_sha256', 'digest_carga', 'snapshot_atomico', 'quantidade_servidores')
OBSERVATION_COLUMNS = ('fonte_id', 'codigo_regional', 'id_origem', 'ip', 'capturado_em',
                       'tentativa_em', 'confirmada', 'status_ultimo_confirmado',
                       'ultima_confirmacao_em', 'duracao_ultima_verificacao_segundos', 'erro_coleta_codigo')
TABLE_COLUMNS = {'fontes_conectividade_servidores': SOURCE_COLUMNS,
                 'conectividade_servidores': OBSERVATION_COLUMNS}
LOCK = (0x49434D50, 29)


@dataclass(frozen=True, repr=False)
class ConnectivityCatalog:
    payload: dict = field(repr=False)
    rows: dict = field(repr=False)

    @property
    def digest(self):
        return self.payload['digest_carga']


def build_catalog(raw):
    payload = validate_capture(raw)
    captured = datetime.fromisoformat(payload['capturado_em'])
    source = (SOURCE, 1, captured, payload['sha256_cadastro'], payload['sha256_observacoes_origem'],
              payload['sha256_projecao'], payload['digest_carga'], False, len(payload['observacoes']))
    records = []
    for row in payload['observacoes']:
        # The previous confirmed result remains historical when the latest attempt is inconclusive.
        records.append((SOURCE, row['codigo_regional'], row['id_origem'], row['ip'], captured,
                        datetime.fromisoformat(row['tentativa_em']), row['confirmada'], row['status_ultimo_confirmado'],
                        datetime.fromisoformat(row['ultima_confirmacao_em']) if row['ultima_confirmacao_em'] else None,
                        row['duracao_ultima_verificacao_segundos'], row['erro_coleta_codigo']))
    return ConnectivityCatalog(payload, {'fontes_conectividade_servidores': (source,),
                                         'conectividade_servidores': tuple(sorted(records))})


def _counts(cursor):
    result = {}
    for table in TABLE_COLUMNS:
        cursor.execute('SELECT count(*) FROM operacional.' + table)
        result[table] = cursor.fetchone()[0]
    return result


def _matches(cursor, catalog):
    matches = True
    for table, columns in TABLE_COLUMNS.items():
        selected = ','.join('host(ip)' if column == 'ip' else column for column in columns)
        cursor.execute('SELECT ' + selected + ' FROM operacional.' + table)
        matches = tuple(sorted(cursor.fetchall())) == catalog.rows[table] and matches
    return matches


def inspect_catalog(connection, catalog):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        destination = destination_status(cursor, catalog.payload)
        counts = _counts(cursor)
        return {**destination, 'tabelas_conectividade_conferidas': True, 'contagens': counts,
                'tabelas_conectividade_vazias': not any(counts.values()),
                'conteudo_confere_com_captura': _matches(cursor, catalog)}


def write_catalog(connection, catalog, *, progress=None):
    progress = progress or DatabaseProgress()
    with connection.cursor() as cursor:
        progress.phase = 'validacao_destino'
        cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
        cursor.execute("SET LOCAL lock_timeout='5s'")
        cursor.execute("SET LOCAL statement_timeout='30s'")
        _identity(cursor)
        from services.server_observation_write_guard import require_legacy_writer
        require_legacy_writer(cursor)
        cursor.execute('SELECT pg_try_advisory_xact_lock(%s,%s)', LOCK)
        if cursor.fetchone() != (True,):
            raise ImportErrorSafe('Outra carga de conectividade em andamento.')
        for table in ('regionais', 'servidores'):
            cursor.execute('LOCK TABLE operacional.' + table + ' IN SHARE MODE')
        for table in TABLE_COLUMNS:
            cursor.execute('LOCK TABLE operacional.' + table + ' IN ROW EXCLUSIVE MODE')
        if not destination_status(cursor, catalog.payload)['destino_compativel']:
            raise ImportErrorSafe('Destino divergente; nenhum vinculo existente sera alterado.')
        if any(_counts(cursor).values()):
            raise ImportErrorSafe('Conectividade ja carregada. Nao repetir a carga inicial.')
        if datetime.fromisoformat(catalog.payload['capturado_em']) > datetime.now(timezone.utc):
            raise ImportErrorSafe('Captura de conectividade com horario futuro.')
        progress.phase = 'insercao_conectividade_servidores'
        for table, columns in TABLE_COLUMNS.items():
            placeholders = ','.join('%s::inet' if column == 'ip' else '%s' for column in columns)
            sql = 'INSERT INTO operacional.' + table + ' (' + ','.join(columns) + ') VALUES (' + placeholders + ')'
            for row in catalog.rows[table]:
                cursor.execute(sql, row)
        progress.phase = 'conferencia_final'
        if not _matches(cursor, catalog):
            raise ImportErrorSafe('Conferencia divergente. Transacao cancelada.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='Captura congelada de conectividade, nao cadastro bruto.')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-database', action='store_true')
    mode.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    progress = DatabaseProgress(phase='leitura_captura')
    try:
        raw = args.source.read_bytes()
        catalog = build_catalog(raw)
        if args.source.read_bytes() != raw:
            raise CaptureError('Captura mudou durante a leitura. Nenhuma gravacao iniciada.')
        result = {'modo': 'simulacao_sem_conexao_ao_banco', **summary(catalog.payload)}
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
                    result['modo'] = 'carga_inicial_conectividade_servidores_confirmada'
                else:
                    result['banco'] = inspect_catalog(connection, catalog)
                    result['modo'] = 'conferencia_somente_leitura'
                progress.phase = 'finalizacao_transacao'
            result.update(postgresql_acessado=True, vinculos_sql_conferidos=True)
        print(json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False))
        return 0
    except (CaptureError, ImportErrorSafe) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(str(_database_error(progress.phase, exc)), file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
