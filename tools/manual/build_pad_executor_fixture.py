"""Monta uma prova isolada da entrada mensal, do runner e do DOCX do PAD."""
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from build_rigel_test_package import ROOT, build


LABEL = 'Sentinel-Prova-Executor-PAD'
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
REL = 'http://schemas.openxmlformats.org/package/2006/relationships'


def make_model(target):
    drawing = ('<w:r><w:drawing><wp:inline><wp:extent cx="914400" cy="914400"/>'
               '<a:graphic><a:graphicData><a:blip r:embed="rIdFicticio"/></a:graphicData></a:graphic>'
               '</wp:inline></w:drawing></w:r>')
    entries = [f'<w:p>{drawing if i in (5, 23, 24) else ""}</w:p>' for i in range(25)]

    def row(*values):
        cells = ''.join(f'<w:tc><w:p><w:r><w:t>{value}</w:t></w:r></w:p></w:tc>' for value in values)
        return f'<w:tr>{cells}</w:tr>'

    for _ in range(2):
        entries.append('<w:tbl>' + row('Login', 'Role', 'Descricao') + row('exemplo', 'Viewer', 'Exemplo') + '</w:tbl>')
    xml = (f'<w:document xmlns:w="{W}" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
           ' xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'
           ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>'
           + ''.join(entries) + '<w:sectPr/></w:body></w:document>')
    with ZipFile(target, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                         '<Default Extension="xml" ContentType="application/xml"/>'
                         '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                         '</Types>')
        archive.writestr('_rels/.rels', f'<Relationships xmlns="{REL}"><Relationship Id="rId1" '
                         'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                         'Target="word/document.xml"/></Relationships>')
        archive.writestr('word/document.xml', xml)
        archive.writestr('word/_rels/document.xml.rels', f'<Relationships xmlns="{REL}"/>')


def build_fixture(destination):
    destination = Path(destination)
    # A árvore gerada e seu manifesto são exclusivos desta prova.
    from tempfile import TemporaryDirectory
    with TemporaryDirectory(dir=destination) as stage:
        root, _ = build(stage, label=LABEL)
        module = root / 'services/access_review_v1/automation/src/auditoria_linux_web.py'
        module.rename(module.with_name('auditoria_linux_real.py'))
        module.write_bytes((ROOT / 'tests/manual/access_review_pad_fixture.py').read_bytes())
        (root / 'PROVA-EXECUTOR.txt').write_text('Dados ficticios da prova PAD.\n', encoding='ascii')
        runtime = root / 'instance/access_review'
        inputs = {
            'config/auditorias.json': {'areas': ['linux'], 'tentativas': 1, 'timeout_seconds': 90,
                                       'automate_execution_timeout_seconds': 180,
                                       'remover_prints_apos_validacao': False},
            'config/linux.json': {'zabbix_url': 'https://zabbix.invalid', 'grafana_url': 'https://grafana.invalid'},
            'config/sharepoint.json': {'enabled': False},
            'credentials/credentials.json': {},
        }
        for name, value in inputs.items():
            path = runtime / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value), encoding='ascii')
        model = runtime / 'modelos/Auditoria Galaxia Linux - Exemplo.docx'
        model.parent.mkdir()
        make_model(model)
        (root / 'Executar-Prova-Executor.ps1').write_bytes(
            (ROOT / 'tools/manual/Executar-Prova-Executor.ps1').read_bytes())
        (root / 'Conferir-Prova-Executor.py').write_bytes(
            (ROOT / 'tools/manual/Conferir-Prova-Executor.py').read_bytes())
        # O manifesto da distribuição comum não descreve nem autoriza esta prova.
        (root / 'Manifesto-Pacote.json').unlink()
        archive = destination / f'{LABEL}.zip'
        with ZipFile(archive, 'x', ZIP_DEFLATED) as package:
            for path in sorted(root.rglob('*')):
                if path.is_file():
                    package.write(path, (Path(LABEL) / path.relative_to(root)).as_posix())
    return archive


if __name__ == '__main__':
    from datetime import datetime
    destination = ROOT / 'output/prova-executor-pad' / datetime.now().strftime('%Y%m%d-%H%M%S')
    destination.mkdir(parents=True, exist_ok=False)
    print(build_fixture(destination))
