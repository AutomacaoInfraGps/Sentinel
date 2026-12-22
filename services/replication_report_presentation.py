"""Escaped primary report for the consolidated HTML; never reads legacy artifacts."""

from html import escape

from services import replication_report_storage as storage
from services.replication_view import build_replication_view


def primary_report():
    try:
        if not storage.enabled():
            return None
        view = build_replication_view(storage.selected_payload())
    except Exception:
        return {'html': '<div class="error-container">Replicacao indisponivel. Nenhuma ausencia de falhas confirmada.</div>',
                'available': False, 'ok': 0, 'problem': 0, 'controllers': 0, 'unknown': 0,
                'operational_errors': 0, 'errors': [], 'status': 'Indisponivel'}
    rows = []
    for row in view['rows']:
        values = (row['name'], row['section'], row['state'], row['delta'],
                  str(row['failures']) if row['failures'] is not None else '-',
                  str(row['total']) if row['total'] is not None else '-', row['detail'])
        rows.append('<tr>' + ''.join('<td>' + escape(value) + '</td>' for value in values) + '</tr>')
    errors = ''.join('<li>' + escape(error) + '</li>' for error in view['errors'])
    status = ('Erro / alerta' if view['problem'] or view['errors'] else
              'Inconclusivo' if view['unknown'] or not view['rows'] else 'Sem falhas no resumo')
    markup = ('<p>' + escape(status) + '</p><p>Horario declarado: ' + escape(view['timestamp'] or 'Nao informado')
              + '</p><table class="tabela"><thead><tr><th>Controlador</th><th>Secao</th><th>Resultado</th>'
              '<th>Delta</th><th>Falhas</th><th>Total</th><th>Detalhes</th></tr></thead><tbody>'
              + ''.join(rows) + '</tbody></table><h3>Erros operacionais: ' + str(len(view['errors']))
              + '</h3><ul>' + errors + '</ul>')
    return {'html': markup, 'available': True, 'ok': view['ok'], 'problem': view['problem'],
            'controllers': view['controllers'], 'unknown': view['unknown'],
            'operational_errors': len(view['errors']), 'errors': list(view['errors']), 'status': status}
