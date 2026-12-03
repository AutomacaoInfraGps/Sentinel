"""Single-consumer queue selection, independent of detection and delivery."""
from .contracts import Lane, MAX_BATCH_EVENTS


class PrioritizedReader:
    def __init__(self, journal, *, recent_weight: int = 4):
        if type(recent_weight) is not int or not 1 <= recent_weight <= 100:
            raise ValueError('invalid recent weight')
        self.journal = journal
        self.recent_weight = recent_weight
        self._recent_batches = 0

    def next_batch(self, *, limit=MAX_BATCH_EVENTS, max_bytes=1_048_576):
        if self._recent_batches >= self.recent_weight:
            rows = self.journal.pending(Lane.RECOVERY, limit=limit, max_bytes=max_bytes)
            if rows:
                self._recent_batches = 0
                return rows
        rows = self.journal.pending(Lane.RECENT, limit=limit, max_bytes=max_bytes)
        if rows:
            self._recent_batches = min(self.recent_weight, self._recent_batches + 1)
            return rows
        self._recent_batches = 0
        return self.journal.pending(Lane.RECOVERY, limit=limit, max_bytes=max_bytes)
