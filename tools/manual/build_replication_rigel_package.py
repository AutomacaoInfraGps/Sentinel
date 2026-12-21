"""Build an isolated Rigel domain collection from an explicit source allowlist."""
import hashlib
import json
from pathlib import Path
import shutil
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[2]


def build(destination=None):
    destination = Path(destination) if destination is not None else ROOT / "output/replicacao-rigel"
    destination.mkdir(parents=True, exist_ok=True)
    folder = destination / "Sentinel-Replicacao-Rigel"
    folder.mkdir(exist_ok=True)
    names = [
        "core/secret_store.py", "services/access_review_v1/process_guard.py",
        "services/replication_details.py", "services/replication_view.py", "services/replication_summary.py",
        "services/replication_runtime.py",
        "scripts/replicacao/Collect-AdReplication.ps1", "scripts/replicacao/collect_ad_health.py",
        "scripts/replicacao/preview_report.py", "templates/replicacao_simples.html",
        "scripts/replicacao/validate_rigel.py",
        "tests/unit/replication_details_test.py", "tests/unit/replication_validation_test.py",
        "tests/unit/replication_unified_test.py",
        "templates/replication_details.html", "static/replication/replication.js",
        "static/replication/replication.css",
        "docs/REPLICACAO_AD_ACESSOS.md",
    ]
    for name in names:
        source = ROOT / name
        if source.is_symlink() or not source.is_file():
            raise ValueError(name)
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if target.suffix == ".ps1":
            target.write_text(source.read_text(encoding="utf-8-sig"), encoding="utf-8-sig")
    for name in ("core", "services", "services/access_review_v1", "scripts", "scripts/replicacao", "tests", "tests/unit"):
        (folder / name).mkdir(parents=True, exist_ok=True)
        (folder / name / "__init__.py").write_text("", encoding="utf-8")
    for name in ("Testar-Rigel.ps1", "Exportar-ReplicacaoAD.ps1", "Validar-Rigel.ps1"):
        launcher = ROOT / "scripts/replicacao" / name
        (folder / name).write_text(launcher.read_text(encoding="utf-8-sig"), encoding="utf-8-sig")
    (folder / "INICIAR-TESTE.cmd").write_text(
        '@echo off\r\ncd /d "%~dp0"\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Testar-Rigel.ps1"\r\npause\r\n',
        encoding="ascii",
    )
    (folder / "COLETAR-JSON.cmd").write_text(
        '@echo off\r\ncd /d "%~dp0"\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Exportar-ReplicacaoAD.ps1"\r\npause\r\n',
        encoding="ascii",
    )
    (folder / "VALIDAR-TUDO.cmd").write_text(
        '@echo off\r\ncd /d "%~dp0"\r\npowershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Validar-Rigel.ps1"\r\npause\r\n',
        encoding="ascii",
    )
    (folder / "templates/base.html").write_text(
        '<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>{% block title %}{% endblock %}</title><style>'
        'body{font-family:Segoe UI,sans-serif;margin:24px;color:#243342;background:#f6f8fa}'
        'button,input,select{font:inherit;padding:8px}a{color:#08788c}table{border-collapse:collapse}'
        'td,th{border-bottom:1px solid #ced5db;text-align:left} [hidden]{display:none!important}'
        '.text-muted{color:#53616e} pre{font-size:12px}</style>'
        '{% block extra_css %}{% endblock %}</head><body>{% block content %}{% endblock %}'
        '{% block extra_js %}{% endblock %}</body></html>', encoding="utf-8",
    )
    (folder / "LEIA-ME.txt").write_text(
        "Extraia o ZIP em uma pasta nova no Rigel.\n"
        "Bateria completa: abra VALIDAR-TUDO.cmd com a conta de servico.\n"
        "Executa simulacoes automatizadas e UMA coleta real, com tempos por etapa.\n"
        "Retorne somente validacao-replicacao-ad-<data>.json, salvo nesta pasta.\n"
        "Para coletar e abrir apenas a tela, use INICIAR-TESTE.cmd.\n"
        "A coleta consulta todos os DCs descobertos em galaxia.local com a conta Windows atual.\n"
        "O navegador abre a lista expansível após a coleta, com limite de 30 minutos.\n"
        "A janela mostra cada etapa e controlador em andamento.\n"
        "O resultado é copiado para report.json na pasta do iniciador.\n"
        "Acesso negado em diagnósticos aparece como inconclusivo por permissão.\n"
        "Para repetir, feche a janela e abra INICIAR-TESTE.cmd novamente.\n"
        "O botão Recarregar resultado relê o arquivo.\n"
        "Para coletar somente o JSON, abra COLETAR-JSON.cmd com a conta de servico.\n"
        "Escopo: inventario, FSMO, falhas, fila, conectividade, diagnosticos permitidos e horario do PDC.\n"
        "Sem consulta de parceiros e particoes ou diagnosticos administrativos restritos.\n"
        "O arquivo replicacao-ad-<data>.json fica ao lado do script.\n", encoding="utf-8",
    )
    page = folder / "templates/replicacao_simples.html"
    page.write_text(page.read_text(encoding="utf-8").replace("Atualizar coleta", "Recarregar resultado"), encoding="utf-8")
    packaged = names + [
        "core/__init__.py", "services/__init__.py", "services/access_review_v1/__init__.py",
        "scripts/__init__.py", "scripts/replicacao/__init__.py", "Testar-Rigel.ps1",
        "tests/__init__.py", "tests/unit/__init__.py", "Validar-Rigel.ps1", "VALIDAR-TUDO.cmd",
        "INICIAR-TESTE.cmd", "COLETAR-JSON.cmd", "Exportar-ReplicacaoAD.ps1", "templates/base.html", "LEIA-ME.txt",
    ]
    manifest = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in sorted(packaged)}
    (folder / "Manifesto.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    archive = destination / "Sentinel-Replicacao-Rigel.zip"
    with ZipFile(archive, "w", ZIP_DEFLATED) as package:
        for name in [*manifest, "Manifesto.json"]:
            package.write(folder / name, folder.name + "/" + name)
    print(archive)


if __name__ == "__main__":
    build()

