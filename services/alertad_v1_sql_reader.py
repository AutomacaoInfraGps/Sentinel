"""Inactive read adapter preserving the current V1 projection/DTO rules."""
from services.alertad_v1.src.alertad.sentinel_read import SentinelAlertReader
from services.alertad_v1_sql_core import IsolatedV1Core


class ReadConnection:
    def __init__(self, store):
        self.scope = store._connection()
        self.connection = self.scope.__enter__()
        self.error = (None, None, None)
        self.closed = False

    def execute(self, *args):
        try:
            return self.connection.execute(*args)
        except BaseException as error:
            self.error = (type(error), error, error.__traceback__)
            raise

    def close(self):
        if not self.closed:
            self.closed = True
            self.scope.__exit__(*self.error)


class IsolatedV1Reader(SentinelAlertReader):
    def __init__(self, store):
        if not isinstance(store, IsolatedV1Core):
            raise TypeError('Leitor exige nucleo SQL isolado explicito.')
        self.store = store

    def _connect(self):
        return ReadConnection(self.store)
