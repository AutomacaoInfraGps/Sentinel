"""SQL scope, per-component health and derived panel snapshots, isolate only.

No production selector or web/worker launcher is changed by this module.
"""
from contextlib import contextmanager
from datetime import datetime
import json
import re

from services.alertad_v2_capture_sql import CaptureSQLError, PostgresCaptureJournal, MAX_INTEGER
from services.alertad_v2_projection_source import ProjectionSource
from services.alertad_v2_schema import STORES
from services.alertad_v2.src.alertad_v2.runtime import parse_scope, health_view
from services.alertad_v2.src.alertad_v2.detection import stamp
from services.alertad_v2.src.alertad_v2.web_projection import build_projection, refresh_projection, account_details

DATABASE = re.compile(r'sentinel_alertad_v2_(?:publication|runtime|web)_[0-9]{8}_[0-9]{6}_[0-9]{3}')
PREFIX = 'operacional.alertad_v2_'
COMPONENTS = {'runtime', 'directory', 'publication'}


def encoded(body, maximum, *, ensure_ascii=True):
    if not isinstance(body, dict):
        raise ValueError('object required')
    value = json.dumps(body, ensure_ascii=ensure_ascii, separators=(',', ':'), allow_nan=False)
    if len(value.encode('utf-8')) > maximum or '\x00' in value:
        raise ValueError('oversized SQL document')
    return value


def revision(value):
    if type(value) is not int or not 0 <= value < MAX_INTEGER:
        raise ValueError('bounded revision required')
    return value


class PostgresPublication:
    def __init__(self, database, factory):
        if not isinstance(database, str) or DATABASE.fullmatch(database) is None:
            raise CaptureSQLError('destino_divergente')
        self.journal = PostgresCaptureJournal(database, factory)

    def _scope(self, cursor):
        cursor.execute('SELECT revision FROM ' + PREFIX + 'scope_head WHERE singleton=1')
        head = cursor.fetchone()
        if head is None:
            raise CaptureSQLError('escopo_nao_inicializado')
        cursor.execute('SELECT source_text FROM ' + PREFIX + 'scope_versions WHERE revision=%s', head)
        stored = cursor.fetchone()
        if stored is None:
            raise CaptureSQLError('escopo_divergente')
        scope = parse_scope(json.loads(stored[0]))
        cursor.execute('SELECT account_sid,account_name FROM ' + PREFIX + 'scope_accounts WHERE revision=%s ORDER BY source_order', head)
        if cursor.fetchall() != list(scope.accounts.items()):
            raise CaptureSQLError('escopo_divergente')
        return head[0], scope

    def replace_scope(self, body, *, expected_revision):
        previous = revision(expected_revision)
        source = encoded(body, 5_000_000, ensure_ascii=False)
        scope = parse_scope(body)
        with self.journal._cursor(write=True, resource='publication') as cursor:
            cursor.execute('SELECT revision FROM ' + PREFIX + 'scope_head WHERE singleton=1')
            found = cursor.fetchone()
            if (found[0] if found else 0) != previous:
                raise CaptureSQLError('conflito')
            updated = previous + 1
            cursor.execute('INSERT INTO ' + PREFIX + 'scope_versions (revision,source_text) VALUES (%s,%s)', (updated, source))
            for order, (sid, name) in enumerate(scope.accounts.items(), 1):
                cursor.execute('INSERT INTO ' + PREFIX + 'scope_accounts VALUES (%s,%s,%s,%s)', (updated, order, sid, name))
            if found:
                cursor.execute('UPDATE ' + PREFIX + 'scope_head SET revision=%s WHERE singleton=1 AND revision=%s', (updated, previous))
            else:
                cursor.execute('INSERT INTO ' + PREFIX + 'scope_head VALUES (1,%s)', (updated,))
            self._before_commit()
        return updated

    def _before_commit(self):
        pass  # Hook for isolated rollback proofs, before the actual connection commit.

    def _health(self, cursor, *, now):
        cursor.execute('SELECT component,revision,payload_text FROM ' + PREFIX + 'component_health ORDER BY component')
        values = {row[0]: (row[1], json.loads(row[2])) for row in cursor.fetchall()}
        raw = values.get('runtime', (0, None))[1]
        body = health_view(raw, now=now) if raw else {'status': 'unavailable', 'stale': True}
        for component in ('directory', 'publication'):
            item = values.get(component, (0, None))[1]
            body[component] = health_view(item, now=now) if item else {'status': 'starting', 'stale': True}
        return body, {component: values.get(component, (0, None))[0] for component in COMPONENTS}

    def _put_health(self, cursor, component, body, expected):
        if component not in COMPONENTS:
            raise ValueError('invalid health component')
        previous = revision(expected)
        stamp(datetime.fromisoformat(body['heartbeat_utc']))
        if not isinstance(body.get('status'), str) or not 1 <= len(body['status']) <= 80:
            raise ValueError('health status required')
        text = encoded(body, 65536)
        cursor.execute('SELECT revision,payload_text FROM ' + PREFIX + 'component_health WHERE component=%s', (component,))
        found = cursor.fetchone()
        if (found[0] if found else 0) != previous:
            raise CaptureSQLError('conflito')
        if found and datetime.fromisoformat(json.loads(found[1])['heartbeat_utc']) > datetime.fromisoformat(body['heartbeat_utc']):
            raise CaptureSQLError('heartbeat_antigo')
        if found:
            cursor.execute('UPDATE ' + PREFIX + 'component_health SET revision=%s,payload_text=%s WHERE component=%s AND revision=%s',
                           (previous + 1, text, component, previous))
        else:
            cursor.execute('INSERT INTO ' + PREFIX + 'component_health VALUES (%s,%s,%s)', (component, 1, text))
        return previous + 1

    def put_health(self, component, body, *, expected_revision):
        if component not in COMPONENTS:
            raise ValueError('invalid health component')
        resource = 'publication' if component == 'publication' else 'health_'+component
        with self.journal._cursor(write=True, resource=resource) as cursor:
            updated = self._put_health(cursor, component, body, expected_revision)
            self._before_commit()
        return updated

    @contextmanager
    def source(self):
        with self.journal._cursor() as cursor:
            cursor.execute('SELECT application_id,schema_version FROM ' + PREFIX + 'publication_metadata WHERE singleton=1')
            if cursor.fetchone() != (1094996018, 1):
                raise CaptureSQLError('publicacao_nao_inicializada')
            for kind in ('effects', 'directory', 'commands'):
                cursor.execute('SELECT application_id,schema_version FROM ' + PREFIX + 'source_control WHERE store_kind=%s', (kind,))
                if cursor.fetchone() != (STORES[kind]['application_id'], STORES[kind]['version']):
                    raise CaptureSQLError('store_nao_inicializado')
            scope_revision, scope = self._scope(cursor)
            source = ProjectionSource(cursor, scope, lambda **kwargs: self._health(cursor, **kwargs)[0])
            source.scope_revision = scope_revision
            yield source

    def prepare(self, *, now):
        """Build from one coherent SQL snapshot; no writes or local files."""
        with self.source() as source:
            source.cursor.execute('SELECT revision FROM ' + PREFIX + 'panel_projection WHERE singleton=1')
            previous = source.cursor.fetchone()
            _, health_revisions = self._health(source.cursor, now=now)
            body = build_projection('unused-sql-source', source.scope, now=now, source=source)
            encoded(body, 16*1024**2)
            return {'body': body, 'scope_revision': source.scope_revision,
                    'expected_revision': previous[0] if previous else 0, 'health_revisions': health_revisions}

    def commit(self, prepared):
        body, previous = prepared['body'], revision(prepared['expected_revision'])
        text = encoded(body, 16*1024**2)
        with self.journal._cursor(write=True, resource='publication') as cursor:
            active, scope = self._scope(cursor)
            if active != prepared['scope_revision']:
                raise CaptureSQLError('conflito_escopo')
            if [row['account_sid'] for row in body['accounts']] != list(scope.accounts):
                raise CaptureSQLError('escopo_divergente')
            cursor.execute('SELECT revision FROM ' + PREFIX + 'panel_projection WHERE singleton=1')
            found = cursor.fetchone()
            if (found[0] if found else 0) != previous:
                raise CaptureSQLError('conflito')
            _, actual_health = self._health(cursor, now=datetime.fromisoformat(body['updated_at_utc']))
            # Other components keep advancing independently; requiring a quiet
            # runtime/directory heartbeat would starve the background publisher.
            if actual_health['publication'] != prepared['health_revisions']['publication']:
                raise CaptureSQLError('conflito_health')
            if found:
                cursor.execute('UPDATE ' + PREFIX + 'panel_projection SET revision=%s,scope_revision=%s,payload_text=%s WHERE singleton=1 AND revision=%s',
                               (previous + 1, active, text, previous))
            else:
                cursor.execute('INSERT INTO ' + PREFIX + 'panel_projection VALUES (1,%s,%s,%s)', (1, active, text))
            self._put_health(cursor, 'publication', {'heartbeat_utc': body['updated_at_utc'], 'status': 'running', 'external_messages': 0}, actual_health['publication'])
            self._before_commit()
        return previous + 1

    def publish(self, *, now):
        return self.commit(self.prepare(now=now))

    def read(self, *, now, sid=None, offset=0, limit=20, notifications=False):
        from services.alertad_v2_bridge import monitor_body, notification_items
        with self.source() as source:
            source.cursor.execute('SELECT scope_revision,payload_text FROM ' + PREFIX + 'panel_projection WHERE singleton=1')
            row = source.cursor.fetchone()
            if row is None or row[0] != source.scope_revision:
                raise CaptureSQLError('projecao_nao_confirmada')
            body = refresh_projection(json.loads(row[1]), health=source.health(now=now), now=now)
            if [account['account_sid'] for account in body['accounts']] != list(source.scope.accounts):
                raise CaptureSQLError('escopo_divergente')
            if notifications:
                if type(limit) is not int or not 1 <= limit <= 100:
                    raise ValueError('bounded notifications required')
                return notification_items(body, limit=limit)
            return monitor_body(body, sid=sid, offset=offset, limit=limit,
                details=lambda account: account_details('unused-sql-source', account, offset=offset, limit=limit, source=source))
