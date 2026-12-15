import copy
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'services/access_review_v1/automation/src'))
with patch.dict(os.environ, {'SENTINEL_ACCESS_REVIEW_HOME':tempfile.gettempdir()}):
    import discover_ad_regions as discovery
    import render_servidores_windows_template as renderer


def fixture():
    base='OU=Regionais,DC=example,DC=invalid'
    support='GGS_Suporte_Compartilhado'
    block='GGS_Bloqueio_OU_Estado'
    ous=[]
    def add(name,parent,groups=()):
        dn=f'OU={name},{parent}'
        rules=[{'Principal':'EXAMPLE\\'+g,'Tipo':kind,'Herdada':False} for g,kind in groups]
        ous.append({'Nome':name,'DN':dn,'Regras':rules})
        return dn
    ous.append({'Nome':'Regionais','DN':base,'Regras':[{'Principal':'EXAMPLE\\GGS_Suporte_Corporativo','Tipo':'Allow','Herdada':False}]})
    state=add('Estado',base,[(support,'Allow'),(block,'Deny')])
    for name in ('Filial A','Filial B'):
        dn=add(name,state, [('GGS_Suporte_A','Allow'),('GGS_Suporte_B','Allow')] if name=='Filial A' else [])
        for child in ('Computadores','Grupos','Departamentos','Computador_Monitoramento'):
            add(child,dn)
    add('Campseg',state,[(support,'Allow'),('GGS_Bloqueio_OU_Campseg','Deny')])
    add('Sao_Paulo_Matriz',state,[('GGS_Bloqueio_OU_Matriz','Deny')])
    add('Demitidos',base,[('GGS_Bloqueio_OU_Demitidos','Deny')])
    groups=[support,block,'GGS_Suporte_Corporativo','GGS_Suporte_A','GGS_Suporte_B',
            'GGS_Bloqueio_OU_Campseg','GGS_Bloqueio_OU_Matriz','GGS_Bloqueio_OU_Demitidos','Domain Admins']
    return {'OuRegionais':base,'OUs':ous,'Grupos':[{'Nome':g} for g in groups],'Falhas':[]}


def make_model(path):
    W,A,WP,R=renderer.W,renderer.A,renderer.WP,renderer.R
    doc=ET.Element(f'{{{W}}}document');body=ET.SubElement(doc,f'{{{W}}}body')
    def paragraph(value='',heading=False,image=False):
        p=ET.SubElement(body,f'{{{W}}}p')
        if heading:
            pr=ET.SubElement(p,f'{{{W}}}pPr');ET.SubElement(pr,f'{{{W}}}pStyle',{f'{{{W}}}val':'Ttulo2'})
        r=ET.SubElement(p,f'{{{W}}}r');ET.SubElement(r,f'{{{W}}}t').text=value
        if image:
            drawing=ET.SubElement(r,f'{{{W}}}drawing')
            ET.SubElement(drawing,f'{{{A}}}blip',{f'{{{R}}}embed':'rId1'})
            ET.SubElement(drawing,f'{{{WP}}}extent',{'cx':'1','cy':'1'})
        return p
    for i in range(65):paragraph(f'Inicial {i}',image=i in (7,8,12))
    paragraph('OU Base.',True)
    paragraph('GGS_Suporte_Base: Grupo com acesso à OU Base.')
    for i in range(3):paragraph('Texto explicativo de suporte' if i else '',image=True)
    paragraph('GGS_Bloqueio_OU_Base: Bloqueio da OU Base.')
    paragraph(image=True);paragraph('Membros Ativos: Definidos para manter o controle de segurança.');paragraph(image=True)
    paragraph('OU Sao_Paulo_Matriz.',True)
    for i in range(7):paragraph('Texto especial Matriz',image=True)
    ET.SubElement(body,f'{{{W}}}sectPr')
    with zipfile.ZipFile(path,'w') as z:
        z.writestr('[Content_Types].xml', '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        z.writestr('word/document.xml',ET.tostring(doc))
        z.writestr('word/_rels/document.xml.rels',f'<Relationships xmlns="{renderer.REL}"><Relationship Id="rId1" Type="{renderer.IMAGE_REL}" Target="media/old.png"/></Relationships>')
        z.writestr('word/media/old.png',b'old')


class DiscoveryTests(unittest.TestCase):
    def test_only_standardized_block_prefix_is_classified(self):
        rules={'Regras':[
            {'Principal':'EXAMPLE\\GGS_Bloqueio_OU_Filial','Tipo':'Deny','Herdada':False},
            {'Principal':'EXAMPLE\\GGS_Bloqueio_Filial','Tipo':'Deny','Herdada':False},
        ]}
        self.assertEqual(discovery.principals(rules, 'ggs_bloqueio_ou_', 'Deny'),
                         ['GGS_Bloqueio_OU_Filial'])

    def test_structure_exceptions_and_technical_exclusion(self):
        regions,containers=discovery.discover(fixture())
        self.assertEqual({r['nome'] for r in regions},{'Filial A','Filial B','Campseg','Sao_Paulo_Matriz'})
        self.assertEqual(len(containers),1)
        self.assertEqual(len(next(r for r in regions if r['nome']=='Filial A')['suporte']),2)

    def test_ancestor_source_is_not_claimed_as_inherited(self):
        regions,_=discovery.discover(fixture())
        region=next(r for r in regions if r['nome']=='Filial B')
        self.assertNotEqual(region['dn'],region['bloqueio'][0]['ou'])
        self.assertTrue(region['bloqueio'][0]['ou'].startswith('OU=Estado,'))

    def test_incomplete_collection_rejected(self):
        data=fixture();data['Falhas']=['erro de leitura']
        with self.assertRaises(ValueError):discovery.discover(data)

    def test_missing_group_details_rejected(self):
        data=fixture();data['Grupos']=[g for g in data['Grupos'] if g['Nome']!='GGS_Suporte_A']
        with self.assertRaises(ValueError):discovery.discover(data)

    @patch.dict(os.environ, {'SENTINEL_ACCESS_REVIEW_HOME':tempfile.gettempdir()})
    def test_model_tasks_and_stable_signature(self):
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder);model=home/'original.docx';make_model(model);original=model.read_bytes()
            inv=discovery.prepare(model,fixture(),home)
            again=discovery.prepare(model,fixture(),home)
            self.assertEqual(original,model.read_bytes())
            self.assertEqual(inv['assinatura_descoberta'],again['assinatura_descoberta'])
            self.assertEqual(inv['regionais_descobertas'],4)
            self.assertEqual(len(inv['secoes']),5)
            slots=[slot for section in inv['secoes'] for task in section['tarefas'] for slot in task['slots']]
            self.assertEqual(len(slots),len(set(slots)))
            self.assertEqual(sum(s['tipo']=='agrupador' for s in inv['secoes']),1)
            self.assertEqual(sum(len(t['slots']) for s in inv['secoes'] if s['tipo']=='matriz' for t in s['tarefas']),7)
            from PIL import Image
            evidence=home/'dados/evidencias/ServidoresWindows';evidence.mkdir(parents=True)
            for item in inv['slots']:Image.new('RGB',(1000,700),'white').save(evidence/(item['slot']+'.png'))
            with patch.object(renderer,'ROOT',home):
                result=renderer.render(Path(inv['modelo_gerado']),home/'dados/execucoes/Inventario-Evidencias-ServidoresWindows.json',home/'simulado.docx')
            self.assertEqual(result['captured_slots'],inv['total_slots'])
            with zipfile.ZipFile(home/'simulado.docx') as z:
                self.assertIsNone(z.testzip())
                xml=ET.fromstring(z.read('word/document.xml'))
                self.assertEqual(len(xml.findall('.//a:blip',renderer.NS)),inv['total_slots'])
                self.assertNotIn('word/media/old.png',z.namelist())


    def test_dispatches_support_and_parent_block_to_correct_ou(self):
        import ast
        from unittest.mock import Mock
        path=ROOT/'services/access_review_v1/automation/src/dynamic_ad_capture.py'
        parsed=ast.parse(path.read_text(encoding='utf-8'))
        fn=next(n for n in parsed.body if isinstance(n,ast.FunctionDef))
        bot=Mock()
        bot.resolve_ad_group.side_effect=lambda name, groups:name
        scope={'bot':bot}
        exec(compile(ast.Module(body=[fn],type_ignores=[]),'<dispatch>', 'exec'),scope)
        region={'secao':'OU Filial','tarefas':[
            {'tipo':'suporte','grupo':'GGS_Suporte_A','ou':'OU=Filial,DC=example','slots':['a','b','c']},
            {'tipo':'bloqueio','grupo':'GGS_Bloqueio_OU_Estado','ou':'OU=Estado,DC=example','slots':['d','e']} ]}
        inventory={'slots':[{'slot':x,'secao':'OU Filial'} for x in 'abcde']}
        scope['capture_dynamic'](123,region,inventory,{'Grupos':[]})
        calls=bot.capture_region.call_args_list
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0].kwargs,{'include_deny':False})
        self.assertEqual(calls[1].kwargs,{'include_support':False})
        self.assertEqual(calls[1].args[1]['ou_atual'],['OU=Estado,DC=example'])
        self.assertEqual([s['slot'] for s in calls[1].args[2][3:]],['d','e'])

    def test_duplicate_aces_do_not_duplicate_region_or_groups(self):
        data=fixture()
        ou=next(o for o in data['OUs'] if o['Nome']=='Filial A')
        ou['Regras']+=copy.deepcopy(ou['Regras'])
        regions,_=discovery.discover(data)
        self.assertEqual(len(regions),4)
        self.assertEqual(len(next(r for r in regions if r['nome']=='Filial A')['suporte']),2)


    @patch.dict(os.environ, {'SENTINEL_ACCESS_REVIEW_HOME':tempfile.gettempdir()})
    def test_servers_added_without_changing_regional_count(self):
        data=fixture()
        data['ServidoresDominio']={'Servidores':[{'Nome':'SRV-TESTE'}],
            'Containers':[{'DN':'OU=Servidores,OU=Galaxia,DC=example,DC=invalid','Nome':'Servidores',
                'Caminho':'example.invalid/Galaxia/Servidores','Servidores':['SRV-TESTE'],'PastaServidores':True}]}
        data['ServidoresDominio']['Containers'].append({'DN':'OU=Computadores,OU=Motus,'+data['OuRegionais'],
            'Nome':'Computadores','Caminho':'example.invalid/Regionais/Motus/Computadores',
            'Servidores':['NAO-COLETAR'],'PastaServidores':False})
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder);model=home/'model.docx';make_model(model)
            inv=discovery.prepare(model,data,home)
            self.assertEqual(inv['regionais_descobertas'],4)
            self.assertEqual(inv['servidores_total'],1)
            self.assertEqual(inv['containers_servidores'],1)
            server=next(r for r in inv['secoes'] if r['tipo']=='servidores')
            self.assertEqual(server['tarefas'][0]['servidores'],['SRV-TESTE'])
            self.assertEqual(len(server['tarefas'][0]['slots']),1)
            self.assertNotEqual(inv['assinatura_descoberta'],discovery.prepare(model,fixture(),home)['assinatura_descoberta'])


if __name__=='__main__':unittest.main()
