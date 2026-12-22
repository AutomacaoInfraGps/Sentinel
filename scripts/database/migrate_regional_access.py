"""Freeze regional permissions and rehearse only in a new isolated database."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.database import audit_regional_access_source as source
from scripts.database import simulate_regional_access as simulation
from services import regional_access_repository as repository

DATABASE = re.compile(r'sentinel_regional_access_rehearsal_[0-9]{8}_[0-9]{6}_[0-9]{3}')


def checked_digest(payload, expected):
    if not isinstance(expected, str) or not re.fullmatch('[0-9a-f]{64}', expected):
        raise repository.RegionalAccessError('dados_invalidos')
    if repository.public_digest(payload) != expected:
        raise repository.RegionalAccessError('conflito')


def read_bundle(path):
    path = Path(path)
    raw = source.read_file(path.parent, path)
    return repository.validate(json.loads(raw.decode('utf-8'), object_pairs_hook=source.unique,
                                          parse_constant=source.reject))


def freeze(path, expected, *, root=ROOT):
    payload = simulation.read_sources(root)
    checked_digest(payload, expected)
    raw = json.dumps(payload, ensure_ascii=True, allow_nan=False).encode('utf-8')
    if len(raw) > repository.MAX_BYTES:
        raise repository.RegionalAccessError('dados_invalidos')
    # The CLI verifies the restricted directory before calling this primitive.
    with Path(path).open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    if read_bundle(path) != payload:
        raise repository.RegionalAccessError('conflito')
    return {**simulation.summarize(payload), 'modo': 'copia_congelada_permissoes_regionais',
            'arquivos_modificados': True, 'arquivo_origem_modificado': False,
            'copia_integral_relegida_confere': True}


def assert_private_path(path):
    """Fail closed outside dedicated rehearsal/cutover folders with private ACLs."""
    path = Path(path)
    backup = Path(r'E:\Sentinel\PostgreSQL\backups')
    if (not path.is_absolute() or path.name != 'permissoes-regionais.json' or
            path.parent.parent != backup or not re.fullmatch(
                r'regional-access-(?:rehearsal|cutover)-[0-9]{8}_[0-9]{6}_[0-9]{3}', path.parent.name)):
        raise repository.RegionalAccessError('dados_invalidos')
    for parent in (backup.parent.parent, backup.parent, backup, path.parent):
        info = parent.lstat()
        if not parent.is_dir() or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise repository.RegionalAccessError('dados_invalidos')
    assert_private_acl(path.parent, path)


def assert_private_acl(folder, path):
    import subprocess
    # The file must inherit the protected directory ACL; existing files are
    # checked too, so a separately permissive file cannot be used as a source.
    script = r'''
$ErrorActionPreference='Stop'
$current=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$allowed=@($current,'S-1-5-18','S-1-5-32-544')
$folder=$args[0]
$file=$args[1]
if (-not (Get-Acl -LiteralPath $folder).AreAccessRulesProtected) { exit 1 }
foreach ($item in @($folder,$file)) {
    if (-not (Test-Path -LiteralPath $item)) { continue }
    $acl=Get-Acl -LiteralPath $item
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) { exit 1 }
    foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $allowed) { exit 1 }
    }
}
'''
    # -Command arguments are supplied as script parameters via stdin JSON to
    # avoid interpolating a path into PowerShell code.
    wrapper = "$inputData=[Console]::In.ReadToEnd()|ConvertFrom-Json; & {" + script + "} @inputData"
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', wrapper],
                            input=json.dumps([str(folder), str(path)]), text=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    if result.returncode != 0:
        raise repository.RegionalAccessError('dados_invalidos')


def rehearsal_repository(database, *, connection_factory=None):
    if not isinstance(database, str) or not DATABASE.fullmatch(database):
        raise repository.RegionalAccessError('dados_invalidos')

    def connect(*, read_only):
        from scripts.database.postgresql_backup import runtime_guard
        from services.operational_postgres_credentials import read_collector_password
        import psycopg
        runtime_guard()
        return psycopg.connect(host='127.0.0.1', port=5433, dbname=database,
                               user='sentinel_collector', password=read_collector_password(),
                               connect_timeout=5, autocommit=False,
                               options='-c search_path=pg_catalog -c timezone=UTC')

    @contextmanager
    def rollback_only(*, read_only):
        db = (connection_factory or connect)(read_only=read_only)
        try:
            if db.autocommit is not False:
                raise repository.RegionalAccessError('dados_invalidos')
            # Do not enter psycopg's context: its normal exit commits.
            yield db
        finally:
            try:
                db.rollback()
            finally:
                db.close()

    def identity(cursor):
        cursor.execute('SELECT current_database(), current_user, inet_server_port()')
        if cursor.fetchone() != (database, 'sentinel_collector', 5433):
            raise repository.RegionalAccessError('conflito')

    return repository.RegionalAccessRepository(connection_factory=rollback_only, identity_validator=identity)


def require_empty(repo):
    try:
        repo.read()
    except repository.RegionalAccessError as error:
        if error.code == 'nao_inicializado':
            return
        raise
    raise repository.RegionalAccessError('conflito')


def fingerprint(repo):
    from scripts.database.postgresql_backup import table_fingerprints
    with repo.cursor() as cursor:
        cursor.execute("SET LOCAL statement_timeout='30s'")
        return table_fingerprints(cursor)


def rehearse(repo, path, expected):
    payload = read_bundle(path)
    checked_digest(payload, expected)
    require_empty(repo)
    before = fingerprint(repo)
    saved = repo.initialize(payload, verify_source=lambda: read_bundle(path) == payload)
    if saved.revision != 1 or saved.payload != payload:
        raise repository.RegionalAccessError('conflito')
    require_empty(repo)
    if fingerprint(repo) != before:
        raise repository.RegionalAccessError('conflito')
    report = simulation.summarize(payload)
    report.pop('cofre_acessado')
    return {**report, 'modo': 'ensaio_permissoes_regionais_sql_revertido',
            'postgresql_acessado': True, 'credencial_sql_existente_utilizada': True,
            'conteudo_integral_retornado_confere': True, 'revisao': saved.revision,
            'rollback_confirmado': True, 'commit_dados_executado': False,
            'autoridade_isolada_vazia_apos_rollback': True,
            'tabelas_anteriores_preservadas': True, 'tabelas_conferidas': len(before),
            'schema_somente_no_banco_isolado': True, 'web_e_escritores_alterados': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--freeze-to', type=Path)
    modes.add_argument('--rehearse-db')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--expected-digest', required=True)
    args = parser.parse_args(argv)
    stage = 'validacao_contexto'
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        if args.freeze_to:
            if args.source:
                raise repository.RegionalAccessError('dados_invalidos')
            assert_private_path(args.freeze_to)
            stage = 'copia_restrita'
            report = freeze(args.freeze_to, args.expected_digest)
        else:
            if not args.source:
                raise repository.RegionalAccessError('dados_invalidos')
            assert_private_path(args.source)
            stage = 'ensaio_isolado'
            report = rehearse(rehearsal_repository(args.rehearse_db), args.source, args.expected_digest)
    except Exception as error:
        print(json.dumps({'modo': 'ensaio_permissoes_regionais_nao_confirmado', 'etapa': stage,
                          'codigo': error.code if isinstance(error, repository.RegionalAccessError) else 'indisponivel',
                          'backend_alterado': False, 'permissoes_producao_alteradas': False,
                          'orientacao': 'Preserve a copia e o banco isolado. Nao repetir automaticamente.'}))
        return 1
    print(json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
