"""Inspect storage or run a finite offline retention sweep. Never starts a worker."""
import argparse
from contextlib import ExitStack
from datetime import datetime,timezone
import json
from pathlib import Path
import shutil
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))

from alertad_v2.instance import instance_lock
from alertad_v2.integrated import IntegratedEffects
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.readonly import read_database
from alertad_v2.retention import RetentionManager
from alertad_v2.snapshot import local_path


def validate_headers(root):
    for name,identifier,version in (('capture.db',0x41445632,3),('effects.db',0x41444532,2)):
        path=root/name
        if not path.is_file() or local_path(path)!=path or path.stat().st_nlink!=1:
            raise ValueError('existing direct V2 database required')
        with path.open('rb') as stream:
            header=stream.read(72)
        if (header[:16]!=b'SQLite format 3\0' or int.from_bytes(header[68:72],'big')!=identifier
                or int.from_bytes(header[60:64],'big')!=version):
            raise ValueError('unexpected V2 database identity/schema')


def storage_summary(root):
    result=[]
    for name,identifier,version in (('capture.db',0x41445632,3),('effects.db',0x41444532,2)):
        path=root/name
        with read_database(path,identifier,(version,),seconds=10) as connection:
            page_size=connection.execute('PRAGMA page_size').fetchone()[0]
            free=connection.execute('PRAGMA freelist_count').fetchone()[0]
        result.append({'database':name,'file_bytes':path.stat().st_size,
                       'reusable_page_bytes':free*page_size})
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state-dir',type=Path,required=True)
    parser.add_argument('--apply',action='store_true',help='explicit offline mutation; default only inspects storage')
    parser.add_argument('--duration',type=int,default=300,help='maximum sweep duration in seconds, 1..3600')
    args=parser.parse_args(argv)
    if not 1<=args.duration<=3600:
        parser.error('duration must be 1..3600')
    try:
        root=local_path(args.state_dir)
        # Validate fixed headers before allowing SQLite to recover a hot
        # journal. Default inspection never performs that write recovery.
        validate_headers(root)
        if not args.apply:
            before=storage_summary(root)
            print(json.dumps({'status':'OK','mode':'readonly_storage','databases':before,
                'raw_days':2,'authentication_days':7,'database_changed':False,
                'physical_compaction':False,'worker_started':False,'messages_sent':False},indent=2))
            return 0
        with ExitStack() as stack:
            for name in ('instance.lock','directory.instance.lock','projection.instance.lock'):
                stack.enter_context(instance_lock(root/name))
            journal=stack.enter_context(SqliteCaptureJournal(root/'capture.db'))
            effects=stack.enter_context(IntegratedEffects(root/'effects.db'))
            before=storage_summary(root)
            manager=RetentionManager(journal,effects,batch_size=500)
            deadline=time.monotonic()+args.duration
            reference=datetime.now(timezone.utc)
            last_report=time.monotonic()
            result={}
            while time.monotonic()<deadline:
                result=manager.step(now=reference,free_bytes=shutil.disk_usage(root).free,force=True)
                if result['status']=='sweep_complete':
                    break
                if result['status'] in {'failed','insufficient_reserve'}:
                    break
                if time.monotonic()-last_report>=10:
                    print(json.dumps({'progress':result}),flush=True)
                    last_report=time.monotonic()
                if result['status'] in {'database_busy','time_budget'}:
                    time.sleep(.1)
            after=storage_summary(root)
        complete=result.get('status')=='sweep_complete'
        print(json.dumps({'status':'OK' if complete else 'INCOMPLETE','mode':'offline_retention',
            'retention':result,'before':before,'after':after,'physical_compaction':False,
            'worker_started':False,'messages_sent':False,
            'note':'Freed pages are reusable inside SQLite; file sizes need not decrease.'},indent=2))
        return 0 if complete else 2
    except Exception as exc:
        print(json.dumps({'status':'FAILED','error_type':type(exc).__name__,
            'sqlite_error':getattr(exc,'sqlite_errorname',None),
            'worker_started':False,'messages_sent':False}))
        return 1


if __name__=='__main__':
    raise SystemExit(main())
