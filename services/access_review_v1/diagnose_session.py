"""Diagnóstico opt-in: não consulta AD, não altera políticas e não desbloqueia Windows."""
import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import os
from pathlib import Path
import time
import sys


class DesktopProbe:
    def __init__(self):
        self.user = ctypes.WinDLL('user32', use_last_error=True)
        self.user.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.user.OpenInputDesktop.restype = wintypes.HANDLE
        self.user.SwitchDesktop.argtypes = [wintypes.HANDLE]
        self.user.CloseDesktop.argtypes = [wintypes.HANDLE]
        self.user.mouse_event.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]

    def available(self):
        desktop = self.user.OpenInputDesktop(0, False, 0x0100)
        if not desktop:
            return False
        try:
            return bool(self.user.SwitchDesktop(desktop))
        finally:
            self.user.CloseDesktop(desktop)

    def idle_seconds(self):
        class LastInput(ctypes.Structure):
            _fields_ = [('size', wintypes.UINT), ('tick', wintypes.DWORD)]
        value = LastInput(ctypes.sizeof(LastInput), 0)
        if not self.user.GetLastInputInfo(ctypes.byref(value)):
            raise ctypes.WinError(ctypes.get_last_error())
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetTickCount.restype = wintypes.DWORD
        return ((kernel.GetTickCount() - value.tick) & 0xffffffff) / 1000

    def move(self):
        # Deslocamento relativo reversível; sem cliques, teclas ou foco de janela.
        self.user.mouse_event(1, 1, 0, 0, 0)
        self.user.mouse_event(1, 0xffffffff, 0, 0, 0)


def service_probe(args, folder, result):
    """Mesmo mecanismo de logon do executor AD, mas somente com tarefa sintética."""
    from .service_account import service_credentials, WindowsLogonProcess
    from .process_guard import ProcessGuard
    from .settings import PROJECT_ROOT
    process = guard = None
    try:
        username, password = service_credentials()
        command = [sys.executable, '-m', 'services.access_review_v1.diagnose_session',
                   '--skip-vault', '--seconds', str(args.seconds), '--output', str((folder / 'ContaTecnica').resolve())]
        if args.move_mouse:
            command.append('--move-mouse')
        try:
            process = WindowsLogonProcess(command, username, password, PROJECT_ROOT)
        finally:
            del username, password
        guard = ProcessGuard(process)
        process.resume()
        exit_code = process.wait(timeout=args.seconds + 60)
        report = folder / 'ContaTecnica' / 'Resultado.json'
        child = json.loads(report.read_text(encoding='utf-8')) if report.is_file() else None
        result['checks'].append(dict(code='SERVICE_CONTEXT', success=exit_code == 0 and bool(child and child.get('success')),
                                     exit_code=exit_code, report='ContaTecnica/Resultado.json' if child else None))
    except Exception as exc:
        result['checks'].append(dict(code=getattr(exc, 'code', 'SERVICE_PROBE_FAILED'), success=False,
                                     exception_type=type(exc).__name__, winerror=getattr(exc, 'winerror', None)))
    finally:
        if process:
            try:
                if process.poll() is None:
                    process.kill()
            finally:
                if guard:
                    guard.close()
                process.close()
        result['finished_at'] = datetime.now().astimezone().isoformat()
        result['success'] = all(item['success'] for item in result['checks'])
        (folder / 'Resultado.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    return 0 if result['success'] else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seconds', type=int, default=90)
    parser.add_argument('--move-mouse', action='store_true', help='Movimenta o mouse a cada 15s somente durante este teste.')
    parser.add_argument('--skip-vault', action='store_true', help='Testa somente o contexto Windows atual.')
    parser.add_argument('--service-context', action='store_true', help='Executa a tarefa sintética na conta técnica usando o mesmo mecanismo de logon do AD.')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    if not 70 <= args.seconds <= 600:
        parser.error('--seconds deve estar entre 70 e 600.')
    if args.service_context and args.skip_vault:
        parser.error('--service-context exige leitura do cofre.')
    if os.name != 'nt':
        parser.exit(2, '[WINDOWS_REQUIRED] Execute no Windows.\n')
    folder = args.output or Path(os.environ['LOCALAPPDATA']) / 'Sentinel' / 'Diagnosticos' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True, exist_ok=False)
    result = {'started_at': datetime.now().astimezone().isoformat(), 'mouse_movement': args.move_mouse,
              'samples': [], 'checks': [], 'scope': 'Contexto Windows atual; não comprova sessão criada pelo Power Automate.'}
    if args.service_context:
        result['scope'] = 'Logon técnico no desktop existente; sem consulta AD e sem criar sessão RDP.'
        code = service_probe(args, folder, result)
        print('Diagnóstico da conta técnica finalizado. Confira:', folder / 'Resultado.json')
        return code
    def check(code, success, **details):
        result['checks'].append(dict(code=code, success=success, **details))
    if not args.skip_vault:
        from .service_account import service_credentials, ServiceAccountError
        try:
            credentials = service_credentials()
            del credentials
            check('VAULT_READ', True)
        except ServiceAccountError:
            check('VAULT_UNAVAILABLE', False)
    elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    check('CURRENT_TOKEN', True, elevated=elevated)  # Não elevado é informação, não falha.
    session = wintypes.DWORD()
    if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        check('WINDOWS_SESSION', session.value != 0, session_id=session.value)
    else:
        check('WINDOWS_SESSION', False, winerror=ctypes.get_last_error())
    print('Teste iniciado. Não interaja com esta sessão até terminar; Ctrl+C interrompe. Pasta:', folder)
    probe = DesktopProbe()
    start = time.monotonic()
    last_move = start - 15
    interrupted = False
    try:
        from PIL import ImageGrab
        while True:
            now = time.monotonic()
            available = probe.available()
            sample = dict(seconds=round(now-start, 1), desktop_available=available,
                          idle_seconds=round(probe.idle_seconds(), 1), captured_at=datetime.now().astimezone().isoformat())
            if args.move_mouse and available and now-last_move >= 15:
                probe.move()
                last_move = now
            if available:
                try:
                    shot = ImageGrab.grab()
                    if not probe.available():
                        raise OSError('DESKTOP_UNAVAILABLE')
                    name = f'Desktop-{len(result["samples"]):03d}.png'
                    shot.save(folder / name)
                    sample.update(capture=name, dimensions=list(shot.size))
                except OSError as exc:
                    sample.update(code='CAPTURE_FAILED', exception_type=type(exc).__name__)
            else:
                sample['code'] = 'DESKTOP_UNAVAILABLE'
            result['samples'].append(sample)
            if now-start >= args.seconds:
                break
            time.sleep(min(5, args.seconds-(now-start)))
    except KeyboardInterrupt:
        interrupted = True
        check('TEST_INTERRUPTED', False)
    except Exception as exc:
        check('PROBE_FAILED', False, exception_type=type(exc).__name__, winerror=getattr(exc, 'winerror', None))
    finally:
        result['finished_at'] = datetime.now().astimezone().isoformat()
        samples = result['samples']
        check('DESKTOP_CAPTURE', bool(samples) and all('capture' in item for item in samples))
        check('DURATION_COMPLETED', not interrupted and bool(samples) and samples[-1]['seconds'] >= args.seconds)
        result['interpretation'] = ('Compare com uma execução sem --move-mouse, sem intervenção humana. '
                                    'Capturas válidas durante este intervalo não comprovam a execução mensal ou uma sessão RDP nova.')
        if not args.move_mouse:
            check('IDLE_INTERVAL_OBSERVED', bool(samples) and max(item['idle_seconds'] for item in samples) >= 60)
        result['success'] = all(item['success'] for item in result['checks'])
        (folder / 'Resultado.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Resultado:', 'SUCESSO_TECNICO' if result['success'] else 'COM_FALHAS', '| Confira visualmente os PNGs e o Resultado.json.')
    return 0 if result['success'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
