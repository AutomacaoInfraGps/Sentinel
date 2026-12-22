"""Credential-free inventory projection; no network, secret store or SQL access."""

FIELDS = (
    'id', 'nome', 'ip', 'tipo', 'tipo_monitoramento', 'modelo', 'funcao',
    'sistema_operacional', 'status', 'ativo', 'ultima_verificacao', 'tempo_resposta',
    'coletado_em', 'coleta_status_confirmada', 'coleta_status_origem',
    'conectividade_desatualizada', 'tentativa_conectividade_em', 'em_manutencao',
)


def build_inventory(catalog, allowed, project):
    rows = []
    for code, regional in (catalog.get('regionais') or {}).items():
        if code not in allowed or not isinstance(regional, dict):
            continue
        for server in regional.get('servidores') or []:
            if not isinstance(server, dict):
                continue
            # Strip unknown fields before and after overlay: never expose credentials.
            safe = project({**{field: server[field] for field in FIELDS if field in server}, 'regional': code})
            row = {field: safe[field] for field in FIELDS if field in safe}
            row['regional'] = code
            row['regional_nome'] = regional.get('nome') or code
            if row.get('ativo') is False:
                row['status'] = 'inativo'
            elif row.get('em_manutencao') is True:
                row['status'] = 'maintenance'
            else:
                row['status'] = str(row.get('status') or 'unknown').lower()
                if row['status'] in ('inactive', 'disabled'):
                    row['status'] = 'inativo'
            rows.append(row)
    return sorted(rows, key=lambda row: (row['regional'], str(row.get('nome') or '').casefold()))
