"""Pure simulation of certificate report metadata, no collection, SQL or secrets."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _unique_object, _time_kind
from scripts.database.audit_certificate_sources import ALIASES
from services.certificate_report_repository import CertificateReportError, validate_report

SOURCE_PATH = ROOT / 'certificate_disk_report_acrab.json'


def _load(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > 8_000_000:
        raise CertificateReportError('dados_invalidos')
    try:
        return validate_report(json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object))
    except (ValueError, UnicodeError, RecursionError):
        raise CertificateReportError('dados_invalidos') from None


def simulate(raw, *, allow_empty=False):
    payload = _load(raw)
    if payload == [] and not allow_empty:
        raise CertificateReportError('dados_invalidos')
    records = [payload] if isinstance(payload, dict) else payload
    canonical = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()
    dates = {}
    for record in records:
        kind = _time_kind(record.get('notAfter') or record.get('NotAfter'))
        dates[kind] = dates.get(kind, 0) + 1
    return {'modo': 'simulacao_relatorio_certificados_sem_banco', 'postgresql_acessado': False,
            'digest_carga': hashlib.sha256(canonical).hexdigest(), 'registros': len(records),
            'formato': 'objeto_unico' if isinstance(payload, dict) else 'lista',
            'campos_preenchidos': {field: sum(bool(record.get(lower) or record.get(upper)) for record in records)
                                   for field, (lower, upper) in ALIASES.items()},
            'vencimentos_por_formato': dates, 'ordem_e_aliases_preservados': True,
            'registros_fundidos': False, 'datas_convertidas_ou_inferidas': False,
            'origem_host_repositorio_e_regional_confirmados': False,
            'confianca_criptografica_ou_uso_validados': False,
            'nomes_assuntos_thumbprints_e_credenciais_exportados': False,
            'cofre_acessado': False, 'chaves_privadas_acessadas': False,
            'coletor_executado': False, 'equipamentos_consultados': False,
            'arquivos_modificados': False, 'backend_alterado': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=SOURCE_PATH)
    parser.add_argument('--allow-empty', action='store_true')
    args = parser.parse_args(argv)
    stage = 'leitura_origem'
    try:
        raw = args.source.read_bytes()
        stage = 'validacao_relatorio'
        report = simulate(raw, allow_empty=args.allow_empty)
        stage = 'conferencia_origem'
        if args.source.read_bytes() != raw:
            raise CertificateReportError('conflito')
    except Exception as error:
        print(json.dumps({'modo': 'simulacao_nao_confirmada', 'etapa': stage,
                          'codigo': error.code if isinstance(error, CertificateReportError) else 'indisponivel',
                          'arquivos_modificados': False, 'postgresql_acessado': False,
                          'erro': 'Confira o relatorio de metadados. Nenhuma alteracao executada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
