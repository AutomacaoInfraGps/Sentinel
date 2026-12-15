"""PowerShell stdin bridge; revision receipt stays in memory, never in a file."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services import replication_report_storage as storage
from services.replication_report_repository import ReplicationReportError


def binding(source, path=None):
    paths = storage.source_paths()
    if path is not None and Path(path).resolve() != paths[source]:
        raise ReplicationReportError('conflito')
    values = {key: str(value) for key, value in paths.items()}
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def prepare(source, path=None):
    if not storage.enabled():
        raise ReplicationReportError('conflito')
    stamp = binding(source, path)
    snapshot = storage.read()
    return {'version': 1, 'source': source, 'revision': snapshot.revision, 'binding': stamp}


def publish(source, receipt, payload, path=None):
    if (not isinstance(receipt, dict) or set(receipt) != {'version', 'source', 'revision', 'binding'}
            or type(receipt['version']) is not int or receipt['version'] != 1
            or receipt['source'] != source or type(receipt['revision']) is not int
            or receipt['revision'] < 1 or receipt['binding'] != binding(source, path)):
        raise ReplicationReportError('conflito')
    token = storage.begin()
    if not token.primary or token.revision != receipt['revision']:
        raise ReplicationReportError('conflito')
    return storage.publish({source: payload}, token)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare', action='store_true')
    mode.add_argument('--publish', action='store_true')
    parser.add_argument('--source', choices=('local', 'publica'), required=True)
    parser.add_argument('--path', type=Path)
    args = parser.parse_args(argv)
    try:
        if args.prepare:
            result = prepare(args.source, args.path)
        else:
            raw = sys.stdin.buffer.read(8_100_001)
            if not raw or len(raw) > 8_100_000:
                raise ReplicationReportError('dados_invalidos')
            envelope = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=storage._unique)
            if not isinstance(envelope, dict) or set(envelope) != {'receipt', 'payload'}:
                raise ReplicationReportError('dados_invalidos')
            snapshot = publish(args.source, envelope['receipt'], envelope['payload'], args.path)
            result = {'publicacao_sql_confirmada': True, 'revisao': snapshot.revision,
                      'arquivos_operacionais_gravados': False}
    except Exception as error:
        print(json.dumps({'publicacao_sql_confirmada': False,
                          'codigo': error.code if isinstance(error, ReplicationReportError) else 'indisponivel',
                          'orientacao': 'Nao repetir publicacao sem conferencia SQL.'}))
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
