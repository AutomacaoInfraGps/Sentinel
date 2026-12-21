"""Server choices are names, never caller-supplied WinRM destinations or commands."""
import ipaddress
import re

NAME = re.compile(r'(?=.{1,253}\Z)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*\Z')
LINUX = re.compile(r'\b(?:linux|ubuntu|debian|centos|rhel|red[\s_-]*hat|rocky|almalinux|fedora|suse|opensuse|alpine)\b', re.IGNORECASE)


def normalize_selection(value):
    if value is None:
        return None  # all; [] explicitly requests AD without local servers
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError('Selecione até 100 servidores.')
    result = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError('Seleção de servidores inválida.')
        name = item.strip().lower()
        if not NAME.fullmatch(name):
            raise ValueError('Seleção de servidores inválida.')
        try:
            ipaddress.ip_address(name)
        except ValueError:
            pass
        else:
            raise ValueError('Selecione nomes de servidores, não endereços IP.')
        if name not in result:
            result.append(name)
    return result


def server_choices(root, sentinel=()):
    """Only the authorized Sentinel inventory supplies choices; no AD/WinRM on browsing."""
    rows = {}
    def add(name, source):
        try:
            key = normalize_selection([name])[0]
        except (ValueError, IndexError):
            return
        short = key.split('.')[0]
        entry = rows.setdefault(short, {'id': key, 'name': short.upper(), 'sources': []})
        if source not in entry['sources']:
            entry['sources'].append(source)
    for server in sentinel:
        is_linux = any(LINUX.search(str(server.get(field, ''))) for field in ('sistema_operacional', 'tipo'))
        if server.get('ativo') is not False and not is_linux:
            add(server.get('nome'), 'Sentinel')
    return sorted(rows.values(), key=lambda row: row['name'])
