"""Resultado operacional separado do aceite da revisão."""
SUCCESS, WARNING, FAILED = 'success', 'warning', 'failed'


def exit_code(result):
    """2 é exclusivamente alerta; falhas nunca são convertidas em sucesso."""
    if result.get('code') in ('REVIEW_BUSY', 'DESKTOP_BUSY'):
        return 3
    if result.get('success'):
        return 0
    if result.get('outcome') == 'cancelled':
        return 0  # Encerramento solicitado e confirmado; não aprova a revisão.
    return 2 if result.get('outcome') == WARNING else 1


def classify(rows):
    if rows and all(row['status'] == 'OK' for row in rows):
        return SUCCESS
    if rows and all(row['status'] == 'OK' or row.get('partial_documents_valid') for row in rows):
        return WARNING
    return FAILED
