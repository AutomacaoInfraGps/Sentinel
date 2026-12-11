"""Gera XLSX local sem interpretar os valores do AD como formulas."""
import json
import sys
from pathlib import Path
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from collections import Counter


def export(source: Path, target: Path):
    data = json.loads(source.read_text(encoding='utf-8-sig'))
    records = data['usuarios']
    if len(records) != data['quantidade']:
        raise ValueError('Contagem de usuarios inconsistente.')
    if any(record.get('Ativo') is not True for record in records):
        raise ValueError('Exportacao interrompida: conta nao habilitada no resultado.')
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Usuarios AD ativos'
    headers = ['Nome', 'Login', 'UPN', 'Email', 'Departamento', 'Cargo', 'Ativo', 'DN', 'Localizacao AD']
    sheet.append(headers)
    for row_index, record in enumerate(sorted(records, key=lambda row: (str(row.get('Departamento') or '').casefold(), str(row.get('Nome') or '').casefold(), str(row.get('Login') or '').casefold())), 2):
        location = str(record.get('DN') or '').split(',', 1)[-1]
        sheet.append([location if key == 'Localizacao AD' else ('Sim' if record[key] else 'Nao') if key == 'Ativo' else record.get(key) or '' for key in headers])
        for column_index in range(1, len(headers) + 1):
            cell = sheet.cell(row_index, column_index)
            cell.data_type = 's'
            if row_index % 2 == 0:
                cell.fill = PatternFill('solid', fgColor='EAF2F8')
    for cell in sheet[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='0A4A63')
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in zip('ABCDEFGHI', [36, 26, 42, 42, 30, 35, 12, 65, 65]):
        sheet.column_dimensions[column].width = width
    sheet.sheet_view.zoomScale = 85
    sheet.print_title_rows = '1:1'
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = 'landscape'
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    summary = workbook.create_sheet('Resumo por departamento')
    summary.append(['Departamento', 'Usuarios ativos'])
    counts = Counter(str(row.get('Departamento') or 'Nao informado') for row in records)
    for department, count in sorted(counts.items(), key=lambda item: item[0].casefold()):
        summary.append([department, count])
        summary.cell(summary.max_row, 1).data_type = 's'
    summary.freeze_panes = 'A2'
    summary.auto_filter.ref = summary.dimensions
    summary.column_dimensions['A'].width = 55
    summary.column_dimensions['B'].width = 20
    info = workbook.create_sheet('Coleta')
    for row in [('Gerado por', 'GPS - Sentinel'), ('Data e hora', data['coleta']),
                ('Total', len(records)), ('Escopo', 'Todos os usuarios do dominio, sem restricao de grupo'), ('Filtro', 'userAccountControl: bit ACCOUNTDISABLE desativado'),
                ('Exclusao', 'GGS_Suporte_Instalacao_Dominio: membros diretos, indiretos e grupo primario')]:
        info.append(row)
    info.column_dimensions['A'].width = 22
    info.column_dimensions['B'].width = 100
    info.append(['Contas consultadas', data.get('contas_consultadas', len(records))])
    info.append(['Contas sem status', data.get('contas_sem_status', 0)])
    info.append(['Resultado', 'PARCIAL: contas sem status nao foram classificadas. Verificar leitura de userAccountControl.' if data.get('contas_sem_status') else 'Completo'])
    sheet.oddFooter.center.text = 'Gerado por GPS - Sentinel - ' + data['coleta']
    for page in workbook.worksheets:
        last_column = page.max_column
        last_row = page.max_row
        page.insert_rows(1)
        page.merge_cells(start_row=1, start_column=1, end_row=1, end_column=last_column)
        label = page.cell(1, 1, 'Classificação: RESTRITA')
        label.font = Font(size=20, bold=True, color='FFFFFF')
        label.fill = PatternFill('solid', fgColor='0A4A63')
        page.row_dimensions[1].height = 32
        if page.auto_filter.ref:
            page.auto_filter.ref = f'A2:{page.cell(last_row + 1, last_column).coordinate}'
        page.freeze_panes = 'A3' if page != info else 'A2'
        page.print_title_rows = '1:2' if page != info else '1:1'
        for footer in (page.oddFooter, page.evenFooter, page.firstFooter):
            footer.center.text = 'Classificação: RESTRITA\nGerado por GPS - Sentinel - ' + data['coleta']
    temporary = target.with_suffix('.tmp.xlsx')
    try:
        workbook.save(temporary)
        check = load_workbook(temporary, read_only=True)
        assert check.worksheets[0].max_row == len(records) + 2
        check.close()
        temporary.replace(target)
    finally:
        workbook.close()
        temporary.unlink(missing_ok=True)



def validate_xlsx(path: Path) -> dict:
    """Confere planilha completa antes da publicacao no Sentinel."""
    from zipfile import ZipFile
    from xml.etree import ElementTree as ET
    result = {'arquivo': str(path.resolve()), 'valido': False, 'erro': None}
    book = None
    try:
        with ZipFile(path) as package:
            if package.testzip():
                raise ValueError('Planilha com entrada ZIP corrompida.')
            for name in package.namelist():
                if name.endswith(('.xml', '.rels')):
                    ET.fromstring(package.read(name))
        book = load_workbook(path, read_only=True, data_only=False)
        sheet = book['Usuarios AD ativos']
        info = dict(book['Coleta'].iter_rows(min_row=2, min_col=1, max_col=2, values_only=True))
        if any(page.cell(1, 1).value != 'Classificação: RESTRITA' for page in book.worksheets):
            raise ValueError('Rotulo de classificacao ausente.')
        if info.get('Resultado') != 'Completo' or info.get('Contas sem status') != 0:
            raise ValueError('A extracao de usuarios esta incompleta.')
        rows = list(sheet.iter_rows(min_row=2, values_only=True))
        if not rows or rows[0][:7] != ('Nome', 'Login', 'UPN', 'Email', 'Departamento', 'Cargo', 'Ativo'):
            raise ValueError('Cabecalhos inesperados na planilha.')
        if len(rows)-1 != info.get('Total') or any(row[6] != 'Sim' for row in rows[1:]):
            raise ValueError('Contagem ou status dos usuarios invalido.')
        if any(cell.data_type == 'f' for row in sheet.iter_rows() for cell in row):
            raise ValueError('Formula inesperada nos registros do AD.')
        result['valido'] = True
    except Exception as error:
        result['erro'] = str(error)
    finally:
        if book is not None:
            book.close()
    return result

if __name__ == '__main__':
    export(Path(sys.argv[1]), Path(sys.argv[2]))
