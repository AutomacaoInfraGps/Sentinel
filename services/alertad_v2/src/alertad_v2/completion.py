"""Finite HML completion policy; draining retained data never erases coverage gaps."""
import math


class RecoveryCompletion:
    def __init__(self, settle_seconds=60):
        if type(settle_seconds) is not int or not 0 <= settle_seconds <= 300:
            raise ValueError('invalid settling window')
        self.settle_seconds = settle_seconds
        self._since = None
        self._previous = None

    def observe(self, health, *, monotonic_now):
        if not math.isfinite(monotonic_now) or (self._previous is not None and monotonic_now < self._previous):
            raise ValueError('invalid monotonic completion clock')
        self._previous = monotonic_now
        pending, coverage = health.get('pending', {}), health.get('coverage', {})
        ready = (health.get('recovery_enabled') is True
                 and health.get('status') in {'capturing','capturing_with_gaps'}
                 and coverage.get('recovering_ranges') == 0
                 and pending.get('recent') == 0 and pending.get('recovery') == 0)
        if not ready:
            self._since = None
            return False
        if self._since is None:
            self._since = monotonic_now
        return monotonic_now-self._since >= self.settle_seconds
