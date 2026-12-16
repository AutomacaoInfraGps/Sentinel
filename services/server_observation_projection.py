"""Atomic normalized ICMP projection; caller owns transaction, identity and locks."""

from datetime import datetime, timezone
import hashlib
import json

from scripts.database.import_server_connectivity import OBSERVATION_COLUMNS

SOURCE = 'sentinel_conectividade_servidores_icmp'
TABLE = 'operacional.conectividade_servidores'
REGIONS_SQL = 'SELECT codigo FROM operacional.regionais WHERE presente_no_cadastro'
SERVERS_SQL = 'SELECT codigo_regional,id_origem,host(ip),ativo,presente_no_snapshot FROM operacional.servidores'
ROWS_SQL = ('SELECT ' + ','.join('host(ip)' if key == 'ip' else key for key in OBSERVATION_COLUMNS)
            + ',presente_na_captura FROM ' + TABLE + ' WHERE fonte_id=%s')


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                    allow_nan=False, separators=(',', ':')).encode()).hexdigest()


def rows_for(targets, payload, now):
    rows = []
    for code, identifier, address in targets:
        observation = payload.get(hashlib.sha256(address.encode('ascii')).hexdigest() + '.json')
        if observation is None:
            continue  # A new target may not have been probed yet.
        rows.append((SOURCE, code, identifier, address, now,
                     datetime.fromisoformat(observation['tentativa_em']),
                     observation['coleta_status_confirmada'], observation.get('status'),
                     datetime.fromisoformat(observation['ultima_verificacao']) if observation.get('ultima_verificacao') else None,
                     observation.get('tempo_resposta'), observation.get('erro_coleta_codigo')))
    return sorted(rows)


def _content(row):
    return (*row[:4], *row[5:11])


def inspect_projection(cursor, targets, payload):
    cursor.execute(REGIONS_SQL)
    regions = {row[0] for row in cursor.fetchall()}
    cursor.execute(SERVERS_SQL)
    normalized = [(code, identifier, address) for code, identifier, address, active, present in cursor.fetchall()
                  if active is not False and present]
    if sorted(normalized) != sorted(targets) or any(code not in regions for code, _, _ in targets):
        raise ValueError('Cadastro normalizado divergente.')
    cursor.execute(ROWS_SQL, (SOURCE,))
    stored = cursor.fetchall()
    expected = rows_for(targets, payload, datetime.now(timezone.utc))
    active = [row for row in stored if row[-1] is True]
    return (sorted(_content(row) for row in active) == sorted(_content(row) for row in expected)), stored, expected


def write_projection(cursor, targets, payload):
    cursor.execute('SELECT id,versao FROM operacional.fontes_conectividade_servidores WHERE id=%s', (SOURCE,))
    if cursor.fetchone() != (SOURCE, 1):
        raise ValueError('Fonte inicial de conectividade ausente.')
    _, stored, expected = inspect_projection(cursor, targets, payload)
    previous = {row[:3]: row for row in stored}
    for row in expected:
        old = previous.get(row[:3])
        if old is None or old[3] != row[3]:
            continue  # Changed IP never inherits the previous address's confirmation.
        if (row[5] < old[5] or (row[5] == old[5] and _content(row) != _content(old))
                or (old[8] and (not row[8] or row[8] < old[8]))
                or (row[8] and row[8] == old[8] and (row[7], row[9]) != (old[7], old[9]))):
            raise ValueError('Projecao mais recente ou conflitante; transacao cancelada.')
    # Release old current-IP bindings before assigning moved/reused addresses.
    keys = {row[:3]: row[3] for row in expected}
    for old in stored:
        if old[-1] and (old[:3] not in keys or keys[old[:3]] != old[3]):
            cursor.execute('UPDATE ' + TABLE + ' SET presente_na_captura=false, atualizado_em=CURRENT_TIMESTAMP '
                           'WHERE fonte_id=%s AND codigo_regional=%s AND id_origem=%s', old[:3])
    placeholders = ','.join('%s::inet' if key == 'ip' else '%s' for key in OBSERVATION_COLUMNS)
    sql = ('INSERT INTO ' + TABLE + ' (' + ','.join(OBSERVATION_COLUMNS) +
           ',presente_na_captura,atualizado_em) VALUES (' + placeholders +
           ',true,CURRENT_TIMESTAMP) ON CONFLICT (fonte_id,codigo_regional,id_origem) DO UPDATE SET ' +
           ','.join(key + '=EXCLUDED.' + key for key in OBSERVATION_COLUMNS[3:]) +
           ',presente_na_captura=true,atualizado_em=CURRENT_TIMESTAMP')
    for row in expected:
        old = previous.get(row[:3])
        if old is None or old[-1] is not True or _content(old) != _content(row):
            cursor.execute(sql, row)
    if expected:
        # Existing schema intentionally records snapshot_atomico=false; raw file
        # migration did not establish atomic evidence across all measurements.
        now = expected[0][4]
        projected = [(*row[:4], *(value.isoformat() if isinstance(value, datetime) else value for value in row[5:]))
                     for row in expected]
        hashes = (_hash(targets), _hash(payload), _hash(projected))
        digest = _hash((SOURCE, *hashes))
        columns = ('versao,capturado_em,cadastro_sha256,observacoes_origem_sha256,'
                   'projecao_sha256,digest_carga,snapshot_atomico,quantidade_servidores')
        cursor.execute('INSERT INTO operacional.sincronizacoes_conectividade_servidores (fonte_id,' + columns +
                       ') VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (fonte_id) DO UPDATE SET ' +
                       ','.join(key + '=EXCLUDED.' + key for key in columns.split(',')) + ',sincronizado_em=CURRENT_TIMESTAMP',
                       (SOURCE, 1, now, *hashes, digest, False, len(expected)))
    if inspect_projection(cursor, targets, payload)[0] is not True:
        raise ValueError('Conferencia final divergente.')
