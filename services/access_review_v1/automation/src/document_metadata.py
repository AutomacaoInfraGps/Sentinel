"""Separa autoria recebida do back da identidade tecnica da coleta."""
import ctypes
from datetime import datetime
import getpass
import os
import socket
import sys


def collection_metadata():
    identity = None
    if sys.platform == 'win32':
        size = ctypes.c_ulong(1024)
        value = ctypes.create_unicode_buffer(size.value)
        if ctypes.windll.secur32.GetUserNameExW(2,value,ctypes.byref(size)):
            identity = value.value
    else:
        identity = getpass.getuser()
    trigger = os.environ.get('SENTINEL_ACCESS_REVIEW_TRIGGER')
    requester = os.environ.get('SENTINEL_ACCESS_REVIEW_REQUESTER', '').strip()
    if trigger not in (None, '', 'manual', 'monthly') or (trigger == 'manual' and not requester):
        raise ValueError('Contexto de autoria indisponivel.')
    author = 'Sentinel' if trigger == 'monthly' else requester or identity
    return {'responsavel':author,'solicitante':requester if trigger == 'manual' else None,
            'acionamento':trigger or 'manual','coletor':socket.gethostname(),
            'ambiente':os.environ.get('USERDNSDOMAIN') or os.environ.get('USERDOMAIN'),
            'inicio':datetime.now().astimezone().isoformat(timespec='seconds')}
