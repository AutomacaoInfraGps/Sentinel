"""Entrada exclusiva do pacote de homologação pré-commit; não é o agendador."""
import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import threading


def verify_package(root):
    root = Path(root).resolve()
    manifest = json.loads((root / 'Manifesto-Pacote.json').read_text(encoding='utf-8'))
    if manifest.get('kind') != 'sentinel-rigel-precommit-test':
        raise ValueError('PACOTE_TESTE_INVALIDO')
    for name, expected in manifest['files'].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or path.is_symlink() or not path.is_file():
            raise ValueError('ARQUIVO_DO_PACOTE_AUSENTE_OU_INVALIDO')
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError('HASH_DO_PACOTE_DIVERGENTE')
    return manifest


class TestMouseActivity:
    """Atividade somente no teste e somente enquanto seu coletor está executando."""
    def __init__(self, enabled, probe_factory=None):
        self.enabled = enabled
        self.probe_factory = probe_factory
        self.stop_event = threading.Event()
        self.thread = None
        self.samples = []

    def start(self):
        if not self.enabled or self.thread or self.stop_event.is_set():
            return
        from .diagnose_session import DesktopProbe
        probe = (self.probe_factory or DesktopProbe)()
        def work():
            while not self.stop_event.is_set():
                sample = {'at': datetime.now().astimezone().isoformat()}
                try:
                    sample['desktop_available'] = probe.available()
                    sample['idle_seconds'] = probe.idle_seconds()
                    if sample['desktop_available']:
                        probe.move()
                        sample['moved'] = True
                    else:
                        sample['code'] = 'DESKTOP_UNAVAILABLE'
                except Exception as exc:
                    sample.update(code='MOUSE_PROBE_FAILED', exception_type=type(exc).__name__)
                self.samples.append(sample)
                if self.stop_event.wait(15):
                    break
        self.thread = threading.Thread(target=work, name='rigel-test-mouse', daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=5)


def prepare(root):
    """Não lê nem copia configurações, cofre ou resultados de C:\\Automacao."""
    from .settings import DATA_ROOT
    from services import access_review_configuration_storage as configurations
    if configurations.enabled():
        configurations.snapshot(DATA_ROOT)
        return DATA_ROOT
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    config_dir = DATA_ROOT / 'config'
    config_dir.mkdir(exist_ok=True)
    target = config_dir / 'auditorias.json'
    if not target.exists():
        target.write_text(json.dumps({'areas':['windows'], 'tentativas':1, 'intervalo_segundos':0,
            'timeout_seconds':21600, 'retention_days':180, 'max_events':1000,
            'remover_prints_apos_validacao':False}, indent=2), encoding='utf-8')
    return DATA_ROOT


def collect(root, move_mouse=False):
    from .outcomes import exit_code
    from .runner import run_access_review
    from .attribution import monthly_attribution
    from .service_account import service_credentials
    from .errors import ReviewBusyError
    service_credentials()  # Falha antes da coleta se o cofre local não estiver pronto.
    data_root = prepare(root)
    report_dir = root / 'resultados-teste' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    report_dir.mkdir(parents=True, exist_ok=False)
    handler = logging.FileHandler(report_dir / 'Log-Tecnico.log', encoding='utf-8')
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))
    logger = logging.getLogger('services.access_review_v1')
    logger.addHandler(handler)
    previous_level = logger.level
    logger.setLevel(logging.INFO)
    activity = TestMouseActivity(move_mouse)
    result = {'started_at':datetime.now().astimezone().isoformat(), 'mouse_enabled':move_mouse,
              'scope':'AD e usuários locais/Administradores; documentos com autoria Sentinel.', 'success':False}
    def progress(percent, message):
        activity.start()  # Só inicia após a reserva de execução do runner.
        print(f'{percent:3d}% | {message}', flush=True)
    def event(area, status, message):
        print(f'[{status}] {message}', flush=True)
        logger.info('area=%s status=%s message=%s', area, status, message)
    try:
        result['collection'] = run_access_review('completa', audit_ids=['windows'], windows_output='ambos',
            attribution=monthly_attribution(), progress=progress, event=event)
        result['success'] = bool(result['collection']['success'])
        result['outcome'] = result['collection'].get('outcome', 'success' if result['success'] else 'failed')
        return_code = exit_code(result['collection'])
    except KeyboardInterrupt:
        result['code'] = 'TEST_INTERRUPTED'
        return_code = 1
    except Exception as exc:
        from .errors import exception_code, MESSAGES
        import traceback
        code = exception_code(exc)
        result.update(code=code, message=MESSAGES.get(code, MESSAGES['REVIEW_INTERNAL']), exception_type=type(exc).__name__,
                      winerror=getattr(exc, 'winerror', None))
        logger.error('code=%s exception_type=%s winerror=%s sqlite_code=%s sqlite_name=%s location=%s',
                     code, result['exception_type'], result['winerror'], getattr(exc, 'sqlite_errorcode', None),
                     getattr(exc, 'sqlite_errorname', None),
                     [(Path(frame.filename).name, frame.name, frame.lineno) for frame in traceback.extract_tb(exc.__traceback__)])
        return_code = 3 if isinstance(exc, ReviewBusyError) or code == 'DESKTOP_BUSY' else 1
    finally:
        activity.close()
        result['mouse_samples'] = activity.samples
        result['mouse_stopped'] = not activity.thread or not activity.thread.is_alive()
        if not result['mouse_stopped'] or any(not sample.get('moved') for sample in activity.samples):
            result['success'] = False
            result['outcome'] = 'failed'
            return_code = 1
            result['mouse_code'] = 'MOUSE_OR_DESKTOP_TEST_FAILED'
        result['finished_at'] = datetime.now().astimezone().isoformat()
        result['data_directory'] = str(data_root)
        (report_dir / 'Resultado-Teste.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        handler.close()
        print('Resultado do teste:', report_dir, flush=True)
        print('Coleta, PNGs e documentos:', data_root / 'dados', flush=True)
    return return_code if result['success'] or return_code else 2


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('verificar','cofre','diagnostico','mouse','coleta','completo'))
    parser.add_argument('--move-mouse', action='store_true')
    args = parser.parse_args(argv)
    from .settings import PROJECT_ROOT
    root = PROJECT_ROOT.resolve()
    try:
        manifest = verify_package(root)
        dependencies = {'filelock':'filelock', 'psutil':'psutil', 'Pillow':'PIL', 'openpyxl':'openpyxl', 'tzdata':'tzdata'}
        missing = [name for name, module in dependencies.items() if importlib.util.find_spec(module) is None]
        if missing:
            print('[DEPENDENCIES_MISSING] Use o Python do Sentinel com:', ', '.join(missing))
            return 1
        print('Pacote íntegro:', manifest['label'], '| Python:', sys.version.split()[0], flush=True)
        if args.action == 'verificar':
            print('Verificação local concluída; AD, cofre e desktop ainda não foram testados.')
            return 0
        if os.name != 'nt':
            raise OSError('WINDOWS_REQUIRED')
        prepare(root)
        if args.action == 'cofre':
            from .configure_credentials import main as configure
            previous = sys.argv
            try:
                sys.argv = [previous[0], 'ad']
                configure()
                return 0
            finally:
                sys.argv = previous
        if args.action in ('diagnostico','mouse','completo'):
            from .diagnose_session import main as diagnose
            parameters = ['--service-context', '--output', str(root / 'resultados-teste' / ('diagnostico-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f')))]
            if args.action in ('mouse','completo'):
                parameters.append('--move-mouse')
            code = diagnose(parameters)
            if code or args.action != 'completo':
                return code
        return collect(root, move_mouse=args.move_mouse or args.action == 'completo')
    except Exception as exc:
        print(f'[{getattr(exc, "code", "TEST_SETUP_FAILED")}] {type(exc).__name__}: confira cofre, integridade, dependências e permissões da pasta de teste.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
