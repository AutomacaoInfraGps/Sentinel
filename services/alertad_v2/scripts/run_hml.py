"""Finite HML runner; AD pilot is opt-in, no external delivery clients."""
import argparse
from datetime import datetime, timezone
import json
import multiprocessing
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from alertad_v2.detection import EffectStore
from alertad_v2.instance import instance_lock
from alertad_v2.isolation import IsolatedLog, WindowsLogFactory
from alertad_v2.journal import SqliteCaptureJournal
from alertad_v2.recovery import RecoveryController
from alertad_v2.runtime import Runtime, load_scope, read_health
from alertad_v2.summary import summarize_effects
from alertad_v2.directory_service import DirectoryService
from alertad_v2.snapshot import backup_state
from alertad_v2.recovery_summary import summarize_recovery
from alertad_v2.completion import RecoveryCompletion
from alertad_v2.integrated import IntegratedEffects
from alertad_v2.publication import PublicationService
from alertad_v2.directory_tasks import DirectoryTasks,IntegratedDirectoryTasks
from alertad_v2.mailbox import CommandMailbox


STATE = Path(r'C:\AlertAD-Test\v2-state')


def utcnow():
    return datetime.now(timezone.utc)


def state_directory(selected=None):
    selected=selected or STATE
    if os.name != 'nt':
        raise ValueError('Windows HML required')
    for part in (selected, *selected.parents):
        if part.exists():
            info = part.lstat()
            if part.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400:
                raise ValueError('redirected HML state is not supported')
    selected.mkdir(parents=True, exist_ok=True)
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--duration', type=int, default=300)
    parser.add_argument('--continuous',action='store_true',help='explicit continuous HML; duration is ignored; no external delivery')
    parser.add_argument('--profile',choices=('core','integrated'),default='core',help='integrated uses separate fresh v2-integrated state')
    parser.add_argument('--scope', type=Path, default=Path(r'C:\AlertAD-Test\contas-escopo\contas-escopo.json'))
    parser.add_argument('--health', action='store_true', help='read health only; never starts a worker')
    parser.add_argument('--summary', action='store_true', help='read-only effects counts; requires completed V2 run')
    parser.add_argument('--backup', action='store_true', help='offline snapshot of V2 state only; never starts a worker')
    parser.add_argument('--recovery-summary', action='store_true', help='read-only capture metadata; requires completed V2 run')
    parser.add_argument('--recover-history', action='store_true', help='enable bounded history; leave disabled while V1 is recovering')
    parser.add_argument('--until-recovered', action='store_true', help='finish after retained recovery and settling, within duration limit')
    parser.add_argument('--settle-seconds', type=int, default=60, help='recent-only observation after drain, 0..300 seconds')
    parser.add_argument('--directory-accounts', type=int, default=0,
                        help='explicit AD pilot, first N enabled accounts (0 disables, maximum 5)')
    parser.add_argument('--directory-all',action='store_true',help='explicit full-scope AD, integrated profile only')
    args = parser.parse_args()
    if args.continuous and (args.until_recovered or args.health or args.summary or args.backup or args.recovery_summary):
        parser.error('continuous excludes completion and diagnostic operations')
    if not 1 <= args.duration <= 3600:
        parser.error('duration must be 1..3600 seconds')
    if not 0 <= args.directory_accounts <= 5:
        parser.error('directory-accounts must be 0..5')
    if not 0 <= args.settle_seconds <= 300 or (args.until_recovered and not args.recover_history):
        parser.error('settle-seconds must be 0..300; until-recovered requires recover-history')
    if args.directory_all and (args.profile!='integrated' or args.directory_accounts):
        parser.error('directory-all requires integrated profile and excludes directory-accounts')
    selected_state=STATE.with_name('v2-integrated') if args.profile=='integrated' else STATE
    try:
        if sum((args.health, args.summary, args.backup, args.recovery_summary)) > 1:
            raise ValueError('choose one diagnostic operation')
        if args.health:
            print(json.dumps(read_health(selected_state / 'health.json', now=utcnow()), indent=2))
            return 0
        if args.backup:
            print(json.dumps(backup_state(selected_state, Path(r'C:\AlertAD-Test\backups')), indent=2))
            return 0
        if args.recovery_summary:
            if read_health(selected_state/'health.json', now=utcnow()).get('status') != 'stopped':
                raise ValueError('metadata summary requires completed V2 run')
            with instance_lock(selected_state/'instance.lock'):
                print(json.dumps(summarize_recovery(selected_state/'capture.db'), indent=2))
            return 0
        if args.summary:
            health = read_health(selected_state / 'health.json', now=utcnow())
            if health.get('status') != 'stopped':
                raise ValueError('summary requires completed V2 run')
            with instance_lock(selected_state / 'instance.lock'):
                print(json.dumps(summarize_effects(selected_state / 'effects.db'), indent=2))
            return 0
        state = state_directory(selected_state) if args.profile=='integrated' else state_directory()
        scope = load_scope(args.scope)
        with instance_lock(state / 'instance.lock'):
            with IsolatedLog(WindowsLogFactory()) as source, \
                    SqliteCaptureJournal(state / 'capture.db') as journal, \
                    (IntegratedEffects if args.profile=='integrated' else EffectStore)(state / 'effects.db', scope=scope) as effects:
                effects.set_access_exceptions(('Fortinet',))
                controller = RecoveryController(journal, source, source_name='local-forwarded-events')
                selected_accounts=tuple(sorted(scope.accounts)) if args.directory_all else tuple(sorted(scope.accounts))[:args.directory_accounts]
                if args.profile=='integrated':
                    with IntegratedDirectoryTasks(state/'directory.db'),CommandMailbox(state/'web_commands'/'commands.db',create=True):
                        pass
                directory = DirectoryService(state,selected_accounts,**({'mailbox_path':state/'web_commands'/'commands.db','tasks_factory':IntegratedDirectoryTasks} if args.profile=='integrated' else {})) if selected_accounts else None
                publication=PublicationService(state,scope,clock=utcnow) if args.profile=='integrated' else None
                runtime = Runtime(controller, effects, state / 'health.json',
                                  recover=args.recover_history, clock=utcnow, directory=directory,publication=publication)
                runtime.start(now=utcnow())
                if directory:
                    directory.start()
                if publication:
                    publication.start()
                completion = RecoveryCompletion(args.settle_seconds) if args.until_recovered else None
                stop_reason = 'duration_elapsed'
                completed=False
                try:
                    deadline = None if args.continuous else time.monotonic() + args.duration
                    last_report = 0.0
                    while deadline is None or time.monotonic() < deadline:
                        health = runtime.step(now=utcnow())
                        if time.monotonic() - last_report >= 10:
                            print(json.dumps(health), flush=True)
                            last_report = time.monotonic()
                        if health['status'] == 'storage_pressure':
                            return 3
                        if completion and completion.observe(health, monotonic_now=time.monotonic()):
                            stop_reason = 'retained_recovery_drained'
                            break
                        time.sleep(1.0 if deadline is None else min(1.0, max(0, deadline - time.monotonic())))
                    completed=True
                finally:
                    try:
                        if directory and not directory.stop():
                            raise RuntimeError('directory shutdown incomplete')
                    finally:
                        if publication:
                            if completed:
                                runtime.stop(now=utcnow(),reason=stop_reason)
                            if not publication.stop():
                                raise RuntimeError('publication shutdown incomplete')
                print(json.dumps(runtime.stop(now=utcnow(), reason=stop_reason)), flush=True)
                if directory and directory.health().get('status') == 'failed':
                    return 4
                if publication and publication.health().get('status')=='failed':
                    return 5
        return 0
    except KeyboardInterrupt:
        print(json.dumps({'status': 'interrupted', 'mode': 'hml', 'external_messages': 0}))
        return 130
    except Exception as exc:
        code = getattr(exc, 'sqlite_errorcode', None)
        print(json.dumps({'status': 'failed', 'error_type': type(exc).__name__,
                          'sqlite_code': code if type(code) is int else None, 'external_messages': 0}))
        return 1


if __name__ == '__main__':
    multiprocessing.freeze_support()
    raise SystemExit(main())
