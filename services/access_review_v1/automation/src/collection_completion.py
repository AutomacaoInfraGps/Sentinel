"""Preserva a coleta antes do logout e limita a finalizacao de navegadores proprios."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from uuid import uuid4
from access_review_progress import publish_detail

COMPLETE_ENV = 'SENTINEL_ACCESS_REVIEW_COMPLETE_FILE'
FINALIZATION_TIMEOUT = 20
NAMES = {'linux':'Linux','admanager':'ADManager','firewalls':'Firewalls'}


def save_result(result, directory, area):
    Path(directory).mkdir(parents=True,exist_ok=True)
    path = Path(directory)/f'Resultado-Auditoria{NAMES[area]}.json'
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    os.replace(temporary,path)


def commit_collection(result, output, directory, root, area):
    if area=='firewalls':
        devices,regionals = result['dispositivos_descobertos'],result['regionais']
        if (not devices or len(set(devices))!=len(devices) or len(regionals)!=len(devices)
                or {r['dispositivo'] for r in regionals}!=set(devices)):
            raise ValueError('A coleta nao possui todas as regionais esperadas.')
        expected = ['p014_1.png','p005_1.png','p008_1.png']+[r['evidencia'] for r in regionals]
    elif area=='linux':
        groups = result['evidencias']
        if not groups['zabbix'] or not groups['grafana']:
            raise ValueError('As evidencias dos dois sistemas sao obrigatorias.')
        expected = groups['zabbix']+groups['grafana']
    else:
        expected = ['p003_1.png','p005_1.png']
    if len(set(expected))!=len(expected) or [Path(name).name for name in result['capturas']]!=expected:
        raise ValueError('A coleta nao possui todas as evidencias esperadas.')
    output = Path(output).resolve()
    for name in expected:
        if Path(name).name!=name:
            raise ValueError('Nome de evidencia fora da pasta da coleta.')
        path = output/name
        if path.is_symlink() or path.resolve().parent!=output or path.stat().st_size<20_000:
            raise ValueError('Evidencia obrigatoria ausente ou invalida.')
        with path.open('rb') as stream:
            if stream.read(8)!=b'\x89PNG\r\n\x1a\n':
                raise ValueError('Evidencia obrigatoria nao e PNG.')
    result['coleta_completa']=True
    result.setdefault('finalizacao','PENDENTE')
    save_result(result,directory,area)
    marker = os.environ.get(COMPLETE_ENV)
    if marker:
        marker = Path(marker)
        if not marker.resolve().is_relative_to((Path(root)/'runtime').resolve()):
            raise ValueError('Marcador de finalizacao fora da instancia.')
        marker.write_text('OK',encoding='ascii')
    progress = os.environ.get('SENTINEL_ACCESS_REVIEW_PROGRESS_FILE')
    if progress:
        collected = Path(progress+'.collected')
        if not collected.resolve().is_relative_to((Path(root)/'runtime').resolve()):
            raise ValueError('Marcador de coleta fora da instancia.')
        collected.write_text('OK',encoding='ascii')


def safe_logout(callback, result):
    try:
        confirmed = callback() is not False
    except Exception:
        confirmed = False
    if not confirmed:
        result['finalizacao']='AVISO_LOGOUT'
        publish_detail('Evidencias preservadas; logout nao confirmado. Confira o encerramento da sessao.',status='warning')
    return confirmed


def close_browser(context, browser, external, result):
    for close in ([context.close] if external else [context.close,browser.close]):
        try:
            close()
        except Exception:
            if not result.get('coleta_completa'):
                raise
            result['finalizacao']='AVISO_ENCERRAMENTO'
            publish_detail('Evidencias completas; fechamento do navegador nao confirmado.',status='warning')


def _terminate_owned_tree(process):
    if os.name=='nt':
        subprocess.run(['taskkill.exe','/PID',str(process.pid),'/T','/F'],
                       stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW,check=False)
    else:
        os.killpg(process.pid,signal.SIGKILL)
    process.wait(timeout=15)


def supervise(script, arguments, root, area):
    runtime = Path(root)/'runtime'
    runtime.mkdir(parents=True,exist_ok=True)
    marker = runtime/('collection-complete-'+uuid4().hex+'.ready')
    environment = dict(os.environ,**{COMPLETE_ENV:str(marker.resolve())})
    options = {'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {'start_new_session':True}
    process = subprocess.Popen([sys.executable,str(script),'--collection-worker',*arguments],env=environment,**options)
    completed_at = None
    forced = False
    try:
        while process.poll() is None:
            if marker.is_file():
                if completed_at is None:
                    completed_at=time.monotonic()
                if time.monotonic()-completed_at>=FINALIZATION_TIMEOUT:
                    _terminate_owned_tree(process)
                    forced=True
                    break
            time.sleep(.25)
        if marker.is_file():
            if forced or process.returncode!=0:
                publish_detail('Evidencias completas. A finalizacao do navegador falhou ou excedeu 20 s; seguindo para montar o documento. Confira o encerramento da sessao.',status='warning')
                directory = Path(root)/'dados/execucoes'/NAMES[area]
                try:
                    result = json.loads((directory/f'Resultado-Auditoria{NAMES[area]}.json').read_text(encoding='utf-8'))
                    result['finalizacao']='AVISO_ENCERRAMENTO'
                    save_result(result,directory,area)
                except (OSError,ValueError):
                    publish_detail('Aviso de finalizacao nao persistido; evidencias completas ja salvas.',status='warning')
            return 0
        return process.returncode
    finally:
        if process.poll() is None:
            _terminate_owned_tree(process)
        marker.unlink(missing_ok=True)
