"""Read-only VM registration reconciliation; never queries hypervisors or exports access data."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database.import_vm_catalog import SOURCE_ID, APPROVED_REGIONAL, STATUSES, build_vm_catalog
from scripts.database.import_server_catalog import _text
from services.operational_postgres import SnapshotError, _identity, connect_collector

SOURCE_FIELDS = ('arquivo_origem_sha256', 'catalogo_regionais_sha256', 'fuso_verificacao_legada', 'digest_carga')
FIELDS = ('id_origem', 'nome', 'ip', 'codigo_regional', 'regional_origem', 'regra_vinculo',
          'descricao', 'status_declarado', 'ultima_verificacao')
ROW_COLUMNS = 'id_origem,nome,host(ip),codigo_regional,regional_origem,regra_vinculo,descricao,status_declarado,ultima_verificacao'


def _source(value):
    if (value is None or len(value) != 4 or any(not isinstance(value[index], str)
            or not re.fullmatch('[0-9a-f]{64}', value[index]) for index in (0, 1, 3))):
        raise SnapshotError('Fonte SQL de VMs ausente ou invalida.')
    if value[2] is not None:
        if not isinstance(value[2], str) or not value[2]:
            raise SnapshotError('Fuso SQL de VMs invalido.')
        ZoneInfo(value[2])
    return tuple(value)


def _index(rows, now):
    result, addresses = {}, set()
    for value in rows:
        row = tuple(value)
        if (len(row) != len(FIELDS) or _text(row[0], 240, required=True) != row[0]
                or _text(row[1], 240, required=True) != row[1] or row[3] != APPROVED_REGIONAL
                or _text(row[4], 240, required=True) != row[4]
                or not isinstance(row[2], str) or _text(row[6], 2000) != row[6] or not isinstance(row[7], str)
                or row[7].lower() not in STATUSES):
            raise SnapshotError('Cadastro SQL de VMs invalido.')
        if not ((row[4] == APPROVED_REGIONAL and row[5] == 'codigo_exato_aprovado')
                or (row[4].casefold() == 'rio de janeiro' and row[5] == 'rotulo_rj_confirmado')):
            raise SnapshotError('Vinculo de VM fora do escopo aprovado.')
        address = ipaddress.ip_address(row[2])
        if getattr(address, 'scope_id', None):
            raise SnapshotError('Endereco de VM invalido.')
        address = str(address)
        if row[0] in result or address in addresses:
            raise SnapshotError('Identidade ou endereco repetido; nenhuma VM foi fundida.')
        if row[8] is not None and (not isinstance(row[8], datetime) or row[8].utcoffset() is None or row[8] > now):
            raise SnapshotError('Verificacao declarada de VM invalida.')
        result[row[0]] = (*row[:2], address, *row[3:])
        addresses.add(address)
    return result


def compare_rows(catalog, source, rows, parents, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise SnapshotError('Auditoria exige horario com fuso.')
    source = _source(source)
    expected, database = _index(catalog.rows, now), _index(rows, now)
    parent_index = {}
    for row in parents:
        if len(row) != 2 or not isinstance(row[0], str) or row[0] in parent_index or type(row[1]) is not bool:
            raise SnapshotError('Cadastro regional SQL invalido.')
        parent_index[row[0]] = row[1]
    differences = Counter()
    metadata_equal = declarations_equal = full_equal = 0
    for key in expected.keys() & database.keys():
        changes = [index for index, (left, right) in enumerate(zip(expected[key], database[key])) if left != right]
        differences.update(FIELDS[index] for index in changes)
        metadata_equal += not any(index < 7 for index in changes)
        declarations_equal += not any(index >= 7 for index in changes)
        full_equal += not changes
    missing = len(expected.keys() - database.keys())
    extras = len(database.keys() - expected.keys())
    parent_ok = all(parent_index.get(code) is True for code in catalog.regional_codes)
    expected_source = (catalog.source_sha256, catalog.regionals_sha256, catalog.source_timezone, catalog.digest)
    source_changes = [name for name, left, right in zip(SOURCE_FIELDS, expected_source, source) if left != right]
    return {'vms_no_cadastro': len(expected), 'vms_no_banco': len(database),
            'comparacao_cadastro': {'iguais': metadata_equal, 'ausentes_no_banco': missing,
                                   'presentes_fora_do_cadastro': extras,
                                   'divergencias_por_campo': {key: value for key, value in sorted(differences.items()) if key in FIELDS[:7]},
                                   'conteudo_confere': not (missing or extras) and metadata_equal == len(expected) and parent_ok},
            'comparacao_declaracoes': {'iguais': declarations_equal,
                                      'divergencias_por_campo': {key: value for key, value in sorted(differences.items()) if key in FIELDS[7:]},
                                      'conteudo_confere': not (missing or extras) and declarations_equal == len(expected)},
            'linhas_integralmente_iguais': full_equal, 'campos_da_fonte_divergentes': source_changes,
            'regionais_das_vms_presentes': parent_ok,
            'vms_sem_regional_presente': sum(parent_index.get(row[3]) is not True for row in database.values()),
            'sem_verificacao_no_cadastro': sum(row[8] is None for row in expected.values()),
            'sem_verificacao_no_banco': sum(row[8] is None for row in database.values()),
            'por_status_declarado_no_banco': dict(sorted(Counter(row[7].lower() for row in database.values()).items())),
            'conteudo_integral_confere': not source_changes and expected == database and parent_ok,
            'campos_tecnicos_nao_importados': dict(catalog.excluded_counts),
            'status_declarado_nao_comprova_estado_do_hipervisor': True,
            'verificacao_declarada_nao_comprova_coleta_real': True,
            'servidores_fundidos': False, 'novos_vinculos_regionais_inferidos': False,
            'cadastro_e_banco_capturados_atomicamente': False}


def read_rows(connection):
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        cursor.execute("SET LOCAL statement_timeout='5s'")
        _identity(cursor)
        cursor.execute('SELECT ' + ','.join(SOURCE_FIELDS) + ' FROM operacional.fontes_cadastro_vms WHERE id=%s', (SOURCE_ID,))
        source = cursor.fetchone()
        cursor.execute('SELECT ' + ROW_COLUMNS + ' FROM operacional.maquinas_virtuais WHERE fonte_id=%s', (SOURCE_ID,))
        rows = cursor.fetchall()
        cursor.execute('SELECT codigo,presente_no_cadastro FROM operacional.regionais')
        parents = cursor.fetchall()
    return source, rows, parents


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    report = {'modo': 'auditoria_cadastro_vms_postgresql_somente_leitura',
              'auditado_em_utc': datetime.now(timezone.utc).isoformat(), 'postgresql_acessado': False,
              'escopo': 'cadastro_vms_rj_revisado_sem_telemetria', 'hipervisores_consultados': False,
              'equipamentos_consultados': False, 'arquivos_modificados': False, 'leitura_das_telas_alterada': False,
              'identidades_ips_e_credenciais_exportados': False, 'credenciais_importadas': False}
    if (os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        print(json.dumps({**report, 'erro': 'Execute somente no Rigel fora do perfil HML.'}))
        return 1
    try:
        paths = (ROOT / 'data/vms.json', ROOT / 'estrutura_regionais.json')
        raw = tuple(path.read_bytes() for path in paths)
        with connect_collector(read_only=True) as connection:
            report['postgresql_acessado'] = True
            source, rows, parents = read_rows(connection)
        catalog = build_vm_catalog(*raw, _source(source)[2])
        if tuple(path.read_bytes() for path in paths) != raw:
            raise SnapshotError('Fonte mudou durante a conferencia.')
        report.update(compare_rows(catalog, source, rows, parents, datetime.now(timezone.utc)))
    except Exception:
        print(json.dumps({**report, 'erro': 'Cadastro revisado ou SQL indisponiveis; nenhuma alteracao realizada.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
