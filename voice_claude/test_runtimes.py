"""実行環境の探索・導入・配布物固定の試験。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import re
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import runtimes as r

class Runtimes(unittest.TestCase):
    def test_locks(self):
        for name in ('sbv2', 'kitten', 'stt'):
            text = (Path(r.__file__).parent / 'envs' / name / 'uv.lock').read_text()
            for asset in re.findall(r'\{ url = [^}]+\}', text):
                self.assertRegex(asset, r'hash = "sha256:[0-9a-f]{64}"')
            for name in ('torch', 'onnxruntime'):
                blocks = [p for p in text.split('[[package]]') if p.startswith('\nname = "' + name + '"')]
                wheels = '\n'.join(blocks)
                self.assertIn('linux', wheels, name)
                self.assertIn('win_amd64', wheels, name)

    def test_windows_default(self):
        with patch.dict(os.environ, {'USERPROFILE': os.environ.get('USERPROFILE', str(Path.home())), 'LOCALAPPDATA':'C:/利用者/田中', 'APPDATA':'/tmp/存在しない設定'}, clear=True):
            self.assertEqual(r.envs_dir(windows=True), Path('C:/claude-voice/envs'))

    def test_readonly_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            partial = Path(tmp) / 'sbv2.partial'
            partial.mkdir()
            readonly = partial / 'pack.idx'
            readonly.write_text('試験')
            readonly.chmod(0o444)
            r.remove_partial(partial)
            self.assertFalse(partial.exists())

    def test_readonly_callback(self):
        for version, key in [((3, 10), 'onerror'), ((3, 12), 'onexc')]:
            with patch('sys.version_info', version), patch.object(r.shutil, 'rmtree') as rm, patch.object(r.os, 'chmod') as chmod:
                r.remove_partial(Path('test.partial'))
                callback = rm.call_args.kwargs[key]
                retry = unittest.mock.Mock()
                exc = PermissionError()
                callback(retry, 'pack.idx', exc if key == 'onexc' else (PermissionError, exc, None))
                chmod.assert_called_once()
                retry.assert_called_once_with('pack.idx')

    def test_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            python = r.python_at(tmp)
            python.parent.mkdir(parents=True)
            python.touch()
            with patch.object(r, 'candidates', return_value=[python]), patch.object(r.subprocess, 'run') as run:
                self.assertEqual(r.install('kitten'), python)
                run.assert_not_called()

    def test_legacy_precedes_managed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            legacy = r.python_at(home / 'ai-tools/kitten-tts')
            managed = r.python_at(home / 'envs/kitten-tts')
            for python in (legacy, managed):
                python.parent.mkdir(parents=True)
                python.touch()
            with patch.dict(os.environ, {'USERPROFILE': os.environ.get('USERPROFILE', str(Path.home()))}, clear=True), patch.object(Path, 'home', return_value=home), patch.object(r, 'envs_dir', return_value=home / 'envs'), patch.object(r.subprocess, 'run') as run:
                self.assertEqual(r.find('kitten'), legacy)
                self.assertEqual(r.install('kitten'), legacy)
                run.assert_not_called()

    def test_install(self):
        for gpu in (False, True):
            with self.subTest(gpu=gpu), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp)/'Irodori-TTS-v41'
                calls=[]
                def run(cmd, **kwargs):
                    calls.append(cmd)
                    cwd=Path(kwargs['cwd'])
                    (cwd/'uv.lock').write_text('固定')
                    return subprocess.CompletedProcess(cmd,0)
                with patch.object(r, 'find', return_value=None), patch.object(r, 'directory', return_value=target), patch.object(r.shutil, 'which', side_effect=lambda n: n if n!='nvidia-smi' or gpu else None), patch.object(r.subprocess, 'run', side_effect=run), patch.object(r.subprocess, 'check_output', return_value=r.manifest()['irodori-v41']['commit']):
                    result=r.install('irodori-v41',lambda _:None)
                sync=next(c for c in calls if 'sync' in c)
                self.assertIn('--frozen',sync)
                self.assertEqual(sync[-1], 'cu128' if gpu else 'cpu')
                applies=[c for c in calls if 'apply' in c]
                self.assertIn('--check', applies[0])
                self.assertNotIn('--check', applies[1])
                self.assertTrue(target.exists())
                self.assertIn('lock_sha256',json.loads((target.parent/'installed.json').read_text())['irodori-v41'])

    def test_wrong_commit_and_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)/'Irodori-TTS'
            with patch.object(r,'find',return_value=None), patch.object(r,'directory',return_value=target), patch.object(r.shutil,'which',return_value='偽'), patch.object(r.subprocess,'run'), patch.object(r.subprocess,'check_output',return_value='違う'):
                for _ in range(2):
                    with self.assertRaises(r.RuntimeError_): r.install('irodori', lambda _:None)
                    self.assertTrue(target.with_name(target.name+'.partial').exists())
                    self.assertFalse(target.exists())

    def test_sync_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / 'kitten-tts'
            def run(cmd, **kwargs):
                if 'sync' in cmd:
                    raise subprocess.CalledProcessError(1, cmd)
            with patch.object(r, 'find', return_value=None), patch.object(r, 'directory', return_value=target), patch.object(r.shutil, 'which', return_value='偽'), patch.object(r.subprocess, 'run', side_effect=run):
                for _ in range(2):
                    with self.assertRaises(r.RuntimeError_):
                        r.install('kitten', lambda _:None)
                    self.assertTrue(target.with_name(target.name + '.partial').is_dir())
                    self.assertFalse(target.exists())

    def test_prepare(self):
        from types import SimpleNamespace
        for setup in (False, True):
            services=SimpleNamespace(names=['speak'],args=SimpleNamespace(voice='sakura'),failures=[],environments={})
            with patch.dict(os.environ,{'USERPROFILE': os.environ.get('USERPROFILE', str(Path.home()))},clear=True), patch.object(r,'find',return_value=None), patch.object(r,'install',return_value=Path('/偽/python')) as install, patch('sys.stdin.isatty',return_value=False), patch('builtins.input') as ask:
                r.prepare(services,setup=setup)
                ask.assert_not_called()
                self.assertEqual(install.call_count, int(setup))
                self.assertEqual(bool(services.failures),not setup)

from voice_claude import test_support

if __name__=='__main__': unittest.main()
