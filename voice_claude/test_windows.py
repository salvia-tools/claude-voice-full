"""Windows 専用部分を偽物のＡＰＩで検証する。実機の確認は別途必要。"""
import ctypes
import importlib
import json
import os
from pathlib import Path
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import controls, ipc, launch, win_bridge
from voice_claude.input_gate import InputGate


class Function:
    def __init__(self, body): self.body = body
    def __call__(self, *args): return self.body(*args)


class Windows(unittest.TestCase):
    def test_unicode_records_and_console_api(self):
        received, sizes = [], []
        def write(handle, records, count, done):
            sizes.append(count)
            received.extend((r.event.key.down, r.event.key.char, r.event.key.vk) for r in records)
            done._obj.value = count
            return 1
        kernel = SimpleNamespace(CreateFileW=Function(lambda *a: 0x123456789),
                                 WriteConsoleInputW=Function(write), CloseHandle=Function(lambda *a: True))
        with patch.object(ctypes, 'windll', SimpleNamespace(kernel32=kernel), create=True):
            console = win_bridge.Console()
            gate = SimpleNamespace(blocked=lambda: False)
            self.assertEqual(win_bridge.deliver('日本😀\n次\r行\x00\x1b', gate, console, idle=lambda: None, sleep=lambda _: None), {'ok': True})
            console.close()
        units = [char for down, char, _ in received if down]
        raw = b''.join(n.to_bytes(2, 'little') for n in units)
        self.assertEqual(raw.decode('utf-16-le'), '\x1b[200~日本😀 次 行\x1b[201~\r')
        self.assertTrue(all(received[i][0] == 1 and received[i + 1][0] == 0 and received[i][1] == received[i + 1][1] for i in range(0, len(received), 2)))
        self.assertEqual(received[-2][2], 13)
        self.assertEqual(ctypes.sizeof(win_bridge.InputRecord), 20)

    def test_hold_before_enter_and_typing(self):
        console = Mock()
        gate = SimpleNamespace(blocked=Mock(side_effect=[False, False, True]))
        reply = win_bridge.deliver('声', gate, console, idle=lambda: None, sleep=lambda _: None)
        self.assertEqual(reply, {'ok': False, 'hold': True})
        console.write.assert_called_once_with('\x1b[200~声\x1b[201~')
        console.reset_mock()
        gate.blocked = lambda: False
        self.assertEqual(win_bridge.deliver('声', gate, console, idle=Mock(side_effect=[2, 0.01]), sleep=lambda _: None), {'ok': False, 'typing': True})
        self.assertEqual(console.write.call_count, 1)
        console.reset_mock()
        self.assertEqual(win_bridge.deliver('声', gate, console, idle=lambda: 0, clock=Mock(side_effect=[0, 0.5, 5]), sleep=lambda _: None), {'ok': False, 'timeout': True})
        console.write.assert_not_called()

    def test_hotkey_fallback_and_explicit(self):
        for specified, expected in (([None, None], ['ctrl+alt+z', 'ctrl+alt+x']), (['ctrl+shift+a', 'ctrl+alt+b'], ['ctrl+shift+a', 'ctrl+alt+b'])):
            calls, removed = [], []
            def register(hwnd, index, mods, vk):
                calls.append((index, mods, vk))
                return not (mods & 8)
            user = SimpleNamespace(RegisterHotKey=register, UnregisterHotKey=lambda hwnd, i: removed.append(i), GetMessageW=lambda *a: 0, PostThreadMessageW=lambda *a: 1)
            api = SimpleNamespace(user32=user, kernel32=SimpleNamespace(GetCurrentThreadId=lambda: 42))
            with patch.object(ctypes, 'windll', api, create=True):
                keys = controls.Hotkeys(lambda _: None, *specified).start()
                keys.close()
            self.assertEqual(keys.keys, expected)
            self.assertEqual(removed, [1, 2])
            self.assertTrue(all(mods & 0x4000 for _, mods, _ in calls))
            if specified == [None, None]:
                self.assertEqual([mods & 15 for _, mods, _ in calls], [8, 3, 8, 3])

    def test_msvcrt_keys_and_locking(self):
        events = queue.SimpleQueue()
        fake = SimpleNamespace(kbhit=lambda: True, getwch=lambda: 'x', LK_NBLCK=1, LK_UNLCK=2, locking=Mock())
        with tempfile.TemporaryDirectory() as directory, patch.dict(sys.modules, {'msvcrt': fake}):
            control = controls.Controls(events, SimpleNamespace())
            with patch.object(controls.os, 'name', 'nt'):
                control.poll()
            self.assertEqual(events.get_nowait(), 'cancel')
            with patch.object(ipc, 'IS_WINDOWS', True):
                with ipc.FileLock(Path(directory) / 'lock'):
                    pass
            self.assertEqual([c.args[1:] for c in fake.locking.call_args_list], [(1, 1), (2, 1)])

    def test_windows_pid_is_query_only(self):
        def exit_code(handle, value):
            value._obj.value = 259
            return True
        kernel = SimpleNamespace(OpenProcess=Function(lambda *a: 0x123456789),
                                 GetExitCodeProcess=Function(exit_code), CloseHandle=Function(lambda *a: True))
        with patch.object(ctypes, 'windll', SimpleNamespace(kernel32=kernel), create=True), patch.object(ipc, 'IS_WINDOWS', True), patch.object(ipc.os, 'kill') as kill:
            self.assertTrue(ipc.pid_alive(123))
            kill.assert_not_called()

    def test_console_lifecycle_and_ctrl_c(self):
        from voice_claude import ear
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory, 'CLAUDE_VOICE_RUNTIME': directory, 'LOCALAPPDATA': str(Path(directory) / 'local'), 'APPDATA': str(Path(directory) / 'roaming')}), patch.object(win_bridge, 'Console') as console, patch.object(ear, 'EarSocket') as ears, patch.object(win_bridge.subprocess, 'Popen') as popen, patch.object(win_bridge.signal, 'signal', return_value='以前の処理') as handler:
            popen.return_value.wait.side_effect = [KeyboardInterrupt(), 42]
            self.assertEqual(win_bridge.bridge(['claude.exe', '--model', 'sonnet']), 42)
            self.assertEqual(popen.call_args.args[0], ['claude.exe', '--model', 'sonnet'])
            self.assertNotIn('creationflags', popen.call_args.kwargs)
            self.assertNotIn('start_new_session', popen.call_args.kwargs)
            self.assertIn('CLAUDE_VOICE_HOLD', popen.call_args.kwargs['env'])
            self.assertEqual(handler.call_args.args[1], '以前の処理')
            console.return_value.close.assert_called_once()
            ears.return_value.close.assert_called_once()

    def test_last_input_and_unknown_foreground(self):
        def last(value):
            value._obj.tick = 900
            return 1
        kernel = SimpleNamespace(GetConsoleWindow=Function(lambda: 123), GetTickCount=lambda: 2000)
        user = SimpleNamespace(GetForegroundWindow=Function(lambda: 123), GetLastInputInfo=last)
        with patch.object(ctypes, 'windll', SimpleNamespace(kernel32=kernel, user32=user), create=True):
            self.assertAlmostEqual(win_bridge.last_input(), 1.1)
            user.GetForegroundWindow = Function(lambda: 456)
            self.assertIsNone(win_bridge.last_input())
            user.GetForegroundWindow = Function(lambda: 0)
            self.assertIsNone(win_bridge.last_input())

    def test_paths_commands_and_background_flags(self):
        python = 'C:\\日本 語\\Python\\python.exe'
        hook = 'C:\\声 の 道具\\hook.py'
        settings = launch.settings(python, hook, windows=True)
        for groups in settings['hooks'].values():
            for group in groups:
                for h in group['hooks']:
                    self.assertEqual(h['command'], python.replace('\\', '/'))
                    self.assertEqual(h['args'], ['-X', 'utf8', hook.replace('\\', '/')])
                    self.assertNotIn('async', h)
        with tempfile.TemporaryDirectory(prefix='日本 語 ') as directory, patch.dict(os.environ, {'XDG_RUNTIME_DIR': directory, 'CLAUDE_VOICE_RUNTIME': directory, 'LOCALAPPDATA': str(Path(directory) / 'local'), 'APPDATA': str(Path(directory) / 'roaming')}), patch.object(launch.subprocess, 'run', return_value=SimpleNamespace(stdout='--append-system-prompt-file')):
            command = launch.claude_command('C:/日本 語/claude.exe', ['--model', 'sonnet'], True)
            self.assertEqual(command[0], 'C:/日本 語/claude.exe')
            self.assertEqual(command[-2:], ['--model', 'sonnet'])
            self.assertIn('--append-system-prompt-file', command)
            self.assertIn('hooks', ipc.read_json(command[2]))
        self.assertEqual(launch.background_flags(True)['creationflags'], 0x08000200)
        self.assertEqual(launch.background_flags(False), {'start_new_session': True})
        with patch.object(launch.os, 'name', 'nt'), patch.object(launch.shutil, 'which', side_effect=lambda name: '実行ファイル' if name == 'claude.exe' else 'バッチ') as which:
            self.assertEqual(launch.claude_executable(), '実行ファイル')
            which.assert_called_once_with('claude.exe')

    def test_import_without_unix_modules(self):
        script = r'''
import builtins, importlib, os, sys
original = builtins.__import__
blocked = {'fcntl', 'termios', 'pty', 'resource', 'grp', 'pwd'}
def load(name, *args, **kwargs):
    if name.split('.')[0] in blocked:
        raise ImportError('試験で利用不可: ' + name)
    return original(name, *args, **kwargs)
builtins.__import__ = load
for name in ('assets', 'ipc', 'speak_socket', 'hook', 'watch', 'win_bridge', 'launch', 'handsfree', 'controls',
             'codex_gate', 'codex_hook', 'codex_watch'):
    importlib.import_module('voice_claude.' + name)
import clip_tts, mic_stt
'''
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, '-c', script], cwd=launch.ROOT, capture_output=True, text=True,
                                    env=dict(os.environ, XDG_RUNTIME_DIR=directory, CLAUDE_VOICE_RUNTIME=directory, LOCALAPPDATA=str(Path(directory) / 'local'), APPDATA=str(Path(directory) / 'roaming'), XDG_STATE_HOME=directory))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_help_without_starting_children(self):
        for name in ('launch.py', '../mic_stt.py', '../clip_tts.py'):
            with tempfile.TemporaryDirectory() as directory:
                result = subprocess.run([sys.executable, str(launch.HERE / name), '--help'], capture_output=True, text=True,
                                        env=dict(os.environ, XDG_RUNTIME_DIR=directory, CLAUDE_VOICE_RUNTIME=directory, LOCALAPPDATA=str(Path(directory) / 'local'), APPDATA=str(Path(directory) / 'roaming')))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('使い方:', result.stdout)
                self.assertIn('オプション', result.stdout)
                self.assertNotIn('usage:', result.stdout)
                self.assertNotIn('options:', result.stdout)
                self.assertFalse(list(Path(directory).glob('*.pid')))
        self.assertFalse(launch.conversation(['--print']))
        self.assertFalse(launch.conversation(['-p', '文']))
        self.assertFalse(launch.conversation(['--version']))


from voice_claude.test_launch import Lifecycle


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__':
    unittest.main()
