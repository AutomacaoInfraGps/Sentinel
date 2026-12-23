"""Explicit paired selection for Access Review; invalid/partial selection fails closed."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
from uuid import UUID

from services.access_review_history_repository import AccessReviewHistoryError

ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = ROOT / 'instance/access_review'
CONFIG_PATH = ROOT / 'instance/access-review-storage.json'
REQUIRED_PATH = ROOT / 'instance/access-review-sql-only.json'


def _unique(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise AccessReviewHistoryError('dados_invalidos')
        result[name] = value
    return result


def _read(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_size > 4096 or path.is_symlink()
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise AccessReviewHistoryError('dados_invalidos')
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)


def enabled(root=DATA_ROOT):
    try:
        if Path(root).resolve() != DATA_ROOT.resolve():
            return False
        if not os.path.lexists(CONFIG_PATH) and not os.path.lexists(REQUIRED_PATH):
            return False
        guard, config = _read(REQUIRED_PATH), _read(CONFIG_PATH)
        if (not isinstance(guard, dict) or set(guard) != {'version'}
                or type(guard['version']) is not int or guard['version'] != 1
                or config != {'backend': 'postgresql'}):
            raise AccessReviewHistoryError('dados_invalidos')
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise AccessReviewHistoryError()
        return True
    except AccessReviewHistoryError:
        raise
    except Exception:
        raise AccessReviewHistoryError() from None


def connect(root=DATA_ROOT):
    if not enabled(root):
        raise AccessReviewHistoryError('conflito')
    from services.access_review_history_session import AccessReviewSession
    return AccessReviewSession()


@contextmanager
def cleanup_transaction(root, identifier, expected_job, expected_audit):
    """Fence SQL rows while removing artifacts, then delete both rows together.

Errors leave SQL records available for retry; filesystem deletion has no rollback.
"""
    from services import access_review_configuration_storage as configurations
    primary_configuration = configurations.enabled()
    if primary_configuration and configurations._execution_scope(root) is not None:
        raise AccessReviewHistoryError('dados_invalidos')
    db = connect(root)
    try:
        with db:
            db.execute('BEGIN IMMEDIATE')
            aliases = (identifier, UUID(identifier).hex)
            for table, field, payload, expected in (
                ('jobs', 'id', 'payload', expected_job),
                ('audit_execution', 'execution_id', 'payload_json', expected_audit),
            ):
                rows = db.execute(f'SELECT {payload} FROM {table} WHERE {field} IN (?,?)', aliases).fetchall()
                if len(rows) > 1 or ([json.loads(row[0]) for row in rows] != ([] if expected is None else [expected])):
                    raise AccessReviewHistoryError('conflito')
                if table == 'jobs' and expected and expected.get('status') not in ('completed', 'failed'):
                    raise AccessReviewHistoryError('conflito')
                if expected:
                    metadata = expected.get('meta' if table == 'jobs' else 'resumo') or {}
                    attribution = metadata.get('attribution')
                    if attribution is not None and (not isinstance(attribution, dict) or attribution.get('trigger') != 'manual'):
                        raise AccessReviewHistoryError('conflito')
            yield db
            db.execute('DELETE FROM audit_execution WHERE execution_id IN (?,?)', aliases)
            db.execute("DELETE FROM jobs WHERE id IN (?,?) AND state IN ('completed','failed')", aliases)
            if primary_configuration:
                # Same session/transaction as both history deletes. The SQL
                # function refuses any still-linked history row; no broad DELETE grant.
                db.execute('SELECT operacional.purge_access_review_execution_configuration(?)',
                           (UUID(identifier).hex,))
    finally:
        db.close()
