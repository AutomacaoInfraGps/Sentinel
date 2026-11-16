"""Consulta estruturada, sem AD, Office ou desktop."""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from xml.etree import ElementTree as E
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('headless', ROOT / 'services/access_review_v1/automation/ad_v2/Gerar-RevisaoAD-SemInterface.py')
headless = importlib.util.module_from_spec(spec)
spec.loader.exec_module(headless)


def fixture():
    member = {'Nome': 'Pessoa Exemplo', 'Login': 'pessoa.exemplo', 'Tipo': 'user',
              'Origem': 'MEMBRO_DIRETO', 'GrupoOrigem': 'GGS_Suporte_Exemplo',
              'Caminho': 'GGS_Suporte_Exemplo', 'DN': 'CN=Pessoa,DC=exemplo,DC=invalid',
              'Situacao': 'Ativo (Enabled=True)'}
    control = {'Id': 'suporte-a', 'Titulo': 'Usuários ativos do suporte',
               'TipoEvidencia': 'suporte-membros', 'Regional': 'OU=Regional A,DC=exemplo,DC=invalid',
               'Grupo': 'GGS_Suporte_Exemplo', 'SIDGrupo': 'S-1-5-21-1-2-3-1100',
               'GrupoDN': 'CN=GGS_Suporte_Exemplo,DC=exemplo,DC=invalid', 'Quantidade': 1,
               'Registros': [member], 'ConsultaParcial': False, 'ReutilizadaDe': None, 'Capturas': []}
    second = dict(copy.deepcopy(control), Id='suporte-b', Regional='OU=Regional B,DC=exemplo,DC=invalid', ReutilizadaDe='suporte-a')
    acl = dict(copy.deepcopy(control), Id='permissoes', Titulo='Delegações do suporte', TipoEvidencia='suporte-delegacoes',
               Registros=[{'Principal': 'EXEMPLO\\GGS_Suporte_Exemplo', 'SIDPrincipal': control['SIDGrupo'],
                           'Direitos': 'WriteProperty', 'Tipo': 'Allow', 'Herdada': False, 'Heranca': 'Descendents',
                           'Alvo': control['Regional'], 'Classe': 'OU', 'Detalhe': 'Reset Password'}])
    users = [{'Nome': 'Pessoa Exemplo', 'Login': 'pessoa.exemplo', 'Email': 'pessoa@example.invalid',
              'Cargo': 'Analista', 'Departamento': 'TI', 'Ativo': True, 'DN': member['DN'],
              'Grupos': [{'Nome': control['Grupo'], 'SID': control['SIDGrupo']}],
              'UltimoLogonAproximado': '2026-11-12T08:00:00-03:00', 'CriadoEm': '2025-01-01T00:00:00-03:00'},
             {'Nome': 'Conta Desativada', 'Login': '=TEXTO_LITERAL()', 'Ativo': False, 'DN': 'CN=Desativado,DC=exemplo,DC=invalid', 'Grupos': []}]
    return {'Execucao': {'Modalidade': 'CONSULTA_ESTRUTURADA_SEM_INTERFACE', 'SomentePlanejamento': False,
                        'Demonstracao': True, 'Id': 'demonstracao-sintetica', 'Dominio': 'exemplo.invalid',
                        'Inicio': '2026-11-13T08:00:00-03:00', 'InicioConsultas': '2026-11-13T08:00:00-03:00',
                        'Fim': '2026-11-13T08:02:00-03:00', 'FimConsultas': '2026-11-13T08:02:00-03:00',
                        'FusoHorario': 'E. South America Standard Time', 'Coletor': 'COLETOR-EXEMPLO',
                        'IPColetor': '192.0.2.20', 'ServidorConsultado': 'DC.exemplo.invalid', 'IPServidorConsultado': '192.0.2.10',
                        'Identidade': 'EXEMPLO\\bot.consulta', 'QuantidadeRegionais': 2,
                        'Resultado': 'CONSULTA_ESTRUTURADA_CONCLUIDA_NO_ESCOPO',
                        'Escopo': 'Demonstração fictícia de grupos, membros e permissões; sem consulta real ao AD.'},
            'Controles': [control, acl, second], 'Falhas': [],
            'ExportacaoUsuarios': {'Resumo': {'Estado': 'CONCLUIDO_NA_VISIBILIDADE_DA_CONTA'}, 'Registros': users},
            'InventarioServidores': [{'Nome': 'DC-EXEMPLO', 'DNS': 'DC.exemplo.invalid', 'Papel': 'DC', 'Ativo': True,
                                     'SistemaOperacional': 'Windows Server', 'DN': 'CN=DC,DC=exemplo,DC=invalid', 'ColetaLocal': 'NAO_EXECUTADA_NESTE_PACOTE'}]}


class HeadlessTest(unittest.TestCase):
    def run_report(self, report):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        source = Path(directory.name) / 'Coleta-Piloto.json'
        source.write_text(json.dumps(report, ensure_ascii=False), encoding='utf-8')
        before = source.read_bytes()
        result = headless.generate(source)
        self.assertEqual(source.read_bytes(), before)
        return source.parent, result

    def test_complete_office_files_traceability_references_and_hashes(self):
        report = fixture()
        folder, result = self.run_report(report)
        self.assertEqual(result['Estado'], 'CONCLUIDO_NO_ESCOPO')
        for name, digest in result['Arquivos'].items():
            self.assertEqual(hashlib.sha256((folder / name).read_bytes()).hexdigest(), digest)
        with ZipFile(folder / 'Revisao-AD-SemInterface.docx') as package:
            self.assertEqual([name for name in package.namelist() if name.startswith('word/media/')], ['word/media/grupo-gps.png'])
            self.assertEqual(package.read('word/media/grupo-gps.png'), headless.base.BRAND_PATH.read_bytes())
            doc = E.fromstring(package.read('word/document.xml'))
            text = '\n'.join(doc.itertext())
            for value in ('COLETOR-EXEMPLO', '192.0.2.20', 'DC.exemplo.invalid', '192.0.2.10', 'Alterar atributos', 'Redefinir senha', 'DADOS FICTÍCIOS'):
                self.assertIn(value, text)
            self.assertNotIn('Evidência não capturada', text)
            self.assertIn('13/11/2026 às 08:00:00', text)
            self.assertNotIn('2026-11-13T', text)
            self.assertNotIn('Consulta estruturada do Active Directory, sem capturas de tela.', text)
            self.assertNotIn('Execução:', text)
            self.assertNotIn('Fuso horário:', text)
            self.assertTrue(doc.findall('.//{%s}hyperlink' % headless.W))
            for props in doc.findall('.//{%s}tcPr' % headless.W):
                self.assertEqual(len([c.tag for c in props]), len({c.tag for c in props}))
        with ZipFile(folder / 'Usuarios-AD-SemInterface.xlsx') as package:
            sheet = E.fromstring(package.read('xl/worksheets/sheet1.xml'))
            self.assertFalse(sheet.findall('.//{%s}f' % headless.base.S))
            self.assertIn('=TEXTO_LITERAL()', ''.join(sheet.itertext()))
            self.assertIn('CRIAÇÃO DA CONTA', ''.join(sheet.itertext()))
            trace = E.fromstring(package.read('xl/worksheets/sheet2.xml'))
            self.assertIn('192.0.2.20', ''.join(trace.itertext()))
            self.assertIn('192.0.2.10', ''.join(trace.itertext()))

    def test_partial_never_becomes_success(self):
        for cause in ('falhas', 'parcial', 'exportacao', 'vazio'):
            report = fixture()
            if cause == 'falhas': report['Falhas'] = [{'Etapa': 'ACL', 'Codigo': 'ACESSO_NEGADO', 'Alvo': 'OU=Exemplo'}]
            elif cause == 'parcial': report['Controles'][0]['ConsultaParcial'] = True
            elif cause == 'exportacao': report['ExportacaoUsuarios']['Resumo']['Estado'] = 'INCOMPLETO'
            else: report['Controles'] = []
            _, result = self.run_report(report)
            self.assertEqual(result['Estado'], 'COM_PENDENCIAS', cause)

    def test_visual_or_planned_source_is_rejected(self):
        report = fixture()
        report['Execucao']['SomentePlanejamento'] = True
        with self.assertRaises(ValueError): self.run_report(report)

    def test_mismatched_counts_and_duplicate_ids_are_rejected(self):
        for duplicate in (False, True):
            report = fixture()
            if duplicate: report['Controles'].append(report['Controles'][0])
            else: report['Controles'][0]['Quantidade'] = 100
            with self.assertRaises(ValueError): self.run_report(report)

    def test_regeneration_preserves_original_query_log(self):
        folder, _ = self.run_report(fixture())
        log = folder / 'Registro-Consulta.jsonl'
        original = log.read_bytes()
        headless.generate(folder / 'Coleta-Piloto.json')
        self.assertEqual(log.read_bytes(), original)

    def test_document_projects_readable_tables_without_technical_repetition(self):
        report = fixture()
        acl = report['Controles'][1]['Registros'][0]
        acl.update(TipoObjeto='GUID-TECNICO-OBJETO', TipoObjetoHerdado='GUID-TECNICO-HERDADO',
                   PermissaoEspecifica='Reset Password', Aplicacao='user')
        report['Controles'][1]['Registros'].append(dict(acl, Herdada=True, Tipo='Deny'))
        report['Controles'][1]['Quantidade'] = 2
        folder, _ = self.run_report(report)
        with ZipFile(folder / 'Revisao-AD-SemInterface.docx') as package:
            doc = E.fromstring(package.read('word/document.xml'))
            text = '\n'.join(doc.itertext())
            for forbidden in ('TipoObjeto', 'GUID-TECNICO', 'SIDPrincipal:', 'Controle:', 'DN do grupo ou objeto:'):
                self.assertNotIn(forbidden, text)
            for required in ('Permissões', 'Aplicação e origem', 'Permitido', 'Negado', 'Regra herdada', 'Redefinir senha', 'Usuários'):
                self.assertIn(required, text)
            for child in doc.find('{%s}body' % headless.W):
                if child.tag == '{%s}p' % headless.W and child.find('.//{%s}bookmarkStart' % headless.W) is not None:
                    after = list(doc.find('{%s}body' % headless.W)).index(child) + 1
                    next_block = list(doc.find('{%s}body' % headless.W))[after]
                    self.assertNotIn('SID:', ''.join(next_block.itertext()))
        source = json.loads((folder / 'Coleta-Piloto.json').read_text(encoding='utf-8'))
        self.assertEqual(source['Controles'][1]['Registros'][0]['TipoObjeto'], 'GUID-TECNICO-OBJETO')

    def test_document_omits_inventory_and_optional_controls_and_uses_requested_note(self):
        report = fixture()
        report['Execucao']['OmissoesOpcionais'] = [{'Alvo': 'OU=Teste', 'Familia': 'suporte', 'Motivo': 'OMISSAO-EXEMPLO'}]
        folder, _ = self.run_report(report)
        with ZipFile(folder / 'Revisao-AD-SemInterface.docx') as package:
            doc = E.fromstring(package.read('word/document.xml'))
            text = '\n'.join(doc.itertext())
            for forbidden in ('Controles opcionais não aplicados', 'OMISSAO-EXEMPLO',
                              'Inventário de servidores', 'Servidores e candidatos inventariados', 'DC-EXEMPLO'):
                self.assertNotIn(forbidden, text)
            children = list(doc.find('{%s}body' % headless.W))
            index = next(i for i, child in enumerate(children) if ''.join(child.itertext())=='Notas da consulta')
            self.assertEqual(''.join(children[index+1].itertext()), 'Resultados limitados ao escopo e à visibilidade da conta executora, horários provenientes do coletor; IPs locais de interfaces IPv4 ativas e IP do DC resolvido por nome. O manifesto registra hashes para conferência de integridade, não assinatura digital.')
            self.assertEqual(children[index+2].tag, '{%s}sectPr' % headless.W)
            footer = ''.join(E.fromstring(package.read('word/footer.xml')).itertext())
            self.assertIn('Gerado por EXEMPLO\\bot.consulta - Sentinel -', footer)
            self.assertIn('13/11/2026 - 08:00', footer)
            self.assertIn('Classificação: Restrita | Página ', footer)

    def test_known_guids_are_resolved_and_unknown_guids_remain_distinct(self):
        expected = {
            'e45795b2-9455-11d1-aebd-0000f80367c1': 'Opções de telefone e e-mail',
            '77b5b886-944a-11d1-aebd-0000f80367c1': 'Informações pessoais',
            '4c164200-20c0-11d0-a768-00aa006e0529': 'Restrições da conta',
            '9b026da6-0d3c-465c-8bee-5199d7165cba': 'Atributos de computador sujeitos à validação do AD',
        }
        for guid, name in expected.items():
            self.assertEqual(headless.specific_name('Direito/propriedade não resolvido ['+guid.upper()+']'), name)
            self.assertEqual(headless.specific_name(guid), name)
        unknown = 'e48d0154-bca8-11d1-fa57-0000f87a57d4'
        self.assertIn(unknown, headless.specific_name('Direito/propriedade não resolvido ['+unknown+']'))
        self.assertNotEqual(headless.specific_name(unknown), 'Informações públicas')
        self.assertEqual(headless.specific_name('Propriedade customizada'), 'Propriedade customizada')

    def test_members_keep_distinct_paths_and_name_collisions(self):
        control = fixture()['Controles'][0]
        first = control['Registros'][0]
        second = dict(first, Origem='GRUPO_PRIMARIO', Caminho='Suporte > Grupo aninhado', DN='CN=OutraPessoa,DC=exemplo,DC=invalid')
        body = E.Element('{%s}body' % headless.W)
        headless.members_table(body, [first, second], control)
        text = '\n'.join(body.itertext())
        self.assertIn('Grupo primário', text)
        self.assertIn('Suporte > Grupo aninhado', text)
        self.assertIn('Localização', text)
        self.assertIn(second['DN'], text)

    def test_friendly_titles_for_all_known_control_types(self):
        expected = {'suporte-membros': 'Usuários ativos', 'delegado-membros': 'Usuários ativos',
                    'padrao-membros': 'Membros', 'bloqueio-membros': 'Membros diretos',
                    'delegado-membros-diretos': 'Membros diretos', 'suporte-vinculo': 'Vínculo',
                    'bloqueio-vinculo': 'Vínculo', 'delegado-vinculo': 'Vínculo',
                    'padrao-permissoes': 'Permissões', 'delegado-permissoes': 'Permissões',
                    'suporte-delegacoes': 'Permissões', 'acl-geral-permissoes': 'Permissões',
                    'complementar-padrao-permissoes': 'Permissões'}
        for kind, label in expected.items():
            control = {'TipoEvidencia': kind, 'Grupo': 'Grupo Exemplo', 'Titulo': 'Texto longo (Enabled=True)'}
            self.assertEqual(headless.control_title(control), label + ' - Grupo Exemplo')

    def test_permission_grouping_keeps_actions_bound_to_their_properties(self):
        rows = []
        for rights, specific in [('ExtendedRight', 'Reset Password'), ('ReadProperty, WriteProperty', 'lockoutTime'),
                                 ('ReadProperty, WriteProperty', 'pwdLastSet'), ('ReadProperty, WriteProperty', 'userAccountControl')]:
            rows.append({'Alvo': 'OU=Regional,DC=exemplo,DC=invalid', 'Principal': 'Grupo Exemplo',
                         'SIDPrincipal': 'S-1-5-21-1-2-3-1100', 'Tipo': 'Allow', 'Herdada': False,
                         'Heranca': 'Descendents', 'Aplicacao': 'user', 'Direitos': rights, 'PermissaoEspecifica': specific})
        original = copy.deepcopy(rows)
        body = E.Element('{%s}body' % headless.W)
        headless.permissions_table(body, rows, {'Grupo': 'Grupo Exemplo', 'Regional': rows[0]['Alvo']}, {})
        table = body.find('{%s}tbl' % headless.W)
        self.assertEqual(len(table.findall('{%s}tr' % headless.W)), 2)
        text = '\n'.join(body.itertext())
        for expected in ('Redefinir senha', 'Ler e alterar atributos: Bloqueio da conta',
                         'Data da última alteração de senha', 'Configurações da conta', 'Permitido', 'Usuários'):
            self.assertIn(expected, text)
        for forbidden in ('ExtendedRight', 'ReadProperty', 'WriteProperty', 'Objeto:'):
            self.assertNotIn(forbidden, text)
        self.assertEqual(text.count('Ler e alterar atributos:'), 1)
        self.assertIn('Bloqueio da conta, Data da última alteração de senha, Configurações da conta', text)
        self.assertEqual(rows, original)

    def test_grouping_does_not_merge_different_security_contexts(self):
        first = {'Alvo': 'OU=A', 'Principal': 'Grupo', 'SIDPrincipal': 'SID-1', 'Tipo': 'Allow',
                 'Herdada': False, 'Heranca': 'All', 'Aplicacao': 'user', 'TipoObjetoHerdado': 'classe-1',
                 'Direitos': 'ReadProperty'}
        for field, changed in [('Alvo', 'OU=B'), ('Principal', 'Outro'), ('SIDPrincipal', 'SID-2'),
                               ('Tipo', 'Deny'), ('Herdada', True), ('Heranca', 'None'),
                               ('Aplicacao', 'computer'), ('TipoObjetoHerdado', 'classe-2'), ('CampoNovo', 'restrição')]:
            self.assertEqual(len(headless.grouped_permissions([first, dict(first, **{field: changed})])), 2, field)

    def test_locations_replace_raw_object_paragraphs(self):
        rows = [{'Alvo': target, 'Principal': 'Enterprise Admins', 'Direitos': 'GenericAll', 'Tipo': 'Allow', 'Herdada': False}
                for target in ('DC=exemplo,DC=invalid', 'CN=Enterprise Admins,CN=Users,DC=exemplo,DC=invalid')]
        body = E.Element('{%s}body' % headless.W)
        headless.permissions_table(body, rows, {'Grupo': 'Enterprise Admins'}, {})
        text = '\n'.join(body.itertext())
        self.assertIn('Local da permissão', text)
        self.assertIn('Domínio exemplo.invalid', text)
        self.assertIn('Users / Enterprise Admins', text)
        self.assertNotIn('Objeto:', text)
        self.assertNotIn('DC=', text)

    def test_right_names_are_clear_and_unknown_rights_remain_visible(self):
        for right, expected in [('CreateChild', 'Criar objetos subordinados'), ('DeleteChild', 'Excluir objetos subordinados'),
                                ('Self', 'Alterar dados após verificações adicionais do AD'), ('WriteProperty', 'Alterar atributos'),
                                ('ExtendedRight', 'Executar operações especiais'), ('GenericRead', 'Ler dados'),
                                ('WriteDacl', 'Alterar permissões de acesso'), ('WriteOwner', 'Assumir a propriedade')]:
            self.assertIn(expected, headless.friendly_permission(right))
        self.assertIn('DireitoNovo', headless.friendly_permission('DireitoNovo'))

    def test_permissions_use_separate_paragraphs_without_splitting_explanations(self):
        row = {'Alvo': 'OU=A', 'Principal': 'Grupo', 'Tipo': 'Allow', 'Herdada': False,
               'Direitos': 'CreateChild, Self, WriteDacl', 'PermissaoEspecifica': 'cn'}
        body = E.Element('{%s}body' % headless.W)
        headless.permissions_table(body, [row], {'Grupo': 'Grupo', 'Regional': 'OU=A'}, {})
        cells = body.find('{%s}tbl' % headless.W).findall('{%s}tr' % headless.W)[1].findall('{%s}tc' % headless.W)
        paragraphs = cells[0].findall('{%s}p' % headless.W)
        self.assertEqual([''.join(p.itertext()) for p in paragraphs], [
            'Criar objetos subordinados: cn', 'Alterar dados após verificações adicionais do AD: cn',
            'Alterar permissões de acesso: cn'])
        for p in paragraphs:
            self.assertIsNotNone(p.find('{%s}pPr/{%s}keepLines' % (headless.W, headless.W)))

    def test_attribute_grouping_preserves_unrestricted_and_distinct_actions(self):
        common = {'Alvo': 'OU=A', 'Principal': 'Grupo', 'Tipo': 'Allow'}
        rows = [dict(common, Direitos=rights, PermissaoEspecifica=attribute)
                for rights, attribute in [('ReadProperty, WriteProperty', 'cn'),
                                          ('ReadProperty, WriteProperty', 'accountExpires'),
                                          ('ReadProperty', 'department'), ('ReadProperty', None),
                                          ('WriteProperty', 'Direito não resolvido [GUID]')]]
        body = E.Element('{%s}body' % headless.W)
        headless.permissions_table(body, rows, {'Grupo': 'Grupo', 'Regional': 'OU=A'}, {})
        text = '\n'.join(body.itertext())
        self.assertIn('Ler e alterar atributos: cn, accountExpires', text)
        self.assertIn('Ler atributos: department', text)
        self.assertIn('\nLer atributos\n', text)
        self.assertIn('Alterar atributos: Direito não resolvido [GUID]', text)
        self.assertNotIn('Ler e alterar atributos: department', text)


if __name__ == '__main__':
    unittest.main()
