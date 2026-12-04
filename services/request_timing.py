"""Tempos agregados de resposta, sem URL, parametros ou identidade do usuario."""

from contextlib import contextmanager
from time import monotonic

from flask import g, has_request_context, request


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

    @app.after_request
    def finish_request_timer(response):
        started = getattr(g, 'response_started_at', None)
        if started is None or request.endpoint in {'static', 'serve_branding_asset'}:
            return response
        duration = (monotonic() - started) * 1000
        notifications = getattr(g, 'notification_duration_ms', None)
        metrics = [f'app;dur={duration:.1f}']
        if notifications is not None:
            metrics.append(f'notifications;dur={notifications:.1f}')
        response.headers.add('Server-Timing', ', '.join(metrics))
        if duration >= 1000:
            app.logger.warning(
                '[performance] endpoint=%s app_ms=%.1f notifications_ms=%.1f',
                request.endpoint or 'unknown', duration, notifications or 0,
            )
        return response
