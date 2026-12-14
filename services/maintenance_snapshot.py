"""Bounded maintenance observations; HTML reads never wait for Zabbix."""

from copy import deepcopy
import os
from threading import Lock, Thread
from time import monotonic

REFRESH_SECONDS = 60
MAX_AGE_SECONDS = 120
RETRY_SECONDS = 10
_lock = Lock()
_reader = None


class MaintenanceUnavailable(RuntimeError):
    pass


class MaintenanceReader:
    def __init__(self, manager, logger=None):
        self.manager = manager
        self.logger = logger
        self._lock = Lock()
        self._snapshot = None
        self._captured_at = None
        self._next_attempt = 0
        self._running = False

    def read(self, kind):
        if kind not in {'hosts', 'windows'}:
            raise ValueError('Unknown maintenance projection')
        now = monotonic()
        with self._lock:
            if not self._running and now >= self._next_attempt:
                self._running = True
                try:
                    Thread(target=self._refresh, name='maintenance-snapshot', daemon=True).start()
                except Exception:
                    self._running = False
                    self._next_attempt = now + RETRY_SECONDS
            age = now - self._captured_at if self._captured_at is not None else None
            if self._snapshot is None or age is None or not 0 <= age <= MAX_AGE_SECONDS:
                raise MaintenanceUnavailable('Maintenance observation unavailable')
            return deepcopy(self._snapshot[kind])

    def _refresh(self):
        started = monotonic()
        snapshot = None
        try:
            hosts = self.manager.obter_hosts_em_manutencao(cache_seconds=0)
            if not isinstance(hosts, list) or any(not isinstance(host, dict) for host in hosts):
                raise MaintenanceUnavailable()
            ids = sorted({str(host.get('maintenanceid')) for host in hosts if host.get('maintenanceid')})
            if hosts and any(not host.get('maintenanceid') or not host.get('hostid') for host in hosts):
                raise MaintenanceUnavailable()
            windows = []
            if ids:
                response = self.manager._call_api('maintenance.get', {
                    'output': ['maintenanceid', 'name', 'description', 'maintenance_type', 'active_since', 'active_till'],
                    'maintenanceids': ids, 'selectHostGroups': ['groupid', 'name'],
                    'selectHosts': ['hostid', 'host', 'name'], 'sortfield': 'name',
                })
                if (not isinstance(response, dict) or not isinstance(response.get('result'), list)
                        or any(not isinstance(item, dict) for item in response['result'])):
                    raise MaintenanceUnavailable()
                windows = [item for item in response['result'] if str(item.get('maintenanceid')) in ids]
                if {str(item.get('maintenanceid')) for item in windows} != set(ids):
                    raise MaintenanceUnavailable()
                if any(not isinstance(item.get(field), list)
                       or any(not isinstance(entry, dict) for entry in item[field])
                       for item in windows for field in ('hosts', 'hostgroups')):
                    raise MaintenanceUnavailable()
            direct = {(str(item.get('maintenanceid')), str(host.get('hostid')))
                      for item in windows for host in item.get('hosts') or []}
            hosts = [{**host, 'maintenance_scope': 'direct'} for host in hosts
                     if (str(host.get('maintenanceid')), str(host.get('hostid'))) in direct]
            snapshot = deepcopy({'hosts': hosts, 'windows': windows})
        except Exception:
            if self.logger:
                self.logger.warning('Atualizacao de manutencao indisponivel; nenhuma ausencia foi confirmada.')
        finally:
            with self._lock:
                if snapshot is not None:
                    self._snapshot, self._captured_at = snapshot, started
                self._next_attempt = monotonic() + (REFRESH_SECONDS if snapshot is not None else RETRY_SECONDS)
                self._running = False


def read_snapshot(manager, kind, logger=None):
    global _reader
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise MaintenanceUnavailable('Maintenance reader outside production')
    with _lock:
        if _reader is None or _reader.manager is not manager:
            _reader = MaintenanceReader(manager, logger)
        reader = _reader
    return reader.read(kind)
