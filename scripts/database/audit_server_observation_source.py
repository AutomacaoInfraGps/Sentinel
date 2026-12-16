"""Simulate complete native ICMP files; no catalog, SQL, vault, ping or hardware."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.audit_ap_sources import _unique_object, _time_kind
from scripts.database.audit_server_connectivity_sources import observation_problems

SOURCE_PATH = ROOT / 'output/server_connectivity'
MAX_FILE_BYTES = 128_000
MAX_TOTAL_BYTES = 32_000_000
MAX_FILES = 10_000
OBSERVATION_NAME = re.compile(r'[0-9a-f]{64}\.json')
FIELDS = frozenset({'tentativa_em', 'status', 'tempo_resposta', 'erro', 'ultima_verificacao',
    'coletado_em', 'coleta_status_confirmada', 'coleta_status_origem', 'erro_coleta_codigo'})
ERROR_CODES = frozenset({'erro_execucao_ping', 'resposta_ping_nao_reconhecida'})


def load(raw):
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_FILE_BYTES:
        raise ValueError()
    def invalid_constant(value):
        raise ValueError()
    payload = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_object,
                         parse_constant=invalid_constant)
    if not isinstance(payload, dict):
        raise ValueError()
    return payload


def _plain_path(path):
    # Reject redirected files/directories before opening them.
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError()
    return info


def _files(directory):
    info = _plain_path(directory)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError()
    paths = sorted(path for path in directory.iterdir() if OBSERVATION_NAME.fullmatch(path.name))
    if len(paths) > MAX_FILES:
        raise ValueError()
    for path in paths:
        if not stat.S_ISREG(_plain_path(path).st_mode):
            raise ValueError()
    return paths


def _read(path):
    with path.open('rb') as stream:
        return stream.read(MAX_FILE_BYTES + 1)


def summarize(payloads, *, now):
    attempts, confirmations, states, preserved, dates, errors, issues = (Counter() for _ in range(7))
    total_unknown = texts = 0
    for payload in payloads.values():
        total_unknown += len(set(payload) - FIELDS)
        problems = observation_problems(payload, now)
        issues.update(problems)
        flag = payload.get('coleta_status_confirmada')
        attempts['confirmadas' if flag is True else 'inconclusivas' if flag is False else 'invalidas'] += 1
        status = payload.get('status')
        if flag is True:
            states[status if status in ('online', 'offline') else 'ausente_ou_outro'] += 1
        elif flag is False:
            preserved[status if status in ('online', 'offline') else 'sem_estado_anterior'] += 1
        confirmations['presente' if payload.get('ultima_verificacao') else 'ausente'] += 1
        dates[_time_kind(payload.get('tentativa_em'))] += 1
        code = payload.get('erro_coleta_codigo')
        errors[code if isinstance(code, str) and code in ERROR_CODES else 'ausente' if code is None else 'outro'] += 1
        texts += isinstance(payload.get('erro'), str) and bool(payload['erro'])
    return {'modo': 'simulacao_observacoes_conectividade_servidores_sem_banco',
            'auditado_em_utc': now.isoformat(),
            'arquivos_observacao': len(payloads), 'tentativas': dict(attempts),
            'estados_das_tentativas_confirmadas': dict(states),
            'estados_anteriores_preservados_nos_inconclusivos': dict(preserved),
            'horarios_ultima_confirmacao': dict(confirmations), 'horarios_tentativa': dict(dates),
            'codigos_de_erro': dict(errors), 'observacoes_com_texto_de_erro': texts,
            'campos_desconhecidos': total_unknown, 'problemas_de_validacao': dict(issues),
            'contagens_sao_arquivos_nao_servidores_unicos': True,
            'vinculos_com_cadastro_ou_sql_validados': False,
            'arquivos_fora_dos_alvos_atuais_identificados': False,
            'snapshot_atomico_entre_arquivos': False,
            'inconclusivo_nao_convertido_para_offline': True,
            'duracao_da_verificacao_nao_e_latencia_de_rede': True,
            'datas_convertidas_ou_inferidas': False,
            'marcador_do_monitor_e_arquivos_de_controle_nao_carregados': True,
            'nomes_hashes_individuais_ips_erros_brutos_e_segredos_exportados': False,
            'postgresql_acessado': False, 'cadastro_regional_acessado': False,
            'cofre_acessado': False, 'aplicativo_importado': False,
            'coletor_executado': False, 'equipamentos_consultados': False,
            'hardware_consultado': False, 'arquivos_modificados': False, 'backend_alterado': False}


def simulate(payloads, *, now, allow_empty=False):
    if not isinstance(payloads, dict) or (not payloads and not allow_empty):
        raise ValueError()
    for name, payload in payloads.items():
        if not isinstance(name, str) or not OBSERVATION_NAME.fullmatch(name) or not isinstance(payload, dict):
            raise ValueError()
    report = summarize(payloads, now=now)
    if report['campos_desconhecidos'] or report['problemas_de_validacao']:
        raise ValueError()
    for payload in payloads.values():
        for field, value in payload.items():
            if field in {'tempo_resposta', 'coleta_status_confirmada'}:
                continue  # The shared evidence validator checks these types and ranges.
            if value is not None and (not isinstance(value, str) or len(value) > 16000 or '\x00' in value):
                raise ValueError()
            if isinstance(value, str):
                value.encode('utf-8')
        code = payload.get('erro_coleta_codigo')
        if code is not None and code not in ERROR_CODES:
            raise ValueError()
    canonical = json.dumps(payloads, ensure_ascii=True, allow_nan=False,
                           sort_keys=True, separators=(',', ':')).encode()
    return {**report, 'digest_carga': hashlib.sha256(canonical).hexdigest(),
            'validacao_completa_confirmada': True}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=SOURCE_PATH)
    parser.add_argument('--allow-empty', action='store_true')
    args = parser.parse_args(argv)
    stage, report = 'lista_observacoes', {}
    try:
        paths = _files(args.directory)
        stage = 'leitura_observacoes'
        raw, payloads, total = {}, {}, 0
        for path in paths:
            content = _read(path)
            total += len(content)
            if total > MAX_TOTAL_BYTES:
                raise ValueError()
            raw[path.name] = content
            payloads[path.name] = load(content)
        now = datetime.now(timezone.utc)
        stage = 'validacao_observacoes'
        report = summarize(payloads, now=now)
        report = simulate(payloads, now=now, allow_empty=args.allow_empty)
        stage = 'estabilidade_observacoes'
        if [path.name for path in _files(args.directory)] != [path.name for path in paths]:
            raise ValueError()
        if any(_read(path) != raw[path.name] for path in paths):
            raise ValueError()
    except Exception:
        report.pop('digest_carga', None)
        report.update(modo='simulacao_nao_confirmada', etapa=stage,
                      validacao_completa_confirmada=False, dados_sensiveis_exportados=False,
                      postgresql_acessado=False, arquivos_modificados=False, backend_alterado=False)
        print(json.dumps(report, ensure_ascii=True, indent=2))
        return 1
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
