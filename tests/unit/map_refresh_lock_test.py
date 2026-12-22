import os
from pathlib import Path
import tempfile
import time
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock
from uuid import uuid4
import ast

from tests.unit.vpn_manager_only_test import load_function


class MapRefreshLockTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.lock_path = Path(self.temp_dir.name) / "map-refresh.lock"
        self.namespace = {
            'os': os, 'time': time, 'uuid4': uuid4,
            '_MAPA_REFRESH_LOCK_FILE': self.lock_path,
            '_MAPA_REFRESH_LOCK_STALE_SECONDS': 30,
            '_mapa_cache_refresh_em_andamento': False,
            '_mapa_cache_refresh_token': None,
            '_mapa_cache_refresh_lock': threading.Lock(),
            '_start_background_job': MagicMock(),
            '_mapa_atualizar_cache_background': MagicMock(),
            'current_app': SimpleNamespace(logger=MagicMock()),
            'app': SimpleNamespace(extensions={}),
        }
        for name in ('_mapa_marcar_refresh_iniciado', '_mapa_marcar_refresh_finalizado',
                     '_mapa_refresh_esta_em_andamento', '_mapa_iniciar_refresh_background'):
            load_function(name, self.namespace)
        root = Path(__file__).resolve().parents[2]
        source = ast.parse((root / 'web_config.py').read_text(encoding='utf-8-sig'))
        registration = next(node for node in source.body if isinstance(node, ast.Assign)
                            and isinstance(node.value, ast.Name)
                            and node.value.id == '_mapa_iniciar_refresh_background')
        exec(compile(ast.Module(body=[registration], type_ignores=[]), 'web_config.py', 'exec'), self.namespace)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_only_one_refresh_can_hold_the_lock(self):
        self.assertTrue(self.namespace['_mapa_marcar_refresh_iniciado']())
        self.assertTrue(self.lock_path.exists())
        self.assertFalse(self.namespace['_mapa_marcar_refresh_iniciado']())

        self.namespace['_mapa_marcar_refresh_finalizado']()

        self.assertFalse(self.lock_path.exists())
        self.assertFalse(self.namespace['_mapa_refresh_esta_em_andamento']())

    def test_stale_lock_is_replaced(self):
        self.lock_path.write_text("abandoned", encoding="ascii")
        stale_time = time.time() - 60
        os.utime(self.lock_path, (stale_time, stale_time))

        self.assertTrue(self.namespace['_mapa_marcar_refresh_iniciado']())
        self.assertNotEqual(self.lock_path.read_text(encoding="ascii"), "abandoned")

        self.namespace['_mapa_marcar_refresh_finalizado']()

    def test_sofia_uses_shared_background_refresh_and_lock(self):
        refresh = self.namespace['app'].extensions['sofia_refresh_snapshot']
        start_job = self.namespace['_start_background_job']
        self.assertTrue(refresh())
        self.assertFalse(refresh())
        start_job.assert_called_once_with(
            self.namespace['_mapa_atualizar_cache_background'], name="mapa-monitoramento-refresh",
        )
        self.namespace['_mapa_marcar_refresh_finalizado']()


if __name__ == "__main__":
    unittest.main()
