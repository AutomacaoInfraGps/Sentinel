"""Pure dual-source replication simulation; never imports the app or runs AD."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _unique_object
from scripts.database.audit_replication_sources import audit_payload, predict_selection, public_source_path
from services.replication_report_repository import ReplicationReportError, validate_report


def _load(raw):
    if raw is None:
        return None
    if not isinstance(raw, bytes) or not raw or len(raw) > 8_000_000:
        raise ReplicationReportError('dados_invalidos')
    # Match existing source encodings without repairing malformed UTF-8 JSON as Latin-1.
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeError:
        text = raw.decode('latin1')
    try:
        return json.loads(text, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ReplicationReportError('dados_invalidos') from None


def build_payload(local_raw, public_raw):
    values = {'local': _load(local_raw), 'publica': _load(public_raw)}
    # Explicit JSON null is not an absent source.
    if (local_raw is not None and values['local'] is None
            or public_raw is not None and values['publica'] is None):
        raise ReplicationReportError('dados_invalidos')
    return validate_report(values)


def simulate(local_raw, public_raw):
    payload = build_payload(local_raw, public_raw)
    canonical = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()
    sources = {}
    for source, document in payload.items():
        if document is None:
            sources[source] = {'presente': False}
            continue
        info = audit_payload(document)
        sources[source] = {'presente': True, **{key: info[key] for key in (
            'formato', 'registros', 'controladores_distintos_por_nome_completo',
            'por_secao_declarada', 'por_status_declarado', 'publicacao',
            'horarios_ultima_replicacao_declarada', 'erros_operacionais',
            'nomes_em_varias_linhas', 'identidades_nome_secao_repetidas',
            'totais_declarados_validos', 'total_usado_pela_selecao_da_tela')}}
    return {'modo': 'simulacao_relatorio_replicacao_sem_banco', 'postgresql_acessado': False,
            'digest_carga': hashlib.sha256(canonical).hexdigest(), 'fontes': sources,
            'selecao_prevista_pela_regra_da_tela': predict_selection(payload['local'], payload['publica']),
            'regra_de_selecao_alterada': False, 'fontes_ou_linhas_fundidas': False,
            'datas_convertidas_ou_inferidas': False, 'ordem_das_listas_preservada': True,
            'erros_operacionais_preservados': True, 'saude_real_do_ad_validada': False,
            'nomes_erros_brutos_e_credenciais_exportados': False, 'cofre_acessado': False,
            'repadmin_executado': False, 'arquivos_modificados': False, 'backend_alterado': False}


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=ROOT / 'data/replicacao.json')
    parser.add_argument('--public-source', type=Path)
    args = parser.parse_args(argv)
    stage = 'leitura_origens'
    try:
        public = args.public_source if args.public_source is not None else public_source_path()[0]
        local_raw, public_raw = _read(args.source), _read(public)
        stage = 'validacao_documentos'
        report = simulate(local_raw, public_raw)
        stage = 'conferencia_origens'
        if _read(args.source) != local_raw or _read(public) != public_raw:
            raise ReplicationReportError('conflito')
    except Exception as error:
        print(json.dumps({'modo': 'simulacao_nao_confirmada', 'etapa': stage,
                          'codigo': error.code if isinstance(error, ReplicationReportError) else 'indisponivel',
                          'arquivos_modificados': False, 'postgresql_acessado': False}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
