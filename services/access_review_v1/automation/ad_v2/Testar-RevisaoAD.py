"""Verifica integridade de pacotes Office e semantica dos resultados; sem AD/GUI."""
import copy
import hashlib
import importlib.util
import json
import posixpath
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from xml.etree import ElementTree as E

spec = importlib.util.spec_from_file_location('review', Path(__file__).with_name('Gerar-RevisaoAD.py'))
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


def fixture():
    return {
        'Execucao': {'Dominio': 'TESTE.invalid', 'Inicio': '2026-10-30T10:00:00-03:00', 'Fim': '2026-10-30T10:05:00-03:00', 'ElaboracaoEm': '2026-10-30T10:00:00-03:00', 'ResponsavelElaboracao': 'TESTE\\pessoa.exemplo', 'Identidade': 'TESTE\\pessoa.exemplo', 'Coletor': 'COLETOR-EXEMPLO', 'ServidorConsultado': 'DC.TESTE.invalid', 'Resultado': 'PLANEJAMENTO_SEM_CAPTURAS', 'SomentePlanejamento': True, 'Escopo': 'DEMONSTRACAO; sem coleta de AD ou evidencias reais.', 'RegionaisDescobertas': [{'Nome': 'Regional Exemplo', 'DN': 'OU=Regional,DC=TESTE,DC=invalid'}]},
        'ExportacaoUsuarios': {'Resumo': {'Estado': 'CONCLUIDO_NA_VISIBILIDADE_DA_CONTA'}, 'Registros': [{'Login': '=FORMULA_NAO_EXECUTAR()', 'Nome': 'Pessoa & Exemplo <teste>', 'Ativo': True, 'Departamento': 'TI'}]},
        'InventarioServidores': [],
        'Controles': [{'Id': 'exemplo-membros', 'Titulo': 'Membros ativos', 'TipoEvidencia': 'suporte-membros', 'Regional': 'Regional Exemplo', 'Grupo': 'Grupo Exemplo', 'SIDGrupo': 'S-1-5-21-1-2-3-1100', 'GrupoDN': 'CN=Grupo,DC=TESTE,DC=invalid', 'Quantidade': 1, 'ConsultaParcial': False, 'Registros': [{'Nome': 'Pessoa Exemplo', 'Login': 'pessoa', 'Tipo': 'user', 'Origem': 'MEMBRO_DIRETO', 'GrupoOrigem': 'Grupo Exemplo', 'Caminho': 'Grupo Exemplo', 'DN': 'CN=Pessoa,DC=TESTE,DC=invalid'}], 'Capturas': [], 'ReutilizadaDe': None}],
        'Falhas': [],
    }


def png_fixture():
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)
    scanlines = (b'\x00' + b'\xff\xff\xff\xff\x00\x00\x00\xff' * 32) * 64
    data = zlib.compress(scanlines, 0)
    header = struct.pack('>IIBBBBB', 64, 64, 8, 6, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'tEXt', b'Fonte\x00teste')
            + chunk(b'IDAT', data[:100]) + chunk(b'IDAT', data[100:]) + chunk(b'IEND', b''))


class ReportsTest(unittest.TestCase):
    def test_manual_requester_and_monthly_sentinel_never_use_executor_as_author(self):
        for mode, requester in (('Manual', 'TESTE\\solicitante'), ('Mensal', None)):
            report = fixture()
            report['Execucao'].update(ModoExecucao=mode, Solicitante=requester,
                                      ResponsavelElaboracao='TESTE\\conta.tecnica', Identidade='TESTE\\conta.tecnica')
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / 'teste.docx'
                review.write_docx(report, output, Path(directory))
                with zipfile.ZipFile(output) as package:
                    body = ''.join(E.fromstring(package.read('word/document.xml')).itertext())
                    footer = ''.join(E.fromstring(package.read('word/footer.xml')).itertext())
                self.assertNotIn('TESTE\\conta.tecnica', body + footer)
                author = requester or 'Sentinel'
                self.assertIn(author, body)
                self.assertIn('Gerado por ' + author, footer)
                self.assertNotIn('Sentinel - Sentinel', footer)
                self.assertIn('30/10/2026', footer)
    def test_local_servers_hierarchy_and_single_final_failure_section(self):
        report = fixture()
        regional = report['Controles'][0]
        local = copy.deepcopy(regional)
        local.update(Id='local-users', TipoEvidencia='servidor-local-usuarios',
                     Titulo='Usuários locais', Regional='Servidores locais — SRV | 192.0.2.10',
                     ServidorLocal={'Nome': 'SRV', 'IP': '192.0.2.10'})
        admins = copy.deepcopy(local)
        admins.update(Id='local-admins', Titulo='Administradores locais', TipoEvidencia='servidor-local-administradores')
        failure = copy.deepcopy(regional)
        failure.update(Id='falhas', TipoEvidencia='falhas', Regional='Falhas da coleta regional', Grupo='Falhas')
        report['Controles'] = [failure, local, regional, admins]
        report['Falhas'] = [{'Etapa': 'CAPTURA', 'Alvo': 'regional', 'Codigo': 'TESTE_FALHA'}]
        original = copy.deepcopy(report)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'teste.docx'
            review.write_docx(report, output, Path(directory))
            with zipfile.ZipFile(output) as package:
                root = E.fromstring(package.read('word/document.xml'))
            headings = []
            for p in root.iter(f'{{{review.W}}}p'):
                level = p.find(f'{{{review.W}}}pPr/{{{review.W}}}outlineLvl')
                if level is not None:
                    headings.append((int(level.get(f'{{{review.W}}}val')), ''.join(p.itertext())))
            self.assertEqual([t for level, t in headings if level == 0],
                             ['Regional Exemplo', 'Servidores Locais', 'Falhas da coleta'])
            self.assertEqual(headings.count((1, 'SRV | 192.0.2.10')), 1)
            self.assertEqual(len([t for level, t in headings if level == 2]), 2)
            text = ''.join(root.itertext())
            self.assertNotIn('Falhas da coleta regional', text)
            self.assertNotIn('Falhas registradas na coleta', text)
            self.assertGreater(text.index('TESTE_FALHA'), text.index('Falhas da coleta', text.index('Servidores Locais')))
        self.assertEqual(report, original)

    def test_reused_evidence_links_to_existing_bookmark_without_forced_regional_breaks(self):
        report = fixture()
        original = report['Controles'][0]
        repeated = copy.deepcopy(original)
        repeated.update(Id='outro-item', Regional='Outra Regional', ReutilizadaDe=original['Id'])
        report['Controles'].append(repeated)
        with tempfile.TemporaryDirectory(prefix='AD-V2-LINK-') as directory:
            output = Path(directory) / 'teste.docx'
            review.write_docx(report, output, Path(directory))
            with zipfile.ZipFile(output) as package:
                root = E.fromstring(package.read('word/document.xml'))
            bookmarks = {item.get(f'{{{review.W}}}name') for item in root.iter(f'{{{review.W}}}bookmarkStart')}
            links = list(root.iter(f'{{{review.W}}}hyperlink'))
            self.assertEqual(len(links), 1)
            self.assertIn(links[0].get(f'{{{review.W}}}anchor'), bookmarks)
            self.assertIn('consultar o item', ''.join(links[0].itertext()))
            self.assertTrue(all(p.get(f'{{{review.W}}}val') == '0' for p in root.iter(f'{{{review.W}}}pageBreakBefore')))

    def test_png_lossless_compression_preserves_scanlines_and_metadata(self):
        def parts(payload):
            result = []
            position = 8
            while position < len(payload):
                length = int.from_bytes(payload[position:position+4], 'big')
                kind = payload[position+4:position+8]
                data = payload[position+8:position+8+length]
                crc = int.from_bytes(payload[position+8+length:position+12+length], 'big')
                self.assertEqual(zlib.crc32(kind + data) & 0xffffffff, crc)
                result.append((kind, data))
                position += length + 12
            return result
        original = png_fixture()
        reduced = review.compact_png(original)
        self.assertLess(len(reduced), len(original))
        before, after = parts(original), parts(reduced)
        self.assertEqual([p for p in before if p[0] != b'IDAT'], [p for p in after if p[0] != b'IDAT'])
        self.assertEqual(zlib.decompress(b''.join(p[1] for p in before if p[0] == b'IDAT')),
                         zlib.decompress(b''.join(p[1] for p in after if p[0] == b'IDAT')))
        self.assertLessEqual(len(review.compact_png(reduced)), len(reduced))
        for invalid in [b'not png', original[:-3], original[:50] + b'broken' + original[56:]]:
            self.assertEqual(review.compact_png(invalid), invalid)

    def test_document_compresses_only_embedded_image_and_preserves_capture_hash(self):
        report = fixture()
        payload = png_fixture()
        capture = {'Arquivo': 'teste.png', 'SHA256': hashlib.sha256(payload).hexdigest()}
        report['Controles'][0]['Capturas'] = [capture]
        with tempfile.TemporaryDirectory(prefix='AD-V2-PNG-SEM-PERDA-') as directory:
            folder = Path(directory)
            (folder / 'evidencias').mkdir()
            source = folder / 'evidencias/teste.png'
            source.write_bytes(payload)
            original, width, height = review.read_capture(folder, capture)
            self.assertEqual(original, payload)
            self.assertEqual((width, height), (64, 64))
            output = folder / 'teste.docx'
            details = review.write_docx(report, output, folder)
            self.assertEqual(details['CompactacaoImagens'], 'PNG_SEM_PERDA')
            self.assertEqual(details['ImagensIncorporadas'], 1)
            self.assertEqual(details['BytesImagensAntes'], len(payload))
            self.assertLess(details['BytesImagensDepois'], len(payload))
            self.assertEqual(source.read_bytes(), payload)
            with zipfile.ZipFile(output) as package:
                self.assertEqual(package.read('word/media/evidencia1.png'), review.compact_png(payload))
            capture['SHA256'] = '0' * 64
            with self.assertRaisesRegex(ValueError, 'HASH_DA_CAPTURA_DIVERGENTE'):
                review.read_capture(folder, capture)

    def check_relationships(self, path):
        with zipfile.ZipFile(path) as package:
            names = set(package.namelist())
            for name in names:
                if name.endswith('.rels'):
                    base = '' if name == '_rels/.rels' else posixpath.dirname(posixpath.dirname(name))
                    for rel in E.fromstring(package.read(name)):
                        self.assertNotEqual(rel.get('TargetMode'), 'External')
                        target = posixpath.normpath(posixpath.join(base, rel.get('Target')))
                        self.assertIn(target, names)

    def test_office_packages_and_missing_evidence(self):
        with tempfile.TemporaryDirectory(prefix='AD-V2-RELATORIOS-') as directory:
            folder = Path(directory)
            source = folder / 'Coleta-Piloto.json'
            source.write_text(json.dumps(fixture()), encoding='utf-8')
            result = review.generate(source)
            self.assertEqual(result['Estado'], 'GERADO_COM_PENDENCIAS')
            self.assertEqual(result['Resultados']['docx']['Detalhes']['ImagensIncorporadas'], 0)
            self.assertEqual(result['Resultados']['xlsx']['Detalhes']['Usuarios'], 1)
            for extension in ['xlsx', 'docx']:
                path = folder / ('Usuarios-AD.xlsx' if extension == 'xlsx' else 'Revisao-Acessos-AD.docx')
                review.validate_package(path)
                self.check_relationships(path)
            with zipfile.ZipFile(folder / 'Usuarios-AD.xlsx') as package:
                sheet = E.fromstring(package.read('xl/worksheets/sheet1.xml'))
                ns = {'s': review.S}
                self.assertEqual(len(sheet.findall('.//s:f', ns)), 0, 'Formula de dado de AD foi executavel')
                self.assertEqual(sheet.find('.//s:row[@r="3"]/s:c', ns).get('t'), 'inlineStr')
                self.assertEqual(sheet.find('.//s:pane', ns).get('ySplit'), '2')
                self.assertIsNone(sheet.find('s:mergeCells', ns))
                title_text = sheet.find('.//s:c[@r="B1"]/s:is/s:t', ns).text
                self.assertEqual(title_text, 'EXTRAÇÃO DE USUÁRIOS - TESTE.INVALID - 30/10/2026')
                self.assertEqual(sheet.find('.//s:row[@r="3"]', ns).get('ht'), '16.5')
                wordmark = sheet.find('.//s:c[@r="A1"]/s:is', ns)
                self.assertEqual([t.text for t in wordmark.iter(f'{{{review.S}}}t')], ['GRUPO ', 'GPS'])
                self.assertEqual([s.get('val') for s in wordmark.iter(f'{{{review.S}}}sz')], ['14', '34'])
                styles = E.fromstring(package.read('xl/styles.xml'))
                self.assertEqual(styles.find(f'{{{review.S}}}numFmts/{{{review.S}}}numFmt').get('formatCode'), 'hh:mm - dd/mm/yyyy')
                self.assertTrue(package.read('[Content_Types].xml').split(b'\n', 1)[1].startswith(b'<Types xmlns='))
                table = E.fromstring(package.read('xl/tables/table1.xml'))
                self.assertEqual(table.get('ref'), 'A2:H3')
                self.assertIsNotNone(table.find(f'{{{review.S}}}autoFilter'))
                workbook = E.fromstring(package.read('xl/workbook.xml'))
                self.assertEqual([s.get('name') for s in workbook.find('s:sheets', ns)], ['Usuarios'])
                content = ''.join(t.text or '' for t in sheet.iter(f'{{{review.S}}}t'))
                self.assertIn('ÚLTIMO LOGON', content)
                self.assertNotIn('APROXIMADO', content)
                for removed in ['USUÁRIOS ATIVOS | EXCLUÍDOS', 'GRUPOS PARCIAIS:', 'ÚLTIMO LOGON APROXIMADO:']:
                    self.assertNotIn(removed, content)
                for address in ['D3', 'E3', 'G3']:
                    self.assertEqual(sheet.find(f'.//s:c[@r="{address}"]/s:is/s:t', ns).text, '-')
            with zipfile.ZipFile(folder / 'Revisao-Acessos-AD.docx') as package:
                root = E.fromstring(package.read('word/document.xml'))
                text = ''.join(t.text or '' for t in root.iter(f'{{{review.W}}}t'))
                self.assertIn('TESTE\\pessoa.exemplo', text)
                self.assertIn('30/10/2026', text)
                for removed in ['Data aprovação', 'Data ultima revisao', 'N° revisão', 'Código', 'Aprovação']:
                    self.assertNotIn(removed, text)
                self.assertIn('PLANEJAMENTO_SEM_CAPTURAS', text)
                self.assertNotIn('word/header.xml', package.namelist())
                self.assertEqual(text.count('ClassificaçãoRestrita'), 1)
                self.assertIn('Classificação', text)
                self.assertEqual(text.count('Revisão de acessos'), 1)
                self.assertNotIn('Escopo e leitura do resultado', text)
                self.assertNotIn('DEMONSTRACAO', text)
                self.assertIsNone(root.find(f'.//{{{review.W}}}headerReference'))
                self.assertEqual(root.findall(f'.//{{{review.W}}}fldSimple'), [], 'Paginação não deve ocupar a abertura')
                page = root.find(f'.//{{{review.W}}}pgSz')
                self.assertEqual(page.get(f'{{{review.W}}}orient'), 'portrait')
                self.assertLess(int(page.get(f'{{{review.W}}}w')), int(page.get(f'{{{review.W}}}h')))
                cover = root.find(f'.//{{{review.W}}}tbl')
                self.assertIsNotNone(cover.find(f'{{{review.W}}}tr/{{{review.W}}}trPr/{{{review.W}}}cantSplit'))
                cover_text = ''.join(t.text or '' for t in cover.iter(f'{{{review.W}}}t'))
                self.assertLess(cover_text.index('Dados da coleta'), cover_text.index('Responsável pela elaboração'))
                self.assertIn('SistemaActive DirectoryDomínioTESTE.invalid', cover_text)
                for label in ['Responsável pela elaboração', 'Dados da coleta', 'Início da coleta', 'Fim da coleta']:
                    self.assertIn(label, cover_text)
                for page_break in cover.iter(f'{{{review.W}}}pageBreakBefore'):
                    self.assertEqual(page_break.get(f'{{{review.W}}}val'), '0')
                for keep in cover.iter(f'{{{review.W}}}keepNext'):
                    self.assertEqual(keep.get(f'{{{review.W}}}val'), '0')
                widths = [int(c.get(f'{{{review.W}}}w')) for c in cover.find(f'{{{review.W}}}tblGrid')]
                self.assertEqual(sum(widths), review.CONTENT_WIDTH)
                for row in cover.findall(f'{{{review.W}}}tr'):
                    self.assertEqual(sum(int(c.find(f'{{{review.W}}}tcPr/{{{review.W}}}tcW').get(f'{{{review.W}}}w')) for c in row.findall(f'{{{review.W}}}tc')), review.CONTENT_WIDTH)
                language = root.find(f'.//{{{review.W}}}lang')
                self.assertEqual(language.get(f'{{{review.W}}}val'), 'pt-BR')
                self.assertIn(b'Gerado por TESTE\\pessoa.exemplo - Sentinel -', package.read('word/footer.xml'))
                footer = E.fromstring(package.read('word/footer.xml'))
                self.assertEqual([f.get(f'{{{review.W}}}instr') for f in footer.iter(f'{{{review.W}}}fldSimple')], ['PAGE', 'NUMPAGES'])
                self.assertIn('Restrita', ''.join(t.text or '' for t in footer.iter(f'{{{review.W}}}t')))
                footer_text = ''.join(t.text or '' for t in footer.iter(f'{{{review.W}}}t'))
                self.assertIn('Classificação: Restrita | Página ', footer_text)
                self.assertNotIn('  |', footer_text)
                for field in footer.iter(f'{{{review.W}}}fldSimple'):
                    self.assertEqual(field.find(f'.//{{{review.W}}}sz').get(f'{{{review.W}}}val'), '14')
                styles = E.fromstring(package.read('word/styles.xml'))
                self.assertEqual(styles.find(f'.//{{{review.W}}}sz').get(f'{{{review.W}}}val'), '14')
                body = root.find(f'{{{review.W}}}body')
                self.assertEqual(list(body)[-1].tag, f'{{{review.W}}}sectPr')

    def test_users_only_preserves_document_and_its_manifest(self):
        with tempfile.TemporaryDirectory(prefix='AD-V2-USUARIOS-') as directory:
            folder = Path(directory)
            source = folder / 'Coleta-Piloto.json'
            source.write_text(json.dumps(fixture()), encoding='utf-8')
            review.generate(source)
            doc = (folder / 'Revisao-Acessos-AD.docx').read_bytes()
            manifest = (folder / 'Documentos-Gerados.json').read_bytes()
            result = review.generate(source, only_users=True)
            self.assertEqual(result['Estado'], 'EXTRACAO_USUARIOS_GERADA')
            self.assertEqual(list(result['Resultados']), ['xlsx'])
            self.assertEqual((folder / 'Revisao-Acessos-AD.docx').read_bytes(), doc)
            self.assertEqual((folder / 'Documentos-Gerados.json').read_bytes(), manifest)
            self.assertTrue((folder / 'Exportacao-Usuarios-Gerada.json').exists())

    def test_optional_omissions_do_not_become_document_sections(self):
        report = fixture()
        report['Execucao']['SomentePlanejamento'] = False
        report['Execucao']['OmissoesOpcionais'] = [{'Familia': 'suporte', 'Motivo': 'SEM_GRUPO_VINCULADO_NESTA_REGIONAL'}]
        report['Controles'] = []
        with tempfile.TemporaryDirectory(prefix='AD-V2-OPCIONAIS-') as directory:
            folder = Path(directory)
            source = folder / 'Coleta-Piloto.json'
            source.write_text(json.dumps(report), encoding='utf-8')
            result = review.generate(source)
            self.assertEqual(result['Estado'], 'GERADO_NO_ESCOPO_AD_SEM_COLETA_LOCAL_DE_SERVIDORES')
            self.assertEqual(result['Resultados']['xlsx']['Detalhes']['Usuarios'], 1)
            with zipfile.ZipFile(folder / 'Revisao-Acessos-AD.docx') as package:
                root = E.fromstring(package.read('word/document.xml'))
                content = ''.join(t.text or '' for t in root.iter(f'{{{review.W}}}t'))
                for absent in ['SEM_GRUPO_VINCULADO', 'Grupo não identificado', 'Falhas registradas', 'Regional Exemplo']:
                    self.assertNotIn(absent, content)

    def test_administrative_ous_are_omitted_from_docx_only(self):
        report = fixture()
        for name in ['Block_Rev_Acesso', 'Demitidos', 'Demitidos_Regional']:
            control = copy.deepcopy(report['Controles'][0])
            control.update(Id=name, Regional=f'OU={name},DC=TESTE,DC=invalid', Grupo=f'Grupo {name}')
            report['Controles'].append(control)
        original = copy.deepcopy(report)
        with tempfile.TemporaryDirectory(prefix='AD-V2-EXCLUSOES-') as directory:
            folder = Path(directory)
            review.write_docx(report, folder / 'teste.docx', folder)
            with zipfile.ZipFile(folder / 'teste.docx') as package:
                root = E.fromstring(package.read('word/document.xml'))
                content = ''.join(t.text or '' for t in root.iter(f'{{{review.W}}}t'))
            self.assertNotIn('Grupo Block_Rev_Acesso', content)
            headings = [t.text for t in root.iter(f'{{{review.W}}}t')]
            self.assertNotIn('Demitidos', headings)
            self.assertNotIn('Block_Rev_Acesso', headings)
            self.assertFalse(any(t and t.endswith(' Grupo Demitidos') for t in headings))
            self.assertIn('2 Demitidos_Regional - Usuários (Grupo Demitidos_Regional)', content)
            self.assertIn('1 Grupo Exemplo - Usuários', content)
            self.assertEqual(report, original)

    def test_regional_sections_keep_each_unit_and_show_parent_ou_path(self):
        report = fixture()
        root_dn = 'OU=Raiz,DC=TESTE,DC=invalid'
        report['Execucao']['LimiteBuscaOUSuperior'] = root_dn
        report['Controles'] = []
        for name, parent in [('Araras', 'Sao_Paulo'), ('Macae', 'Rio_de_Janeiro'), ('ABC', 'Sao_Paulo'), ('Cristovao', 'Rio_de_Janeiro')]:
            control = copy.deepcopy(fixture()['Controles'][0])
            control.update(Id=name, Regional=f'OU={name},OU={parent},{root_dn}')
            if name == 'Macae':
                control['ReutilizadaDe'] = 'Cristovao'
            report['Controles'].append(control)
        original = copy.deepcopy(report)
        with tempfile.TemporaryDirectory(prefix='AD-V2-SECOES-REGIONAIS-') as directory:
            output = Path(directory) / 'teste.docx'
            review.write_docx(report, output, Path(directory))
            with zipfile.ZipFile(output) as package:
                root = E.fromstring(package.read('word/document.xml'))
                section_titles = []
                for p in root.iter(f'{{{review.W}}}p'):
                    level = p.find(f'{{{review.W}}}pPr/{{{review.W}}}outlineLvl')
                    if level is not None and level.get(f'{{{review.W}}}val') == '0':
                        section_titles.append(''.join(t.text or '' for t in p.iter(f'{{{review.W}}}t')))
                self.assertEqual(section_titles, ['Rio de Janeiro / Cristovao', 'Rio de Janeiro / Macae', 'Sao Paulo / ABC', 'Sao Paulo / Araras', 'Falhas da coleta'])
                content = ''.join(t.text or '' for t in root.iter(f'{{{review.W}}}t'))
                self.assertIn('consultar o item 1, na seção Rio de Janeiro / Cristovao.', content)
        self.assertEqual(report, original)
        self.assertEqual(review.regional_section_title('OU=Unidade\\, Exemplo,OU=Estado,' + root_dn, report['Execucao']), 'Estado / Unidade, Exemplo')

    def test_evidence_titles_identify_unit_group_and_content(self):
        control = {'Regional': 'OU=Rhmed,OU=Rio_de_Janeiro,OU=Raiz,DC=TESTE,DC=invalid'}
        metadata = {'LimiteBuscaOUSuperior': 'OU=Raiz,DC=TESTE,DC=invalid'}
        for kind, label in [('suporte-membros', 'Usuários'), ('suporte-delegacoes', 'Permissões'),
                            ('suporte-vinculo', 'Vínculo'), ('bloqueio-membros', 'Grupos membros'),
                            ('delegado-membros-diretos', 'Grupos membros')]:
            control['TipoEvidencia'] = kind
            self.assertEqual(review.evidence_title(control, 'Grupo Exemplo', metadata), f'Rhmed - {label} (Grupo Exemplo)')
        control.update(Regional='Bloco geral do domínio', TipoEvidencia='padrao-permissoes')
        self.assertEqual(review.evidence_title(control, 'Administrators', metadata), 'Administrators - Permissões')

    def test_shared_group_explanation_is_after_image_and_uses_acl_target(self):
        report = fixture()
        report['Execucao']['LimiteBuscaOUSuperior'] = 'OU=Raiz,DC=TESTE,DC=invalid'
        report['Controles'] = []
        sid = 'S-1-5-21-1-2-3-1100'
        for name in ['Unidade A', 'Unidade B']:
            control = copy.deepcopy(fixture()['Controles'][0])
            dn = f'OU={name},OU=Estado,OU=Raiz,DC=TESTE,DC=invalid'
            control.update(Id=name, TipoEvidencia='suporte-vinculo', Regional=dn, Grupo='GGS_Suporte_Compartilhado', SIDGrupo=sid,
                           Registros=[{'OUReferenciaRegras': dn, 'RegrasNoAlvo': 4}],
                           Capturas=[{'Arquivo': 'teste.png'}])
            report['Controles'].append(control)
        with tempfile.TemporaryDirectory(prefix='AD-V2-EXPLICACAO-ACL-') as directory:
            folder = Path(directory)
            (folder / 'evidencias').mkdir()
            (folder / 'evidencias/teste.png').write_bytes(png_fixture())
            output = folder / 'teste.docx'
            review.write_docx(report, output, folder)
            with zipfile.ZipFile(output) as package:
                root = E.fromstring(package.read('word/document.xml'))
                paragraphs = list(root.find(f'{{{review.W}}}body'))
                images = [i for i, p in enumerate(paragraphs) if p.tag == f'{{{review.W}}}p' and p.find(f'.//{{{review.W}}}drawing') is not None]
                self.assertEqual(len(images), 2)
                for i, unit in zip(images, ['Unidade A', 'Unidade B']):
                    self.assertEqual(paragraphs[i].find(f'{{{review.W}}}pPr/{{{review.W}}}keepNext').get(f'{{{review.W}}}val'), '1')
                    caption = ''.join(t.text or '' for t in paragraphs[i+1].iter(f'{{{review.W}}}t'))
                    self.assertIn(f'Motivo desta evidência na seção Estado / {unit}', caption)
                    self.assertIn('4 regras de permissão para o grupo GGS_Suporte_Compartilhado', caption)
                    self.assertIn(f'na OU Estado / {unit}.', caption)
        control = report['Controles'][0]
        self.assertEqual(review.shared_group_explanation(control, {}, {}, report['Execucao']), '')

    def test_capture_cannot_escape_folder(self):
        with tempfile.TemporaryDirectory(prefix='AD-V2-CAMINHO-') as directory:
            with self.assertRaisesRegex(ValueError, 'CAMINHO_DE_CAPTURA_INVALIDO'):
                review.read_capture(Path(directory), {'Arquivo': '../credenciais.png'})

    def test_user_columns_groups_abbreviations_and_dates(self):
        report = fixture()
        user = report['ExportacaoUsuarios']['Registros'][0]
        user.update(Cargo='Auxiliar de Administração', Departamento='Administração', Email='Pessoa@example.invalid', UltimoLogonAproximado='2026-10-30T14:25:00-03:00', Grupos=[{'Nome': 'Domain Users', 'SID': 'S-1-5-21-1-2-3-513'}, {'Nome': 'Domain Admins', 'SID': 'S-1-5-21-1-2-3-512'}, {'Nome': 'GGS_Suporte_UnidadeExemplo', 'SID': 'S-1-5-21-1-2-3-1234'}])
        original = copy.deepcopy(report)
        row = review.user_spreadsheet_rows(report)[0]
        self.assertEqual(list(row), ['Grupo', 'Login', 'Nome', 'Email', 'Cargo', 'Departamento', 'Último logon', 'Ativo'])
        self.assertEqual(row['Grupo'], 'DOMAIN ADMINS\nGGS_SUPORTE_UNIDADEEXEMPLO')
        self.assertEqual(row['Cargo'], 'AUX. DE ADM.')
        self.assertEqual(row['Departamento'], 'ADM.')
        self.assertEqual(row['Email'], 'PESSOA@EXAMPLE.INVALID')
        self.assertFalse(review.relevant_group({'Nome': 'Lista', 'Categoria': 'Distribution'}))
        self.assertFalse(review.relevant_group({'Nome': 'Usuários', 'SID': 'S-1-5-32-545'}))
        self.assertFalse(review.relevant_group({'Nome': 'Grupo específico', 'SID': 'S-1-5-21-1-2-3-1513'}))
        self.assertAlmostEqual(row['Último logon'] % 1, (14*60+25)/1440)
        self.assertEqual(report, original)
        user['Grupos'] = []
        self.assertIn('SEM GRUPOS ESPECÍFICOS', review.user_spreadsheet_rows(report)[0]['Grupo'])
        user['Grupos'] = [{'Nome': 'Domain Users', 'SID': 'S-1-5-21-1-2-3-513'}]
        self.assertEqual(review.user_spreadsheet_rows(report)[0]['Grupo'], 'DOMAIN USERS')
        del user['Grupos']
        self.assertEqual(review.user_spreadsheet_rows(report)[0]['Grupo'], 'NÃO COLETADO')

    def test_group_lines_resize_one_user_row(self):
        report = fixture()
        report['ExportacaoUsuarios']['Registros'][0]['Grupos'] = [
            {'Nome': name, 'SID': sid} for name, sid in
            [('Domain Users', 'S-1-5-21-1-2-3-513'), ('Domain Admins', 'S-1-5-21-1-2-3-512'), ('Backup Operators', 'S-1-5-32-551'), ('Schema Admins', 'S-1-5-21-1-2-3-518'), ('Domain Admins', 'S-1-5-21-1-2-3-512')]
        ]
        with tempfile.TemporaryDirectory(prefix='AD-V2-GRUPOS-') as directory:
            output = Path(directory) / 'teste.xlsx'
            review.write_xlsx(report, output)
            with zipfile.ZipFile(output) as package:
                root = E.fromstring(package.read('xl/worksheets/sheet1.xml'))
                rows = root.find(f'{{{review.S}}}sheetData').findall(f'{{{review.S}}}row')
                self.assertEqual(len(rows), 3)
                self.assertEqual(float(rows[-1].get('ht')), 49.5)
                group_cell = rows[-1].find(f'{{{review.S}}}c')
                value = ''.join(t.text or '' for t in group_cell.iter(f'{{{review.S}}}t'))
                self.assertEqual(value.splitlines(), ['BACKUP OPERATORS', 'DOMAIN ADMINS', 'SCHEMA ADMINS'])
                styles = E.fromstring(package.read('xl/styles.xml'))
                style = list(styles.find(f'{{{review.S}}}cellXfs'))[int(group_cell.get('s'))]
                self.assertEqual(style.find(f'{{{review.S}}}alignment').get('wrapText'), '1')

    def test_full_names_active_and_disabled_in_requested_order(self):
        report = fixture()
        report['ExportacaoUsuarios']['Registros'][0].update(Nome='João de Teste', Ativo=True)
        disabled = copy.deepcopy(report['ExportacaoUsuarios']['Registros'][0])
        disabled.update(Login='desativado', Nome='Maria de Teste', Ativo=False)
        report['ExportacaoUsuarios']['Registros'].append(disabled)
        original = copy.deepcopy(report)
        with tempfile.TemporaryDirectory(prefix='AD-V2-TODOS-USUARIOS-') as directory:
            output = Path(directory) / 'teste.xlsx'
            review.write_xlsx(report, output)
            with zipfile.ZipFile(output) as package:
                sheet = E.fromstring(package.read('xl/worksheets/sheet1.xml'))
                ns = {'s': review.S}
                headers = [t.text for t in sheet.find('.//s:row[@r="2"]', ns).iter(f'{{{review.S}}}t')]
                self.assertEqual(headers, ['GRUPO', 'LOGIN', 'NOME', 'EMAIL', 'CARGO', 'DEPARTAMENTO', 'ÚLTIMO LOGON', 'ATIVO'])
                for address, expected in [('C3', 'JOÃO DE TESTE'), ('C4', 'MARIA DE TESTE'), ('H3', 'Sim'), ('H4', 'Não')]:
                    self.assertEqual(sheet.find(f'.//s:c[@r="{address}"]/s:is/s:t', ns).text, expected)
                self.assertEqual(len(sheet.find('s:sheetData', ns)), 4)
        self.assertEqual(report, original)

    def test_only_selected_groups_and_domain_users_fallback(self):
        for sid in ['S-1-5-32-544', 'S-1-5-32-548', 'S-1-5-32-551', 'S-1-5-32-550', 'S-1-5-21-1-2-3-512', 'S-1-5-21-1-2-3-518', 'S-1-5-21-1-2-3-519']:
            self.assertTrue(review.relevant_group({'Nome': 'Nome localizado', 'SID': sid}))
        self.assertTrue(review.relevant_group({'Nome': 'GGS_Suporte_Exemplo', 'SID': 'S-1-5-21-1-2-3-1234'}))
        self.assertFalse(review.relevant_group({'Nome': 'Server Operators', 'SID': 'S-1-5-32-549'}))
        report = fixture()
        user = report['ExportacaoUsuarios']['Registros'][0]
        user['Grupos'] = [{'Nome': 'Domain Users', 'SID': 'S-1-5-21-1-2-3-513'},
                          {'Nome': 'GGS_ACESSO_WIFI', 'SID': 'S-1-5-21-1-2-3-1100'},
                          {'Nome': 'GGS_REPLICACAO_SENHA', 'SID': 'S-1-5-21-1-2-3-1101'}]
        self.assertEqual(review.user_spreadsheet_rows(report)[0]['Grupo'], 'DOMAIN USERS')
        user['Grupos'].append({'Nome': 'GGS_Suporte_Exemplo', 'SID': 'S-1-5-21-1-2-3-1102'})
        user['Grupos'].append({'Nome': 'GGS_Suporte_Instalacao_Dominio', 'SID': 'S-1-5-21-1-2-3-1103'})
        self.assertEqual(review.user_spreadsheet_rows(report)[0]['Grupo'], 'GGS_SUPORTE_EXEMPLO')
        self.assertFalse(review.relevant_group({'Nome': 'ggs_suporte_instalacao_dominio', 'SID': 'S-1-5-21-1-2-3-1103'}))

    def test_cell_limit_preserves_original(self):
        report = fixture()
        report['ExportacaoUsuarios']['Registros'][0]['Cargo'] = 'A' * 32768
        with tempfile.TemporaryDirectory(prefix='AD-V2-LIMITE-') as directory:
            path = Path(directory) / 'Coleta-Piloto.json'
            original = json.dumps(report)
            path.write_text(original, encoding='utf-8')
            result = review.generate(path)
            self.assertEqual(result['Falhas'][0]['Etapa'], 'MONTAGEM_XLSX')
            self.assertEqual(path.read_text(encoding='utf-8'), original)
            self.assertIn('docx', result['Resultados'], 'Falha isolada impediu documento independente')

    def test_expanded_abbreviations_preserve_analista(self):
        for original, expected in [
            ('Gerente de Qualidade', 'GER. DE QUALIDADE'),
            ('Analista de Desenvolvimento Organizacional', 'ANALISTA DE DESENV. ORGANIZ.'),
            ('Coordenadora Administrativa', 'COORD. ADM.'),
            ('Supervisão de Operações', 'SUPERV. DE OPER.'),
            ('Técnico de Segurança do Trabalho', 'TÉC. DE SEG. DO TRABALHO'),
            ('Departamento Financeiro', 'DEP. FIN.'),
            ('Suprimentos e Logística', 'SUPR. E LOG.'),
            ('Jurídico', 'JUR.'), ('QSSMA', 'QSSMA'),
        ]:
            self.assertEqual(review.compact_job(original), expected)

    def test_old_collection_does_not_invent_user_export(self):
        report = fixture()
        del report['ExportacaoUsuarios']
        with tempfile.TemporaryDirectory(prefix='AD-V2-ANTIGA-') as directory:
            source = Path(directory) / 'Coleta-Piloto.json'
            source.write_text(json.dumps(report), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'COLETA_ANTERIOR_SEM_EXPORTACAO_USUARIOS'):
                review.generate(source)

    def test_unicode_in_titles_and_damaged_legacy_terms(self):
        self.assertEqual(review.compact_job('ASSISTENTE DE OPERA\ufffd\ufffdES SENIOR'), 'ASSIST. DE OPER. SENIOR')
        self.assertEqual(review.compact_job('Técnico de Seguran\ufffda do Trabalho'), 'TÉC. DE SEG. DO TRABALHO')
        self.assertEqual(review.compact_job('Gest\ufffdo Operacional'), 'GESTÃO OPER.')
        self.assertEqual(review.compact_job('Operac\u0327o\u0303es'), 'OPER.')
        self.assertEqual(review.compact_job('Relações Públicas'), 'RELAÇÕES PÚBLICAS')
        self.assertEqual(review.compact_job('Fun\ufffd\ufffdo desconhecida'), 'FUNO DESCONHECIDA')
        self.assertEqual(review.compact_job('Comprador Pl\ufffd \ufffd \ufffd'), 'COMPRADOR PL')
        report = fixture()
        report['ExportacaoUsuarios']['Registros'][0]['Cargo'] = 'ASSISTENTE DE OPERA\ufffd\ufffdES SENIOR'
        report['ExportacaoUsuarios']['Registros'][0]['Departamento'] = 'Relações Públicas'
        original = copy.deepcopy(report)
        with tempfile.TemporaryDirectory(prefix='AD-V2-UNICODE-') as directory:
            output = Path(directory) / 'teste.xlsx'
            review.write_xlsx(report, output)
            with zipfile.ZipFile(output) as package:
                sheet = E.fromstring(package.read('xl/worksheets/sheet1.xml'))
                content = ''.join(t.text or '' for t in sheet.iter(f'{{{review.S}}}t'))
                self.assertIn('ASSIST. DE OPER. SENIOR', content)
                self.assertIn('RELAÇÕES PÚBLICAS', content)
                self.assertNotIn('\ufffd', content)
            self.assertEqual(report, original)


if __name__ == '__main__':
    unittest.main()
