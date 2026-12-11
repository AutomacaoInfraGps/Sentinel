"""Gera somente dois ZIPs estáveis de homologação, sem dados de execução ou segredos."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED
from build_rigel_test_package import build, ROOT


def package_ui(stage, source):
    folder = stage / 'Sentinel-Homologacao-Interface'
    files = ('templates/revisao_acessos.html', 'tests/manual/access_review_isolated_ui.py',
             'tests/manual/access_review_shared_ui.py')
    for name in files:
        original = source / name
        if original.is_symlink() or not original.is_file():
            raise ValueError('Fonte da interface ausente ou inválida.')
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
    instructions = '''# Homologação da interface

Este pacote contém o template real do módulo e um backend sintético em memória.
Não importa web_config, não usa autenticação corporativa, cofre, AD ou Automate.
Ele não comprova a autenticação nem a integração real do front com o executor.

Usando o Python da venv do Sentinel, na pasta extraída:

    python tests/manual/access_review_isolated_ui.py

Abrir http://127.0.0.1:5099/revisao-acessos em uma janela normal (Operador A)
e uma janela privada (Operador B). Iniciar no painel e conferir solicitante,
progresso compartilhado, bloqueio da segunda solicitação e recarga. Os controles
de homologação simulam mensal, alerta, erro e perda/retorno do backend.
O servidor escuta somente 127.0.0.1. Ctrl+C encerra; nada é persistido.

Teste automatizado opcional, com Playwright e Edge já instalados; verifica duas
sessões, autoria, progresso, recarga, recusa 409, alertas, falhas e reconexão
com todas as respostas HTTP simuladas:

    python tests/manual/access_review_shared_ui.py

Dependências: Flask/Jinja2. O teste automatizado também usa Playwright.
Não instalar ou atualizar dependências no Python de produção para este pacote.
'''
    (folder / 'LEIA-ME.md').write_text(instructions, encoding='utf-8')
    hashes = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in folder.rglob('*') if p.is_file()}
    (folder / 'Manifesto-Pacote.json').write_text(json.dumps({'kind': 'sentinel-ui-isolated-test', 'files': hashes}, indent=2), encoding='utf-8')
    archive = stage / (folder.name + '.zip')
    with ZipFile(archive, 'w', ZIP_DEFLATED) as zipped:
        for path in folder.rglob('*'):
            if path.is_file():
                zipped.write(path, str(Path(folder.name) / path.relative_to(folder)))
    return archive


def consolidated(output=ROOT / 'output/homologacao', source=ROOT):
    output, source = Path(output).resolve(), Path(source).resolve()
    allowed = (source / 'output').resolve()
    if not output.is_relative_to(allowed) or output == allowed:
        raise ValueError('Use uma subpasta de output para os pacotes consolidados.')
    output.mkdir(parents=True, exist_ok=True)
    for name in ('Sentinel-Homologacao-Rigel.zip', 'Sentinel-Homologacao-Rigel.zip.sha256',
                 'Sentinel-Homologacao-Interface.zip', 'Sentinel-Homologacao-Interface.zip.sha256',
                 'Pacotes.json', 'LEIA-ME.md'):
        target = output / name
        if target.is_symlink() or not target.resolve().is_relative_to(output):
            raise ValueError('Destino de pacote com redirecionamento.')
    index = {'generated_at': datetime.now().astimezone().isoformat(), 'packages': []}
    with tempfile.TemporaryDirectory(prefix='.build-', dir=output) as temporary:
        stage = Path(temporary).resolve()
        if not stage.is_relative_to(output):
            raise ValueError('Área de montagem fora do destino.')
        _, rigel = build(stage, source=source, label='Sentinel-Homologacao-Rigel')
        interface = package_ui(stage, source)
        for archive in (rigel, interface):
            with ZipFile(archive) as package:
                if package.testzip():
                    raise ValueError('ZIP inválido.')
                if any(part in ('.credentials', 'instance', 'venv', '.venv', '.git', '__pycache__')
                       for name in package.namelist() for part in Path(name).parts):
                    raise ValueError('Diretório privado no pacote.')
            destination = output / archive.name
            shutil.copyfile(archive, destination)
            digest = hashlib.sha256(destination.read_bytes()).hexdigest()
            destination.with_suffix('.zip.sha256').write_text(digest + '  ' + destination.name + '\n', encoding='utf-8')
            index['packages'].append({'file': destination.name, 'sha256': digest, 'bytes': destination.stat().st_size})
    (output / 'Pacotes.json').write_text(json.dumps(index, indent=2), encoding='utf-8')
    (output / 'LEIA-ME.md').write_text('''# Pacotes atuais de homologação

- Sentinel-Homologacao-Rigel.zip: pacote isolado C:\\testes, roteiros 1 (coleta),
  2 (consentimento) e 3 (segurança/recuperação). Não usar na instalação de produção.
- Sentinel-Homologacao-Interface.zip: interface real com backend sintético local.

Os arquivos .sha256 conferem integridade; não são assinatura digital.
Pacotes novos substituem estes nomes; não são mantidas cópias por horário.
LEIA-ME de cada ZIP contém comandos. Pacotes não contêm cofre ou dados reais.
Limpeza.json registra a remoção autorizada de artefatos antigos.
''', encoding='utf-8')
    return index


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'output/homologacao')
    args = parser.parse_args()
    index = consolidated(args.output)
    for package in index['packages']:
        print(args.output / package['file'])
    print('Dois pacotes conferidos; nomes estáveis, sem credenciais ou evidências reais.')


if __name__ == '__main__':
    main()
