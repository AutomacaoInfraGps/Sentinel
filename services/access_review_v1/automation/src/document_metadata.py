"""Identifica a coleta real sem usar o usuario web nem guardar credenciais."""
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
    return {'responsavel':identity,'coletor':socket.gethostname(),
            'ambiente':os.environ.get('USERDNSDOMAIN') or os.environ.get('USERDOMAIN'),
            'inicio':datetime.now().astimezone().isoformat(timespec='seconds')}
