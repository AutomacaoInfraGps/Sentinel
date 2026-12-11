"""Layout aprovado, aplicado depois de preencher os slots dos modelos."""
import copy
import importlib.util
from datetime import datetime
from pathlib import Path
import re
from lxml import etree as E

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
NS = {'w': W, 'a': 'http://schemas.openxmlformats.org/drawingml/2006/main',
      'wp': 'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing'}
WIDTH = 10206
MISSING = 'Não registrado nesta coleta'
_spec = importlib.util.spec_from_file_location('review_brand', Path(__file__).resolve().parents[1] / 'ad_v2/Gerar-RevisaoAD.py')
_brand = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_brand)
BRAND_PATH = _brand.BRAND_PATH


def element(parent, tag, **attributes):
    return E.SubElement(parent, '{'+W+'}'+tag, {'{'+W+'}'+key:str(value) for key,value in attributes.items()})


def clean(value):
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', str(value or MISSING))[:300]


def date_text(value, with_time=True):
    try:
        return datetime.fromisoformat(str(value).replace('Z','+00:00')).strftime('%d/%m/%Y - %H:%M' if with_time else '%d/%m/%Y')
    except (TypeError,ValueError):
        return MISSING


def paragraph(parent, text='', size=22, color='202020', bold=False, level=None, after=100):
    p = element(parent,'p')
    props = element(p,'pPr')
    element(props,'keepNext',val=1 if level is not None else 0)
    element(props,'pageBreakBefore',val=0)
    element(props,'spacing',before=0,after=after,line=240,lineRule='auto')
    if level is not None:
        element(props,'outlineLvl',val=level)
    run = element(p,'r')
    style = element(run,'rPr')
    element(style,'rFonts',ascii='Arial',hAnsi='Arial')
    element(style,'sz',val=size)
    element(style,'color',val=color)
    element(style,'lang',val='pt-BR')
    element(style,'b',val=1 if bold else 0)
    element(run,'t').text = clean(text) if text else ''
    return p


def title(parent,text,level=0):
    return paragraph(parent,text,size=30 if level==0 else 25,color='064B63',bold=True,level=level)


def table(parent,widths):
    tbl = element(parent,'tbl')
    props = element(tbl,'tblPr')
    element(props,'tblW',w=WIDTH,type='dxa')
    borders = element(props,'tblBorders')
    for edge in ('top','left','bottom','right','insideH','insideV'):
        element(borders,edge,val='nil')
    element(props,'tblLayout',type='fixed')
    margins = element(props,'tblCellMar')
    for edge in ('top','left','bottom','right'):
        element(margins,edge,w=0,type='dxa')
    grid = element(tbl,'tblGrid')
    for width in widths:
        element(grid,'gridCol',w=width)
    return tbl


def metadata_row(tbl,fields,widths):
    row = element(tbl,'tr')
    element(element(row,'trPr'),'cantSplit')
    for (label,value),width in zip(fields,widths):
        cell = element(row,'tc')
        props = element(cell,'tcPr')
        element(props,'tcW',w=width,type='dxa')
        element(element(props,'tcBorders'),'bottom',val='single',sz=4,color='DFE5E8')
        margins = element(props,'tcMar')
        for edge,amount in [('top',180),('bottom',180),('left',0),('right',220)]:
            element(margins,edge,w=amount,type='dxa')
        paragraph(cell,label,size=18,color='59666E',after=80)
        paragraph(cell,clean(value),after=0)


def separator(parent):
    spacing = paragraph(parent,size=2,after=0).find('w:pPr/w:spacing',NS)
    spacing.set('{'+W+'}line','1')
    spacing.set('{'+W+'}lineRule','exact')


def opening(body,system,metadata,scope):
    block = element(body,'sdt')
    element(element(block,'sdtPr'),'tag',val='SentinelReviewCover')
    content = element(block,'sdtContent')
    outer = table(content,[WIDTH])
    row = element(outer,'tr')
    element(element(row,'trPr'),'cantSplit')
    cell = element(row,'tc')
    element(element(cell,'tcPr'),'tcW',w=WIDTH,type='dxa')
    temporary = _brand.E.Element('{'+W+'}body')
    brand = E.fromstring(_brand.xml(_brand.logo_paragraph(temporary)))
    cell.append(brand)
    props = brand.find('w:pPr',NS)
    element(element(props,'pBdr'),'bottom',val='single',sz=8,space=12,color='064B63')
    paragraph(cell,'Revisão de acessos',size=46,bold=True,after=300)
    paragraph(cell,'Dados da coleta',size=24,color='064B63',bold=True,after=100)
    widths = [5100,2600,2506]
    metadata_row(table(cell,widths), [('Responsável pela elaboração',metadata.get('responsavel')),
        ('Data de elaboração',datetime.now().astimezone().strftime('%d/%m/%Y')),('Classificação','Restrita')],widths)
    separator(cell)
    tbl = table(cell,[WIDTH//2,WIDTH//2])
    for fields in [[('Sistema',system),('Ambiente',metadata.get('ambiente'))],
        [('Servidor coletor',metadata.get('coletor')),('Objeto da revisão',scope)],
        [('Início da coleta',date_text(metadata.get('inicio'))),('Fim da coleta',date_text(metadata.get('fim')))]]:
        metadata_row(tbl,fields,[WIDTH//2,WIDTH//2])
    separator(cell)
    separator(body)


def add_image(body,source):
    image = paragraph(body)
    image.remove(image.find('w:r',NS))
    element(image.find('w:pPr',NS),'jc',val='center')
    for run in source.findall('w:r',NS):
        if run.find('w:drawing',NS) is not None or run.find('w:pict',NS) is not None:
            image.append(copy.deepcopy(run))
    extent = image.find('.//wp:extent',NS)
    if extent is not None:
        width,height = int(extent.get('cx')),int(extent.get('cy'))
        scale = min(WIDTH*635/width,4.4*914400/height)
        for size in image.findall('.//wp:extent',NS)+image.findall('.//a:xfrm/a:ext',NS):
            size.set('cx',str(round(width*scale)))
            size.set('cy',str(round(height*scale)))


def normalize_review_layout(document,system,*,report,relationships,metadata=None):
    body = document.find('w:body',NS)
    if body is None:
        raise ValueError('Documento sem corpo')
    images = [p for p in body.findall('w:p',NS) if p.find('.//a:blip',NS) is not None]
    section = body.find('w:sectPr',NS)
    names = [''.join(p.itertext()).strip() for p in body.findall('w:p',NS)]
    regional_names = [m.group(1) for value in names if (m:=re.match(r'^\d+\s+(.+)',value))]
    if any(''.join(p.itertext()).strip()=='1 FortiManager' for p in body.xpath('w:p[w:pPr/w:outlineLvl]',namespaces=NS)):
        regional_names = [m.group(1) for value in names if (m:=re.match(r'^3\.\d+\s+(.+)',value))]
    targets = {r.get('Id'):r.get('Target','') for r in relationships}
    if report=='linux':
        sections = []
        for number,prefix,name in [(1,'p005','Zabbix'),(2,'p023','Grafana')]:
            captures = [p for p in images if any(prefix in targets.get(b.get('{'+R+'}embed'),'') or
                (prefix=='p023' and 'p024' in targets.get(b.get('{'+R+'}embed'),'')) for b in p.findall('.//a:blip',NS))]
            sections.append((f'{number} {name}',[(f'{number}.1 Contas e perfis de acesso',captures)]))
        scope = 'Contas e perfis de acesso'
    elif report=='admanager':
        if len(images)!=2:
            raise ValueError('ADManager requer as duas evidências de configuração e acesso.')
        sections = [('1 ADManager Plus',[('1.1 Conexão com o Active Directory',images[:1]),('1.2 Acesso ao painel administrativo',images[1:])])]
        scope = 'Conexão com o AD e acesso ao painel'
    elif report=='firewalls':
        if len(images)!=3+len(regional_names):
            raise ValueError('Evidências e títulos de dispositivos incompatíveis.')
        sections = [('1 FortiManager',[('1.1 Dispositivos gerenciados',images[:1]),('1.2 Contas administrativas',images[1:2])]),
            ('2 FortiAnalyzer',[('2.1 Contas administrativas',images[2:3])])]
        if regional_names:
            sections.append(('3 Firewalls por regional',[(f'3.{i} {name}',[p]) for i,(name,p) in enumerate(zip(regional_names,images[3:]),1)]))
        scope = 'Acessos administrativos'
    else:
        raise ValueError('Tipo de relatório inválido.')
    assigned = [p for _,topics in sections for _,captures in topics for p in captures]
    if len(assigned)!=len(images) or any(not captures for _,topics in sections for _,captures in topics):
        raise ValueError('Evidência ausente ou não associada a uma seção.')
    for child in list(body):
        body.remove(child)
    opening(body,system,metadata or {},scope)
    logo_id = next((item.get('Id') for item in relationships if item.get('Target')=='media/grupo-gps.png'), None)
    if logo_id is None:
        logo_id = 'rIdBrandLogo'
        used = {item.get('Id') for item in relationships}
        while logo_id in used:
            logo_id += '_'
        E.SubElement(relationships, '{http://schemas.openxmlformats.org/package/2006/relationships}Relationship',
                     Id=logo_id, Type=R+'/image', Target='media/grupo-gps.png')
    body.find('.//a:blip', NS).set('{'+R+'}embed', logo_id)
    paragraph(body,'Tipos de permissão',size=22,color='064B63',bold=True,after=60)
    permission_types = {
        'linux': [
            'Zabbix — User: consulta recursos autorizados. Admin: administra recursos autorizados. Super admin: administração ampla.',
            'Grafana — Viewer: consulta painéis. Editor: cria e edita painéis. Admin: administra a organização, não necessariamente o servidor Grafana.',
        ],
        'admanager': [
            'Administrador: administra a aplicação e suas delegações. Técnico delegado: executa as tarefas e os escopos atribuídos.',
        ],
        'firewalls': [
            'Perfis administrativos: permitem consultar ou alterar configurações conforme os privilégios concedidos. Perfis de leitura: permitem somente consultas no escopo autorizado.',
        ],
    }
    for description in permission_types[report]:
        paragraph(body,description,size=18,after=60)
    paragraph(body,'O acesso efetivo depende das configurações e do escopo atribuídos. O nome de um perfil personalizado não comprova seus privilégios.',size=18,color='59666E',after=140)
    for heading,topics in sections:
        title(body,heading)
        if report=='admanager':
            paragraph(body,'Revisão da configuração de conexão com o Active Directory e dos acessos ao painel administrativo.')
        for label,captures in topics:
            title(body,label,level=1)
            for capture in captures:
                add_image(body,capture)
    if section is None:
        section = E.Element('{'+W+'}sectPr')
    for reference in list(section.findall('w:headerReference',NS)):
        section.remove(reference)
    for tag,attrs in [('pgSz',dict(w=11906,h=16838,orient='portrait')),
        ('pgMar',dict(top=900,bottom=800,left=850,right=850,header=250,footer=300,gutter=0))]:
        child = section.find('w:'+tag,NS)
        if child is None:
            child = element(section,tag)
        for key,value in attrs.items():
            child.set('{'+W+'}'+key,str(value))
    body.append(section)
