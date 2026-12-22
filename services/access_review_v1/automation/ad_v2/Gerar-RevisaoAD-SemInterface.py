"""Relatorio de consulta estruturada do AD; sem Office, desktop ou dependencias externas."""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import re
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as E
from zipfile import ZipFile, ZIP_DEFLATED

spec = importlib.util.spec_from_file_location('ad_report', Path(__file__).with_name('Gerar-RevisaoAD.py'))
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
W = base.W
ACL_NAMES = json.loads((Path(__file__).with_name('assets') / 'acl-right-names.json').read_text(encoding='utf-8'))
LABELS = {'Nome': 'Nome', 'Login': 'Login', 'DN': 'DN', 'Principal': 'Principal',
          'SIDPrincipal': 'SID do principal', 'Direitos': 'Direitos', 'Permissao': 'Permissão',
          'Tipo': 'Tipo', 'Herdada': 'Regra herdada', 'Heranca': 'Herança', 'Alvo': 'Alvo',
          'GrupoOrigem': 'Grupo de origem', 'Caminho': 'Caminho da associação',
          'Situacao': 'Situação', 'Origem': 'Origem', 'SistemaOperacional': 'Sistema operacional',
          'ColetaLocal': 'Consulta local', 'CriadoEm': 'Criação', 'Ativo': 'Ativo'}
RIGHT_NAMES = {
    'CreateChild': 'Criar objetos subordinados', 'DeleteChild': 'Excluir objetos subordinados',
    'ListChildren': 'Listar conteúdo', 'Self': 'Alterar dados após verificações adicionais do AD',
    'ReadProperty': 'Ler atributos', 'WriteProperty': 'Alterar atributos',
    'DeleteTree': 'Excluir todos os objetos subordinados', 'ListObject': 'Visualizar o objeto',
    'ExtendedRight': 'Executar operações especiais', 'Delete': 'Excluir o objeto',
    'ReadControl': 'Consultar permissões', 'GenericExecute': 'Consultar permissões e listar conteúdo',
    'GenericWrite': 'Consultar permissões e alterar atributos, incluindo alterações validadas',
    'GenericRead': 'Ler dados, consultar permissões e listar conteúdo',
    'WriteDacl': 'Alterar permissões de acesso', 'WriteOwner': 'Assumir a propriedade do objeto',
    'GenericAll': 'Controle total', 'Synchronize': 'Sincronizar acesso ao objeto',
    'AccessSystemSecurity': 'Consultar e alterar regras de auditoria',
}
SPECIFIC_NAMES = {'Reset Password': 'Redefinir senha', 'Change Password': 'Alterar senha',
                  'Receive As': 'Receber em nome de', 'lockoutTime': 'Bloqueio da conta',
                  'pwdLastSet': 'Data da última alteração de senha',
                  'userAccountControl': 'Configurações da conta', 'member': 'Membros do grupo'}
APPLICATION_NAMES = {'user': 'Usuários', 'group': 'Grupos', 'computer': 'Computadores',
                     'organizationalUnit': 'Unidades organizacionais'}
SCOPE_NAMES = {'All': 'Objeto e descendentes', 'None': 'Somente este objeto',
               'Descendents': 'Somente descendentes', 'Children': 'Filhos imediatos',
               'SelfAndChildren': 'Objeto e filhos imediatos'}


def value(item):
    if item is None or item == '':
        return 'Não informado'
    if isinstance(item, bool):
        return 'Sim' if item else 'Não'
    if isinstance(item, (list, dict)):
        return json.dumps(item, ensure_ascii=False, sort_keys=True)
    return str(item)


def paragraph(parent, text='', **kwargs):
    return base.paragraph(parent, base.safe_text(text), **kwargs)


def heading(parent, text, level=1):
    p = base.title(parent, text, level)
    for color in p.iter(f'{{{W}}}color'):
        color.set(f'{{{W}}}val', '000000')
    return p


def table(parent, headers, rows, widths=None):
    widths = widths or [2400, base.CONTENT_WIDTH - 2400]
    tbl = base.cover_table(parent, widths)
    props = tbl.find(f'{{{W}}}tblPr')
    borders = props.find(f'{{{W}}}tblBorders')
    if borders is not None:
        props.remove(borders)
    borders = base.node(props, W, 'tblBorders')
    for side in ('top', 'left', 'bottom', 'right', 'insideH', 'insideV'):
        base.node(borders, W, side, {f'{{{W}}}val': 'single', f'{{{W}}}sz': '4', f'{{{W}}}color': 'D9D9D9'})
    props.remove(borders)
    props.insert(1, borders)
    for index, cells in enumerate([headers, *rows]):
        row = base.node(tbl, W, 'tr')
        if index == 0:
            base.node(base.node(row, W, 'trPr'), W, 'tblHeader')
        for width, text in zip(widths, cells):
            cell = base.cover_cell(row, width)
            cell_props = cell.find(f'{{{W}}}tcPr')
            cell_props.find(f'{{{W}}}vAlign').set(f'{{{W}}}val', 'center')
            for margin in cell_props.find(f'{{{W}}}tcMar'):
                margin.set(f'{{{W}}}w', '100' if margin.tag.endswith(('top', 'bottom')) else '120')
            fill = '063E4C' if index == 0 else ('F0F5F7' if index % 2 else 'FFFFFF')
            cell_props.insert(1, E.Element(f'{{{W}}}shd', {f'{{{W}}}fill': fill}))
            for line in value(text).splitlines():
                p = paragraph(cell, line, size=18, bold=index == 0, color='FFFFFF' if index == 0 else '202020')
                base.node(p.find(f'{{{W}}}pPr'), W, 'keepLines')
                spacing = p.find(f'{{{W}}}pPr/{{{W}}}spacing')
                if spacing is not None:
                    spacing.set(f'{{{W}}}after', '50')
    paragraph(parent, '', size=4)


def record_table(parent, records):
    rows = []
    for index, record in enumerate(records, 1):
        identity_keys = [key for key in ('Nome', 'Login', 'Principal', 'Grupo') if key in record]
        identity = '\n'.join(f'{LABELS.get(k, k)}: {value(record[k])}' for k in identity_keys)
        details = '\n'.join(f'{LABELS.get(k, k)}: {value(v)}' for k, v in record.items()
                            if k not in identity_keys and k not in {'TipoObjeto', 'TipoObjetoHerdado'})
        rows.append((f'{index}. {identity}' if identity else str(index), details or 'Sem campos adicionais.'))
    if rows:
        table(parent, ['Registro', 'Informações da consulta'], rows)
    else:
        paragraph(parent, 'Nenhum registro retornado para este controle. Conferir o estado da consulta e as pendências.')


def readable_path(dn, metadata):
    if not dn:
        return 'Não informado'
    if str(dn).lower().startswith('ou='):
        return base.regional_section_title(dn, metadata)
    parts = re.split(r'(?<!\\),', str(dn))
    if parts and all(part.lower().startswith('dc=') for part in parts):
        return 'Domínio ' + '.'.join(part[3:] for part in parts)
    if parts and parts[0].lower().startswith('cn='):
        name = parts[0][3:].replace('\\,', ',')
        containers = [part[3:].replace('\\,', ',') for part in reversed(parts[1:])
                      if part.lower().startswith(('ou=', 'cn='))]
        return ' / '.join(containers + [name])
    return str(dn)


def control_title(control):
    kind = control.get('TipoEvidencia', '')
    if kind.endswith(('permissoes', 'delegacoes')):
        label = 'Permissões'
    elif kind in {'suporte-membros', 'delegado-membros'}:
        label = 'Usuários ativos'
    elif kind.endswith('membros-diretos') or kind == 'bloqueio-membros':
        label = 'Membros diretos'
    elif kind.endswith('membros'):
        label = 'Membros'
    elif kind.endswith('vinculo'):
        label = 'Vínculo'
    else:
        label = control.get('Titulo') or 'Consulta'
    group = control.get('Grupo')
    return label + ' - ' + group if group and group not in {'NAO_APLICAVEL', 'NAO_IDENTIFICADO'} else label


def specific_name(specific):
    if not specific:
        return specific
    raw = str(specific)
    match = re.fullmatch(r'(?:.*não resolvido\s*\[)?([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\]?', raw, re.IGNORECASE)
    if match:
        guid = match.group(1).lower()
        if guid == '00000000-0000-0000-0000-000000000000':
            return 'Sem filtro de direito/propriedade'
        return ACL_NAMES.get(guid, 'Nome não identificado no catálogo [' + guid + ']')
    return SPECIFIC_NAMES.get(raw, raw)


def friendly_permission(rights, specific=None):
    specific = specific_name(specific)
    tokens = tuple(sorted(t.strip() for t in str(rights or '').split(',') if t.strip()))
    if tokens == ('ExtendedRight',) and specific in SPECIFIC_NAMES.values():
        return specific
    if tokens == ('ReadProperty', 'WriteProperty'):
        label = 'Ler e alterar atributos'
    else:
        label = '\n'.join(RIGHT_NAMES.get(t, t) for t in tokens) or 'Permissão não informada'
    if specific and specific != 'Sem filtro de direito/propriedade':
        label = '\n'.join(line + ': ' + SPECIFIC_NAMES.get(specific, str(specific)) for line in label.splitlines())
    return label


def grouped_permissions(records):
    grouped = {}
    for record in records:
        # Mesmo principal, objeto e abrangencia; nunca unir Allow/Deny ou regras herdadas/explicitas.
        fields = ('Alvo', 'Principal', 'SIDPrincipal', 'Classe', 'Tipo', 'Herdada', 'Heranca', 'Aplicacao', 'TipoObjetoHerdado')
        unknown = {k: v for k, v in record.items() if k not in fields and
                   k not in {'Direitos', 'TipoObjeto', 'PermissaoEspecifica', 'Permissao', 'Detalhe'}}
        key = tuple(record.get(field) for field in fields) + (json.dumps(unknown, sort_keys=True, ensure_ascii=False),)
        grouped.setdefault(key, []).append(record)
    return list(grouped.values())


def query_time(raw):
    if not raw:
        return 'Não informado'
    try:
        return datetime.fromisoformat(str(raw).replace('Z', '+00:00')).strftime('%d/%m/%Y às %H:%M:%S')
    except ValueError:
        return 'Horário inválido na origem; conferir o JSON'


def members_table(parent, records, control):
    same_name = all(r.get('Nome') == r.get('Login') for r in records)
    types = {r.get('Tipo') for r in records}
    label = 'Grupo' if types == {'group'} else 'Nome'
    columns = [(label, lambda r: r.get('Nome'))]
    if not same_name:
        columns.append(('Login', lambda r: r.get('Login')))
    if len(types) > 1 or not types <= {'user', 'group'}:
        columns.append(('Tipo', lambda r: {'user': 'Usuário', 'group': 'Grupo'}.get(r.get('Tipo'), r.get('Tipo'))))
    # A associacao simples ja e identificada pelo titulo do grupo; caminhos diferentes continuam visiveis.
    if any(r.get('Caminho') not in (None, '', control.get('Grupo')) or
           r.get('Origem') not in (None, '', 'MEMBRO_DIRETO') for r in records):
        def association(r):
            origin = {'MEMBRO_DIRETO': 'Direta', 'GRUPO_PRIMARIO': 'Grupo primário'}.get(r.get('Origem'), r.get('Origem'))
            path = r.get('Caminho')
            return '\n'.join(str(x) for x in (origin, path if path != control.get('Grupo') else None) if x)
        columns.append(('Associação', association))
    statuses = {r.get('Situacao') for r in records}
    if statuses - {None, '', 'Ativo (Enabled=True)', 'Grupo (Enabled não se aplica)'}:
        columns.append(('Situação', lambda r: r.get('Situacao')))
    names = {}
    for r in records:
        names.setdefault((r.get('Nome'), r.get('Login')), set()).add(r.get('DN'))
    if any(len(dns) > 1 for dns in names.values()):
        columns.append(('Localização', lambda r: r.get('DN')))
    weights = {'Nome': 3, 'Grupo': 4, 'Login': 2, 'Tipo': 1, 'Associação': 4, 'Situação': 2, 'Localização': 4}
    total = sum(weights[h] for h, _ in columns)
    widths = [base.CONTENT_WIDTH * weights[h] // total for h, _ in columns]
    widths[-1] += base.CONTENT_WIDTH - sum(widths)
    table(parent, [h for h, _ in columns], [[value(getter(r)) for _, getter in columns] for r in records], widths)


def permissions_table(parent, records, control, metadata):
    show_location = any(r.get('Alvo') != control.get('Regional') for r in records)
    show_principal = any(r.get('Principal') != control.get('Grupo') for r in records)
    headers, widths = [], []
    if show_location:
        headers.append('Local da permissão'); widths.append(2400)
    if show_principal:
        headers.append('Grupo ou conta'); widths.append(2000)
    headers += ['Permissões', 'Acesso', 'Aplicação e origem']
    widths += [base.CONTENT_WIDTH - sum(widths) - 3500, 1100, 2400]
    rows = []
    for group in grouped_permissions(records):
        record = group[0]
        permissions = {}
        for item in group:
            specific = specific_name(item.get('PermissaoEspecifica') or item.get('Permissao') or item.get('Detalhe') or item.get('TipoObjeto'))
            if specific == 'Sem filtro de direito/propriedade':
                specific = None
            rights = item.get('Direitos')
            if str(rights).strip() == 'ExtendedRight' and specific in SPECIFIC_NAMES.values():
                permissions.setdefault((specific, False), [])
                continue
            for label in friendly_permission(rights).splitlines():
                attributes = permissions.setdefault((label, bool(specific)), [])
                if specific:
                    attribute = SPECIFIC_NAMES.get(specific, str(specific))
                    if attribute not in attributes:
                        attributes.append(attribute)
        lines = [label + (': ' + ', '.join(attributes) if scoped else '')
                 for (label, scoped), attributes in permissions.items()]
        application = specific_name(record.get('Aplicacao'))
        scope = SCOPE_NAMES.get(record.get('Heranca'), record.get('Heranca'))
        origin = 'Regra herdada' if record.get('Herdada') is True else 'Regra explícita' if record.get('Herdada') is False else 'Origem não informada'
        context = '\n'.join(str(x) for x in (APPLICATION_NAMES.get(application, application) if application != 'Sem filtro de classe' else None, scope, origin) if x)
        row = [readable_path(record.get('Alvo'), metadata)] if show_location else []
        if show_principal:
            row.append(record.get('Principal'))
        rows.append(row + ['\n'.join(lines), {'Allow': 'Permitido', 'Deny': 'Negado'}.get(record.get('Tipo'), value(record.get('Tipo'))), context])
    table(parent, headers, rows, widths)


def bindings_table(parent, records, control, metadata):
    for record in records:
        origin = record.get('OUReferenciaRegras')
        origin_label = 'Na própria regional' if origin == control.get('Regional') else readable_path(origin, metadata)
        rows = [('Origem da delegação', origin_label)]
        for key, label in [('Vinculo', 'Vínculo'), ('RegrasNoAlvo', 'Regras no alvo'),
                           ('Bloqueio', 'Regra de bloqueio')]:
            if record.get(key) is not None:
                content = record[key]
                if key == 'Bloqueio':
                    translated = []
                    for line in str(content).splitlines():
                        field, separator, detail = line.partition(': ')
                        detail = friendly_permission(detail) if field == 'Direitos' else SCOPE_NAMES.get(detail, APPLICATION_NAMES.get(detail, SPECIFIC_NAMES.get(detail, detail)))
                        translated.append(field + separator + detail)
                    content = '\n'.join(translated)
                rows.append((label, content))
        for key, label in [('SuportesVinculados', 'Suportes vinculados'), ('SuportesHerdadosNoAlvo', 'Suportes herdados')]:
            if record.get(key) and record[key] != control.get('Grupo'):
                rows.append((label, record[key]))
        if record.get('RegrasDenyNoAlvo') is not None and record['RegrasDenyNoAlvo'] != record.get('RegrasNoAlvo'):
            rows.append(('Regras de negação no alvo', record['RegrasDenyNoAlvo']))
        table(parent, ['Vínculo', 'Informação'], rows)


def control_table(parent, records, control, metadata):
    if not records:
        paragraph(parent, 'Nenhum registro retornado.' if not control.get('ConsultaParcial') else 'Consulta incompleta; conferir as pendências.', size=18)
    elif all('Direitos' in r for r in records):
        permissions_table(parent, records, control, metadata)
    elif all('Nome' in r and 'Tipo' in r for r in records):
        members_table(parent, records, control)
    elif control.get('TipoEvidencia', '').endswith('vinculo'):
        bindings_table(parent, records, control, metadata)
    else:
        record_table(parent, records)


def write_xlsx(report, target):
    base.write_xlsx(report, target)
    with ZipFile(target) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    S = base.S
    sheet = E.fromstring(parts['xl/worksheets/sheet1.xml'])
    rows = sheet.find(f'{{{S}}}sheetData').findall(f'{{{S}}}row')
    sheet.find(f'{{{S}}}dimension').set('ref', f'A1:I{len(rows)}')
    base.node(sheet.find(f'{{{S}}}cols'), S, 'col', {'min': '9', 'max': '9', 'width': '26', 'customWidth': '1'})
    # A coluna adicional preserva a data original, nao apenas sua versao resumida no DOCX.
    base.add_cell(rows[1], 'I2', 'CRIAÇÃO DA CONTA', 1)
    for index, user in enumerate(report['ExportacaoUsuarios']['Registros'], 3):
        created = user.get('CriadoEm')
        if created:
            created = (datetime.fromisoformat(created.replace('Z', '+00:00')).replace(tzinfo=None) - datetime(1899, 12, 30)).total_seconds() / 86400
        base.add_cell(rows[index-1], f'I{index}', created if created is not None and created != '' else '-', 8 if index % 2 else 9)
    if 'xl/tables/table1.xml' in parts:
        tbl = E.fromstring(parts['xl/tables/table1.xml'])
        tbl.set('ref', f'A2:I{len(rows)}')
        tbl.find(f'{{{S}}}autoFilter').set('ref', f'A2:I{len(rows)}')
        columns = tbl.find(f'{{{S}}}tableColumns')
        columns.set('count', '9')
        base.node(columns, S, 'tableColumn', {'id': '9', 'name': 'CRIAÇÃO DA CONTA'})
        parts['xl/tables/table1.xml'] = base.xml(tbl)
    parts['xl/worksheets/sheet1.xml'] = base.xml(sheet)
    meta = report['Execucao']
    info = E.Element(f'{{{S}}}worksheet')
    base.node(base.node(info, S, 'sheetViews'), S, 'sheetView', {'workbookViewId': '0', 'showGridLines': '0'})
    cols = base.node(info, S, 'cols')
    for index, width in ((1, 35), (2, 105)):
        base.node(cols, S, 'col', {'min': str(index), 'max': str(index), 'width': str(width), 'customWidth': '1'})
    data = base.node(info, S, 'sheetData')
    details = [('Consulta estruturada do AD', 'Dados fictícios — demonstração' if meta.get('Demonstracao') else 'Informações restritas'),
               ('Campo', 'Informação'), ('Coletor', meta.get('Coletor')), ('IP do coletor', meta.get('IPColetor')),
               ('DC consultado', meta.get('ServidorConsultado')), ('IP do DC', meta.get('IPServidorConsultado')),
               ('Domínio', meta.get('Dominio')), ('Identidade', meta.get('Identidade')),
               ('Início da consulta', meta.get('InicioConsultas')), ('Fim da consulta', meta.get('FimConsultas')),
               ('Fuso horário', meta.get('FusoHorario')), ('Resultado', meta.get('Resultado')),
               ('Escopo', meta.get('Escopo')), ('Exportação de usuários', report['ExportacaoUsuarios'].get('Resumo')),
               ('Origem dos dados', 'Consulta PowerShell; dados originais em Coleta-Piloto.json. Sem capturas de tela.'),
               ('Horários e IPs', 'Relógio do coletor com deslocamento UTC. IP local: interfaces IPv4 ativas. IP do DC: resolução do nome consultado.')]
    for index, (label, content) in enumerate(details, 1):
        height = min(409.5, max(28, 15 * (1 + len(value(content)) // 90)))
        row = base.node(data, S, 'row', {'r': str(index), 'ht': str(height), 'customHeight': '1'})
        base.add_cell(row, f'A{index}', label, 1 if index == 2 else 10)
        base.add_cell(row, f'B{index}', value(content), 1 if index == 2 else 10)
    workbook = E.fromstring(parts['xl/workbook.xml'])
    base.node(workbook.find(f'{{{S}}}sheets'), S, 'sheet', {'name': 'Consulta', 'sheetId': '2', f'{{{base.R}}}id': 'rIdConsulta'})
    rels = E.fromstring(parts['xl/_rels/workbook.xml.rels'])
    E.SubElement(rels, f'{{{base.REL}}}Relationship', {'Id': 'rIdConsulta', 'Type': base.R + '/worksheet', 'Target': 'worksheets/sheet2.xml'})
    types = E.fromstring(parts['[Content_Types].xml'])
    E.SubElement(types, f'{{{base.CT}}}Override', {'PartName': '/xl/worksheets/sheet2.xml', 'ContentType': 'application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml'})
    parts.update({'xl/worksheets/sheet2.xml': base.xml(info), 'xl/workbook.xml': base.xml(workbook),
                  'xl/_rels/workbook.xml.rels': base.xml(rels), '[Content_Types].xml': base.xml(types)})
    with ZipFile(target, 'w', ZIP_DEFLATED) as package:
        for name, payload in parts.items():
            package.writestr(name, payload)


def write_docx(report, target):
    # Reutiliza a abertura, o rodape e o pacote Office ja aprovados, sem criar imagens ficticias.
    shell = copy.deepcopy(report)
    shell['Controles'] = []
    shell['Falhas'] = []
    shell['Execucao']['Inicio'] = report['Execucao'].get('InicioConsultas') or report['Execucao'].get('Inicio')
    shell['Execucao']['Fim'] = report['Execucao'].get('FimConsultas') or report['Execucao'].get('Fim')
    base.write_docx(shell, target, target.parent)
    with ZipFile(target) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    document = E.fromstring(parts['word/document.xml'])
    body = document.find(f'{{{W}}}body')
    section = body.find(f'{{{W}}}sectPr')
    body.remove(section)
    meta = report['Execucao']
    for cell in list(body.iter(f'{{{W}}}tc')):
        labels = [''.join(p.itertext()) for p in cell.findall(f'{{{W}}}p')]
        ip = meta.get('IPColetor') if 'Servidor coletor' in labels else meta.get('IPServidorConsultado') if 'Controlador de domínio' in labels else None
        if ip:
            paragraph(cell, 'IP: ' + value(ip), size=18)
        for old_label, label, raw in [('Início da coleta', 'Início da consulta', meta.get('InicioConsultas') or meta.get('Inicio')),
                                      ('Fim da coleta', 'Fim da consulta', meta.get('FimConsultas') or meta.get('Fim'))]:
            if old_label in labels:
                for p in list(cell.findall(f'{{{W}}}p')):
                    cell.remove(p)
                base.cover_paragraph(cell, label, size=18, color='59666E', after=80)
                base.cover_paragraph(cell, query_time(raw), size=22, after=0)
    for p in body.iter(f'{{{W}}}p'):
        if ''.join(p.itertext()) == 'Revisão de acessos':
            props = p.find(f'{{{W}}}pPr')
            if props is not None:
                props.insert(0, E.Element(f'{{{W}}}pStyle', {f'{{{W}}}val': 'Title'}))
    if meta.get('Demonstracao'):
        paragraph(body, 'DEMONSTRAÇÃO COM DADOS FICTÍCIOS — não representa uma consulta real ao AD.', bold=True, color='9C2E21')
    if meta.get('Identidade') != (meta.get('ResponsavelElaboracao') or meta.get('Identidade')):
        paragraph(body, 'Identidade executora: ' + value(meta.get('Identidade')), size=18)
    controls = base.items(report.get('Controles'))
    heading(body, 'Resumo da consulta')
    export = report.get('ExportacaoUsuarios') or {}
    table(body, ['Indicador', 'Quantidade'], [
        ('Regionais descobertas', meta.get('QuantidadeRegionais', 'Não informado')),
        ('Controles', len(controls)),
        ('Usuários exportados no escopo', len(base.items(export.get('Registros')))),
        ('Falhas registradas', len(base.items(report.get('Falhas')))),
    ])
    paragraph(body, 'Permitido e Negado indicam o tipo da regra de acesso. Regra explícita: definida no próprio local. Regra herdada: recebida de um local superior.', size=18)
    ids = {c['Id']: n for n, c in enumerate(controls, 1)}
    by_id = {c['Id']: c for c in controls}
    current = None
    for number, control in enumerate(controls, 1):
        regional = base.regional_section_title(control.get('Regional') or 'Bloco geral do domínio', meta)
        if regional != current:
            heading(body, regional)
            current = regional
        p = heading(body, f'{number} {control_title(control)}', 2)
        base.node(p, W, 'bookmarkStart', {f'{{{W}}}id': str(number), f'{{{W}}}name': f'Controle_{number}'})
        base.node(p, W, 'bookmarkEnd', {f'{{{W}}}id': str(number)})
        if control.get('ConsultaParcial'):
            paragraph(body, 'CONSULTA PARCIAL — os registros abaixo não representam um resultado completo.', bold=True, color='9C2E21')
        reused = control.get('ReutilizadaDe')
        if reused and reused in by_id and control.get('Registros') == by_id[reused].get('Registros'):
            p = paragraph(body, 'Lista compartilhada com o ')
            link = base.node(p, W, 'hyperlink', {f'{{{W}}}anchor': f'Controle_{ids[reused]}'})
            run = base.node(link, W, 'r')
            props = base.node(run, W, 'rPr')
            base.node(props, W, 'color', {f'{{{W}}}val': '0563C1'})
            base.node(props, W, 'u', {f'{{{W}}}val': 'single'})
            base.node(run, W, 't', text=f'controle {ids[reused]}.')
        else:
            control_table(body, base.items(control.get('Registros')), control, meta)
    if report.get('Falhas'):
        heading(body, 'Falhas da coleta')
        record_table(body, base.items(report['Falhas']))
    heading(body, 'Notas da consulta')
    paragraph(body, 'Resultados limitados ao escopo e à visibilidade da conta executora, horários provenientes do coletor; IPs locais de interfaces IPv4 ativas e IP do DC resolvido por nome. O manifesto registra hashes para conferência de integridade, não assinatura digital.', size=18)
    body.append(section)
    parts['word/document.xml'] = base.xml(document)
    styles = E.fromstring(parts['word/styles.xml'])
    title_style = base.node(styles, W, 'style', {f'{{{W}}}type': 'paragraph', f'{{{W}}}styleId': 'Title'})
    base.node(title_style, W, 'name', {f'{{{W}}}val': 'Title'})
    parts['word/styles.xml'] = base.xml(styles)
    with ZipFile(target, 'w', ZIP_DEFLATED) as package:
        for name, payload in parts.items():
            package.writestr(name, payload)


def generate(source):
    source = Path(source).resolve()
    report = json.loads(source.read_text(encoding='utf-8-sig'))
    meta = report['Execucao']
    if meta.get('Modalidade') != 'CONSULTA_ESTRUTURADA_SEM_INTERFACE' or meta.get('SomentePlanejamento'):
        raise ValueError('COLETA_NAO_E_CONSULTA_ESTRUTURADA')
    controls = base.items(report.get('Controles'))
    ids = [c['Id'] for c in controls]
    if len(set(ids)) != len(ids):
        raise ValueError('CONTROLES_DUPLICADOS')
    if any(c.get('Quantidade') != len(base.items(c.get('Registros'))) for c in controls):
        raise ValueError('QUANTIDADE_DE_REGISTROS_DIVERGENTE')
    export = report.get('ExportacaoUsuarios')
    if not isinstance(export, dict) or not isinstance(export.get('Registros'), list):
        raise ValueError('EXPORTACAO_USUARIOS_AUSENTE')
    folder = source.parent
    complete = (bool(controls) and not report.get('Falhas') and
                not any(c.get('ConsultaParcial') for c in controls) and
                export.get('Resumo', {}).get('Estado') == 'CONCLUIDO_NA_VISIBILIDADE_DA_CONTA' and
                meta.get('Resultado') == 'CONSULTA_ESTRUTURADA_CONCLUIDA_NO_ESCOPO')
    result = {'Modalidade': meta['Modalidade'], 'Estado': 'CONCLUIDO_NO_ESCOPO' if complete else 'COM_PENDENCIAS',
              'GeradoEm': datetime.now().astimezone().isoformat(), 'Arquivos': {}}
    log = folder / 'Registro-Consulta.jsonl'
    events = [dict(evento='execucao', **meta)]
    events.extend({'evento': 'controle', 'Id': c['Id'], 'Quantidade': c['Quantidade'],
                   'ConsultaParcial': c.get('ConsultaParcial'), 'ReutilizadaDe': c.get('ReutilizadaDe')} for c in controls)
    if not log.exists():
        log.write_text('\n'.join(json.dumps(e, ensure_ascii=False) for e in events) + '\n', encoding='utf-8')
    for suffix, writer in [('docx', write_docx), ('xlsx', write_xlsx)]:
        final = folder / ('Revisao-AD-SemInterface.docx' if suffix == 'docx' else 'Usuarios-AD-SemInterface.xlsx')
        temporary = final.with_suffix(final.suffix + '.tmp')
        try:
            writer(report, temporary)
            base.validate_package(temporary)
            temporary.replace(final)
        finally:
            temporary.unlink(missing_ok=True)
    for path in (source, log, folder / 'Revisao-AD-SemInterface.docx', folder / 'Usuarios-AD-SemInterface.xlsx'):
        result['Arquivos'][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    (folder / 'Manifesto-SemInterface.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('coleta', type=Path)
    args = parser.parse_args()
    try:
        result = generate(args.coleta)
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit('Falha na geracao. Dados originais preservados; detalhes brutos omitidos.')
    print('Montagem: ' + result['Estado'])
    raise SystemExit(0 if result['Estado'] == 'CONCLUIDO_NO_ESCOPO' else 2)
