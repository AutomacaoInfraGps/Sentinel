"""Empacota somente código selecionado do workspace; nunca usa git archive nem copia segredos."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[2]
MODULES = ('__init__', 'activity', 'collector_diagnostics', 'setup', 'server_selection', 'ad_v2', 'ad_vault', 'attribution', 'configure_credentials', 'diagnose_session',
           'documents', 'errors', 'metrics', 'notifications', 'persistence', 'process_guard',
           'recovery', 'rigel_test', 'runner', 'service_account', 'settings', 'outcomes', 'session_gate', 'windows_sessions',
           'automate', 'configure_automate', 'run_automate', 'run_monthly', 'sharepoint_publication', 'integrated_test', 'session_test', 'session_notice', 'security_test', 'front_test', 'watchdog', 'schedule', 'storage', 'maintenance')
AD_FILES = ('Coleta-Regionais.ps1', 'Coleta-ServidoresLocais.ps1', 'Coletar-PilotoAD.ps1',
            'Consultar-UsuariosAD.ps1', 'Descoberta-Dominio.ps1', 'Exportacao-AD.ps1',
            'Gerar-RevisaoAD.py', 'Tabelas-Evidencia.ps1', 'Tela-Evidencia.ps1')
SECURITY_TESTS = ('access_review_automate_sas_test', 'access_review_automate_test',
                  'access_review_session_gate_test', 'access_review_session_notice_test',
                  'access_review_session_roadmap_test', 'access_review_shared_execution_test',
                  'access_review_attribution_test', 'access_review_ad_vault_test', 'access_review_watchdog_test', 'access_review_lifecycle_test')


def build(destination, source=ROOT, label=None):
    source, destination = Path(source).resolve(), Path(destination).resolve()
    label = label or 'Sentinel-Teste-Rigel-' + datetime.now().strftime('%Y%m%d-%H%M%S')
    if not label or any(char not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for char in label):
        raise ValueError('Nome de pacote inválido.')
    folder = destination / label
    folder.mkdir(parents=True, exist_ok=False)
    package = Path('services/access_review_v1')
    names = [Path('services/__init__.py'), Path('core/secret_store.py')]
    # JobStore/errors now import the SQL routing contract even when the isolated
    # package uses SQLite. Include only code, never selection files or SQL secrets.
    names += [Path('services') / (name + '.py') for name in (
        'access_review_history_repository', 'access_review_history_storage', 'access_review_history_session',
        'access_review_configuration_repository', 'access_review_configuration_storage', 'http_read_snapshot')]
    names += [package / (name + '.py') for name in MODULES]
    names += [package / 'automation' / name for name in ('execute.ps1','Executar-AD-V2.ps1','Executar-AD-Servico.ps1','Executar-PAD.ps1')]
    names += [package / 'automation/ad_v2' / name for name in AD_FILES]
    names += [package / 'automation/ad_v2/assets' / name for name in ('grupo-gps.png','acl-right-names.json')]
    names += [package / 'automation/src' / name for name in ('validar_documentos.py', 'export_domain_users.py', 'document_metadata.py', 'access_review_credentials.py', 'access_review_configuration.py')]
    names += [package / 'automation/src' / name for name in (
        'access_review_progress.py', 'windows_evidence.py', 'Capturar-Monitor.ps1',
        'collection_completion.py', 'paginated_users.py', 'document_footer.py', 'document_layout.py',
        'auditoria_linux_web.py', 'auditoria_firewalls_web.py', 'auditoria_admanager_web.py',
        'render_auditoria_linux.py', 'render_auditoria_firewalls.py', 'render_auditoria_admanager.py')]
    names += [package / 'config' / name for name in (
        'auditorias.example.json', 'credentials.example.json', 'linux.example.json',
        'firewalls.example.json', 'admanager.example.json')]
    names += [Path('tests/unit') / (name + '.py') for name in SECURITY_TESTS]
    names += [Path('templates/revisao_acessos.html')]
    for name in names:
        original = source / name
        if original.is_symlink() or not original.is_file():
            raise ValueError(f'Arquivo de código ausente ou link: {name}')
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
        if target.suffix.lower() == '.ps1':
            target.write_text(original.read_text(encoding='utf-8-sig'), encoding='utf-8-sig')
    # Pacotes namespace são permitidos no projeto, mas inicializadores explícitos
    # impedem colisão com módulos homônimos instalados na venv do servidor.
    for name in ('core/__init__.py', 'services/access_review_v1/automation/__init__.py',
                 'services/access_review_v1/automation/src/__init__.py', 'tests/__init__.py', 'tests/unit/__init__.py'):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text('"""Pacote isolado de homologação."""\n', encoding='utf-8')
    for name in ('Testar-Rigel.ps1','Testar-Integracao.ps1','LEIA-ME-TESTE.md'):
        shutil.copyfile(source / package / 'automation/test_rigel' / name, folder / name)
    # BOM permite mensagens em português no Windows PowerShell 5.1.
    ps_script = folder / 'Testar-Rigel.ps1'
    ps_script.write_text(ps_script.read_text(encoding='utf-8'), encoding='utf-8-sig')
    integration_script = folder / 'Testar-Integracao.ps1'
    integration_script.write_text(integration_script.read_text(encoding='utf-8'), encoding='utf-8-sig')
    for name in ('Homologar-PA.py', 'Executar-Homologacao.ps1'):
        original = source / package / 'automation/test_rigel' / name
        target = folder / name
        target.write_text(original.read_text(encoding='utf-8-sig'),
                          encoding='utf-8-sig' if name.endswith('.ps1') else 'utf-8')
    (folder / 'Testar-Rigel.py').write_text('from services.access_review_v1.rigel_test import main\nraise SystemExit(main())\n', encoding='utf-8')
    manifest = {'kind':'sentinel-rigel-precommit-test', 'label':label,
                'created_at':datetime.now().astimezone().isoformat(),
                'source':'Workspace atual, incluindo alterações não commitadas; distribuição por lista explícita.',
                'files':{path.relative_to(folder).as_posix():hashlib.sha256(path.read_bytes()).hexdigest()
                         for path in sorted(folder.rglob('*')) if path.is_file()}}
    (folder / 'Manifesto-Pacote.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    archive_path = destination / (label + '.zip')
    with ZipFile(archive_path, 'x', ZIP_DEFLATED) as archive:
        for path in sorted(folder.rglob('*')):
            if path.is_file():
                archive.write(path, (Path(label) / path.relative_to(folder)).as_posix())
    (destination / (label + '.zip.sha256')).write_text(hashlib.sha256(archive_path.read_bytes()).hexdigest() + '  ' + archive_path.name + '\n', encoding='utf-8')
    return folder, archive_path


if __name__ == '__main__':
    from build_access_review_homologation import main
    main()
