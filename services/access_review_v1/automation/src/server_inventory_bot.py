"""Captura listas reais de servidores no ADUC com conferência dos nomes."""
import ctypes
import time
from ctypes import wintypes
import unicodedata

import aduc_list as native
from aduc_bot import run_python, wait_for, capture
from aduc_windows import children, only, top_windows, user32


class HDITEMW(ctypes.Structure):
    _fields_=[('mask',wintypes.UINT),('cxy',ctypes.c_int),('pszText',ctypes.c_void_p),
              ('hbm',wintypes.HANDLE),('cchTextMax',ctypes.c_int),('fmt',ctypes.c_int),
              ('lParam',ctypes.c_ssize_t),('iImage',ctypes.c_int),('iOrder',ctypes.c_int),
              ('type',wintypes.UINT),('pvFilter',ctypes.c_void_p),('state',wintypes.UINT)]


def list_names(pid, hwnd, header=False):
    process=native.kernel32.OpenProcess(native.PROCESS_VM_OPERATION|native.PROCESS_VM_READ|native.PROCESS_VM_WRITE,False,pid)
    native.check(process,'OpenProcess')
    remote=native.kernel32.VirtualAllocEx(process,None,4096,native.MEM_COMMIT|native.MEM_RESERVE,native.PAGE_READWRITE)
    try:
        native.check(remote,'VirtualAllocEx')
        written=ctypes.c_size_t()
        names=[]
        for index in range(user32.SendMessageW(hwnd,0x1200 if header else 0x1004,0,0)):
            request=HDITEMW() if header else native.LVITEMW()
            if header:request.mask=2
            else:request.iSubItem=0
            request.pszText=remote+512;request.cchTextMax=1000
            native.check(native.kernel32.WriteProcessMemory(process,remote,ctypes.byref(request),ctypes.sizeof(request),ctypes.byref(written)),'WriteProcessMemory')
            length=user32.SendMessageW(hwnd,0x120B if header else 0x1073,index,remote)
            if header:native.check(length,'HDM_GETITEMW')
            buffer=ctypes.create_unicode_buffer(1000)
            native.check(native.kernel32.ReadProcessMemory(process,remote+512,buffer,2000,ctypes.byref(written)),'ReadProcessMemory')
            names.append(buffer.value if header else buffer.value[:length])
        return names
    finally:
        if remote:native.kernel32.VirtualFreeEx(process,remote,0,native.MEM_RELEASE)
        native.kernel32.CloseHandle(process)


def capture_servers(pid, task, slot):
    from prefix_bot import archive_excess
    from auditoria_linux_web import largest_monitor
    main=only(top_windows(pid),cls='MMCMainFrame')
    monitor=largest_monitor()
    if monitor:
        user32.ShowWindow(main['hwnd'],9)
        user32.MoveWindow(main['hwnd'],monitor['x'],monitor['y'],monitor['width'],monitor['height'],True)
    user32.ShowWindow(main['hwnd'],3)
    tree=only(children(main['hwnd']),cls='SysTreeView32')
    run_python('aduc_tree.py',pid,tree['hwnd'],'--select',task['caminho'])
    expected={name.casefold() for name in task['servidores']}
    def loaded():
        lists=[x for x in children(main['hwnd']) if x['class']=='SysListView32' and user32.IsWindowVisible(x['hwnd'])]
        for view in lists:
            names={name.casefold() for name in list_names(pid,view['hwnd'])}
            if expected<=names:return view
        return None
    view=wait_for(loaded,'lista de servidores completa no ADUC',30)
    hwnd=view['hwnd']
    # Expõe o nome completo e reserva a maior parte da lista para a descrição.
    user32.GetClientRect.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype=wintypes.BOOL
    rect=wintypes.RECT();native.check(user32.GetClientRect(hwnd,ctypes.byref(rect)),'GetClientRect')
    header=user32.SendMessageW(hwnd,0x101F,0,0)
    headers=list_names(pid,header,True)
    name_width=max(180,max((len(n) for n in task['servidores']),default=10)*9+24)
    clean=lambda value:''.join(c for c in unicodedata.normalize('NFKD',value.casefold()) if c.isalnum())
    labels=[clean(h) for h in headers]
    widths=[name_width if h in ('nome','name') else 110 if h in ('tipo','type') else 160 if h in ('site',) else 140 if h.startswith(('tipodecontr','domaincontroller')) else 0 for h in labels]
    if 'descricao' in labels or 'description' in labels:
        description=labels.index('descricao') if 'descricao' in labels else labels.index('description')
        widths[description]=max(200,rect.right-sum(widths)-24)
    for index,width in enumerate(widths):user32.SendMessageW(hwnd,0x101E,index,width)
    user32.SendMessageW(hwnd,0x0115,6,0)
    time.sleep(.3)
    if not task.get('pasta_servidores',True):
        for index,name in enumerate(task['servidores'],1):
            run_python('aduc_list.py',pid,hwnd,name,'--main-hwnd',main['hwnd'])
            user32.ShowWindow(main['hwnd'],3)
            capture(pid,f"{slot.removesuffix('_1')}_{index}",force=True)
        archive_excess(slot.removesuffix('_1'),len(task['servidores']))
        return
    count=user32.SendMessageW(hwnd,0x1004,0,0)
    per_page=user32.SendMessageW(hwnd,0x1028,0,0)
    if count and per_page<=0:raise RuntimeError('Lista de servidores sem área visível para captura.')
    previous=-1;number=0
    while True:
        top=user32.SendMessageW(hwnd,0x1027,0,0)
        if top<=previous:raise RuntimeError('Rolagem da lista de servidores interrompida.')
        previous=top;number+=1
        user32.ShowWindow(main['hwnd'],3)
        capture(pid,f"{slot.removesuffix('_1')}_{number}",force=True)
        if top+per_page>=count:break
        user32.SendMessageW(hwnd,0x0115,3,0);time.sleep(.4)
    archive_excess(slot.removesuffix('_1'),number)
