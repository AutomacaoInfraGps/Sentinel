"""One explicit read of an enabled scoped account; no database, worker or messages."""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from alertad_v2.directory_reader import PowerShellDirectoryReader
from alertad_v2.directory_tasks import DirectoryUnavailable
from alertad_v2.runtime import load_scope


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scope', type=Path, default=Path(r'C:\AlertAD-Test\contas-escopo\contas-escopo.json'))
    args = parser.parse_args()
    started = time.monotonic()
    try:
        scope = load_scope(args.scope)
        selected = sorted(scope.accounts)[0]
        facts = PowerShellDirectoryReader().read_snapshot(selected)
        print(json.dumps({'status': 'OK', 'accounts_queried': 1,
            'expiry_available': facts.password.expires_at is not None,
            'last_set_available': facts.password.last_set is not None,
            'never_expires': facts.password.never_expires, 'must_change': facts.password.must_change,
            'lockout_read_ok': True, 'elapsed_seconds': round(time.monotonic()-started, 3),
            'database_opened': False, 'worker_started': False, 'messages_sent': False}, indent=2))
        return 0
    except (DirectoryUnavailable, ValueError, OSError):
        print(json.dumps({'status': 'unavailable', 'database_opened': False, 'worker_started': False, 'messages_sent': False}))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
