"""Descobre filiais pelo AD e prepara o modelo sem modificar o original."""
import copy
import csv
import hashlib
import json
import re
import unicodedata
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from render_servidores_windows_template import NS, W, namespace_map, serialize_xml, replace_paragraph_text

TECHNICAL = {'computadores', 'departamentos', 'grupos', 'servidores', 'demitidos', 'block_rev_acesso'}
REQUIRED = {'computadores', 'grupos', 'departamentos'}


def canonical(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', value.casefold()) if not unicodedata.combining(c)).replace(' ', '_')


def parent_dn(dn):
    parts = re.split(r'(?<!\\),', dn, maxsplit=1)
    return parts[1] if len(parts) > 1 else ''


def principals(ou, prefix, kind):
    return sorted({r['Principal'].split('\\')[-1] for r in ou.get('Regras', [])
                   if not r.get('Herdada') and r.get('Tipo') == kind
                   and r['Principal'].split('\\')[-1].casefold().startswith(prefix)})


def discover(collection):
    if collection.get('Falhas'):
        raise ValueError('Coleta do AD contém falhas; descoberta não pode ser considerada completa.')
    ous = {o['DN'].casefold(): o for o in collection['OUs']}
    base = collection['OuRegionais'].casefold()
    children = {}
    for key, ou in ous.items():
        children.setdefault(parent_dn(key), set()).add(canonical(ou['Nome']))
    candidates = {}
    for key, ou in ous.items():
        if key == base or not key.endswith(',' + base):
            continue
        if canonical(ou['Nome']) in TECHNICAL or any(
            canonical(part.removeprefix('ou=')) == 'departamentos' for part in re.split(r'(?<!\\),', key)):
            continue
        structural = REQUIRED <= children.get(key, set())
        if structural or principals(ou, 'ggs_bloqueio_ou_', 'Deny'):
            candidates[key] = dict(ou, estrutural=structural)
    containers = {key for key in candidates if any(k.endswith(',' + key) for k in candidates)}

    def nearest(ou, prefix, kind, corporate=False):
        key = ou['DN'].casefold()
        while key in ous:
            source = ous[key]
            groups = principals(source, prefix, kind)
            if not corporate:
                groups = [g for g in groups if g.casefold() != 'ggs_suporte_corporativo']
            if groups:
                return [{'grupo': g, 'ou': source['DN']} for g in groups]
            key = parent_dn(key)
        return []

    found = []
    known = {g['Nome'].casefold() for g in collection['Grupos']}
    for key, ou in sorted(candidates.items()):
        if key in containers:
            continue
        support = nearest(ou, 'ggs_suporte_', 'Allow') or nearest(ou, 'ggs_suporte_', 'Allow', True)
        deny = nearest(ou, 'ggs_bloqueio_ou_', 'Deny')
        if not support or not deny:
            raise ValueError(f"OU sem associação de suporte/bloqueio confirmada: {ou['DN']}")
        if any(x['grupo'].casefold() not in known for x in support + deny):
            raise ValueError('Grupo associado sem detalhes na coleta do AD.')
        found.append({'dn': ou['DN'], 'nome': ou['Nome'], 'suporte': support, 'bloqueio': deny,
                      'matriz': canonical(ou['Nome']) == 'sao_paulo_matriz', 'estrutural': ou['estrutural']})
    if not found or sum(r['matriz'] for r in found) != 1:
        raise ValueError('Descoberta vazia ou seção especial de São Paulo Matriz não identificada de forma única.')
    return found, [candidates[k]['DN'] for k in sorted(containers)]


def text(node):
    return ''.join(t.text or '' for t in node.findall('.//w:t', NS))


def title(node):
    style = node.find('w:pPr/w:pStyle', NS)
    return style is not None and style.get(f'{{{W}}}val') == 'Ttulo2' and text(node).startswith('OU ')


def prepare(model, collection, home):
    regions, containers = discover(collection)
    with zipfile.ZipFile(model) as archive:
        entries = {n: archive.read(n) for n in archive.namelist()}
    namespaces = namespace_map(entries['word/document.xml'])
    doc = ET.fromstring(entries['word/document.xml'])
    body = doc.find('w:body', NS)
    nodes = list(body)
    starts = [i for i,n in enumerate(nodes) if title(n)]
    if not starts:
        raise ValueError('Modelo sem seções regionais.')
    blocks = [nodes[start:(starts[i+1] if i+1 < len(starts) else len(nodes))]
              for i,start in enumerate(starts)]
    blocks = [[n for n in block if n.tag != f'{{{W}}}sectPr'] for block in blocks]
    count_images = lambda block: sum(len(n.findall('.//a:blip', NS)) for n in block)
    standard = next((b for b in blocks if count_images(b) == 5), None)
    matrix = next((b for b in blocks if count_images(b) == 7 and 'Matriz' in text(b[0])), None)
    if standard is None or matrix is None:
        raise ValueError('Modelo sem blocos padrão e Matriz válidos.')
    image_positions = [i for i,n in enumerate(standard) if n.findall('.//a:blip', NS)]
    split = image_positions[2] + 1
    support_base, deny_base = standard[:split], standard[split:]
    source_support = re.search(r'GGS_Suporte_[\w&.-]+', ' '.join(map(text, support_base))).group()
    source_deny = re.search(r'GGS_Bloqueio_[\w&.-]+', ' '.join(map(text, deny_base))).group()
    source_ou = text(standard[0]).rstrip('.').split(' / OU ')[-1].removeprefix('OU ')
    # Preserva a grafia editorial das regionais já presentes no modelo.
    old_titles = {}
    for b in blocks:
        leaf = text(b[0]).rstrip('.').split(' / OU ')[-1].removeprefix('OU ')
        key = 'curitiba' if canonical(leaf) == 'parana' else canonical(leaf)
        old_titles[key] = text(b[0]).rstrip('.')
    def heading(region):
        if canonical(region['nome']) in old_titles and sum(canonical(r['nome'])==canonical(region['nome']) for r in regions)==1:
            return old_titles[canonical(region['nome'])]
        path = region['dn'][:-(len(collection['OuRegionais'])+1)]
        return ' / '.join('OU '+p[3:] for p in reversed(re.split(r'(?<!\\),', path)))

    for n in nodes[starts[0]:]:
        body.remove(n)
    definitions = []
    def clone(block, replacements):
        result = copy.deepcopy(block)
        for n in result:
            value = text(n)
            for old,new in replacements:
                value = value.replace(old,new)
            if value != text(n):
                replace_paragraph_text(n, value)
            for parent in n.iter():
                for child in list(parent):
                    if child.tag in (f'{{{W}}}bookmarkStart', f'{{{W}}}bookmarkEnd'):
                        parent.remove(child)
        return result

    grouping = []
    by_dn = {o['DN'].casefold():o for o in collection['OUs']}
    for dn in containers:
        ou = by_dn[dn.casefold()]
        deny = principals(ou, 'ggs_bloqueio_ou_', 'Deny')
        if deny:
            grouping.append({'dn':dn,'nome':ou['Nome'],'suporte':[],
                             'bloqueio':[{'grupo':g,'ou':dn} for g in deny],
                             'matriz':False,'agrupador':True})
    for region in sorted(regions + grouping, key=lambda r: (r.get('agrupador',False),r['matriz'], r['dn'].casefold())):
        label = heading(region)
        if region.get('agrupador'):
            label += ' — Permissões do agrupador'
        tasks = []
        if region['matriz']:
            if len(region['bloqueio']) != 1:
                raise ValueError('Matriz exige revisão: mais de um bloqueio associado.')
            block = clone(matrix, [(text(matrix[0]).rstrip('.'), label)])
            tasks = [{'tipo':'matriz','ou':region['dn'],'grupo':'GGS_Suporte_Corporativo',
                      'bloqueio':region['bloqueio'][0]['grupo'],'quantidade':7}]
        else:
            block = []
            if region.get('agrupador'):
                block = clone(standard[:1], [(text(standard[0]).rstrip('.'),label)])
            for index, group in enumerate(region['suporte']):
                support_ou_name = re.split(r'(?<!\\),',group['ou'])[0][3:]
                part = clone(support_base, [(source_support,group['grupo']), ('OU '+source_ou, 'OU '+support_ou_name)])
                if index:
                    part = [n for n in part if not title(n)]
                else:
                    replace_paragraph_text(part[0], label+'.')
                block.extend(part)
                tasks.append({'tipo':'suporte','grupo':group['grupo'],'ou':group['ou'],
                              'origem_delegacao':group['ou'],'quantidade':3})
            for group in region['bloqueio']:
                source_name = re.split(r'(?<!\\),',group['ou'])[0][3:]
                part = clone(deny_base, [(source_deny,group['grupo']), ('OU '+source_ou, 'OU '+source_name)])
                if group['ou'].casefold() != region['dn'].casefold():
                    note = copy.deepcopy(support_base[1])
                    replace_paragraph_text(note, f"Bloqueio registrado na OU agrupadora {source_name}. A evidência abaixo corresponde a essa OU; não representa uma regra herdada na filial.")
                    block.append(note)
                block.extend(part)
                tasks.append({'tipo':'bloqueio','grupo':group['grupo'],'ou':group['ou'],'quantidade':2})
        for node in block:
            body.append(node)
        definitions.append(dict(region, secao=label, tarefas=tasks))
    server_data = collection.get('ServidoresDominio') or {}
    seen_containers = set()
    server_count = 0
    domain_dn = collection['OuRegionais'].split(',',1)[1]
    server_roots = ['OU=Domain Controllers,'+domain_dn, 'OU=Servidores,OU=Galaxia,'+domain_dn]
    for view in server_data.get('Containers', []):
        dn = view['DN']
        if not any(dn.casefold() == base.casefold() or dn.casefold().endswith(','+base.casefold()) for base in server_roots):
            continue
        if dn.casefold() in seen_containers:
            raise ValueError('Container de servidores duplicado.')
        seen_containers.add(dn.casefold())
        names = sorted(set(view['Servidores']))
        server_count += len(names)
        path = view['Caminho']
        label = 'OU ' + path.split('/',1)[-1].replace('/', ' / OU ') + ' — Inventário de servidores'
        head = clone(standard[:1], [(text(standard[0]).rstrip('.'),label)])
        note = clone(support_base[1:2], [])
        replace_paragraph_text(note[0], f"Servidores nesta localização: {len(names)}. Relação coletada no ADUC; as capturas seguintes cobrem a lista e exibem a data e hora do Windows.")
        picture = clone([standard[image_positions[0]]], [])
        for item in head + note + picture:
            body.append(item)
        task = {'tipo':'servidores','ou':dn,'caminho':path,'servidores':names,'pasta_servidores':view.get('PastaServidores',True),'quantidade':1}
        definitions.append({'dn':dn,'nome':view['Nome'],'secao':label,'suporte':[],
                            'bloqueio':[],'matriz':False,'servidores':True,'tarefas':[task]})
    for n in nodes:
        if n.tag == f'{{{W}}}sectPr':
            body.append(copy.deepcopy(n))
    for i,n in enumerate(doc.findall('.//wp:docPr', NS),1):
        n.set('id',str(i))
    generated = home / 'dados/execucoes/ServidoresWindows/Modelo-Descoberto.docx'
    generated.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(generated.with_suffix('.tmp'),'w',zipfile.ZIP_DEFLATED) as archive:
        for name,payload in entries.items():
            archive.writestr(name,serialize_xml(doc,namespaces) if name=='word/document.xml' else payload)
    generated.with_suffix('.tmp').replace(generated)

    from inspecionar_modelos import inspect
    from gerar_inventario_evidencias import PREFIX, OMITTED_SLOTS, REGIONAL, MATRIZ
    paragraphs = inspect(generated)['paragrafos']
    section = 'Rede Galaxia e grupos principais'
    slots, sections, omitted = [], [], []
    by_title = {r['secao']:r for r in definitions}
    for paragraph in paragraphs:
        if paragraph['estilo']=='Ttulo2' and paragraph['texto'].startswith('OU '):
            section=paragraph['texto'].rstrip('.')
        for number,_ in enumerate(paragraph['imagens'],1):
            slot=f"p{paragraph['indice']:03}_{number}"
            if section=='Rede Galaxia e grupos principais' and slot in OMITTED_SLOTS:
                omitted.append(slot)
                continue
            slots.append({'slot':slot,'secao':section,'descricao':PREFIX.get(paragraph['indice'],'Evidência regional') if section not in by_title else 'Evidência regional',
                          'legenda_modelo':paragraph['texto'],'arquivo_esperado':f'dados/evidencias/ServidoresWindows/{slot}.png',
                          'status':'capturada' if (home/f'dados/evidencias/ServidoresWindows/{slot}.png').is_file() else 'pendente'})
    for region in definitions:
        section_slots=[s for s in slots if s['secao']==region['secao']]
        cursor=0
        for task in region['tarefas']:
            allocated=section_slots[cursor:cursor+task['quantidade']]
            if len(allocated)!=task['quantidade']:
                raise ValueError('Quantidade de imagens incompatível com o plano descoberto.')
            labels=['Inventário de servidores no ADUC'] if task['tipo']=='servidores' else MATRIZ if task['tipo']=='matriz' else REGIONAL[:3] if task['tipo']=='suporte' else REGIONAL[3:]
            task['slots']=[s['slot'] for s in allocated]
            for slot,label in zip(allocated,labels):
                slot['descricao']=label
            cursor+=task['quantidade']
        if cursor!=len(section_slots):
            raise ValueError('Imagens regionais sem tarefa associada.')
        covered = [r['secao'] for r in definitions if not r.get('agrupador') and r['dn'].casefold().endswith(','+region['dn'].casefold())]
        sections.append({'secao':region['secao'],'tipo':'servidores' if region.get('servidores') else 'agrupador' if region.get('agrupador') else 'matriz' if region['matriz'] else 'regional',
                         'ou_atual':[region['dn']],'ou_atual_encontrada':True,
                         'grupos_suporte_modelo':[g['grupo'] for g in region['suporte']],
                         'grupos_bloqueio_na_imagem_modelo':[g['grupo'] for g in region['bloqueio']],
                         'tarefas':region['tarefas'],'regionais_cobertas':covered})
    signature = hashlib.sha256(json.dumps(sections,ensure_ascii=False,sort_keys=True).encode('utf-8')).hexdigest()
    inventory={'servidores_total':server_count, 'containers_servidores':len(seen_containers), 'descoberta_automatica':True,'modelo_gerado':str(generated), 'regionais_descobertas':len(regions),
               'assinatura_descoberta':signature,'agrupadores':containers,'total_slots':len(slots),'slots':slots,'slots_omitidos':omitted,'secoes':sections}
    target=home/'dados/execucoes/Inventario-Evidencias-ServidoresWindows.json'
    target.write_text(json.dumps(inventory,ensure_ascii=False,indent=2),encoding='utf-8')
    with target.with_suffix('.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(slots[0]));writer.writeheader();writer.writerows(slots)
    return inventory
