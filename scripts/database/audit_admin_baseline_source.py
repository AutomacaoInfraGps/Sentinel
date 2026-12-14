"""Simulate the configured approved baseline only; no SQL, vault or equipment calls."""

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.admin_baseline_repository import AdminBaselineError, validate_baseline


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def _load(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > 8_000_000:
        raise AdminBaselineError('dados_invalidos')
    try:
        return json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)
    except (ValueError, UnicodeError, RecursionError):
        raise AdminBaselineError('dados_invalidos') from None


def configured_source():
    environment = _load((ROOT / 'environment.json').read_bytes())
    if not isinstance(environment, dict):
        raise AdminBaselineError('dados_invalidos')
    settings = environment.get('fortianalyzer', {})
    if not isinstance(settings, dict):
        raise AdminBaselineError('dados_invalidos')
    configured = settings.get('admin_baseline_file', 'admin_baseline.json')
    if not isinstance(configured, str) or not configured.strip():
        raise AdminBaselineError('dados_invalidos')
    path = Path(configured)
    return path if path.is_absolute() else ROOT / path


def simulate(raw, *, allow_empty=False):
    baseline = validate_baseline(_load(raw))
    if not baseline and not allow_empty:
        raise AdminBaselineError('dados_invalidos')
    canonical = json.dumps(baseline, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()
    return {'modo': 'simulacao_baseline_aprovada_sem_banco', 'postgresql_acessado': False,
            'digest_carga': hashlib.sha256(canonical).hexdigest(), 'dispositivos': len(baseline),
            'contas_aprovadas_por_dispositivo': sum(len(accounts) for accounts in baseline.values()),
            'dispositivos_com_lista_vazia': sum(not accounts for accounts in baseline.values()),
            'contagens_nao_sao_pessoas_unicas': True, 'ordem_das_listas_preservada': True,
            'contas_normalizadas_ou_fundidas': False, 'observacoes_usadas_para_aprovar': False,
            'nomes_de_dispositivos_contas_e_credenciais_exportados': False,
            'vinculos_com_inventario_validados': False, 'cofre_acessado': False,
            'equipamentos_consultados': False, 'arquivos_modificados': False,
            'backend_alterado': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--allow-empty', action='store_true')
    args = parser.parse_args(argv)
    stage = 'configuracao_origem'
    try:
        path = args.source if args.source is not None else configured_source()
        stage = 'leitura_origem'
        raw = path.read_bytes()
        stage = 'validacao_baseline'
        result = simulate(raw, allow_empty=args.allow_empty)
    except Exception as error:
        print(json.dumps({'modo': 'simulacao_nao_confirmada',
                          'etapa': stage,
                          'codigo': error.code if isinstance(error, AdminBaselineError) else 'indisponivel',
                          'erro': 'Confira configuracao, arquivo e listas da baseline. Nenhuma alteracao executada.'}))
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
