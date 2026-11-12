"""Executa as tarefas descobertas usando as rotinas nativas existentes."""
from pathlib import Path
import aduc_bot as bot


def capture_dynamic(pid, region, inventory, collection):
    slots = {s['slot']: s for s in inventory['slots'] if s['secao'] == region['secao']}
    admins = bot.resolve_ad_group('Domain Admins', collection['Grupos'])
    for task in region['tarefas']:
        if task['tipo'] == 'servidores':
            from server_inventory_bot import capture_servers
            allocated = [slots[s] for s in task['slots']]
            if len(allocated) != 1:
                raise ValueError('Tarefa de servidores sem posição de evidência única.')
            capture_servers(pid, task, allocated[0]['slot'])
            continue
        group = bot.resolve_ad_group(task['grupo'], collection['Grupos'])
        allocated = [slots[s] for s in task['slots']]
        ou = task['ou']
        ou_name = ou.split(',', 1)[0][3:]
        current = dict(region, ou_atual=[ou], grupos_suporte_modelo=[group])
        bot.publish_detail('Evidência do Active Directory', target=f"{region['secao']} / {group}")
        try:
            if task['tipo'] == 'matriz':
                deny = bot.resolve_ad_group(task['bloqueio'], collection['Grupos'])
                bot.capture_matrix(pid, current, allocated, group, admins, deny)
            elif task['tipo'] == 'suporte':
                bot.capture_region(pid, current, allocated + [None, None], group, '', include_deny=False)
            elif task['tipo'] == 'bloqueio':
                bot.capture_region(pid, current, [None, None, None] + allocated, group, group, include_support=False)
            else:
                raise ValueError('Tipo de tarefa AD desconhecido.')
        finally:
            for name in (f'Configurações de Segurança Avançadas de {ou_name}',
                         f'Propriedades de {ou_name}', f'Propriedades de {group}', f'Propriedades de {admins}'):
                try:
                    bot.close(pid, name)
                except Exception:
                    pass
