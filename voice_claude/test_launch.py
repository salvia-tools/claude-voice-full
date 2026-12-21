"""小さな偽の常駐プロセスで、共有と引き継ぎを検証する。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import ipc, launch

SERVICE = r'''
import json, os, pathlib, sys, time
from voice_claude import ipc
parent = os.getppid()
root, name = pathlib.Path(sys.argv[1]), sys.argv[2]
if name == '失敗':
    print('試験用の起動失敗', flush=True)
    sys.exit(3)
path = root / (name + '.json')
path.write_text(json.dumps({'pid': os.getpid(), 'token': '試験', 'port': 1}))
with (root / '起動記録').open('a') as log: log.write(name + '\n')
try:
    while root.exists() and (os.name != 'nt' or ipc.pid_alive(parent)) and not (root / (name + '.quit')).exists(): time.sleep(0.01)
finally:
    path.unlink(missing_ok=True)
    (root / (name + '.quit')).unlink(missing_ok=True)
'''

CLAUDE = r'''
import pathlib, sys, time
path = pathlib.Path(sys.argv[1])
path.with_suffix('.準備完了').touch()
while not path.exists(): time.sleep(0.01)
sys.exit(23)
'''

WORKER = r'''
import json, os, pathlib, subprocess, sys
from types import SimpleNamespace
from voice_claude import ipc, launch
root = pathlib.Path(sys.argv[1])
args = SimpleNamespace(voice='calm', speed=1.0, auto=False, no_mic=False, no_speak=False, keep=sys.argv[3]=='keep')
def command(name, args):
    if sys.argv[3] == 'fail' and name == 'mic': name = '失敗'
    return [sys.executable, str(root / 'service.py'), str(root), name]
def request(value, path, timeout=1):
    path = pathlib.Path(path)
    info = ipc.read_json(path)
    if not ipc.pid_alive(info['pid']): raise OSError('終了済み')
    if value['op'] == 'quit': (root / (path.stem + '.quit')).touch()
    if value['op'] == 'speak':
        with (root / '読み上げ記録').open('a') as log: log.write(value['text'] + '\n')
    return {'ok': True, 'keys': '試験キー'}
ipc.request = request
services = launch.Services(args, command=command)
services.start()
try:
    child = subprocess.Popen([sys.executable, str(root / 'claude.py'), str(root / sys.argv[2])])
    (root / (sys.argv[2] + '.claude-pid')).write_text(str(child.pid))
    result = child.wait()
finally:
    services.close()
sys.exit(result)
'''


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(test_support.clean_directory, self.temp)
        self.root = Path(self.temp.name)
        for name, body in [('service.py', SERVICE), ('claude.py', CLAUDE)]:
            (self.root / name).write_text(body, encoding='utf-8')
        self.env = dict(os.environ, XDG_RUNTIME_DIR=self.temp.name, CLAUDE_VOICE_RUNTIME=self.temp.name, LOCALAPPDATA=str(Path(self.temp.name) / 'local'), APPDATA=str(Path(self.temp.name) / 'roaming'))
        self.env['PYTHONPATH'] = str(launch.ROOT)
        self.workers, self.external = [], []
        self.addCleanup(self.cleanup)

    def wait_for(self, predicate, seconds=30 if os.name == 'nt' else 5):   # Windows はプロセスの起動が遅い
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate(): return
            time.sleep(0.01)
        self.fail('試験用プロセスが時間内に応答しません')

    def state(self):
        return ipc.read_json(self.root / 'services.json')

    def alive_owned(self):
        return [v['pid'] for v in self.state()['owned'].values() if ipc.pid_alive(v['pid'])]

    def worker(self, marker, mode='normal'):
        log = open(self.root / (marker + '.log'), 'w')
        proc = subprocess.Popen([sys.executable, '-c', WORKER, self.temp.name, marker, mode],
                                cwd=launch.ROOT, env=self.env, stdout=log, stderr=log)
        log.close()
        self.workers.append(proc)
        self.wait_for(lambda: (self.root / (marker + '.準備完了')).exists())
        return proc

    def finish(self, marker, proc):
        (self.root / marker).touch()
        self.assertEqual(proc.wait(timeout=15), 23, (self.root / (marker + '.log')).read_text())

    def cleanup(self):
        # 起動元を止める前に、記録された試験専用の子を回収する。
        pids = []
        for path in list(self.root.glob('*.claude-pid')) + list(self.root.glob('speak.json')) + list(self.root.glob('mic.json')):
            try:
                value = ipc.read_json(path)
                pids.append(value['pid'] if isinstance(value, dict) else value)
            except (OSError, ValueError):
                pass
        try:
            pids.extend(v['pid'] for v in ipc.read_json(self.root / 'services.json')['owned'].values())
        except (OSError, ValueError):
            pass
        for pid in set(pids):
            if ipc.pid_alive(pid):
                try:
                    os.kill(pid, 9 if os.name != 'nt' else 15)
                except ProcessLookupError:
                    pass
        for pid in set(pids):
            if os.name != 'nt':
                try:
                    os.waitpid(pid, 0)
                except ChildProcessError:
                    pass
            self.wait_for(lambda: not ipc.pid_alive(pid))
        for proc in self.workers + self.external:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)

    def test_new_shared_last_exit_and_single_ready_announcement(self):
        first = self.worker('一番')
        self.wait_for(lambda: (self.root / 'mic.json').exists() and (self.root / 'speak.json').exists())
        pids = self.alive_owned()
        self.assertEqual(len(pids), 2)
        second = self.worker('二番')
        self.assertEqual(self.alive_owned(), pids)
        self.finish('一番', first)
        self.assertTrue(all(ipc.pid_alive(p) for p in pids))
        self.finish('二番', second)
        self.assertTrue(all(not ipc.pid_alive(p) for p in pids))
        self.assertEqual((self.root / '起動記録').read_text().splitlines().count('speak'), 1)
        self.assertEqual((self.root / '読み上げ記録').read_text().splitlines(), ['音声の準備ができました。'])

    def test_existing_manual_services_are_preserved(self):
        for name in ('speak', 'mic'):
            self.external.append(subprocess.Popen([sys.executable, str(self.root / 'service.py'), self.temp.name, name], env=self.env))
        self.wait_for(lambda: (self.root / 'mic.json').exists() and (self.root / 'speak.json').exists())
        proc = self.worker('手動')
        self.assertEqual(self.state()['owned'], {})
        self.finish('手動', proc)
        self.assertTrue(all(p.poll() is None for p in self.external))

    def test_start_failure_is_reported_after_claude(self):
        proc = self.worker('失敗時', 'fail')
        self.wait_for(lambda: (self.root / '読み上げ記録').exists())
        self.finish('失敗時', proc)
        log = (self.root / '失敗時.log').read_text()
        self.assertIn('mic_stt.log', log)
        self.assertIn('試験用の起動失敗', (self.root / 'mic_stt.log').read_text())
        self.assertFalse(self.alive_owned())

    def test_adopt_after_launcher_is_killed(self):
        first = self.worker('強制終了')
        self.wait_for(lambda: (self.root / 'mic.json').exists() and (self.root / 'speak.json').exists())
        pids = self.alive_owned()
        first.kill()
        first.wait(timeout=3)
        if os.name == 'nt':
            self.wait_for(lambda: all(not ipc.pid_alive(p) for p in pids))
        second = self.worker('引継ぎ')
        if os.name != 'nt':
            self.assertEqual(self.alive_owned(), pids)
        self.assertEqual(self.state()['users'], [second.pid])
        self.finish('引継ぎ', second)
        self.assertTrue(all(not ipc.pid_alive(p) for p in pids))
        # 強制終了された親が残した、試験専用の Claude も正常に終える。
        (self.root / '強制終了').touch()

    def test_keep_and_reuse(self):
        first = self.worker('残す', 'keep')
        self.wait_for(lambda: (self.root / 'mic.json').exists() and (self.root / 'speak.json').exists())
        pids = self.alive_owned()
        self.finish('残す', first)
        if os.name == 'nt':
            self.wait_for(lambda: all(not ipc.pid_alive(p) for p in pids))
        else:
            self.assertTrue(all(ipc.pid_alive(p) for p in pids))
        second = self.worker('再利用')
        if os.name != 'nt':
            self.assertEqual(self.alive_owned(), pids)
        self.finish('再利用', second)
        self.assertTrue(all(not ipc.pid_alive(p) for p in pids))

    @unittest.skipIf(os.name == 'nt', 'Linux のプロセスグループの試験')
    def test_force_stop_only_owned_descendants(self):
        children = {'/proc/123/task/123/children': '124 125',
                    '/proc/124/task/124/children': '126'}
        def read(path, *args, **kwargs):
            return children.get(str(path), '')
        with patch.object(Path, 'read_text', read), patch.object(launch.os, 'kill') as kill, patch.object(launch.os, 'killpg', create=True) as killpg:
            launch.force_stop(123, 123)
        self.assertEqual([c.args[0] for c in kill.call_args_list], [125, 126, 124])
        killpg.assert_called_once_with(123, launch.signal.SIGKILL)

    def test_nonconversation_does_not_start_services(self):
        for args in (['-p', '文'], ['--print'], ['--version'], ['auth', 'status']):
            with patch.dict(os.environ, self.env), patch.object(launch, 'config_path', return_value=self.root / '設定.json'), patch.object(launch, 'claude_executable', return_value=sys.executable), patch.object(launch.subprocess, 'call', return_value=17) as call, patch.object(launch.Services, 'start') as start:
                self.assertEqual(launch.main(args), 17)
                call.assert_called_once_with([sys.executable, *args])
                start.assert_not_called()
        self.assertFalse((self.root / 'services.json').exists())


class LowVramTests(unittest.TestCase):
    def pick(self, usual='calm', **options):
        import types
        args = types.SimpleNamespace(**{'voice': None, 'low_vram': False, 'no_vram': False, 'cpu': False, **options})
        errors = []
        launch.choose_voice(args, usual, errors.append)
        return args.voice, args.cpu, errors

    def test_choice(self):
        self.assertEqual(self.pick(), ('calm', False, []))
        self.assertEqual(self.pick(low_vram=True), ('ami', True, []))
        self.assertEqual(self.pick(no_vram=True), ('ami', True, []))
        self.assertEqual(self.pick(low_vram=True, voice='m2'), ('m2', True, []))
        self.assertEqual(self.pick(low_vram=True, usual='sakura'), ('sakura', True, []))
        self.assertIn('sun', self.pick(low_vram=True, voice='sun')[2][0])


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__':
    unittest.main()
