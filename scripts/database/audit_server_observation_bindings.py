"""Reconcile native ICMP files with the current SQL catalog, without writing."""

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import audit_server_observation_source as source
from scripts.database.capture_server_connectivity import _targets


def _sql_targets():
    from services import regional_structure_storage as storage
    from services.regional_structure_repository import RegionalStructureRepository
    if not storage.enabled():
        raise ValueError()
    # Read the authority directly: never select the retired JSON catalog.
    snapshot = RegionalStructureRepository().read()
    return snapshot.revision, _targets(snapshot.payload)


def reconcile(targets, payloads):
    expected = {hashlib.sha256(address.encode('ascii')).hexdigest() + '.json'
                for _, _, address in targets}
    if len(expected) != len(targets):
        raise ValueError()  # Shared IP must not choose an arbitrary server.
    present = expected.intersection(payloads)
    states = Counter(payloads[name].get('status') for name in present
                     if payloads[name]['coleta_status_confirmada'] is True)
    return {'servidores_ativos_no_cadastro_sql': len(targets),
            'alvos_com_observacao': len(present),
            'alvos_sem_observacao': len(expected - payloads.keys()),
            'arquivos_fora_dos_alvos_ativos': len(payloads.keys() - expected),
            'tentativas_confirmadas_dos_alvos': sum(states.values()),
            'estados_confirmados_dos_alvos': dict(states),
            'tentativas_inconclusivas_dos_alvos': len(present) - sum(states.values()),
            'todos_alvos_com_observacao': present == expected,
            'arquivos_fora_dos_alvos_removidos': False}


def audit(directory, *, capture=_sql_targets):
    report = {'modo': 'conferencia_vinculos_conectividade_nao_confirmada',
              'conferencia_confirmada': False, 'postgresql_acesso_tentado': False,
              'postgresql_acessado': False,
              'credencial_sql_existente_utilizada': False,
              'credenciais_servidores_acessadas': False,
              'cadastro_json_lido': False, 'projecao_normalizada_sql_conferida': False,
              'snapshot_atomico_entre_arquivos_e_sql': False,
              'nomes_ids_ips_hashes_individuais_erros_e_segredos_exportados': False,
              'coletor_executado': False, 'equipamentos_consultados': False,
              'arquivos_modificados': False, 'backend_alterado': False}
    stage = 'cadastro_sql'
    try:
        report['postgresql_acesso_tentado'] = True
        revision, targets = capture()
        report.update(postgresql_acessado=True, credencial_sql_existente_utilizada=True)
        stage = 'observacoes_nativas'
        paths = source._files(directory)
        raw, payloads, total = {}, {}, 0
        for path in paths:
            content = source._read(path)
            total += len(content)
            if total > source.MAX_TOTAL_BYTES:
                raise ValueError()
            raw[path.name] = content
            payloads[path.name] = source.load(content)
        simulation = source.simulate(payloads, now=datetime.now(timezone.utc), allow_empty=True)
        bindings = reconcile(targets, payloads)
        stage = 'estabilidade_cadastro_sql'
        if capture() != (revision, targets):
            raise ValueError()
        stage = 'estabilidade_observacoes'
        if [p.name for p in source._files(directory)] != [p.name for p in paths]:
            raise ValueError()
        if any(source._read(path) != raw[path.name] for path in paths):
            raise ValueError()
        report.update(bindings, modo='conferencia_vinculos_conectividade_somente_leitura',
                      conferencia_confirmada=True, revisao_cadastro_sql=revision,
                      arquivos_observacao=len(payloads), digest_carga=simulation['digest_carga'],
                      vinculos_exatos_por_regional_id_e_ip=True)
    except Exception:
        # Never expose database errors, raw observations or individual file names.
        report['etapa'] = stage
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check-database', action='store_true', required=True)
    args = parser.parse_args(argv)
    report = audit(source.SOURCE_PATH)
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report['conferencia_confirmada'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
