"""Windows 検証で見つかった問題の再発防止。"""
import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import ipc, launch, windows_policy, test_support


class Regression(unittest.TestCase):
    def test_windows_runtime_does_not_touch_original(self):
        with tempfile.TemporaryDirectory() as d:
            original = Path(d) / 'original'
            original.mkdir()
            (original / '既存').write_bytes(b'123')
            before = [(p.name, p.read_bytes(), p.stat().st_mtime_ns) for p in original.iterdir()]
            with patch.object(ipc, 'IS_WINDOWS', True), patch.dict(os.environ, {'LOCALAPPDATA': str(original), 'APPDATA': d + '/roaming', 'CLAUDE_VOICE_RUNTIME': d + '/isolated'}):
                ipc.atomic_json(ipc.runtime_dir() / 'services.json', {})
            self.assertEqual(before, [(p.name, p.read_bytes(), p.stat().st_mtime_ns) for p in original.iterdir()])

    def test_owned_identity(self):
        args = SimpleNamespace(no_speak=True, no_mic=True)
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {'CLAUDE_VOICE_RUNTIME': d}):
            service = launch.Services(args)
            for created, should_stop in [('old', False), (None, False), ('now', True)]:
                info = {'pid': 123, 'created': created}
                state = {'owned': {'speak': info}, 'users': []}
                ipc.atomic_json(service.path, state)
                with patch.object(ipc, 'process_created', return_value='now'), patch.object(ipc, 'pid_alive', side_effect=[True, False, False]), patch.object(ipc, 'request') as request, patch.object(launch, 'force_stop') as force:
                    service._stop_owned(state)
                    self.assertEqual(request.called, should_stop)
                    force.assert_not_called()
                    self.assertEqual(state['owned'], {})
                if not should_stop:
                    with patch.object(ipc, 'process_created', return_value='now'):
                        self.assertEqual(service.load()['owned'], {})

    def test_service_exits_when_work_folder_disappears(self):
        import shutil
        import subprocess
        import time
        from voice_claude.test_launch import SERVICE
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'work'
            root.mkdir()
            env = dict(os.environ, PYTHONPATH=str(launch.ROOT))
            proc = subprocess.Popen([sys.executable, '-c', SERVICE, str(root), 'speak'], env=env)
            self.addCleanup(test_support._reap, proc)
            deadline = time.monotonic() + 5
            while not (root / 'speak.json').exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue((root / 'speak.json').exists())
            shutil.rmtree(root)
            self.assertEqual(proc.wait(timeout=5), 0)

    def test_control_explanation(self):
        with patch.object(windows_policy.os, 'name', 'nt'):
            message = windows_policy.explain('OSError: [WinError 4551] torch_cuda.dll')
        self.assertIn('スマート アプリ コントロール', message)
        self.assertIn('torch_cuda.dll', message)
        self.assertIn('署名の無い DLL', message)

    def test_redirected_progress(self):
        service = SimpleNamespace(names=['speak'], args=SimpleNamespace(voice='calm'), environments={}, failures=[])
        output = io.StringIO()
        def ensure(name, progress):
            progress('モデル: 10%')
            progress('モデル: 20%')
        with patch('voice_claude.assets.Store') as store, patch('voice_claude.assets.environment', return_value={}), contextlib.redirect_stdout(output):
            store.return_value.ensure.side_effect = ensure
            launch.prepare_assets(service)
        self.assertNotIn('\x1b', output.getvalue())
        self.assertNotIn('\r', output.getvalue())
        self.assertIn('10%\n', output.getvalue())


if __name__ == '__main__':
    unittest.main()
