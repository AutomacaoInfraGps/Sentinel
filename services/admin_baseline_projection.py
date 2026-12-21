"""Approval projection only; caller owns the authority transaction and lock."""

import hashlib
import json

from services.admin_baseline_repository import AdminBaselineError

SOURCE_ID = 'sentinel_admin_monitor'


def baseline_bytes(payload):
    return json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()


def verify_projection(cursor, payload):
    cursor.execute('SELECT chave_dispositivo,usuario FROM operacional.baseline_admins_aprovada '
                   'WHERE fonte_id=%s AND presente_na_fonte ORDER BY chave_dispositivo,usuario', (SOURCE_ID,))
    expected = tuple(sorted((key, account) for key, accounts in payload.items() for account in accounts))
    if tuple(sorted(cursor.fetchall())) != expected:
        raise AdminBaselineError('conflito')
    cursor.execute('SELECT chave_dispositivo FROM operacional.dispositivos_monitor_admins '
                   'WHERE fonte_id=%s AND presente_na_fonte AND presente_na_baseline '
                   'ORDER BY chave_dispositivo', (SOURCE_ID,))
    if tuple(sorted(cursor.fetchall())) != tuple((key,) for key in sorted(payload)):
        raise AdminBaselineError('conflito')
    cursor.execute('SELECT baseline_sha256 FROM operacional.fontes_monitor_admins WHERE id=%s', (SOURCE_ID,))
    if cursor.fetchone() != (hashlib.sha256(baseline_bytes(payload)).hexdigest(),):
        raise AdminBaselineError('conflito')


def write_projection(cursor, snapshot):
    payload = snapshot.payload
    cursor.execute('SELECT id FROM operacional.fontes_monitor_admins WHERE id=%s FOR UPDATE', (SOURCE_ID,))
    if cursor.fetchone() != (SOURCE_ID,):
        raise AdminBaselineError('nao_inicializado')
    keys = list(payload)
    cursor.execute('UPDATE operacional.dispositivos_monitor_admins SET presente_na_baseline=false '
                   'WHERE fonte_id=%s AND presente_no_cache AND presente_na_fonte', (SOURCE_ID,))
    # Baseline-only devices remain historical rows, retaining their original flags.
    cursor.execute('UPDATE operacional.dispositivos_monitor_admins SET presente_na_fonte=false '
                   'WHERE fonte_id=%s AND NOT presente_no_cache '
                   'AND NOT (chave_dispositivo=ANY(%s))', (SOURCE_ID, keys))
    for key in payload:
        kind = {'__fortimanager__': 'fortimanager', '__fortianalyzer__': 'fortianalyzer'}.get(
            key, 'nao_identificado')
        binding = 'central_sem_regional' if kind != 'nao_identificado' else 'somente_baseline'
        cursor.execute('INSERT INTO operacional.dispositivos_monitor_admins '
                       '(fonte_id,chave_dispositivo,nome,tipo,vinculo_regional,presente_no_cache,presente_na_baseline) '
                       'VALUES (%s,%s,%s,%s,%s,false,true) ON CONFLICT(fonte_id,chave_dispositivo) DO UPDATE SET '
                       'presente_na_baseline=true,presente_na_fonte=true', (SOURCE_ID, key, key, kind, binding))
    cursor.execute('UPDATE operacional.baseline_admins_aprovada SET presente_na_fonte=false WHERE fonte_id=%s',
                   (SOURCE_ID,))
    for key, accounts in payload.items():
        for account in accounts:
            cursor.execute('INSERT INTO operacional.baseline_admins_aprovada '
                           '(fonte_id,chave_dispositivo,usuario) VALUES (%s,%s,%s) '
                           'ON CONFLICT(fonte_id,chave_dispositivo,usuario) DO UPDATE SET presente_na_fonte=true',
                           (SOURCE_ID, key, account))
    digest = hashlib.sha256(baseline_bytes(payload)).hexdigest()
    cursor.execute('UPDATE operacional.fontes_monitor_admins SET baseline_sha256=%s WHERE id=%s',
                   (digest, SOURCE_ID))
    # Invalidate the previous proof, without inventing a new synchronization time.
    invalidated = hashlib.sha256(('baseline_revision:' + str(snapshot.revision) + ':' + digest).encode()).hexdigest()
    cursor.execute('UPDATE operacional.sincronizacoes_monitor_admins SET conteudo_sha256=%s WHERE fonte_id=%s',
                   (invalidated, SOURCE_ID))
    verify_projection(cursor, payload)
