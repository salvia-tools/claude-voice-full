"""起動中の預かりと公開競合の試験。"""
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voice_claude import ipc, pending
from voice_claude.speak_socket import SpeakSocket, send_request


class PendingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'CLAUDE_VOICE_RUNTIME': self.tmp.name,
                                         'CLAUDE_VOICE_NO_SPEAK': '0'})
        self.env.start()
        self.endpoint = patch('voice_claude.speak_socket.socket_path', lambda: str(Path(self.tmp.name) / 'speak.json'))
        self.endpoint.start()
        ipc.atomic_json(Path(self.tmp.name) / 'services.json', {'owned': {'speak': {
            'pid': os.getpid(), 'created': ipc.process_created(os.getpid())}}})
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.env.stop)
        self.addCleanup(self.endpoint.stop)
        # 通信層は既存の test_ipc が担当する。ここでは公開と同時送信を検証する。
        servers = {}
        class LocalServer:
            def __init__(self, handler, path):
                self.handler, self.path = handler, Path(path)
            def start(self):
                servers[str(self.path)] = self
                ipc.atomic_json(self.path, {})
                return self
            def close(self):
                self.path.unlink(missing_ok=True)
                servers.pop(str(self.path), None)
        def local_request(value, path, timeout=1):
            ipc.read_json(path)
            return servers[str(path)].handler(value)
        for mocked in (patch.object(ipc, 'Server', LocalServer),
                       patch.object(ipc, 'request', local_request)):
            mocked.start()
            self.addCleanup(mocked.stop)

    def send(self, text, **kw):
        send_request(dict(op='speak', text=text, owner=os.getpid(), wait=True, **kw))

    def drain(self):
        result = []
        with pending.lock():
            pending.drain(lambda r: result.append(r['text']))
        return result

    def test_latest_and_cancel(self):
        for text in ['古い', '書き出し', '残り']:
            self.send(text)
        self.assertEqual(self.drain(), ['書き出し', '残り'])
        self.send('返答')
        send_request({'op': 'stop', 'owner': os.getpid()})
        self.assertEqual(self.drain(), [])
        self.send('返答')
        send_request({'op': 'stop'})
        self.assertEqual(self.drain(), [])
        self.send('旧')
        send_request({'op': 'speak', 'text': '新', 'owner': os.getpid()})
        self.assertEqual(self.drain(), ['新'])

    def test_expired_dead_disabled(self):
        self.send('期限切れ')
        data = ipc.read_json(pending.path())
        data[0]['at'] = time.time() - 121
        ipc.atomic_json(pending.path(), data)
        self.assertEqual(self.drain(), [])
        with patch.object(ipc, 'pid_alive', side_effect=lambda pid: pid == os.getpid()):
            send_request({'op': 'speak', 'text': '閉じた窓', 'owner': 99999999})
            self.assertEqual(self.drain(), [])
        with patch.dict(os.environ, {'CLAUDE_VOICE_NO_SPEAK': '1'}):
            self.send('無効')
        self.assertFalse(pending.path().exists())
        (Path(self.tmp.name) / 'services.json').unlink()
        self.send('不在')
        self.assertFalse(pending.path().exists())

    def test_ready_race(self):
        for i in range(50):
            played = []
            server = SpeakSocket(threading.Lock(), lambda text: text,
                                 played.append, lambda: None)
            errors = []
            barrier = threading.Barrier(2)
            def write():
                try:
                    barrier.wait()
                    self.send(str(i))
                except Exception as exc:
                    errors.append(exc)
            thread = threading.Thread(target=write)
            thread.start()
            barrier.wait()
            server.start()
            thread.join()
            deadline = time.monotonic() + 2
            while not played and time.monotonic() < deadline:
                time.sleep(.005)
            server.close()
            self.assertEqual(errors, [])
            self.assertEqual(played, [str(i)])
            self.assertFalse(pending.path().exists())

    def test_notice_does_not_remove_answers(self):
        self.send('書き出し')
        self.send('残り')
        played = []
        server = SpeakSocket(threading.Lock(), lambda text: text, played.append, lambda: None)
        server.start()
        try:
            send_request({'op': 'speak', 'text': '音声の準備ができました。',
                          'wait': True, 'owner': 'startup-notice'})
            deadline = time.monotonic() + 2
            while len(played) < 3 and time.monotonic() < deadline:
                time.sleep(.005)
            self.assertEqual(played[:2], ['書き出し', '残り'])
        finally:
            server.close()


if __name__ == '__main__':
    unittest.main()
