"""Bounded, opt-in profiles of real requests. Never records request values."""

import cProfile
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pstats
import sys
import threading
from time import monotonic, thread_time

from flask import g, request

CONFIG_PATH = Path(__file__).resolve().parents[1] / 'instance/web-performance-profile.json'
ENDPOINTS = frozenset({'login', 'api_notifications', 'listar_regionais'})
_lock = threading.Lock()
_profiler_lock = threading.Lock()
_counts = {}


def begin():
    endpoint = request.endpoint
    if endpoint not in ENDPOINTS or (endpoint == 'login' and request.method != 'POST'):
        return
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production') != 'production'
            or sys.getprofile() is not None):
        return
    try:
        with CONFIG_PATH.open(encoding='utf-8-sig') as stream:
            config = json.loads(stream.read(1025))
        expires = datetime.fromisoformat(config['expires_at'])
        now = datetime.now(timezone.utc)
        if config.get('enabled') is not True or expires.utcoffset() is None or not 0 < (expires-now).total_seconds() <= 900:
            return
    except (OSError, ValueError, TypeError, KeyError):
        return
    # cProfile may share the interpreter's monitoring slot. Never wait for
    # another request or profile concurrent requests in the same process.
    if not _profiler_lock.acquire(blocking=False):
        return
    # Two per endpoint per process, even when the local flag is rewritten.
    with _lock:
        if _counts.get(endpoint, 0) >= 2:
            _profiler_lock.release()
            return
        _counts[endpoint] = _counts.get(endpoint, 0) + 1
    try:
        profiler = cProfile.Profile()
        g.web_request_profile = (profiler, endpoint, monotonic(), thread_time())
        profiler.enable()
    except Exception:
        if g.pop('web_request_profile', None) is not None:
            profiler.disable()
        _profiler_lock.release()
        raise


def finish(logger):
    state = g.pop('web_request_profile', None)
    if state is None:
        return
    profiler, endpoint, started, cpu_started = state
    try:
        profiler.disable()
    finally:
        _profiler_lock.release()
    elapsed, cpu = monotonic()-started, thread_time()-cpu_started
    rows = []
    stats = pstats.Stats(profiler).stats
    for (filename, line, name), (_, calls, own, cumulative, _) in sorted(
            stats.items(), key=lambda item: item[1][2], reverse=True)[:20]:
        rows.append({'arquivo': Path(filename).name, 'linha': line, 'funcao': name[:120],
                     'chamadas': calls, 'proprio_ms': round(own*1000, 1),
                     'acumulado_ms': round(cumulative*1000, 1)})
    logger.warning('[request-profile] %s', json.dumps({
        'endpoint': endpoint, 'total_ms': round(elapsed*1000, 1),
        'cpu_thread_ms': round(cpu*1000, 1), 'funcoes': rows}, ensure_ascii=True))


def abandon():
    state = g.pop('web_request_profile', None)
    if state is not None:
        try:
            state[0].disable()
        finally:
            _profiler_lock.release()
