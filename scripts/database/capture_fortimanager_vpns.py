"""Captura tipada das VPNs FortiManager, sem SQL, cofre ou consulta a equipamentos."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[2]
SOURCE = 'sentinel_vpns_fortimanager_proxy'
FIELDS = ('device_namespace', 'device', 'vdom', 'tunel', 'regional', 'interface',
          'status', 'coletado_em', 'ultima_verificacao')


class CaptureError(ValueError):
    pass


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(value).hexdigest()


def text(value, required=False, limit=240):
    if value is None and not required:
        return None
    if (not isinstance(value, str) or value != value.strip() or len(value) > limit
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            or (required and not value)):
        raise CaptureError('Campo textual invalido. Valores omitidos.')
    return value or None


def aware(value):
    value = text(value, required=True, limit=80)
    try:
        stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if 'T' not in value or stamp.utcoffset() is None:
            raise ValueError()
        return stamp.astimezone(timezone.utc).isoformat()
    except ValueError:
        raise CaptureError('VPN exige coletado_em completo com fuso. Nenhuma data foi inferida.') from None


def project(raw_source, raw_regionals):
    state = json.loads(raw_source.decode('utf-8-sig'))
    catalog = json.loads(raw_regionals.decode('utf-8-sig'))
    regions = catalog.get('regionais') if isinstance(catalog, dict) else None
    if not isinstance(regions, dict) or not regions:
        raise CaptureError('Catalogo regional ausente ou vazio.')
    for code, regional in regions.items():
        if text(code, required=True, limit=120) != code or code != code.upper() or not isinstance(regional, dict):
            raise CaptureError('Catalogo regional invalido.')
    group = (state.get('groups') or {}).get('vpns') if isinstance(state, dict) else None
    if (not isinstance(group, dict) or group.get('source') not in {'vpn_manual', 'mapa'}
            or not isinstance(group.get('records'), list) or not group['records']):
        raise CaptureError('Grupo de VPNs ausente, vazio ou com origem nao reconhecida.')
    rows, identities, contexts, times = [], set(), set(), set()
    for record in group['records']:
        if (not isinstance(record, dict) or record.get('vpn_source') != 'fortimanager_proxy'
                or record.get('vdom_origem') != 'consulta_fortimanager'):
            raise CaptureError('Captura exige somente a fonte FortiManager e seu VDOM declarado.')
        namespace = text(record.get('device_namespace'), required=True)
        # O namespace e opaco. Nao o transforma em serial nem o funde com SSH.
        if not re.fullmatch(r'fortimanager:[A-Za-z0-9._:\[\]-]+:[A-Za-z0-9_.-]+', namespace):
            raise CaptureError('Namespace FortiManager invalido.')
        device = text(record.get('device'), required=True)
        vdom = text(record.get('vdom'), required=True, limit=120)
        if vdom != 'root':
            raise CaptureError('Esta etapa aceita apenas o VDOM root consultado pelo coletor atual.')
        tunnel = text(record.get('tunel'), required=True)
        identity = (namespace, device, vdom, tunnel)
        if identity in identities:
            raise CaptureError('Identidade composta repetida; nenhum registro sera descartado.')
        identities.add(identity)
        contexts.add(identity[:3])
        collected = aware(record.get('coletado_em'))
        times.add(collected)
        status = record.get('status')
        if status not in {'online', 'offline'}:
            raise CaptureError('Status operacional nao reconhecido.')
        legacy = text(record.get('ultima_verificacao'), limit=8)
        if legacy:
            try:
                datetime.strptime(legacy, '%H:%M:%S')
            except ValueError:
                raise CaptureError('Hora legada invalida; nao sera usada como data de coleta.') from None
        regional = text(record.get('regional'), limit=120)
        code = regional if regional in regions else None
        binding = 'vinculado' if code else 'ausente' if regional in (None, 'SEM_REGIONAL') else 'nao_encontrado'
        interface = text(record.get('interface'))
        rows.append(dict(zip(FIELDS, (namespace, device, vdom, tunnel, regional,
                                     None if interface == 'N/A' else interface, status, collected, legacy))) |
                    {'codigo_regional': code, 'vinculo_regional': binding})
    if len(contexts) != 1 or len(times) != 1:
        raise CaptureError('Captura mistura contextos ou instantes de coleta; exige conferencia separada.')
    rows.sort(key=lambda row: tuple(row[key] for key in FIELDS[:4]))
    return {'version': 1, 'fonte': SOURCE, 'snapshot_atomico': False,
            'sha256_estado_operacional': digest(raw_source), 'sha256_catalogo_regionais': digest(raw_regionals),
            'sha256_projecao': digest(encode(rows)), 'regionais_no_catalogo': sorted(regions), 'vpns': rows}


def validate(payload):
    if (not isinstance(payload, dict) or payload.get('version') != 1 or payload.get('fonte') != SOURCE
            or payload.get('snapshot_atomico') is not False):
        raise CaptureError('Envelope de captura invalido.')
    for field in ('sha256_estado_operacional', 'sha256_catalogo_regionais', 'sha256_projecao', 'digest_carga'):
        if not isinstance(payload.get(field), str) or not re.fullmatch('[0-9a-f]{64}', payload[field]):
            raise CaptureError('Digest de captura invalido.')
    if digest(encode({key: value for key, value in payload.items() if key != 'digest_carga'})) != payload['digest_carga']:
        raise CaptureError('Conteudo da captura diverge do digest.')
    allowed = {'version', 'fonte', 'snapshot_atomico', 'sha256_estado_operacional', 'sha256_catalogo_regionais',
               'sha256_projecao', 'regionais_no_catalogo', 'vpns', 'capturado_em', 'digest_carga'}
    if set(payload) != allowed:
        raise CaptureError('Campos inesperados na captura.')
    aware(payload['capturado_em'])
    rows, regions = payload['vpns'], payload['regionais_no_catalogo']
    if (not isinstance(rows, list) or not rows or not isinstance(regions, list)
            or not all(isinstance(code, str) for code in regions) or len(set(regions)) != len(regions)):
        raise CaptureError('Estrutura de captura invalida.')
    expected = set(FIELDS) | {'codigo_regional', 'vinculo_regional'}
    if any(not isinstance(row, dict) or set(row) != expected for row in rows):
        raise CaptureError('Campos inesperados na projecao.')
    rebuilt = project(encode({'groups': {'vpns': {'source': 'vpn_manual', 'records': [
        {**row, 'vpn_source': 'fortimanager_proxy', 'vdom_origem': 'consulta_fortimanager'} for row in rows]}}}),
        encode({'regionais': {code: {} for code in regions}}))
    if rebuilt['vpns'] != rows or digest(encode(rows)) != payload['sha256_projecao']:
        raise CaptureError('Projecao de captura invalida.')
    return payload


def capture(raw_source, raw_regionals):
    payload = project(raw_source, raw_regionals)
    payload['capturado_em'] = datetime.now(timezone.utc).isoformat()
    payload['digest_carga'] = digest(encode(payload))
    return validate(payload)


def summary(payload):
    rows = payload['vpns']
    return {key: payload[key] for key in ('version', 'fonte', 'capturado_em', 'snapshot_atomico',
            'sha256_estado_operacional', 'sha256_catalogo_regionais', 'sha256_projecao', 'digest_carga')} | {
        'vpns': len(rows), 'contextos_fortimanager_dispositivo_vdom': len({tuple(row[key] for key in FIELDS[:3]) for row in rows}),
        'por_status': dict(Counter(row['status'] for row in rows)),
        'vinculos': dict(Counter(row['vinculo_regional'] for row in rows)),
        'data_coleta_com_fuso': True, 'serial_inferido': False, 'identidades_ssh_reutilizadas': False,
        'vinculos_aprovados_automaticamente': False, 'postgresql_acessado': False,
        'coletor_executado': False, 'cofre_acessado': False, 'arquivos_origem_modificados': False,
        'sincronizacao_automatica_vpns_alterada': False, 'identidades_ips_e_credenciais_exportados_no_resumo': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--source', type=Path, help='Revalida uma captura congelada.')
    mode.add_argument('--capture', type=Path, help='Cria arquivo novo com projecao restrita; exige diretorio protegido.')
    args = parser.parse_args(argv)
    try:
        if args.source:
            payload = validate(json.loads(args.source.read_text(encoding='utf-8-sig')))
        else:
            payload = capture((ROOT / 'output/sentinel_operational_state.json').read_bytes(),
                              (ROOT / 'estrutura_regionais.json').read_bytes())
        if args.capture:
            with args.capture.open('xb') as stream:
                stream.write(encode(payload))
                stream.flush()
                os.fsync(stream.fileno())
        print(json.dumps({'modo': 'captura_congelada_sem_postgresql' if args.capture else 'simulacao_sem_postgresql',
                          **summary(payload)}, indent=2, ensure_ascii=True, allow_nan=False))
        return 0
    except CaptureError as error:
        print(str(error), file=sys.stderr)
    except Exception:
        print('Falha na leitura ou captura de VPNs. Valores, caminhos e mensagens brutas omitidos.', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
