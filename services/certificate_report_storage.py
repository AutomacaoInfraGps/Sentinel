"""Opt-in report boundary; capture revision before collection, never SQL fallback."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile

from services.certificate_report_repository import CertificateReportError, CertificateReportRepository

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / 'certificate_disk_report_acrab.json'
CONFIG_PATH = ROOT / 'instance/certificate-report-storage.json'
REQUIRED_PATH = ROOT / 'instance/certificate-report-sql-only.json'


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CertificateReportError('dados_invalidos')
        result[key] = value
    return result


def enabled():
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise CertificateReportError()
        try:
            config = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        except FileNotFoundError:
            if required:
                raise CertificateReportError() from None
            return False
        if not isinstance(config, dict) or config != {'backend': 'postgresql'} or not required:
            raise CertificateReportError()
        if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
                or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
            raise CertificateReportError()
    except (OSError, ValueError):
        raise CertificateReportError() from None
    return True


def _canonical(path):
    selected = Path(path).resolve()
    if selected != SOURCE_PATH.resolve():
        raise CertificateReportError('conflito')
    return selected


def read(path):
    if not enabled():
        raise CertificateReportError('conflito')
    _canonical(path)
    return CertificateReportRepository().read_published()


@dataclass(repr=False)
class Publication:
    source: Path
    primary: bool
    revision: object = None
    consumed: bool = False


def begin(path):
    primary = enabled()
    source = _canonical(path) if primary else Path(path).resolve()
    revision = CertificateReportRepository().read().revision if primary else None
    return Publication(source, primary, revision)


def publish(path, payload, publication):
    if not isinstance(publication, Publication) or publication.consumed:
        raise CertificateReportError('conflito')
    publication.consumed = True
    if enabled() != publication.primary or Path(path).resolve() != publication.source:
        raise CertificateReportError('conflito')
    if publication.primary:
        _canonical(path)
        return CertificateReportRepository().save(payload, expected_revision=publication.revision)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=publication.source.parent,
                prefix='.' + publication.source.name + '.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, indent=2, ensure_ascii=False)
        if enabled():
            raise CertificateReportError('conflito')
        os.replace(temporary, publication.source)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
