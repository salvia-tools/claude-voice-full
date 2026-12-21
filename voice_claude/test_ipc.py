"""実際の置き場所、モデル、既存プロセスを使わない通信の試験。"""
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import ipc
from voice_claude.input_gate import InputGate, update_hold


class Connection:
    def __init__(self, value):
        self.data = [value, b'']
        self.reply = bytearray()
        self.timeouts = []

    def __enter__(self): return self
    def __exit__(self, *args): pass
    def recv(self, size):
        data = self.data.pop(0)
        if len(data) > size:
            self.data.insert(0, data[size:])
        return data[:size]
    def sendall(self, data): self.reply.extend(data)
    def settimeout(self, value): self.timeouts.append(value)


class Protocol(unittest.TestCase):
    def test_authentication_and_limits(self):
        handler = Mock(return_value={'ok': True})
        server = ipc.Server(handler, '/未使用')
        for value in ({'op': 'quit'}, {'op': 'quit', 'token': '違う'}, {'token': 1}, [], '壊れた'):
            data = json.dumps(value).encode() if value != '壊れた' else b'!'
            conn = Connection(data)
            server._client(conn)
            self.assertEqual(conn.reply, b'')
        handler.assert_not_called()
        for data in (b'x' * (ipc.MAX_BYTES + 1), b'\xff'):
            conn = Connection(data)
            server._client(conn)
            self.assertEqual(conn.reply, b'')
        conn = Connection(json.dumps({'op': 'quit', 'token': server.token}).encode())
        server._client(conn)
        self.assertEqual(json.loads(conn.reply), {'ok': True})
        handler.assert_called_once_with({'op': 'quit'})
        self.assertTrue(all(0 < n <= 1 for n in conn.timeouts))

    def test_absolute_receive_deadline(self):
        conn = Connection(b'123')
        with patch.object(ipc.time, 'monotonic', side_effect=[0, 0.1, 1.01]):
            with self.assertRaises(ValueError):
                ipc.receive(conn)

    def test_concurrent_connections(self):
        calls = []
        server = ipc.Server(lambda value: calls.append(value['i']) or {'ok': True}, '/未使用')
        clients = [Connection(json.dumps({'token': server.token, 'i': i}).encode()) for i in range(12)]
        threads = [threading.Thread(target=server._client, args=(c,)) for c in clients]
        for t in threads: t.start()
        for t in threads: t.join(2)
        self.assertEqual(sorted(calls), list(range(12)))
        self.assertTrue(all(json.loads(c.reply) == {'ok': True} for c in clients))


class Files(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        env = patch.dict(os.environ, {'XDG_RUNTIME_DIR': self.temp.name, 'CLAUDE_VOICE_RUNTIME': self.temp.name, 'LOCALAPPDATA': str(Path(self.temp.name) / 'local'), 'APPDATA': str(Path(self.temp.name) / 'roaming')})
        env.start()
        self.addCleanup(env.stop)

    def test_atomic_mode_retry_and_dead_owner(self):
        path = self.root / '口.json'
        ipc.atomic_json(path, {'pid': 99999999, 'port': 1, 'token': '古い'})
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(OSError), patch.object(ipc.socket, 'create_connection') as connect:
            ipc.request({'op': 'quit'}, path)
        connect.assert_not_called()
        original = os.replace
        calls = []
        def replace(a, b):
            calls.append(1)
            if len(calls) < 3: raise PermissionError()
            return original(a, b)
        with patch.object(ipc.os, 'replace', side_effect=replace):
            ipc.atomic_json(path, {'新しい': True})
        self.assertEqual(ipc.read_json(path), {'新しい': True})
        self.assertEqual(len(calls), 3)
        self.assertEqual(list(self.root.iterdir()), [path])

    def fake_start(self, server):
        listener = Mock()
        listener.getsockname.return_value = ('127.0.0.1', 1234)
        with patch.object(ipc.socket, 'socket', return_value=listener), patch.object(ipc.threading.Thread, 'start'):
            server.start()
        return server

    def test_stale_file_live_owner_and_owned_cleanup(self):
        path = self.root / '口.json'
        ipc.atomic_json(path, {'pid': 99999999})
        server = self.fake_start(ipc.Server(lambda _: None, path))
        self.assertEqual(ipc.read_json(path)['pid'], os.getpid())
        with self.assertRaises(OSError):
            self.fake_start(ipc.Server(lambda _: None, path))
        ipc.atomic_json(path, {'pid': os.getpid(), 'token': '別の受け口'})
        server.close()
        self.assertTrue(path.exists())
        with self.assertRaises(OSError):
            self.fake_start(ipc.Server(lambda _: None, path))

    def test_instance(self):
        instance = ipc.Instance('試験')
        with instance:
            self.assertEqual(ipc.read_json(instance.path), os.getpid())
            with self.assertRaises(OSError):
                ipc.Instance('試験').__enter__()
        self.assertFalse(instance.path.exists())

    def test_real_tcp(self):
        try:
            server = ipc.Server(lambda value: {'ok': value.get('op') == 'ping'}, self.root / '実通信.json').start()
        except PermissionError:
            self.skipTest('この実行環境はローカルＴＣＰ通信を許可していません')
        try:
            self.assertEqual(ipc.request({'op': 'ping'}, server.path), {'ok': True})
        finally:
            server.close()


class Holds(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / '印'
        env = patch.dict(os.environ, {'CLAUDE_VOICE_HOLD': str(self.path)})
        env.start()
        self.addCleanup(env.stop)
        self.gate = InputGate(self.path)

    def event(self, name, tool='Bash', value=None, **extra):
        update_hold({'hook_event_name': name, 'tool_name': tool, 'tool_input': value or {}, **extra})

    def test_unrelated_completion_preserves_hold(self):
        self.event('PermissionRequest', value={'command': '危険'})
        self.event('PostToolUse', 'Read')
        self.event('PostToolUseFailure', 'Read')
        self.assertTrue(self.gate.blocked())
        self.event('PostToolUse', value={'command': '危険'})
        self.assertFalse(self.gate.blocked())

    def test_only_exact_answer_removes_oldest_permission(self):
        self.event('PermissionRequest', value={'command': '最初'})
        self.event('PermissionRequest', value={'command': '次'})
        first = min(self.path.iterdir(), key=lambda p: ipc.read_json(p)['created'])
        for data in (b'\x1b[A', b'\x1b[1;5D', b'123', b'yes', b'a\r'):
            self.gate.key(data, 10)
            self.assertTrue(first.exists())
        for data in (b'\x1b[I', b'\x1b[O', b'\x1b[<0;1;2M', b'\x1b[?62;c', b'\x1b[12;3R', b'\x1b[Mabc'):
            self.gate.last_key = 0
            self.gate.key(data, 10)
            self.assertEqual(self.gate.last_key, 0)
            self.assertTrue(first.exists())
        self.gate.key(b'\r', 10)
        self.assertFalse(first.exists())
        self.assertEqual(len(list(self.path.iterdir())), 1)
        self.gate.key(b'n', 11)
        self.assertFalse(self.gate.blocked())

    def test_questions_notifications_and_clear_events(self):
        for tool in ('AskUserQuestion', 'ExitPlanMode'):
            self.event('PreToolUse', tool)
            self.gate.key(b'\r', 1)
            self.gate.key(b'\x1b', 2)
            self.assertTrue(self.gate.blocked())
            self.event('PostToolUse', tool)
            self.assertFalse(self.gate.blocked())
        self.event('Elicitation', value={'a': 1})
        self.gate.key(b'1', 2)
        self.assertTrue(self.gate.blocked())
        self.event('ElicitationResult', value={'a': 1})
        self.assertFalse(self.gate.blocked())
        self.event('PermissionRequest', value={'command': '確認する処理'})
        update_hold({'hook_event_name': 'Notification', 'notification_type': 'permission_prompt'})
        update_hold({'hook_event_name': 'Notification', 'notification_type': 'permission_prompt', 'tool_name': 'Bash'})
        self.assertEqual(len(list(self.path.iterdir())), 1)
        self.event('PostToolUse', value={'command': '確認する処理'})
        self.event('PermissionRequest')
        self.event('Notification', notification_type='permission_prompt')
        self.assertEqual(len(list(self.path.iterdir())), 1)
        self.event('PostToolUse')
        self.event('Notification', '', notification_type='permission_prompt')
        self.event('Notification', '', notification_type='permission_prompt')
        self.assertEqual(len(list(self.path.iterdir())), 1)
        self.gate.key(b'y', 2)
        self.assertFalse(self.gate.blocked())
        for name in ('Stop', 'StopFailure', 'UserPromptSubmit', 'Interrupt'):
            self.event('PermissionRequest')
            self.event('Elicitation')
            self.event(name)
            self.assertFalse(self.gate.blocked())

    def test_unreadable_hold_fails_closed(self):
        with patch.object(Path, 'iterdir', side_effect=PermissionError()):
            self.assertTrue(self.gate.blocked())
        self.path.write_text('旧形式も届けない', encoding='utf-8')
        self.assertTrue(self.gate.blocked())

    def test_typing_and_timeout_are_spoken_and_logged(self):
        import mic_stt
        from voice_claude import speak_socket
        for reason in ('typing', 'timeout'):
            with patch.object(speak_socket, 'send_request', side_effect=[speak_socket.RequestRejected({'ok': False, reason: True}), None]) as send, patch('sys.stdout', new_callable=io.StringIO) as out:
                result = mic_stt.deliver_talk('残す言葉')
                self.assertEqual(result, '文字を打っている途中だったので、今の言葉は届けていません。')
                self.assertIn('残す言葉', out.getvalue())
                self.assertEqual(send.call_args_list[1].args[0]['text'], result)


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__':
    unittest.main()
