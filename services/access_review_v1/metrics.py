"""Metricas numericas por execucao; nao armazena contas, nomes ou caminhos."""
import math
from datetime import datetime, timezone

SYSTEMS = {
    'windows': ('windows',), 'linux': ('zabbix', 'grafana'),
    'admanager': ('admanager',), 'firewalls': ('fortianalyzer', 'fortimanager', 'firewalls'),
}
COUNTS = {'captures_ok','captures_failed','capture_attempts','attempts','failed_attempts','errors','metrics_version','regions'}
FIELDS = COUNTS | {'region_seconds', 'collection_seconds'}


def sanitize_metrics(value):
    if not isinstance(value, dict):
        return None
    result = {}
    for system in {s for group in SYSTEMS.values() for s in group}:
        if not isinstance(value.get(system), dict):
            continue
        row = {}
        for key in FIELDS:
            number = value[system].get(key)
            if type(number) not in (int, float) or not 0 <= number <= 100_000_000 or not math.isfinite(number):
                continue
            if key in COUNTS and int(number) != number:
                continue
            row[key] = round(number, 3)
        if row:
            result[system] = row
    return result or None


class CaptureMetrics:
    def __init__(self, area):
        self.area, self.values, self.started = area, {}, {}
        self.failed, self.capture_errors = set(), set()

    def begin_attempt(self):
        # Previous screenshots are archived by the collector, not part of the final set.
        for row in self.values.values():
            row['captures_ok'] = 0
        self.failed.clear()
        self.capture_errors.clear()

    def observe(self, event):
        metric = event.get('metric')
        if not isinstance(metric, dict) or metric.get('system') not in SYSTEMS[self.area]:
            return
        system, kind = metric['system'], metric.get('kind')
        if kind not in {'start', 'finish', 'failed', 'capture_ok', 'capture_failed', 'scope', 'region_time'}:
            return
        timestamp = datetime.fromisoformat(event.get('occurred_at','').replace('Z', '+00:00'))
        if timestamp.tzinfo is None:
            return
        row = self.values.setdefault(system, {'captures_ok':0,'captures_failed':0,'capture_attempts':0,
            'attempts':0,'failed_attempts':0,'errors':0,'metrics_version':2})
        if kind == 'start':
            row['attempts'] += 1
            self.started[system] = timestamp
        elif kind == 'failed':
            self.fail(system)
            self.finish(system,timestamp)
        elif kind == 'finish':
            self.finish(system, timestamp)
        elif kind in {'capture_ok', 'capture_failed'}:
            row['captures_ok' if kind == 'capture_ok' else 'captures_failed'] += 1
            row['capture_attempts'] += 1
            if kind=='capture_failed':
                row['errors'] += 1
                self.capture_errors.add(system)
        elif kind == 'scope':
            number = metric.get('count')
            if type(number) is int and 0 <= number <= 1_000_000:
                row['regions'] = number
        elif kind == 'region_time':
            seconds = metric.get('seconds')
            if type(seconds) in (int, float) and 0 <= seconds <= 1_000_000 and math.isfinite(seconds):
                row['region_seconds'] = row.get('region_seconds', 0) + seconds

    def finish(self, system, timestamp):
        start = self.started.pop(system, None)
        if start is not None:
            row = self.values[system]
            row['collection_seconds'] = row.get('collection_seconds', 0) + max(0, (timestamp-start).total_seconds())

    def fail(self, system):
        if system not in self.failed:
            self.failed.add(system)
            self.values[system]['failed_attempts'] += 1
            if system not in self.capture_errors:
                self.values[system]['errors'] += 1

    def close(self):
        for system in list(self.started):
            self.fail(system)
            self.finish(system, datetime.now(timezone.utc))
        return sanitize_metrics(self.values)
