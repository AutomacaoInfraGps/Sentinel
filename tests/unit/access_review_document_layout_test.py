"""Verifica o padrao aprovado sem Office nem dados corporativos."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile
from lxml import etree as E

SRC = Path(__file__).resolve().parents[2] / 'services/access_review_v1/automation/src'
sys.path.insert(0,str(SRC))
from document_layout import NS, W, R, normalize_review_layout
from document_metadata import collection_metadata
from document_footer import add_generation_footer
from document_layout import BRAND_PATH


def fixture(report):
    root = E.fromstring(f'<w:document xmlns:w="{W}" xmlns:a="{NS["a"]}" xmlns:wp="{NS["wp"]}"><w:body/></w:document>')
    body = root.find('w:body',NS)
    E.SubElement(E.SubElement(E.SubElement(body,'{'+W+'}p'),'{'+W+'}r'),'{'+W+'}t').text='Texto antigo redundante'
    relationships = E.Element('Relationships')
    names = ['p005_1_capture1','p005_1_capture2','p023_1_capture1','p023_1_capture2','p023_1_capture3'] if report=='linux' else ['p003_1','p005_1'] if report=='admanager' else ['p005_1','p008_1','p014_1','p017_1']
    for i,name in enumerate(names):
        if report=='firewalls' and i==3:
            E.SubElement(E.SubElement(E.SubElement(body,'{'+W+'}p'),'{'+W+'}r'),'{'+W+'}t').text='1 DEVICE_TESTE'
            E.SubElement(E.SubElement(E.SubElement(body,'{'+W+'}p'),'{'+W+'}r'),'{'+W+'}t').text='Usuários e permissões identificados: conta_teste (super_admin).'
        p = E.SubElement(body,'{'+W+'}p')
        drawing = E.SubElement(E.SubElement(p,'{'+W+'}r'),'{'+W+'}drawing')
        E.SubElement(drawing,'{'+NS['wp']+'}extent',cx='6000000',cy='3300000')
        E.SubElement(drawing,'{'+NS['a']+'}blip',{'{'+R+'}embed':f'rId{i}'})
        E.SubElement(relationships,'Relationship',Id=f'rId{i}',Target=f'media/auditoria_{name}.png')
    E.SubElement(body,'{'+W+'}sectPr')
    return root,relationships,len(names)


class ReviewLayoutTest(unittest.TestCase):
    def test_logo_is_embedded_in_each_document_with_original_proportions(self):
        import struct
        width, height = struct.unpack('>II', BRAND_PATH.read_bytes()[16:24])
        for report in ('linux', 'admanager', 'firewalls'):
            root, rels, _ = fixture(report)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'review.docx'
                with ZipFile(path, 'w') as package:
                    package.writestr('word/document.xml', E.tostring(root))
                    package.writestr('word/_rels/document.xml.rels', E.tostring(rels))
                    package.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
                add_generation_footer(path, system=report, report=report)
                add_generation_footer(path, system=report, report=report)
                with ZipFile(path) as package:
                    self.assertEqual(package.read('word/media/grupo-gps.png'), BRAND_PATH.read_bytes())
                    doc = E.fromstring(package.read('word/document.xml'))
                    extent = doc.find('.//wp:extent', NS)
                    self.assertAlmostEqual(int(extent.get('cx')) / int(extent.get('cy')), width / height, places=4)
                    types = E.fromstring(package.read('[Content_Types].xml'))
                    self.assertEqual(sum(item.get('Extension')=='png' for item in types), 1)

    def test_approved_structure_preserves_all_images_and_is_idempotent(self):
        metadata = {'responsavel':'TESTE\\operador','coletor':'COLETOR-TESTE','ambiente':'TESTE.invalid',
                    'inicio':'2026-11-12T09:00:00-03:00','fim':'2026-11-12T09:10:00-03:00'}
        for report,system,count in [('linux','Zabbix e Grafana',4),('admanager','ADManager Plus',3),('firewalls','FortiManager e FortiAnalyzer',7)]:
            with self.subTest(report=report):
                root,rels,images = fixture(report)
                original_ids=[b.get('{'+R+'}embed') for b in root.findall('.//a:blip',NS)]
                for _ in range(2):
                    normalize_review_layout(root,system,report=report,relationships=rels,metadata=metadata)
                text = ''.join(root.itertext())
                for value in (system,'Revisão de acessos','Dados da coleta','Restrita','TESTE\\operador','COLETOR-TESTE','12/11/2026 - 09:10'):
                    self.assertIn(value,text)
                self.assertNotIn('Texto antigo redundante',text)
                self.assertNotIn('conta_teste',text)
                self.assertEqual(text.count('Tipos de permissão'),1)
                self.assertIn('O acesso efetivo depende das configurações',text)
                self.assertEqual(len(root.findall('.//a:blip',NS)),images+1)
                self.assertEqual([b.get('{'+R+'}embed') for b in root.findall('.//a:blip',NS)][1:],original_ids)
                logo_id = root.find('.//a:blip',NS).get('{'+R+'}embed')
                self.assertEqual(next(r.get('Target') for r in rels if r.get('Id')==logo_id), 'media/grupo-gps.png')
                self.assertEqual(sum(r.get('Target')=='media/grupo-gps.png' for r in rels), 1)
                self.assertEqual(len(root.findall('.//w:outlineLvl',NS)),count)
                self.assertEqual(root.findall('.//w:hyperlink',NS),[])
                self.assertEqual(len(root.findall('w:body/w:sdt',NS)),1)
                self.assertEqual(root.findall('w:body/w:tbl',NS),[])
                self.assertTrue(all(p.get('{'+W+'}val')=='0' for p in root.findall('.//w:pageBreakBefore',NS)))

    def test_unknown_old_metadata_is_not_invented(self):
        root,rels,_ = fixture('admanager')
        normalize_review_layout(root,'ADManager Plus',report='admanager',relationships=rels,metadata={'inicio':'invalid'})
        self.assertIn('Não registrado nesta coleta',''.join(root.itertext()))
        self.assertNotIn('GPS - Sentinel',''.join(root.itertext()))

    def test_unassigned_image_fails_without_discarding_evidence(self):
        root,rels,_ = fixture('linux')
        rels[0].set('Target','media/desconhecida.png')
        original = E.tostring(root)
        with self.assertRaises(ValueError):
            normalize_review_layout(root,'Linux',report='linux',relationships=rels)
        self.assertEqual(E.tostring(root),original)

    @patch('document_metadata.sys.platform','linux')
    @patch('document_metadata.getpass.getuser',return_value='coletor-teste')
    @patch('document_metadata.socket.gethostname',return_value='HOST-TESTE')
    def test_collection_metadata_contains_no_credentials(self,*_):
        metadata = collection_metadata()
        self.assertEqual(metadata['responsavel'],'coletor-teste')
        self.assertEqual(metadata['coletor'],'HOST-TESTE')
        self.assertEqual(set(metadata),{'responsavel','solicitante','acionamento','coletor','ambiente','inicio'})
        self.assertIsNone(metadata['solicitante'])
        self.assertEqual(metadata['acionamento'],'manual')


if __name__=='__main__':
    unittest.main()
