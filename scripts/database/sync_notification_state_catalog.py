"""Capture a private-data-free receipt or inspect the notification mirror; writes are explicit."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.import_firewall_cache import ImportErrorSafe, _database_error
from services import operational_notification_state as sync


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--publication', type=Path, default=sync.PUBLICATION_PATH)
    parser.add_argument('--initial-digest')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--capture', action='store_true')
    mode.add_argument('--current', action='store_true')
    mode.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-digest')
    args = parser.parse_args(argv)
    phase = 'leitura_publicacao'
    try:
        if not sync.allowed_runtime():
            raise ImportErrorSafe('Execute somente no Rigel fora do perfil HML.')
        if args.initial_digest is not None and not (args.capture or args.current):
            raise ImportErrorSafe('Digest inicial so pode ser declarado na captura ou conferencia atual.')
        if args.expected_digest is not None and not args.apply:
            raise ImportErrorSafe('Digest esperado so pode ser usado com --apply.')
        if args.current:
            snapshot = sync.read_current_snapshot(args.initial_digest)
            phase = 'conexao'
            with sync.connect_collector(read_only=True) as connection:
                phase = 'conferencia'
                result = sync.inspect_snapshot(connection, snapshot)
                phase = 'finalizacao_transacao'
        elif args.capture or args.apply:
            with sync._InterprocessFileLock(sync.LOCK_PATH, timeout=0.25):
                if args.capture:
                    snapshot = sync.read_current_snapshot(args.initial_digest)
                    sync.save_publication(snapshot, args.publication)
                    result = {**snapshot.summary(), 'modo': 'captura_sem_conexao_ao_banco'}
                else:
                    snapshot = sync.load_publication(args.publication)
                    if args.expected_digest != snapshot.digest:
                        raise ImportErrorSafe('Gravacao exige o digest exato do recibo revisado.')
                    phase = 'conexao'
                    with sync.connect_collector(read_only=False) as connection:
                        phase = 'sincronizacao'
                        result = {**snapshot.summary(), 'modo': sync.write_snapshot(connection, snapshot)}
                        phase = 'finalizacao_transacao'
        else:
            snapshot = sync.load_publication(args.publication)
            phase = 'conexao'
            with sync.connect_collector(read_only=True) as connection:
                phase = 'conferencia'
                result = sync.inspect_snapshot(connection, snapshot)
                phase = 'finalizacao_transacao'
        print(json.dumps(result, indent=2, ensure_ascii=True))
        return 0
    except (ImportErrorSafe, sync.SnapshotError) as exc:
        print(str(exc), file=sys.stderr)
    except Exception as exc:
        print(str(_database_error(phase, exc)), file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
