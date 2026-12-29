"""Snapshot writer isolated from ingestion and all directory/network calls."""
from datetime import datetime, timezone
from pathlib import Path
import threading
import sqlite3

from .instance import instance_lock
from .runtime import write_health,read_health
from .web_projection import build_projection
from .capture import is_database_busy
from .contracts import CaptureBusy


class PublicationService:
    def __init__(self,root,scope,*,clock=None,poll_seconds=5,storage=None):
        self.root=Path(root)
        self.scope=scope
        self.clock=clock or (lambda:datetime.now(timezone.utc))
        self.poll_seconds=poll_seconds
        self._stop=threading.Event()
        self.ready=threading.Event()
        self._thread=None
        self._error=None
        self.storage=storage

    def publish(self):
        if self.storage is not None:
            return self.storage.publish(now=self.clock())
        snapshot=build_projection(self.root,self.scope,now=self.clock())
        write_health(self.root/'published'/'monitor.json',snapshot)
        write_health(self.root/'projection-health.json',{'heartbeat_utc':self.clock().isoformat(),'status':'running','external_messages':0})

    def health(self):
        if self._error:
            return {'status':'failed','error_type':self._error}
        try:
            return self.storage.health(now=self.clock()) if self.storage is not None else read_health(self.root/'projection-health.json',now=self.clock())
        except (OSError,ValueError,KeyError):
            return {'status':'starting'}

    def _run(self):
        try:
            with self.storage.open() if self.storage is not None else instance_lock(self.root/'projection.instance.lock'):
                if self.storage is None:
                    (self.root/'published').mkdir(exist_ok=True)
                while not self._stop.is_set():
                    try:
                        self.publish()
                    except (sqlite3.OperationalError, CaptureBusy) as exc:
                        if not is_database_busy(exc):
                            raise
                        self._publish_health('database_busy')
                    self.ready.set()
                    self._stop.wait(self.poll_seconds)
                self.publish()
                self._publish_health('stopped')
        except Exception as exc:
            self._error=type(exc).__name__
            self.ready.set()

    def _publish_health(self,status):
        body={'heartbeat_utc':self.clock().isoformat(),'status':status,'external_messages':0}
        if self.storage is not None:
            self.storage.write_health(body)
        else:
            write_health(self.root/'projection-health.json',body)

    def start(self):
        if self._thread:
            raise RuntimeError('projection already started')
        self._thread=threading.Thread(target=self._run,name='alertad-v2-publication',daemon=True)
        self._thread.start()

    def stop(self,timeout=10):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
            return not self._thread.is_alive()
        return True
