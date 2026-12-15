"""Opt-in VM authority. SQL mode never consults or recreates the legacy data file."""

import json
import os
from pathlib import Path

from services.vm_repository import VMRepository, VMRepositoryError, VMCredentials

CONFIG_PATH = Path(__file__).resolve().parents[1] / 'instance/vm-storage.json'
REQUIRED_PATH = CONFIG_PATH.with_name('vm-sql-only.json')


def enabled():
    required = False
    try:
        required = REQUIRED_PATH.exists()
        if required:
            guard = json.loads(REQUIRED_PATH.read_text(encoding='utf-8-sig'))
            if (not isinstance(guard, dict) or set(guard) != {'version'}
                    or type(guard['version']) is not int or guard['version'] != 1):
                raise VMRepositoryError()
        settings = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        if required:
            raise VMRepositoryError() from None
        return False
    except (OSError, ValueError):
        raise VMRepositoryError() from None
    if not isinstance(settings, dict) or set(settings) != {'backend'}:
        raise VMRepositoryError()
    if settings['backend'] == 'legacy' and not required:
        return False
    if (settings['backend'] != 'postgresql' or not required
            or os.environ.get('COMPUTERNAME', '').upper() != 'RIGEL'
            or os.environ.get('SENTINEL_RUNTIME_MODE', 'production').strip().lower() != 'production'):
        raise VMRepositoryError()
    return True


def repository():
    if not enabled():
        raise VMRepositoryError()
    return VMRepository(require_activation=True)


def regional_code(label):
    if isinstance(label, str) and label.strip().casefold() == 'rio de janeiro':
        return 'REG_RIO_DE_JANEIRO'
    # All other codes must already be exact; the repository checks the active FK.
    return label


def list_native():
    return [record.native() for record in repository().list()]


def create(name, ip, username, password, regional, description='', **extra):
    record = repository().create({'name': name, 'ip': ip, 'regional': regional,
                                 'description': description, **extra}, regional_code(regional),
                                 credentials=VMCredentials(username, password))
    return record.native()


def remove(vm_id):
    repo = repository()
    record = repo.get(vm_id)
    repo.delete(vm_id, expected_revision=record.revision)


def credentials(vm):
    if not isinstance(vm, dict):
        raise VMRepositoryError('dados_invalidos')
    repo = repository()
    if not vm.get('ip'):
        raise VMRepositoryError('dados_invalidos')
    _, value = repo.target(vm.get('id'), expected_ip=vm['ip'])
    return value.username, value.password


def declare(vm_id, fields, *, expected_ip, origin):
    return repository().update_declarations(vm_id, fields, origin=origin, expected_ip=expected_ip).native()


def verify(vm_id, online, details):
    """Callbacks are invoked only after SQL lookup; a changed IP rejects late results."""
    from datetime import datetime, timezone
    repo = repository()
    record, access = repo.target(vm_id)
    ip = record.catalog['ip']
    try:
        reachable = online(ip)
        fields = {'status': 'Running' if reachable else 'Unreachable',
                  'last_check': datetime.now(timezone.utc).isoformat()}
        if reachable:
            result = details(ip, access.username, access.password)
            if result.get('success'):
                info = result['details']
                fields.update({key: info[key] for key in ('operatingSystem', 'processors', 'memory') if key in info})
                fields['details'] = info
    except Exception:
        # Remote exceptions can contain access data; never log or return their text.
        raise VMRepositoryError() from None
    vm = repo.update_declarations(vm_id, fields, origin='vm_manager_declarado', expected_ip=ip).native()
    return {'success': True, 'message': 'Verificacao declarada gravada no SQL.', 'vm': vm}


def http_error(error):
    """Only called for a repository/configuration failure, never a successful empty list."""
    from flask import jsonify
    status = {'conflito': 409, 'nao_encontrada': 404, 'dados_invalidos': 400,
              'vinculo_invalido': 400}.get(error.code, 503)
    return jsonify({'success': False, 'message': str(error), 'code': error.code}), status
