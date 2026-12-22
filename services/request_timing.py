"""Tempos agregados de resposta, sem URL, parametros ou identidade do usuario."""

from contextlib import contextmanager
from functools import wraps
from time import monotonic

from flask import g, has_request_context, request


def timed_stage(name):
    """Mede etapas nomeadas pelo codigo; nao usa dados da requisicao."""
    def decorate(function):
        @wraps(function)
        def measured(*args, **kwargs):
            started = monotonic()
            try:
                return function(*args, **kwargs)
            finally:
                if has_request_context():
                    stages = getattr(g, 'response_stage_ms', None)
                    if stages is None:
                        stages = g.response_stage_ms = {}
                    stages[name] = stages.get(name, 0) + (monotonic() - started) * 1000
        return measured
    return decorate


@contextmanager
def notification_timing():
    started = monotonic()
    try:
        yield
    finally:
        if has_request_context():
            g.notification_duration_ms = (monotonic() - started) * 1000


def configure_request_timing(app):
    @app.before_request
    def start_request_timer():
        g.response_started_at = monotonic()
        from services import web_request_profile
        try:
            web_request_profile.begin()
        except Exception:
            web_request_profile.abandon()

    @app.after_request
    def finish_request_timer(response):
        from services import web_request_profile
        try:
            web_request_profile.finish(app.logger)
        except Exception:
            web_request_profile.abandon()
        started = getattr(g, 'response_started_at', None)
        if started is None or request.endpoint in {'static', 'serve_branding_asset'}:
            return response
        duration = (monotonic() - started) * 1000
        notifications = getattr(g, 'notification_duration_ms', None)
        metrics = [f'app;dur={duration:.1f}']
        if notifications is not None:
            metrics.append(f'notifications;dur={notifications:.1f}')
        stages = getattr(g, 'response_stage_ms', {})
        for name, elapsed in sorted(stages.items()):
            metrics.append(f'{name};dur={elapsed:.1f}')
        response.headers.add('Server-Timing', ', '.join(metrics))
        if duration >= 1000:
            app.logger.warning(
                '[performance] endpoint=%s app_ms=%.1f notifications_ms=%.1f stages=%s',
                request.endpoint or 'unknown', duration, notifications or 0,
                ' '.join(f'{name}_ms={elapsed:.1f}' for name, elapsed in sorted(stages.items())) or 'none',
            )
        return response

    @app.teardown_request
    def stop_request_profile(_error):
        from services import web_request_profile
        web_request_profile.abandon()
