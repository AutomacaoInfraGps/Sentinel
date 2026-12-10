"""Monta XLSX/DOCX a partir da coleta salva. Usa somente a biblioteca padrao."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import unicodedata
import zipfile
import zlib
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree as E

S = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
REL = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT = 'http://schemas.openxmlformats.org/package/2006/content-types'
PAGE_WIDTH = 11906
PAGE_HEIGHT = 16838
PAGE_MARGIN = 850
CONTENT_WIDTH = PAGE_WIDTH - 2 * PAGE_MARGIN
BRAND_PATH = Path(__file__).with_name('assets') / 'grupo-gps.png'
E.register_namespace('w', W)
E.register_namespace('r', R)


def node(parent, ns, tag, attrs=None, text=None):
    item = E.SubElement(parent, f'{{{ns}}}{tag}', attrs or {})
    item.text = text
    return item


def xml(root):
    return E.tostring(root, encoding='utf-8', xml_declaration=True)


def items(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def text(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'Sim' if value else 'Não'
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def safe_text(value):
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text(value))


def date_text(value, with_time=True):
    try:
        return datetime.fromisoformat(value).strftime('%d/%m/%Y - %H:%M' if with_time else '%d/%m/%Y')
    except (TypeError, ValueError):
        return text(value) or 'Não informado'


def relationships(entries):
    root = E.Element(f'{{{REL}}}Relationships')
    for rid, kind, target in entries:
        node(root, REL, 'Relationship', {'Id': rid, 'Type': f'{R}/{kind}', 'Target': target})
    E.register_namespace('', REL)
    return xml(root)


def content_types(defaults, overrides):
    root = E.Element(f'{{{CT}}}Types')
    for extension, kind in defaults:
        node(root, CT, 'Default', {'Extension': extension, 'ContentType': kind})
    for path, kind in overrides:
        node(root, CT, 'Override', {'PartName': '/' + path, 'ContentType': kind})
    E.register_namespace('', CT)
    return xml(root)


def col_name(index):
    result = ''
    while index:
        index, rem = divmod(index - 1, 26)
        result = chr(65 + rem) + result
    return result


def spreadsheet_styles():
    root = E.Element(f'{{{S}}}styleSheet')
    formats = node(root, S, 'numFmts', {'count': '1'})
    node(formats, S, 'numFmt', {'numFmtId': '164', 'formatCode': 'hh:mm - dd/mm/yyyy'})
    fonts = node(root, S, 'fonts', {'count': '6'})
    for size, bold, color in [(10, False, '243746'), (10, True, 'FFFFFF'), (12, True, 'A32020'), (15, True, '064B63'), (10, False, '536775'), (25, True, 'FFFFFF')]:
        font = node(fonts, S, 'font')
        node(font, S, 'sz', {'val': str(size)})
        node(font, S, 'name', {'val': 'Arial'})
        node(font, S, 'color', {'rgb': 'FF' + color})
        if bold:
            node(font, S, 'b')
    fills = node(root, S, 'fills', {'count': '6'})
    for pattern, color in [('none', ''), ('gray125', ''), ('solid', '064B63'), ('solid', 'EDF4F7'), ('solid', 'FDECEC'), ('solid', 'FFFFFF')]:
        fill = node(fills, S, 'fill')
        pat = node(fill, S, 'patternFill', {'patternType': pattern})
        if pattern == 'solid':
            node(pat, S, 'fgColor', {'rgb': 'FF' + color})
            node(pat, S, 'bgColor', {'indexed': '64'})
    borders = node(root, S, 'borders', {'count': '1'})
    border = node(borders, S, 'border')
    for edge in ['left', 'right', 'top', 'bottom', 'diagonal']:
        node(border, S, edge)
    base = node(root, S, 'cellStyleXfs', {'count': '1'})
    node(base, S, 'xf', {'numFmtId': '0', 'fontId': '0', 'fillId': '0', 'borderId': '0'})
    xfs = node(root, S, 'cellXfs', {'count': '12'})
    for style, (font, fill, align, fmt) in enumerate([(0,5,'left',0), (1,2,'left',0), (2,4,'center',0), (3,5,'left',0), (4,5,'left',0), (5,2,'center',0), (0,3,'left',0), (4,3,'left',0), (0,5,'center',164), (0,3,'center',164), (0,5,'left',0), (0,3,'left',0)]):
        xf = node(xfs, S, 'xf', {'numFmtId': str(fmt), 'fontId': str(font), 'fillId': str(fill), 'borderId': '0', 'xfId': '0', 'applyFont': '1', 'applyFill': '1', 'applyNumberFormat': '1', 'applyAlignment': '1'})
        node(xf, S, 'alignment', {'vertical': 'center', 'horizontal': align, 'wrapText': '1' if style in {1, 2, 10, 11} else '0'})
    styles = node(root, S, 'cellStyles', {'count': '1'})
    node(styles, S, 'cellStyle', {'name': 'Normal', 'xfId': '0', 'builtinId': '0'})
    node(root, S, 'dxfs', {'count': '0'})
    node(root, S, 'tableStyles', {'count': '0', 'defaultTableStyle': 'TableStyleMedium2', 'defaultPivotStyle': 'PivotStyleLight16'})
    return xml(root)


def add_cell(row, address, value, style=0):
    if isinstance(value, bool):
        cell = node(row, S, 'c', {'r': address, 's': str(style), 't': 'b'})
        node(cell, S, 'v', text='1' if value else '0')
    elif isinstance(value, (int, float)):
        cell = node(row, S, 'c', {'r': address, 's': str(style)})
        node(cell, S, 'v', text=str(value))
    else:
        value = safe_text(value)
        if len(value) > 32767:
            raise ValueError('CELULA_EXCEDE_LIMITE_DO_EXCEL_DADOS_PRESERVADOS_NO_JSON')
        cell = node(row, S, 'c', {'r': address, 's': str(style), 't': 'inlineStr'})
        node(node(cell, S, 'is'), S, 't', {'{http://www.w3.org/XML/1998/namespace}space': 'preserve'}, value)


def add_gps_wordmark(row):
    cell = node(row, S, 'c', {'r': 'A1', 's': '5', 't': 'inlineStr'})
    value = node(cell, S, 'is')
    for label, size, bold in [('GRUPO ', 14, False), ('GPS', 34, True)]:
        run = node(value, S, 'r')
        props = node(run, S, 'rPr')
        node(props, S, 'rFont', {'val': 'Arial'})
        node(props, S, 'sz', {'val': str(size)})
        node(props, S, 'color', {'rgb': 'FFFFFFFF'})
        if bold:
            node(props, S, 'b')
        node(run, S, 't', {'{http://www.w3.org/XML/1998/namespace}space': 'preserve'}, label)


def worksheet(title, headers, rows, metadata, table_id):
    if len(rows) > 1048570 or len(headers) > 16384:
        raise ValueError('CONJUNTO_EXCEDE_LIMITE_DO_EXCEL_DADOS_PRESERVADOS_NO_JSON')
    root = E.Element(f'{{{S}}}worksheet')
    last = 2 + len(rows)
    last_col = col_name(len(headers))
    node(root, S, 'dimension', {'ref': f'A1:{last_col}{last}'})
    view = node(node(root, S, 'sheetViews'), S, 'sheetView', {'workbookViewId': '0'})
    view.set('showGridLines', '0')
    node(view, S, 'pane', {'ySplit': '2', 'topLeftCell': 'A3', 'activePane': 'bottomLeft', 'state': 'frozen'})
    node(root, S, 'sheetFormatPr', {'defaultRowHeight': '16.5'})
    columns = node(root, S, 'cols')
    widths = {'Grupo': 52, 'Login': 26, 'Nome': 44, 'Email': 42, 'Cargo': 38, 'Departamento': 34, 'Ativo': 22, 'Último logon': 26}
    for index, header in enumerate(headers, 1):
        node(columns, S, 'col', {'min': str(index), 'max': str(index), 'width': str(widths.get(header, 29)), 'customWidth': '1'})
    data = node(root, S, 'sheetData')
    row = node(data, S, 'row', {'r': '1', 'ht': '36', 'customHeight': '1'})
    add_gps_wordmark(row)
    add_cell(row, 'B1', 'EXTRAÇÃO DE USUÁRIOS - ' + metadata.get('Dominio', 'NÃO INFORMADO').upper() + ' - ' + date_text(metadata.get('Inicio'), False), 3)
    add_cell(row, f'{last_col}1', 'INFORMAÇÕES\nRESTRITAS !', 2)
    header_row = node(data, S, 'row', {'r': '2', 'ht': '28', 'customHeight': '1'})
    for index, header in enumerate(headers, 1):
        add_cell(header_row, f'{col_name(index)}2', header.upper(), 1)
    for row_index, record in enumerate(rows, 3):
        # O Excel grava a altura em pontos: 16,5 pt correspondem a 22 px em 96 DPI.
        group_count = max(1, len(text(record.get('Grupo')).splitlines()))
        row = node(data, S, 'row', {'r': str(row_index), 'ht': str(min(409.5, 16.5 * group_count)), 'customHeight': '1'})
        for index, header in enumerate(headers, 1):
            style = (8 if row_index % 2 else 9) if header == 'Último logon' else (0 if row_index % 2 else 6)
            if header == 'Grupo':
                style = 10 if row_index % 2 else 11
            value = record.get(header)
            if value is None or isinstance(value, str) and not value.strip():
                value = '-'
            if isinstance(value, str) and header != 'Grupo':
                value = ' '.join(value.splitlines())
            add_cell(row, f'{col_name(index)}{row_index}', value, style)
    ref = f'A2:{last_col}{last}'
    if not rows:
        node(root, S, 'autoFilter', {'ref': ref})
    node(root, S, 'pageMargins', {'left': '0.25', 'right': '0.25', 'top': '0.5', 'bottom': '0.5', 'header': '0.2', 'footer': '0.2'})
    node(root, S, 'headerFooter').append(E.fromstring(f'<oddFooter xmlns="{S}">&amp;C RESTRITA</oddFooter>'))
    table = None
    if rows:
        parts = node(root, S, 'tableParts', {'count': '1'})
        node(parts, S, 'tablePart', {f'{{{R}}}id': 'rId1'})
        table = E.Element(f'{{{S}}}table', {'id': str(table_id), 'name': f'Auditoria{table_id}', 'displayName': f'Auditoria{table_id}', 'ref': ref, 'totalsRowShown': '0'})
        node(table, S, 'autoFilter', {'ref': ref})
        columns = node(table, S, 'tableColumns', {'count': str(len(headers))})
        for index, header in enumerate(headers, 1):
            node(columns, S, 'tableColumn', {'id': str(index), 'name': header.upper()})
        node(table, S, 'tableStyleInfo', {'showFirstColumn': '0', 'showLastColumn': '0', 'showRowStripes': '0', 'showColumnStripes': '0'})
    return xml(root), xml(table) if table is not None else None


def relevant_group(group):
    sid = text(group.get('SID')).upper()
    if text(group.get('Nome')).upper() == 'GGS_SUPORTE_INSTALACAO_DOMINIO':
        return False
    if text(group.get('Categoria')).casefold() == 'distribution':
        return False
    return (sid in {'S-1-5-32-544', 'S-1-5-32-548', 'S-1-5-32-551', 'S-1-5-32-550'}
            or bool(re.fullmatch(r'S-1-5-21-\d+-\d+-\d+-(512|518|519)', sid))
            or text(group.get('Nome')).upper().startswith('GGS_SUPORTE_'))


def compact_job(value):
    value = unicodedata.normalize('NFC', text(value)).upper()
    # A coleta antiga já contém U+FFFD; só recuperamos palavras de significado conhecido.
    recovered_words = {
        'OPERA\ufffd\ufffdES': 'OPERAÇÕES', 'SEGURAN\ufffdA': 'SEGURANÇA',
        'GEST\ufffdO': 'GESTÃO', 'NEG\ufffdCIO': 'NEGÓCIO', 'JUR\ufffdDICO': 'JURÍDICO',
        'T\ufffdCNICO': 'TÉCNICO', 'T\ufffdCNICA': 'TÉCNICA',
        'MANUTEN\ufffd\ufffdO': 'MANUTENÇÃO', 'B\ufffdLICO': 'BÉLICO',
    }
    for damaged, recovered in recovered_words.items():
        value = re.sub(r'(?<!\w)' + re.escape(damaged) + r'(?!\w)', recovered, value)
    if '\ufffd' in value:
        value = re.sub(r'\s+', ' ', re.sub(r'\ufffd+', '', value)).strip()
    abbreviations = {
        'ADM.': 'ADMINISTRACAO ADMINISTRATIVO ADMINISTRATIVA ADMINISTRATIVOS ADMINISTRATIVAS',
        'AUX.': 'AUXILIAR AUXILIARES',
        'GER.': 'GERENTE GERENTES GERENCIA',
        'ASSIST.': 'ASSISTENTE ASSISTENTES',
        'COORD.': 'COORDENADOR COORDENADORA COORDENADORES COORDENADORAS COORDENACAO',
        'SUPERV.': 'SUPERVISOR SUPERVISORA SUPERVISORES SUPERVISORAS SUPERVISAO',
        'TÉC.': 'TECNICO TECNICA TECNICOS TECNICAS',
        'DEP.': 'DEPARTAMENTO DEPARTAMENTOS',
        'DESENV.': 'DESENVOLVIMENTO', 'ORGANIZ.': 'ORGANIZACIONAL',
        'FIN.': 'FINANCEIRO FINANCEIRA FINANCEIROS FINANCEIRAS',
        'OPER.': 'OPERACIONAL OPERACIONAIS OPERACAO OPERACOES',
        'COM.': 'COMERCIAL COMERCIAIS', 'SEG.': 'SEGURANCA',
        'RECRUT.': 'RECRUTAMENTO', 'SEL.': 'SELECAO',
        'REC.': 'RECURSOS', 'HUM.': 'HUMANOS', 'JUR.': 'JURIDICO JURIDICA',
        'FAT.': 'FATURAMENTO', 'SUPR.': 'SUPRIMENTOS',
        'PLAN.': 'PLANEJAMENTO', 'LOG.': 'LOGISTICA LOGISTICO',
        'CONS.': 'CONSULTOR CONSULTORA CONSULTORES CONSULTORAS',
        'ASSESS.': 'ASSESSOR ASSESSORA ASSESSORIA',
        'DIR.': 'DIRETOR DIRETORA DIRETORES DIRETORAS DIRETORIA',
        'ESPEC.': 'ESPECIALISTA ESPECIALISTAS',
        'ESTAG.': 'ESTAGIARIO ESTAGIARIA', 'ENC.': 'ENCARREGADO ENCARREGADA',
        'INSP.': 'INSPETOR INSPETORA', 'CONTÁB.': 'CONTABIL CONTABILIDADE',
        'INFORM.': 'INFORMATICA', 'MONIT.': 'MONITORAMENTO', 'MANUT.': 'MANUTENCAO',
        'ENG.': 'ENGENHEIRO ENGENHEIRA ENGENHARIA', 'ENF.': 'ENFERMAGEM',
    }
    lookup = {word: short for short, words in abbreviations.items() for word in words.split()}
    def replace(match):
        word = match.group()
        key = ''.join(c for c in unicodedata.normalize('NFD', word) if unicodedata.category(c) != 'Mn')
        return lookup.get(key, word)
    # Só abrevia termos conhecidos; ANALISTA e os demais termos mantêm seu significado.
    return re.sub(r'[^\W\d_]+', replace, value)


def user_spreadsheet_rows(report):
    known = {}
    for control in items(report.get('Controles')):
        group = {'Nome': control.get('Grupo'), 'SID': control.get('SIDGrupo')}
        if not relevant_group(group) or 'membros' not in control.get('TipoEvidencia', ''):
            continue
        for member in items(control.get('Registros')):
            if member.get('Tipo') == 'user' and member.get('DN'):
                known.setdefault(member['DN'].casefold(), set()).add(text(group['Nome']).upper())
    rows = []
    for user in items(report['ExportacaoUsuarios']['Registros']):
        if 'Grupos' in user:
            groups = sorted({text(g.get('Nome')).upper() for g in items(user['Grupos']) if relevant_group(g)})
            if not groups:
                groups = sorted({text(g.get('Nome')).upper() for g in items(user['Grupos'])
                                 if re.fullmatch(r'S-1-5-21-\d+-\d+-\d+-513', text(g.get('SID')).upper())})
            group_text = '\n'.join(groups) or 'SEM GRUPOS ESPECÍFICOS NO CATÁLOGO VISÍVEL'
        else:
            groups = sorted(known.get(text(user.get('DN')).casefold(), set()))
            group_text = '\n'.join(groups) + ' [PARCIAL]' if groups else 'NÃO COLETADO'
        try:
            logon = datetime.fromisoformat(user['UltimoLogonAproximado']).replace(tzinfo=None)
            logon = (logon - datetime(1899, 12, 30)).total_seconds() / 86400
        except (KeyError, TypeError, ValueError):
            logon = ''
        status = 'Sim' if user.get('Ativo') is True else 'Não' if user.get('Ativo') is False else ''
        rows.append({'Grupo': group_text, 'Login': text(user.get('Login')).upper(), 'Nome': text(user.get('Nome')).upper(), 'Email': text(user.get('Email')).upper(), 'Cargo': compact_job(user.get('Cargo')), 'Departamento': compact_job(user.get('Departamento')), 'Último logon': logon, 'Ativo': status})
    return rows


def write_xlsx(report, path):
    export = report.get('ExportacaoUsuarios')
    if not isinstance(export, dict) or 'Registros' not in export:
        raise ValueError('EXTRACAO_DE_USUARIOS_AUSENTE')
    user_rows = user_spreadsheet_rows(report)
    headers = ['Grupo', 'Login', 'Nome', 'Email', 'Cargo', 'Departamento', 'Último logon', 'Ativo']
    sheets = [('Usuarios', headers, user_rows)]
    user_metadata = dict(report['Execucao'])
    workbook = E.Element(f'{{{S}}}workbook')
    node(workbook, S, 'bookViews').append(E.Element(f'{{{S}}}workbookView'))
    entries = node(workbook, S, 'sheets')
    overrides = [('xl/workbook.xml', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml'), ('xl/styles.xml', 'application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml')]
    rels = []
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as package:
        package.writestr('_rels/.rels', relationships([('rId1', 'officeDocument', 'xl/workbook.xml')]))
        package.writestr('xl/styles.xml', spreadsheet_styles())
        for index, (title, headers, rows) in enumerate(sheets, 1):
            node(entries, S, 'sheet', {'name': title, 'sheetId': str(index), f'{{{R}}}id': f'rId{index}'})
            rels.append((f'rId{index}', 'worksheet', f'worksheets/sheet{index}.xml'))
            payload, table = worksheet(title, headers, rows, user_metadata, index)
            package.writestr(f'xl/worksheets/sheet{index}.xml', payload)
            overrides.append((f'xl/worksheets/sheet{index}.xml', 'application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml'))
            if table:
                package.writestr(f'xl/tables/table{index}.xml', table)
                package.writestr(f'xl/worksheets/_rels/sheet{index}.xml.rels', relationships([('rId1', 'table', f'../tables/table{index}.xml')]))
                overrides.append((f'xl/tables/table{index}.xml', 'application/vnd.openxmlformats-officedocument.spreadsheetml.table+xml'))
        rels.append((f'rId{len(sheets)+1}', 'styles', 'styles.xml'))
        package.writestr('xl/workbook.xml', xml(workbook))
        package.writestr('xl/_rels/workbook.xml.rels', relationships(rels))
        package.writestr('[Content_Types].xml', content_types([('rels', 'application/vnd.openxmlformats-package.relationships+xml'), ('xml', 'application/xml')], overrides))
    return {name: len(rows) for name, _, rows in sheets}


def paragraph(parent, value='', size=22, bold=False, color='202020', align='left', keep=False):
    p = node(parent, W, 'p')
    props = node(p, W, 'pPr')
    node(props, W, 'keepNext', {f'{{{W}}}val': '1' if keep else '0'})
    node(props, W, 'pageBreakBefore', {f'{{{W}}}val': '0'})
    node(props, W, 'spacing', {f'{{{W}}}after': '100'})
    node(props, W, 'jc', {f'{{{W}}}val': align})
    run = node(p, W, 'r')
    style = node(run, W, 'rPr')
    node(style, W, 'rFonts', {f'{{{W}}}ascii': 'Arial', f'{{{W}}}hAnsi': 'Arial'})
    if bold:
        node(style, W, 'b')
    node(style, W, 'color', {f'{{{W}}}val': color})
    node(style, W, 'sz', {f'{{{W}}}val': str(size)})
    node(style, W, 'lang', {f'{{{W}}}val': 'pt-BR'})
    node(run, W, 't', {'{http://www.w3.org/XML/1998/namespace}space': 'preserve'}, safe_text(value))
    return p


def title(parent, value, level=1, new_page=False):
    p = paragraph(parent, value, size=30 if level == 1 else 25, bold=True, color='064B63', keep=True)
    props = p.find(f'{{{W}}}pPr')
    if new_page:
        props.find(f'{{{W}}}pageBreakBefore').set(f'{{{W}}}val', '1')
    node(props, W, 'outlineLvl', {f'{{{W}}}val': str(level-1)})
    return p


def cover_table(parent, widths):
    """Grade discreta, com largura fixa e sem moldura de formulário."""
    table = node(parent, W, 'tbl')
    props = node(table, W, 'tblPr')
    node(props, W, 'tblW', {f'{{{W}}}w': str(CONTENT_WIDTH), f'{{{W}}}type': 'dxa'})
    borders = node(props, W, 'tblBorders')
    for edge in ['top', 'left', 'bottom', 'right', 'insideH', 'insideV']:
        node(borders, W, edge, {f'{{{W}}}val': 'nil'})
    node(props, W, 'tblLayout', {f'{{{W}}}type': 'fixed'})
    margins = node(props, W, 'tblCellMar')
    for edge in ['top', 'left', 'bottom', 'right']:
        node(margins, W, edge, {f'{{{W}}}w': '0', f'{{{W}}}type': 'dxa'})
    grid = node(table, W, 'tblGrid')
    for width in widths:
        node(grid, W, 'gridCol', {f'{{{W}}}w': str(width)})
    return table


def cover_cell(row, width, bottom_rule=False):
    tc = node(row, W, 'tc')
    props = node(tc, W, 'tcPr')
    node(props, W, 'tcW', {f'{{{W}}}w': str(width), f'{{{W}}}type': 'dxa'})
    if bottom_rule:
        node(node(props, W, 'tcBorders'), W, 'bottom', {f'{{{W}}}val': 'single', f'{{{W}}}sz': '4', f'{{{W}}}color': 'DFE5E8'})
    margins = node(props, W, 'tcMar')
    for edge, amount in [('top', '180'), ('left', '0'), ('bottom', '180'), ('right', '220')]:
        node(margins, W, edge, {f'{{{W}}}w': amount, f'{{{W}}}type': 'dxa'})
    node(props, W, 'vAlign', {f'{{{W}}}val': 'top'})
    return tc


def cover_paragraph(parent, value, size=22, bold=False, color='202020', after=80, before=0, align='left'):
    p = paragraph(parent, value, size=size, bold=bold, color=color, align=align)
    spacing = p.find(f'{{{W}}}pPr/{{{W}}}spacing')
    spacing.set(f'{{{W}}}after', str(after))
    spacing.set(f'{{{W}}}before', str(before))
    return p


def cover_separator(parent):
    # Separação estrutural entre tabelas, sem uma linha vazia visível.
    p = cover_paragraph(parent, '', size=2, after=0)
    spacing = p.find(f'{{{W}}}pPr/{{{W}}}spacing')
    spacing.set(f'{{{W}}}line', '1')
    spacing.set(f'{{{W}}}lineRule', 'exact')
    return p


def document_cover_header(parent, domain, author, elaboration):
    """Abertura em retrato: marca, título e classificação com hierarquia visual."""
    brand = logo_paragraph(parent)
    rule = E.Element(f'{{{W}}}pBdr')
    brand.find(f'{{{W}}}pPr').insert(0, rule)
    node(rule, W, 'bottom', {f'{{{W}}}val': 'single', f'{{{W}}}sz': '8', f'{{{W}}}space': '12', f'{{{W}}}color': '064B63'})
    cover_paragraph(parent, 'Revisão de acessos', size=46, bold=True, after=300)
    cover_paragraph(parent, 'Dados da coleta', size=24, bold=True, color='064B63', after=100)
    widths = [5100, 2600, CONTENT_WIDTH - 7700]
    table = cover_table(parent, widths)
    row = node(table, W, 'tr')
    node(node(row, W, 'trPr'), W, 'cantSplit')
    for width, label, value in [(widths[0], 'Responsável pela elaboração', author), (widths[1], 'Data de elaboração', elaboration), (widths[2], 'Classificação', 'Restrita')]:
        tc = cover_cell(row, width, bottom_rule=True)
        cover_paragraph(tc, label, size=18, color='59666E', after=80)
        cover_paragraph(tc, value, size=22, after=0)
    return table


def document_collection_details(parent, meta):
    cover_separator(parent)
    widths = [CONTENT_WIDTH // 2, CONTENT_WIDTH - CONTENT_WIDTH // 2]
    table = cover_table(parent, widths)
    fields = [
        [('Sistema', 'Active Directory'), ('Domínio', meta.get('Dominio') or 'Não informado')],
        [('Servidor coletor', meta.get('Coletor') or 'Não informado'), ('Controlador de domínio', meta.get('ServidorConsultado') or 'Não informado')],
        [('Início da coleta', date_text(meta.get('Inicio'))), ('Fim da coleta', date_text(meta.get('Fim')))],
    ]
    for fields_row in fields:
        row = node(table, W, 'tr')
        node(node(row, W, 'trPr'), W, 'cantSplit')
        for width, (label, value) in zip(widths, fields_row):
            tc = cover_cell(row, width, bottom_rule=True)
            cover_paragraph(tc, label, size=18, color='59666E', after=80)
            cover_paragraph(tc, value, size=22, after=0)


def logo_paragraph(parent):
    width, height = struct.unpack('>II', BRAND_PATH.read_bytes()[16:24])
    p = image_paragraph(parent, 'rIdBrandLogo', 0, width, height, max_width=2400000, max_height=900000)
    p.find(f'{{{W}}}pPr/{{{W}}}jc').set(f'{{{W}}}val', 'right')
    p.find(f'{{{W}}}pPr/{{{W}}}spacing').set(f'{{{W}}}after', '260')
    props = p.find('.//{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr')
    props.set('name', 'Logo Grupo GPS')
    props.set('descr', 'Grupo GPS')
    return p


def image_paragraph(parent, rid, number, width, height, *, max_width=CONTENT_WIDTH * 635, max_height=7.3 * 914400):
    # Imagem integral; nao recorta nem produz pixels de evidencia.
    wp = 'http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing'
    a = 'http://schemas.openxmlformats.org/drawingml/2006/main'
    pic = 'http://schemas.openxmlformats.org/drawingml/2006/picture'
    # A largura segue a área útil da página A4 em retrato; a imagem permanece
    # integral, incluindo a barra de tarefas, sem corte ou alteração de pixels.
    scale = min(max_width / width, max_height / height)
    cx, cy = str(round(width * scale)), str(round(height * scale))
    p = paragraph(parent, align='center')
    p.remove(p.find(f'{{{W}}}r'))
    inline = node(node(node(p, W, 'r'), W, 'drawing'), wp, 'inline', {'distT': '0', 'distB': '0', 'distL': '0', 'distR': '0'})
    node(inline, wp, 'extent', {'cx': cx, 'cy': cy})
    node(inline, wp, 'docPr', {'id': str(number), 'name': f'Evidencia {number}'})
    node(node(inline, wp, 'cNvGraphicFramePr'), a, 'graphicFrameLocks', {'noChangeAspect': '1'})
    graphic = node(node(inline, a, 'graphic'), a, 'graphicData', {'uri': pic})
    picture = node(graphic, pic, 'pic')
    nonvisual = node(picture, pic, 'nvPicPr')
    node(nonvisual, pic, 'cNvPr', {'id': '0', 'name': f'Evidencia {number}.png'})
    node(nonvisual, pic, 'cNvPicPr')
    fill = node(picture, pic, 'blipFill')
    node(fill, a, 'blip', {f'{{{R}}}embed': rid})
    node(node(fill, a, 'stretch'), a, 'fillRect')
    shape = node(picture, pic, 'spPr')
    transform = node(shape, a, 'xfrm')
    node(transform, a, 'off', {'x': '0', 'y': '0'})
    node(transform, a, 'ext', {'cx': cx, 'cy': cy})
    node(node(shape, a, 'prstGeom', {'prst': 'rect'}), a, 'avLst')
    return p


def read_capture(folder, capture):
    name = capture.get('Arquivo', '')
    if not name or Path(name).name != name or '/' in name or '\\' in name or not name.lower().endswith('.png'):
        raise ValueError('CAMINHO_DE_CAPTURA_INVALIDO')
    base = (folder / 'evidencias').resolve()
    path = (base / name).resolve()
    if path.parent != base or not path.is_file():
        raise ValueError('ARQUIVO_DE_CAPTURA_AUSENTE_OU_FORA_DA_PASTA')
    payload = path.read_bytes()
    if capture.get('SHA256') and hashlib.sha256(payload).hexdigest().lower() != capture['SHA256'].lower():
        raise ValueError('HASH_DA_CAPTURA_DIVERGENTE')
    if len(payload) < 24 or payload[:8] != b'\x89PNG\r\n\x1a\n' or payload[12:16] != b'IHDR':
        raise ValueError('FORMATO_PNG_INVALIDO')
    width, height = struct.unpack('>II', payload[16:24])
    if width < 1 or height < 1:
        raise ValueError('DIMENSOES_PNG_INVALIDAS')
    return payload, width, height


def compact_png(payload):
    # Recompacta só IDAT: resolução, pixels, cores e metadados permanecem iguais.
    if payload[:8] != b'\x89PNG\r\n\x1a\n':
        return payload
    chunks, image_data = [], []
    position = 8
    while position < len(payload):
        if position + 12 > len(payload):
            return payload
        length = int.from_bytes(payload[position:position+4], 'big')
        end = position + length + 12
        if end > len(payload):
            return payload
        kind = payload[position+4:position+8]
        data = payload[position+8:end-4]
        if zlib.crc32(kind + data) & 0xffffffff != int.from_bytes(payload[end-4:end], 'big'):
            return payload
        chunks.append((kind, payload[position:end]))
        if kind == b'IDAT':
            image_data.append(data)
        position = end
    if not image_data or chunks[-1][0] != b'IEND':
        return payload
    try:
        decoder = zlib.decompressobj()
        # A compactação é opcional; imagens que excedam o orçamento ficam originais.
        limit = 64 * 1024 * 1024
        scanlines = decoder.decompress(b''.join(image_data), limit + 1)
        if len(scanlines) > limit or not decoder.eof or decoder.unused_data:
            return payload
        compressed = zlib.compress(scanlines, 9)
    except zlib.error:
        return payload
    replacement = struct.pack('>I', len(compressed)) + b'IDAT' + compressed + struct.pack('>I', zlib.crc32(b'IDAT' + compressed) & 0xffffffff)
    result = bytearray(payload[:8])
    inserted = False
    for kind, chunk in chunks:
        if kind == b'IDAT':
            if not inserted:
                result.extend(replacement)
                inserted = True
        else:
            result.extend(chunk)
    return bytes(result) if len(result) < len(payload) else payload


def regional_section_title(regional, metadata):
    if regional.casefold().startswith('ou='):
        boundary = text(metadata.get('LimiteBuscaOUSuperior'))
        if boundary and regional.casefold().endswith(',' + boundary.casefold()):
            regional = regional[:-len(boundary)-1]
        names = [part[3:].replace('\\,', ',') for part in re.split(r'(?<!\\),', regional)
                 if part.casefold().startswith('ou=')]
        names.reverse()
        return ' / '.join(name.replace('_', ' ') if i < len(names)-1 else name
                          for i, name in enumerate(names))
    return {'Bloco geral do dominio': 'Bloco geral do domínio', 'NAO_APLICAVEL': 'Falhas e limitações'}.get(regional, regional)


def evidence_title(control, group_title, metadata):
    if control.get('ServidorLocal'):
        server = control['ServidorLocal']
        return f"{server['Nome']} | {server['IP']} — {control['Titulo']}"
    kind = control.get('TipoEvidencia') or ''
    if kind.endswith('membros-diretos'):
        label = 'Grupos membros'
    elif kind.endswith('membros'):
        label = 'Grupos membros' if kind.startswith('bloqueio-') else 'Usuários'
    elif kind.endswith(('permissoes', 'delegacoes')):
        label = 'Permissões'
    elif kind.endswith('vinculo'):
        label = 'Vínculo'
    else:
        return group_title
    regional = control.get('Regional') or ''
    if regional.casefold().startswith('ou='):
        unit = regional_section_title(regional, metadata).rsplit(' / ', 1)[-1]
        return f'{unit} - {label} ({group_title})'
    return f'{group_title} - {label}'


def shared_group_explanation(control, bindings, units, metadata):
    sid = control.get('SIDGrupo')
    if len(units.get(sid, set())) < 2:
        return ''
    binding = bindings.get((sid, control.get('Regional')))
    if not binding:
        return ''
    count = binding.get('RegrasNoAlvo') or 0
    if not count:
        return ''
    source = regional_section_title(binding.get('OUReferenciaRegras') or control['Regional'], metadata)
    unit = regional_section_title(control['Regional'], metadata)
    rules = 'regra de permissão' if count == 1 else 'regras de permissão'
    identified = 'foi identificada' if count == 1 else 'foram identificadas'
    return (f'Motivo desta evidência na seção {unit}: {identified} {count} {rules} '
            f'para o grupo {control["Grupo"]} na OU {source}.')


def write_docx(report, path, folder):
    meta = report['Execucao']
    body = node(E.Element(f'{{{W}}}document'), W, 'body')
    author = 'Sentinel' if meta.get('ModoExecucao') == 'Mensal' else meta.get('Solicitante') or meta.get('ResponsavelElaboracao') or meta.get('Identidade') or 'Não informado'
    elaboration = date_text(meta.get('ElaboracaoEm') or meta.get('Inicio'), with_time=False)
    domain = meta.get('Dominio', 'Não informado')
    # Mantém a abertura como um único bloco. O Word não deve distribuir
    # as linhas da ficha por páginas separadas ao recalcular a paginação.
    cover = cover_table(body, [CONTENT_WIDTH])
    cover_row = node(cover, W, 'tr')
    node(node(cover_row, W, 'trPr'), W, 'cantSplit')
    cover_content = cover_cell(cover_row, CONTENT_WIDTH)
    for margin in cover_content.find(f'{{{W}}}tcPr/{{{W}}}tcMar'):
        margin.set(f'{{{W}}}w', '0')
    document_cover_header(cover_content, domain, author, elaboration)
    if meta.get('SomentePlanejamento'):
        paragraph(cover_content, 'SEM CAPTURAS — consulta de dados; revisão visual incompleta.', bold=True, color='C00000')
    elif report.get('Falhas'):
        paragraph(cover_content, f"COLETA COM PENDÊNCIAS — {len(items(report['Falhas']))} falha(s) registrada(s).", bold=True, color='C00000')
    document_collection_details(cover_content, meta)
    cover_separator(cover_content)
    cover_separator(body)
    # Estas OUs administrativas ficam na coleta técnica, fora das seções do DOCX.
    excluded_ous = {'block_rev_acesso', 'demitidos'}
    controls = [c for c in items(report.get('Controles'))
                if not any(part.strip().casefold().removeprefix('ou=') in excluded_ous
                           for part in re.split(r'(?<!\\),', c.get('Regional') or ''))]
    # Ordena os caminhos das OUs; preserva a sequência dos controles de cada unidade.
    def section_key(control):
        regional = control.get('Regional') or 'Bloco geral do domínio'
        name = regional_section_title(regional, meta)
        normalized = ''.join(c for c in unicodedata.normalize('NFD', name.casefold()) if not unicodedata.combining(c))
        kind = control.get('TipoEvidencia') or ''
        rank = 3 if kind == 'falhas' else 2 if kind.startswith('servidor-local-') else int(regional.casefold().startswith('ou='))
        return (rank, normalized, regional.casefold())
    controls.sort(key=section_key)
    numbers = {c.get('Id'): i for i, c in enumerate(controls, 1)}
    controls_by_id = {c.get('Id'): c for c in controls}
    bindings, units = {}, {}
    for control in controls:
        if control.get('TipoEvidencia') == 'suporte-vinculo' and items(control.get('Registros')):
            sid, regional = control.get('SIDGrupo'), control.get('Regional')
            bindings[(sid, regional)] = items(control['Registros'])[0]
            units.setdefault(sid, set()).add(regional)
    rels = [('rIdFooter', 'footer', 'footer.xml'), ('rIdSettings', 'settings', 'settings.xml'), ('rIdStyles', 'styles', 'styles.xml'),
            ('rIdBrandLogo', 'image', 'media/grupo-gps.png')]
    pictures, problems = {}, []
    original_image_bytes = 0
    current_regional = None
    local_section = False
    failure_section = False
    for index, control in enumerate(controls, 1):
        regional = control.get('Regional') or 'Bloco geral do domínio'
        kind = control.get('TipoEvidencia') or ''
        local = kind.startswith('servidor-local-') and control.get('ServidorLocal')
        failure = kind == 'falhas'
        if local:
            if not local_section:
                title(body, 'Servidores Locais')
                local_section = True
            if regional != current_regional:
                title(body, f"{local['Nome']} | {local['IP']}", 2)
                current_regional = regional
        elif failure:
            if not failure_section:
                title(body, 'Falhas da coleta')
                failure_section = True
        elif regional != current_regional:
            title(body, regional_section_title(regional, meta))
            current_regional = regional
        group_title = control.get('Grupo')
        if not group_title or group_title in {'NAO_IDENTIFICADO', 'NAO_APLICAVEL'}:
            group_title = 'Grupo não identificado' if group_title == 'NAO_IDENTIFICADO' else 'Falhas da coleta'
        label = control['Titulo'] if local else 'Evidências das falhas' if failure else evidence_title(control, group_title, meta)
        heading = title(body, f'{index} {label}', 3 if local else 2)
        node(heading, W, 'bookmarkStart', {f'{{{W}}}id': str(index), f'{{{W}}}name': f'Evidencia_{index}'})
        node(heading, W, 'bookmarkEnd', {f'{{{W}}}id': str(index)})
        explanation = shared_group_explanation(control, bindings, units, meta)
        if control.get('ConsultaParcial'):
            paragraph(body, 'Consulta parcial; consultar Falhas da coleta ao final.', color='C00000', bold=True)
        reused = control.get('ReutilizadaDe')
        if reused:
            if reused not in numbers:
                problems.append({'Controle': control.get('Id'), 'Codigo': 'ORIGEM_DA_REUTILIZACAO_NAO_ENCONTRADA'})
                paragraph(body, 'Falha: origem da evidência reaproveitada não encontrada.', color='C00000')
            else:
                origin = regional_section_title(controls_by_id[reused].get('Regional') or 'Bloco geral do domínio', meta)
                reference = paragraph(body, f'Membros de {group_title}: ')
                link = node(reference, W, 'hyperlink', {f'{{{W}}}anchor': f'Evidencia_{numbers[reused]}', f'{{{W}}}history': '1'})
                run = node(link, W, 'r')
                props = node(run, W, 'rPr')
                node(props, W, 'color', {f'{{{W}}}val': '0563C1'})
                node(props, W, 'u', {f'{{{W}}}val': 'single'})
                node(run, W, 't', text=safe_text(f'consultar o item {numbers[reused]}, na seção {origin}.'))
                if explanation:
                    paragraph(body, explanation, size=18, color='536775')
            continue
        captures = items(control.get('Capturas'))
        if not captures:
            message = control.get('FalhaCaptura') or ('PLANEJAMENTO_SEM_CAPTURAS' if meta.get('SomentePlanejamento') else 'EVIDENCIA_VISUAL_NAO_DISPONIVEL')
            paragraph(body, 'Evidência não capturada; consultar Falhas da coleta ao final.', color='C00000')
            problems.append({'Controle': control.get('Id'), 'Codigo': message})
        for capture in captures:
            try:
                payload, width, height = read_capture(folder, capture)
            except (OSError, ValueError) as error:
                code = str(error) if isinstance(error, ValueError) else 'FALHA_DE_LEITURA_DA_CAPTURA'
                problems.append({'Controle': control.get('Id'), 'Codigo': code})
                paragraph(body, 'Evidência indisponível; consultar Falhas da coleta ao final.', color='C00000')
                continue
            number = len(pictures) + 1
            rid = f'rIdImage{number}'
            target = f'media/evidencia{number}.png'
            original_image_bytes += len(payload)
            pictures[target] = compact_png(payload)
            rels.append((rid, 'image', target))
            image = image_paragraph(body, rid, number, width, height)
            if explanation:
                image.find(f'{{{W}}}pPr/{{{W}}}keepNext').set(f'{{{W}}}val', '1')
                caption = paragraph(body, explanation, size=18, color='536775')
                node(caption.find(f'{{{W}}}pPr'), W, 'keepLines', {f'{{{W}}}val': '1'})
    failures = items(report.get('Falhas')) + [dict(Etapa='MONTAGEM', Alvo=p.get('Controle'), Codigo=p.get('Codigo')) for p in problems]
    if failures:
        if not failure_section:
            title(body, 'Falhas da coleta')
        seen = set()
        for failure in failures:
            key = tuple(text(failure.get(k)) for k in ['Etapa', 'Alvo', 'Codigo', 'SID'])
            if key[1:] in seen:
                continue
            seen.add(key[1:])
            paragraph(body, ' | '.join(value for value in key if value), size=19)
    section = node(body, W, 'sectPr')
    node(section, W, 'footerReference', {f'{{{W}}}type': 'default', f'{{{R}}}id': 'rIdFooter'})
    node(section, W, 'pgSz', {f'{{{W}}}w': str(PAGE_WIDTH), f'{{{W}}}h': str(PAGE_HEIGHT), f'{{{W}}}orient': 'portrait'})
    node(section, W, 'pgMar', {f'{{{W}}}top': '900', f'{{{W}}}right': str(PAGE_MARGIN), f'{{{W}}}bottom': '800', f'{{{W}}}left': str(PAGE_MARGIN), f'{{{W}}}header': '250', f'{{{W}}}footer': '300', f'{{{W}}}gutter': '0'})
    footer_xml = E.Element(f'{{{W}}}ftr')
    collection_time = date_text(meta.get('InicioConsultas') or meta.get('Inicio'))
    byline = 'Gerado por Sentinel' if author == 'Sentinel' else 'Gerado por ' + safe_text(author) + ' - Sentinel'
    cover_paragraph(footer_xml, byline + ' - ' + collection_time, size=16, color='59666E', after=40, align='center')
    pagination = cover_paragraph(footer_xml, 'Classificação: Restrita | Página ', size=14, color='59666E', after=0, align='center')
    for field, cached in [('PAGE', '1'), ('NUMPAGES', '—')]:
        if field == 'NUMPAGES':
            run = node(pagination, W, 'r')
            node(node(run, W, 'rPr'), W, 'sz', {f'{{{W}}}val': '14'})
            node(run, W, 't', {'{http://www.w3.org/XML/1998/namespace}space': 'preserve'}, ' de ')
        simple = node(pagination, W, 'fldSimple', {f'{{{W}}}instr': field})
        run = node(simple, W, 'r')
        style = node(run, W, 'rPr')
        node(style, W, 'rFonts', {f'{{{W}}}ascii': 'Arial', f'{{{W}}}hAnsi': 'Arial'})
        node(style, W, 'color', {f'{{{W}}}val': '59666E'})
        node(style, W, 'sz', {f'{{{W}}}val': '14'})
        node(run, W, 't', text=cached)
    # O estilo do parágrafo também define o tamanho dos campos recalculados
    # pelo Word, evitando que os números herdem a fonte maior do corpo.
    node(pagination.find(f'{{{W}}}pPr'), W, 'rPr').append(E.Element(f'{{{W}}}sz', {f'{{{W}}}val': '14'}))
    pagination.find(f'{{{W}}}pPr').insert(0, E.Element(f'{{{W}}}pStyle', {f'{{{W}}}val': 'AuditFooter'}))
    styles = E.Element(f'{{{W}}}styles')
    footer_style = node(styles, W, 'style', {f'{{{W}}}type': 'paragraph', f'{{{W}}}styleId': 'AuditFooter'})
    node(footer_style, W, 'name', {f'{{{W}}}val': 'Rodapé da auditoria'})
    footer_font = node(footer_style, W, 'rPr')
    node(footer_font, W, 'rFonts', {f'{{{W}}}ascii': 'Arial', f'{{{W}}}hAnsi': 'Arial'})
    node(footer_font, W, 'color', {f'{{{W}}}val': '59666E'})
    node(footer_font, W, 'sz', {f'{{{W}}}val': '14'})
    node(footer_font, W, 'szCs', {f'{{{W}}}val': '14'})
    settings = E.Element(f'{{{W}}}settings')
    # PAGE/NUMPAGES sao campos internos de paginacao. Nao solicitar uma
    # atualizacao global ao abrir, que pode provocar o aviso de campos do Word.
    types = [('word/document.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml'), ('word/footer.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml'), ('word/settings.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml')]
    types.append(('word/styles.xml', 'application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml'))
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as package:
        document = E.Element(f'{{{W}}}document')
        document.append(body)
        package.writestr('word/document.xml', xml(document))
        package.writestr('word/footer.xml', xml(footer_xml))
        package.writestr('word/settings.xml', xml(settings))
        package.writestr('word/styles.xml', xml(styles))
        package.writestr('_rels/.rels', relationships([('rId1', 'officeDocument', 'word/document.xml')]))
        package.writestr('word/_rels/document.xml.rels', relationships(rels))
        package.writestr('[Content_Types].xml', content_types([('rels', 'application/vnd.openxmlformats-package.relationships+xml'), ('xml', 'application/xml'), ('png', 'image/png')], types))
        package.writestr('word/media/grupo-gps.png', BRAND_PATH.read_bytes())
        for name, payload in pictures.items():
            package.writestr('word/' + name, payload)
    return {'ImagensIncorporadas': len(pictures), 'PendenciasMontagem': problems,
            'CompactacaoImagens': 'PNG_SEM_PERDA', 'BytesImagensAntes': original_image_bytes,
            'BytesImagensDepois': sum(len(payload) for payload in pictures.values())}


def validate_package(path):
    with zipfile.ZipFile(path) as package:
        if package.testzip() is not None:
            raise ValueError('PACOTE_OFFICE_INVALIDO')
        for name in package.namelist():
            if name.endswith(('.xml', '.rels')):
                E.fromstring(package.read(name))


def generate(source, only_users=False, only_evidence=False):
    source = Path(source).resolve()
    report = json.loads(source.read_text(encoding='utf-8-sig'))
    if not isinstance(report.get('Execucao'), dict):
        raise ValueError('COLETA_SEM_METADADOS')
    if only_users and only_evidence:
        raise ValueError('SAIDA_DA_MONTAGEM_INVALIDA')
    if not only_evidence and 'ExportacaoUsuarios' not in report:
        raise ValueError('COLETA_ANTERIOR_SEM_EXPORTACAO_USUARIOS_EXECUTE_PREPARAR_REVISAO_AD')
    folder = source.parent
    files = []
    result = {'Classificacao': 'RESTRITA', 'Coleta': source.name, 'GeradoEm': datetime.now().astimezone().isoformat(), 'Resultados': {}, 'Falhas': []}
    artifacts = [] if only_evidence else [('xlsx', write_xlsx, 'Usuarios-AD')]
    if not only_users:
        artifacts.append(('docx', write_docx, 'Revisao-Acessos-AD'))
    for extension, writer, basename in artifacts:
        final = folder / (basename + '.' + extension)
        temporary = final.with_suffix(final.suffix + '.tmp')
        try:
            data = writer(report, temporary, folder) if extension == 'docx' else writer(report, temporary)
            validate_package(temporary)
            try:
                temporary.replace(final)
            except PermissionError:
                # Word/Excel pode manter o arquivo anterior aberto. Publicar uma
                # nova versao preserva o documento em uso e a montagem concluida.
                suffix = datetime.now().astimezone().strftime('%Y%m%d-%H%M%S-%f')
                final = folder / (f'{basename}-Atualizada-{suffix}.' + extension)
                temporary.replace(final)
            files.append(final)
            result['Resultados'][extension] = {'Arquivo': final.name, 'SHA256': hashlib.sha256(final.read_bytes()).hexdigest(), 'ValidacaoEstrutural': 'OK', 'Detalhes': data}
        except (OSError, ValueError, KeyError, TypeError, E.ParseError, zipfile.BadZipFile):
            temporary.unlink(missing_ok=True)
            result['Falhas'].append({'Etapa': 'MONTAGEM_' + extension.upper(), 'Codigo': 'FALHA_NA_MONTAGEM_OU_VALIDACAO_CONSULTE_JSON_ORIGINAL'})
    pending = result['Resultados'].get('docx', {}).get('Detalhes', {}).get('PendenciasMontagem', [])
    user_state = (report.get('ExportacaoUsuarios') or {}).get('Resumo', {}).get('Estado', '')
    partial = any(c.get('ConsultaParcial') or c.get('FalhaCaptura') for c in items(report.get('Controles')))
    if 'ColetaServidoresLocais' in report and report['ColetaServidoresLocais'].get('Estado') != 'CONCLUIDO':
        partial = True
    if only_users:
        result['Estado'] = 'EXPORTACAO_COM_PENDENCIAS' if result['Falhas'] or user_state.startswith('INCOMPLETO') or not user_state else 'EXTRACAO_USUARIOS_GERADA'
    elif only_evidence:
        result['Estado'] = 'EVIDENCIAS_AD_COM_PENDENCIAS' if result['Falhas'] or pending or partial or report.get('Falhas') or report['Execucao'].get('SomentePlanejamento') else 'EVIDENCIAS_AD_GERADAS'
    else:
        success = 'GERADO_NO_ESCOPO_AD' if 'ColetaServidoresLocais' in report else 'GERADO_NO_ESCOPO_AD_SEM_COLETA_LOCAL_DE_SERVIDORES'
        result['Estado'] = 'GERADO_COM_PENDENCIAS' if result['Falhas'] or pending or partial or report.get('Falhas') or report['Execucao'].get('SomentePlanejamento') or user_state.startswith('INCOMPLETO') or not user_state else success
    result['ExtracaoUsuarios'] = (report.get('ExportacaoUsuarios') or {}).get('Resumo', {})
    manifest = 'Exportacao-Usuarios-Gerada.json' if only_users else 'Evidencias-AD-Geradas.json' if only_evidence else 'Documentos-Gerados.json'
    (folder / manifest).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    with (folder / 'Resumo.txt').open('a', encoding='utf-8') as summary:
        summary.write('\nMontagem: ' + result['Estado'] + '\n')
        summary.writelines('Arquivo: ' + path.name + '\n' for path in files)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Gera DOCX e XLSX da revisao AD, sem nova consulta ou captura.')
    parser.add_argument('coleta', type=Path)
    parser.add_argument('--somente-usuarios', action='store_true', help='Gera somente a planilha de usuarios da coleta, sem remontar o DOCX.')
    parser.add_argument('--somente-evidencias', action='store_true', help='Gera somente o DOCX com as evidencias do AD.')
    args = parser.parse_args()
    try:
        result = generate(args.coleta, only_users=args.somente_usuarios, only_evidence=args.somente_evidencias)
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit('Falha ao ler a coleta. Verifique o JSON da execucao completa; dados brutos foram omitidos.')
    print('Montagem: ' + result['Estado'])
    for entry in result['Resultados'].values():
        print('Arquivo: ' + str(args.coleta.resolve().parent / entry['Arquivo']))
    raise SystemExit(1 if result['Falhas'] else 0)
