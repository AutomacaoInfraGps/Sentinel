"""Snapshot writer isolated from ingestion and all directory/network calls."""
from datetime import datetime, timezone
from pathlib import Path
import threading
import sqlite3

from .instance import instance_lock
from .runtime import write_health,read_health
from .web_projection import build_projection
from .capture import is_database_busy


class PublicationService:
    def __init__(self,root,scope,*,clock=None,poll_seconds=5):
        self.root=Path(root)
        self.scope=scope
        self.clock=clock or (lambda:datetime.now(timezone.utc))
        self.poll_seconds=poll_seconds
        self._stop=threading.Event()
        self.ready=threading.Event()
        self._thread=None
        self._error=None

    def publish(self):
        snapshot=build_projection(self.root,self.scope,now=self.clock())
        write_health(self.root/'published'/'monitor.json',snapshot)
        write_health(self.root/'projection-health.json',{'heartbeat_utc':self.clock().isoformat(),'status':'running','external_messages':0})

    def health(self):
        if self._error:
            return {'status':'failed','error_type':self._error}
        try:
            return read_health(self.root/'projection-health.json',now=self.clock())
        except (OSError,ValueError,KeyError):
            return {'status':'starting'}

    def _run(self):
        try:
            with instance_lock(self.root/'projection.instance.lock'):
                (self.root/'published').mkdir(exist_ok=True)
                while not self._stop.is_set():
                    try:
                        self.publish()
                    except sqlite3.OperationalError as exc:
                        if not is_database_busy(exc):
                            raise
                        write_health(self.root/'projection-health.json',{'heartbeat_utc':self.clock().isoformat(),'status':'database_busy','external_messages':0})
                    self.ready.set()
                    self._stop.wait(self.poll_seconds)
                self.publish()
                write_health(self.root/'projection-health.json',{'heartbeat_utc':self.clock().isoformat(),'status':'stopped','external_messages':0})
        except Exception as exc:
            self._error=type(exc).__name__
            self.ready.set()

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
