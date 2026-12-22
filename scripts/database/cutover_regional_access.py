"""Explicit regional permission cutover primitives; no AD or automatic fallback."""

import argparse
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import migrate_regional_access as migration
from scripts.database import simulate_regional_access as simulation
from services import regional_access_repository as repository
from services import regional_access_storage as storage


def legacy_required():
    for path in (storage.REQUIRED_PATH, storage.CONFIG_PATH):
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        raise repository.RegionalAccessError('conflito')


def private_source(path, kind):
    path = Path(path)
    if not re.fullmatch(r'regional-access-'+kind+r'-[0-9]{8}_[0-9]{6}_[0-9]{3}', path.parent.name):
        raise repository.RegionalAccessError('dados_invalidos')
    migration.assert_private_path(path)
    return path


def reviewed_source(path, expected):
    legacy_required()
    payload = migration.read_bundle(private_source(path, 'rehearsal'))
    migration.checked_digest(payload, expected)
    if simulation.read_sources() != payload:
        raise repository.RegionalAccessError('conflito')
    return payload


def capture(path, reviewed, expected):
    path = private_source(path, 'cutover')
    payload = reviewed_source(reviewed, expected)
    report = migration.freeze(path, expected)
    if migration.read_bundle(path) != payload or simulation.read_sources() != payload:
        raise repository.RegionalAccessError('conflito')
    return {**report, 'modo': 'copia_congelada_permissoes_regionais_para_corte',
            'conteudo_integral_confere_com_copia_revisada': True}


def load_source(path, expected):
    payload = migration.read_bundle(private_source(path, 'cutover'))
    migration.checked_digest(payload, expected)
    return payload


def require_live_equal(path, payload):
    if migration.read_bundle(path) != payload or simulation.read_sources() != payload:
        raise repository.RegionalAccessError('conflito')
    return True


def sql_report(snapshot):
    report = simulation.summarize(snapshot.payload)
    for key in ('cofre_acessado', 'segunda_leitura_integral_confere'):
        report.pop(key, None)
    return {**report, 'modo': 'conferencia_sql_permissoes_regionais_somente_leitura',
            'postgresql_acessado': True, 'schema_sql': 'presente',
            'autoridade_inicializada': True, 'destino_vazio': False,
            'relatorio_sql_validado': True, 'revisao': snapshot.revision,
            'cadastro_json_lido': False, 'conteudo_integral_confere_com_origem': None,
            'fonte_efetiva_no_processo_web_comprovada': False}


def check_database(repo, *, source=None, expected=None):
    # An absent table is distinct from an existing but uninitialized authority.
    with repo.cursor() as cursor:
        cursor.execute("SELECT to_regclass('operacional.regional_access_runtime') IS NOT NULL")
        present = cursor.fetchone()[0]
    if not present:
        if source is not None:
            raise repository.RegionalAccessError('conflito')
        return {'modo': 'conferencia_sql_permissoes_regionais_somente_leitura',
                'postgresql_acessado': True, 'schema_sql': 'ausente',
                'autoridade_inicializada': False, 'destino_vazio': False,
                'relatorio_sql_validado': False, 'cadastro_json_lido': False}
    try:
        snapshot = repo.read()
    except repository.RegionalAccessError as error:
        if error.code != 'nao_inicializado' or source is not None:
            raise
        return {'modo': 'conferencia_sql_permissoes_regionais_somente_leitura',
                'postgresql_acessado': True, 'schema_sql': 'presente',
                'autoridade_inicializada': False, 'destino_vazio': True,
                'relatorio_sql_validado': False, 'cadastro_json_lido': False}
    report = sql_report(snapshot)
    if source is not None:
        payload = load_source(source, expected)
        if snapshot.revision != 1 or snapshot.payload != payload:
            raise repository.RegionalAccessError('conflito')
        report.update(cadastro_json_lido=True, conteudo_integral_confere_com_origem=True)
    return report


def apply(repo, path, expected):
    legacy_required()
    payload = load_source(path, expected)
    require_live_equal(path, payload)
    migration.require_empty(repo)
    def verify():
        legacy_required()
        return require_live_equal(path, payload)
    saved = repo.initialize(payload, verify_source=verify)
    verify()
    reread = repo.read()
    if saved.revision != 1 or reread.revision != 1 or reread.payload != payload:
        raise repository.RegionalAccessError('conflito')
    return {**sql_report(reread), 'modo': 'carga_sql_permissoes_regionais_confirmada',
            'commit_executado': True, 'conteudo_integral_confere_com_origem': True,
            'cadastro_json_lido': True, 'backend_alterado': False}


def ensure_flag(path, content):
    # Existing partial selection is accepted only with the exact expected bytes.
    try:
        info = path.lstat()
    except FileNotFoundError:
        with path.open('xb') as stream:
            stream.write(content)
            stream.flush(); os.fsync(stream.fileno())
        return
    if (not path.is_file() or path.is_symlink() or info.st_size != len(content) or getattr(info, 'st_file_attributes', 0) & 0x400
            or path.read_bytes() != content):
        raise repository.RegionalAccessError('conflito')


def select(repo, path, expected):
    payload = load_source(path, expected)
    snapshot = repo.read()
    if snapshot.revision != 1 or snapshot.payload != payload:
        raise repository.RegionalAccessError('conflito')
    require_live_equal(path, payload)
    for flag, content in ((storage.REQUIRED_PATH, b'{"version":1}'),
                          (storage.CONFIG_PATH, b'{"backend":"postgresql"}')):
        # Validate existing flags before creating either missing flag.
        try:
            info = flag.lstat()
        except FileNotFoundError:
            continue
        if (not flag.is_file() or flag.is_symlink() or info.st_size != len(content) or getattr(info, 'st_file_attributes', 0) & 0x400
                or flag.read_bytes() != content):
            raise repository.RegionalAccessError('conflito')
    ensure_flag(storage.REQUIRED_PATH, b'{"version":1}')
    ensure_flag(storage.CONFIG_PATH, b'{"backend":"postgresql"}')
    if not storage.enabled():
        raise repository.RegionalAccessError('conflito')
    return {'backend_permissoes_regionais': 'postgresql_exclusivo', 'fallback_json': False,
            'ad_consultado': False, 'regras_de_acesso_reavaliadas': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    for name in ('review', 'capture', 'apply', 'select', 'check-database'):
        modes.add_argument('--'+name, action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--reviewed-source', type=Path)
    parser.add_argument('--expected-digest')
    parser.add_argument('--writers-stopped', action='store_true')
    parser.add_argument('--require-selected', action='store_true')
    args = parser.parse_args(argv)
    stage, attempted = 'validacao_contexto', False
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        if args.capture or args.apply or args.select:
            if not args.writers_stopped or args.source is None:
                raise repository.RegionalAccessError('dados_invalidos')
            from scripts.database.migrate_vm_runtime import require_stopped_web
            require_stopped_web()
        if args.require_selected and not args.check_database:
            raise repository.RegionalAccessError('dados_invalidos')
        stage = next(name for name in ('review', 'capture', 'apply', 'select', 'check_database') if getattr(args, name))
        if args.review:
            if args.reviewed_source is None:
                raise repository.RegionalAccessError('dados_invalidos')
            report = simulation.summarize(reviewed_source(args.reviewed_source, args.expected_digest))
        elif args.capture:
            if args.reviewed_source is None:
                raise repository.RegionalAccessError('dados_invalidos')
            report = capture(args.source, args.reviewed_source, args.expected_digest)
        else:
            repo = repository.RegionalAccessRepository()
            if args.apply:
                attempted = True
                report = apply(repo, args.source, args.expected_digest)
            elif args.select:
                report = select(repo, args.source, args.expected_digest)
            else:
                report = check_database(repo, source=args.source, expected=args.expected_digest)
                if args.require_selected:
                    if not storage.enabled() or not report['autoridade_inicializada']:
                        raise repository.RegionalAccessError('conflito')
                    report.update(backend='postgresql_exclusivo', fallback_json_permitido=False)
    except Exception as error:
        from scripts.database.rehearse_regional_access_consumers import diagnostic
        print(json.dumps({'modo': 'corte_permissoes_regionais_nao_confirmado', 'etapa': stage,
                          'codigo': error.code if isinstance(error, repository.RegionalAccessError) else 'indisponivel',
                          'diagnostico': diagnostic(error), 'carga_pode_ter_sido_tentada': attempted,
                          'orientacao': 'Preserve flags e backup; confira SQL antes de repetir.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
