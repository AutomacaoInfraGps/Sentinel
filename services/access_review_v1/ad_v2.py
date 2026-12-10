"""Liga a coleta AD V2 ao armazenamento do Sentinel, sem consultar o AD."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import shutil
from xml.etree import ElementTree as E
from zipfile import BadZipFile, ZipFile

OUTPUTS = {'docx': 'Revisao-Acessos-AD.docx', 'xlsx': 'Usuarios-AD.xlsx'}
SUCCESS = 'GERADO_NO_ESCOPO_AD_SEM_COLETA_LOCAL_DE_SERVIDORES'
SUCCESS_BY_OUTPUT = {'evidencias': 'EVIDENCIAS_AD_GERADAS', 'xlsx': 'EXTRACAO_USUARIOS_GERADA', 'ambos': SUCCESS}
POINTER = 'Resultado-AD-V2.json'


def is_success(state, output):
    return state == SUCCESS_BY_OUTPUT[output] or (output == 'ambos' and state == 'GERADO_NO_ESCOPO_AD')


def output_dir(root):
    root = Path(root)
    path = root / 'dados/execucoes/ServidoresWindows'
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Pasta AD V2 fora da instancia.')
    return path


def generator():
    path = Path(__file__).parent / 'automation/ad_v2/Gerar-RevisaoAD.py'
    spec = importlib.util.spec_from_file_location('sentinel_ad_v2_generator', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _inside(base, relative):
    path = base / relative
    if path.is_symlink() or not path.resolve().is_relative_to(base.resolve()):
        raise ValueError('Arquivo AD V2 fora da pasta de resultados.')
    return path


def read_result(root, since_ns=0):
    folder = output_dir(root)
    path = _inside(folder, POINTER)
    if path.stat().st_mtime_ns < since_ns:
        raise ValueError('Resultado AD V2 anterior a tentativa atual.')
    result = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(result, dict) or not isinstance(result.get('Resultados'), dict):
        raise ValueError('Manifesto AD V2 invalido.')
    if not re.fullmatch(r'AD-V2/[A-Za-z0-9-]+/Coleta-Piloto\.json', result.get('Coleta', '')):
        raise ValueError('Caminho da coleta AD V2 invalido.')
    _inside(folder, result['Coleta'])
    return result


def collection_source(root):
    result = read_result(root)
    return _inside(output_dir(root), result['Coleta'])


def final_documents(root, since_ns=0):
    result = read_result(root, since_ns)
    folder = output_dir(root)
    documents = []
    for extension, name in OUTPUTS.items():
        item = result.get('Resultados', {}).get(extension)
        if not item:
            continue
        if not isinstance(item, dict):
            raise ValueError('Registro de documento AD V2 invalido.')
        if item.get('Arquivo') != name:
            raise ValueError('Nome de documento AD V2 inesperado.')
        path = _inside(folder, name)
        if hashlib.sha256(path.read_bytes()).hexdigest() != item.get('SHA256'):
            raise ValueError('Documento AD V2 alterado apos a montagem.')
        if not validate_document(path)['valido']:
            raise ValueError('Documento AD V2 invalido.')
        documents.append(path)
    return documents, result


def validate_document(path):
    result = {'arquivo': str(path), 'valido': False, 'erro': None}
    try:
        generator().validate_package(path)
        with ZipFile(path) as package:
            if path.suffix == '.xlsx':
                sheet = E.fromstring(package.read('xl/worksheets/sheet1.xml'))
                ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
                headers = [t.text for t in sheet.find('.//s:row[@r="2"]', ns).iter(f'{{{ns["s"]}}}t')]
                if headers != ['GRUPO', 'LOGIN', 'NOME', 'EMAIL', 'CARGO', 'DEPARTAMENTO', 'ÚLTIMO LOGON', 'ATIVO']:
                    raise ValueError('Cabecalho AD V2 invalido.')
                if sheet.find('.//s:f', ns) is not None:
                    raise ValueError('Formula inesperada no XLSX AD V2.')
            else:
                document = E.fromstring(package.read('word/document.xml'))
                if document.find('{http://schemas.openxmlformats.org/wordprocessingml/2006/main}body') is None:
                    raise ValueError('DOCX AD V2 sem corpo.')
        result['valido'] = True
    except (OSError, ValueError, KeyError, AttributeError, E.ParseError, BadZipFile) as error:
        result['erro'] = type(error).__name__
    return result


def evidence_files(root):
    source = collection_source(root)
    report = json.loads(source.read_text(encoding='utf-8-sig'))
    result = read_result(root)
    needs_docx = 'docx' in result['Resultados']
    needs_xlsx = 'xlsx' in result['Resultados']
    if (needs_docx and report['Execucao'].get('SomentePlanejamento')) or (needs_xlsx and not report.get('ExportacaoUsuarios')):
        raise ValueError('Coleta AD V2 sem capturas ou usuarios.')
    files = {source, output_dir(root) / POINTER}
    review = generator()
    if needs_docx:
        for control in review.items(report.get('Controles')):
            if not control.get('Capturas') and not control.get('ReutilizadaDe') and not control.get('FalhaCaptura'):
                raise ValueError('Controle AD V2 sem evidencia ou justificativa.')
            for capture in review.items(control.get('Capturas')):
                review.read_capture(source.parent, capture)
                files.add(_inside(source.parent, 'evidencias/' + capture['Arquivo']))
    return sorted(files)


def publish(root, source, output='ambos'):
    folder = output_dir(root)
    source = Path(source).resolve()
    relative = source.relative_to(folder.resolve()).as_posix()
    if not re.fullmatch(r'AD-V2/[A-Za-z0-9-]+/Coleta-Piloto\.json', relative):
        raise ValueError('Coleta fora do diretorio AD V2.')
    review = generator()
    if output == 'auto':
        current = read_result(root)
        extensions = set(current['Resultados'])
        output = 'ambos' if extensions == {'docx', 'xlsx'} else 'evidencias' if extensions == {'docx'} else 'xlsx'
    if output not in SUCCESS_BY_OUTPUT:
        raise ValueError('Saida AD V2 invalida.')
    result = review.generate(source, only_users=output == 'xlsx', only_evidence=output == 'evidencias')
    report = json.loads(source.read_text(encoding='utf-8-sig'))
    for extension, item in result['Resultados'].items():
        original = _inside(source.parent, item['Arquivo'])
        target = _inside(folder, OUTPUTS[extension])
        temporary = target.with_suffix(target.suffix + '.tmp')
        shutil.copyfile(original, temporary)
        temporary.replace(target)
        item['Arquivo'] = target.name
    result['Coleta'] = relative
    result['FalhasColeta'] = [
        {key: str(failure.get(key, ''))[:160] for key in ('Etapa', 'Alvo', 'Codigo', 'SID')}
        for failure in review.items(report.get('Falhas'))
    ]
    local = report.get('ColetaServidoresLocais') or {}
    result['ResumoServidoresLocais'] = {
        'total': len(local.get('Servidores', [])),
        'consultados': sum(s.get('Estado') in {'CONSULTADO', 'CONSULTADO_COM_AVISOS'} for s in local.get('Servidores', [])),
        'avisos': len(local.get('Avisos', [])),
        'comparacao': local.get('Comparacao'),
    } if local else None
    result['ControlesComFalha'] = [
        str(control.get('Id', ''))[:160] for control in review.items(report.get('Controles'))
        if control.get('FalhaCaptura') or control.get('ConsultaParcial')
    ]
    temporary = folder / (POINTER + '.tmp')
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(folder / POINTER)
    return result


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['locate', 'publish'])
    parser.add_argument('root', type=Path)
    parser.add_argument('source', type=Path, nargs='?')
    parser.add_argument('--saida', choices=['evidencias', 'xlsx', 'ambos', 'auto'], default='ambos')
    args = parser.parse_args()
    try:
        if args.action == 'locate':
            print(collection_source(args.root))
        else:
            output = args.saida
            if output == 'auto':
                current = read_result(args.root)
                extensions = set(current['Resultados'])
                output = 'ambos' if extensions == {'docx', 'xlsx'} else 'evidencias' if extensions == {'docx'} else 'xlsx'
            result = publish(args.root, args.source, output)
            print(result['Estado'])
            raise SystemExit(0 if is_success(result['Estado'], output) else 2)
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit('Falha na integracao AD V2; dados brutos omitidos.')
