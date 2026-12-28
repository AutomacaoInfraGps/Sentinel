"""Embedded V1 SQL entry point. Requires explicit selection; never opens SQLite."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import alertad_v1_storage as storage
from services.alertad_v1.src.alertad import cli


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = cli._build_parser().parse_args(argv)
    try:
        if args.command not in {'worker', 'status', 'report', 'diagnose', 'accounts',
                                'authentications', 'lockouts', 'occurrences'}:
            raise storage.CoreError('comando_nao_permitido')
        storage.require_source(args.database)
        if getattr(args, 'dry_run', False) or getattr(args, 'initialize_at_end', False):
            raise storage.CoreError('modo_ou_reset_nao_permitido')
        if args.command == 'report':
            from services.alertad_v1.src.alertad.reporting import _same_existing_file
            storage._guard(args.output)
            for protected in (storage.CONFIG_PATH, storage.REQUIRED_PATH, ROOT / 'environment.json'):
                if args.output.resolve() == protected.resolve() or _same_existing_file(args.output, protected):
                    raise storage.CoreError('destino_protegido')
        writable = args.command == 'worker' or (args.command == 'occurrences' and args.occurrence_command == 'resolve')
        # CLI worker acquires its own lifetime lock. An administrative resolution
        # must also acquire exclusion, refusing a running worker rather than racing it.
        if args.command == 'occurrences' and writable:
            store = storage.store(args.database, worker=True)
            with store.worker_lock():
                return cli.main(argv, store_factory=lambda *a, **k: store, reader_factory=storage.reader)
        def factory(path, **kwargs):
            return storage.store(path, worker=writable, **kwargs)
        return cli.main(argv, store_factory=factory, reader_factory=storage.reader)
    except Exception:
        print(json.dumps({'modo': 'runtime_alertad_v1_sql_nao_confirmado',
            'sqlite_utilizado': False, 'orientacao': 'Preserve selecao e tarefas; conferir SQL antes de repetir.'}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
