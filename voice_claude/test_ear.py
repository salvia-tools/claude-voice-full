"""実物の Claude・音声装置・追加パッケージを使わない耳の試験。"""

import ast
import errno
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import pty
import select
import signal
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import termios
import time
import unittest
import unittest.mock
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_claude import ipc
from voice_claude.input_gate import update_hold, hold_key
BRIDGE = ROOT / 'voice_claude/pty_bridge.py'
spec = importlib.util.spec_from_file_location('ear', BRIDGE)
ear = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ear)

CHILD = r'''
import os, signal, sys, termios, tty
import pathlib, shutil
shutil.rmtree(pathlib.Path(os.environ['CLAUDE_VOICE_HOLD']), ignore_errors=True)   # 会話が始まった (SessionStart)
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
tty.setraw(0)
if sys.argv[2:] == ['interrupt']:
    tty.setcbreak(0)
    attrs = termios.tcgetattr(0)
    attrs[3] |= termios.ISIG
    termios.tcsetattr(0, termios.TCSANOW, attrs)
    signal.signal(signal.SIGINT, lambda *_: sys.exit(42))
def resize(*args):
    import fcntl, struct
    with open(sys.argv[1] + '.size', 'w') as f:
        f.write(str(struct.unpack('HHHH', fcntl.ioctl(0, termios.TIOCGWINSZ, b'\0'*8))[:2]))
signal.signal(signal.SIGWINCH, resize)
open(sys.argv[1] + '.ready', 'w').close()
os.write(1, '準備完了'.encode())
while True:
    data = os.read(0, 4096)
    if not data:
        break
    os.write(fd, data)
    if b'\x04' in data:
        sys.exit(23)
'''


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ear-')
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.path = self.directory / 'claude-voice-ear.sock'
        self.processes = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        # この試験が起動した子だけを終了させる。
        for proc, master, slave, _, _ in self.processes:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            os.close(master)
            os.close(slave)

    def wait_for(self, condition, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return
            for _, master, _, _, _ in self.processes:
                if select.select([master], [], [], 0)[0]:
                    try:
                        os.read(master, 65536)
                    except OSError:
                        pass
            time.sleep(0.01)
        self.fail('試験用プロセスの応答が時間内に届きません')

    def require_socket(self):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(('127.0.0.1', 0))
        except PermissionError:
            self.skipTest('この実行環境はローカルＴＣＰ通信を許可していません')

    def start(self):
        self.require_socket()
        master, slave = pty.openpty()
        saved = termios.tcgetattr(slave)
        target = self.directory / f'bytes-{len(self.processes)}'
        proc = subprocess.Popen([sys.executable, str(BRIDGE), '--', sys.executable,
                                 '-c', CHILD, str(target)], stdin=slave, stdout=slave,
                                stderr=slave, env={**os.environ, 'CLAUDE_VOICE_EAR_SOCK': str(self.path),
                                                   'XDG_RUNTIME_DIR': str(self.directory), 'CLAUDE_VOICE_RUNTIME': str(self.directory), 'LOCALAPPDATA': str(Path(str(self.directory)) / 'local'), 'APPDATA': str(Path(str(self.directory)) / 'roaming')})
        item = (proc, master, slave, saved, target)
        self.processes.append(item)
        self.wait_for(lambda: Path(str(target) + '.ready').exists() and self.path.exists()
                      and ipc.read_json(self.path)['pid'] == proc.pid)
        return item

    def request(self, request, expect=True):
        info = ipc.read_json(self.path)
        if isinstance(request, dict):
            request = dict(request, token=info['token'])
        with socket.create_connection(('127.0.0.1', info['port'])) as client:
            client.settimeout(6)
            try:
                client.sendall(json.dumps(request, ensure_ascii=False).encode())
                client.shutdown(socket.SHUT_WR)
                result = client.recv(256)
            except (BrokenPipeError, ConnectionResetError):
                if expect:
                    raise
                result = b''
        if expect:
            self.assertEqual(json.loads(result), {'ok': True})
        else:
            self.assertEqual(result, b'')

    def content(self, item):
        return item[4].read_bytes()

    def test_keys_paste_controls_long_text_and_exit(self):
        item = self.start()
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.request({'op': 'ping'})
        os.write(item[1], b'abc\x03')
        self.wait_for(lambda: self.content(item) == b'abc\x03')
        text = '声\x00\x1b\x7f\x85\tです\n次\r行'
        self.request({'op': 'say', 'text': text})
        expected = b'abc\x03\x1b[200~' + '声\tです 次 行'.encode() + b'\x1b[201~\r'
        self.wait_for(lambda: self.content(item) == expected)
        long_text = '日本' * 10000
        self.request({'op': 'say', 'text': long_text})
        expected += b'\x1b[200~' + long_text.encode() + b'\x1b[201~\r'
        self.wait_for(lambda: self.content(item) == expected)
        self.request({'op': 'say', 'text': '\x00\x1b'}, expect=False)
        self.request({'op': 'say', 'text': 123}, expect=False)
        self.request([], expect=False)
        with socket.create_connection(('127.0.0.1', ipc.read_json(self.path)['port'])) as client:
            client.settimeout(3)
            client.sendall(b'{broken')
            client.shutdown(socket.SHUT_WR)
            self.assertEqual(client.recv(256), b'')
        self.request({'op': 'say', 'text': 'あ' * 22000}, expect=False)
        os.write(item[1], b'\x04')
        self.wait_for(lambda: item[0].poll() is not None)
        self.assertEqual(item[0].returncode, 23)
        self.assertEqual(termios.tcgetattr(item[2]), item[3])
        self.assertFalse(self.path.is_symlink())
        self.assertFalse(self.path.exists())
        self.assertFalse(list(self.directory.glob('claude-voice-ear-*.json')))

    def test_multiple_activation_and_cleanup(self):
        self.require_socket()
        stale = self.directory / 'claude-voice-ear-99999999.json'
        ipc.atomic_json(stale, {'pid': 99999999})
        first = self.start()
        self.assertFalse(stale.exists())
        first_sock = ipc.read_json(self.path)['token']
        second = self.start()
        self.request({'op': 'say', 'text': '二番'})
        self.wait_for(lambda: '二番'.encode() in self.content(second))
        self.assertEqual(self.content(first), b'')
        os.write(first[1], b'k')
        self.wait_for(lambda: ipc.read_json(self.path)['token'] == first_sock)
        self.request({'op': 'say', 'text': '一番'})
        self.wait_for(lambda: '一番'.encode() in self.content(first))
        second[0].terminate()
        self.wait_for(lambda: second[0].poll() is not None)
        self.assertEqual(ipc.read_json(self.path)['token'], first_sock)
        self.assertEqual(termios.tcgetattr(second[2]), second[3])
        first[0].send_signal(signal.SIGHUP)
        self.wait_for(lambda: first[0].poll() is not None)
        self.assertEqual(termios.tcgetattr(first[2]), first[3])
        self.assertFalse(self.path.exists())
        self.assertFalse(list(self.directory.glob('claude-voice-ear-*.json')))
        self.assertFalse(self.path.is_symlink())

    def test_resize(self):
        item = self.start()
        fcntl.ioctl(item[2], termios.TIOCSWINSZ, struct.pack('HHHH', 37, 101, 0, 0))
        item[0].send_signal(signal.SIGWINCH)
        size = Path(str(item[4]) + '.size')
        self.wait_for(lambda: size.exists() and size.read_text() == '(37, 101)')

    def test_nonterminal_exec(self):
        result = subprocess.run([sys.executable, str(BRIDGE), '--', sys.executable,
                                 '-c', 'import sys; print(sys.stdin.read()); sys.exit(17)'],
                                input='日本語', text=True, capture_output=True,
                                env={**os.environ, 'CLAUDE_VOICE_EAR_SOCK': str(self.path),
                                     'XDG_RUNTIME_DIR': str(self.directory), 'CLAUDE_VOICE_RUNTIME': str(self.directory), 'LOCALAPPDATA': str(Path(str(self.directory)) / 'local'), 'APPDATA': str(Path(str(self.directory)) / 'roaming')})
        self.assertEqual(result.returncode, 17)
        self.assertEqual(result.stdout, '日本語\n')
        self.assertFalse(self.path.exists())

    def test_exec_failure_restores_terminal(self):
        self.require_socket()
        master, slave = pty.openpty()
        saved = termios.tcgetattr(slave)
        proc = subprocess.Popen([sys.executable, str(BRIDGE), '--', '/存在しない実行ファイル'],
                                stdin=slave, stdout=slave, stderr=slave,
                                env={**os.environ, 'CLAUDE_VOICE_EAR_SOCK': str(self.path)})
        self.processes.append((proc, master, slave, saved, self.directory / 'unused'))
        self.wait_for(lambda: proc.poll() is not None)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(termios.tcgetattr(slave), saved)
        self.assertFalse(self.path.is_symlink())


class TerminalTests(unittest.TestCase):
    def test_terminal_without_socket_transport(self):
        # 通信を代役にし、ソケット禁止環境でも端末そのものは実測する。
        with tempfile.TemporaryDirectory(prefix='ear-terminal-') as directory:
            for ending in ('key', 'interrupt', 'term', 'hup', 'failure'):
                with self.subTest(ending=ending):
                    master, slave = pty.openpty()
                    saved = termios.tcgetattr(slave)
                    target = Path(directory) / ending
                    bootstrap = r"""
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location('ear', sys.argv[1])
ear = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ear)
class Transport:
    def __init__(self):
        self.listener, self.other = os.pipe()
        self.clients = {}
    def start(self): pass
    def activate(self): pass
    def close(self):
        os.close(self.listener)
        os.close(self.other)
ear.EarSocket = Transport
command = [sys.executable, '-c', sys.argv[2], sys.argv[3], sys.argv[4]]
if sys.argv[4] == 'failure':
    command = ['/存在しない実行ファイル']
sys.exit(ear.bridge(command))
"""
                    proc = subprocess.Popen([sys.executable, '-c', bootstrap, str(BRIDGE),
                                             CHILD, str(target), ending],
                                            stdin=slave, stdout=slave, stderr=slave,
                                            env={**os.environ, 'XDG_RUNTIME_DIR': directory, 'CLAUDE_VOICE_RUNTIME': directory, 'LOCALAPPDATA': str(Path(directory) / 'local'), 'APPDATA': str(Path(directory) / 'roaming')})
                    try:
                        deadline = time.monotonic() + 5
                        while proc.poll() is None and time.monotonic() < deadline:
                            if select.select([master], [], [], 0.01)[0]:
                                os.read(master, 65536)
                            if Path(str(target) + '.ready').exists():
                                break
                        if ending != 'failure':
                            self.assertIsNone(proc.poll())
                            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 41, 103, 0, 0))
                            proc.send_signal(signal.SIGWINCH)
                            size = Path(str(target) + '.size')
                            deadline = time.monotonic() + 3
                            while not size.exists() and time.monotonic() < deadline:
                                time.sleep(0.01)
                            self.assertTrue(size.exists())
                            self.assertEqual(size.read_text(), '(41, 103)')
                            if ending == 'key':
                                os.write(master, b'abc\x03\x04')
                            elif ending == 'interrupt':
                                os.write(master, b'\x03')
                            else:
                                proc.send_signal(signal.SIGTERM if ending == 'term' else signal.SIGHUP)
                        code = proc.wait(timeout=5)
                        self.assertEqual(termios.tcgetattr(slave), saved)
                        if ending == 'key':
                            self.assertEqual(code, 23)
                            self.assertEqual(target.read_bytes(), b'abc\x03\x04')
                        elif ending == 'interrupt':
                            self.assertEqual(code, 42)
                        elif ending == 'failure':
                            self.assertEqual(code, 127)
                        else:
                            self.assertEqual(code, 128 + (signal.SIGTERM if ending == 'term' else signal.SIGHUP))
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                            proc.wait()
                        os.close(master)
                        os.close(slave)


class BufferTests(unittest.TestCase):
    def test_partial_and_eagain(self):
        pending = bytearray(b'abcdef')
        with patch.object(ear.os, 'write', side_effect=[2, BlockingIOError(errno.EAGAIN, ''), 4]):
            ear.write_pending(5, pending)
            self.assertEqual(pending, b'cdef')
            ear.write_pending(5, pending)
            self.assertEqual(pending, b'cdef')
            ear.write_pending(5, pending)
            self.assertEqual(pending, b'')


class RecordingTests(unittest.TestCase):
    def setUp(self):
        # モデル・再実行・音声パッケージを読み込まず、状態クラスだけを検証する。
        tree = ast.parse((ROOT / 'mic_stt.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'TalkRecording')
        scope = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'mic_stt.py', 'exec'), scope)
        self.state = scope['TalkRecording']()

    def test_start_finish_preroll(self):
        for n in range(12):
            self.state.feed(n, 0.05)
        self.state.start()
        self.assertTrue(self.state.recording)
        for n in range(8):
            self.state.feed(n + 12, 0.05)
        result = self.state.finish()
        self.assertEqual(result, list(range(2, 20)))
        self.assertFalse(self.state.recording)

    def test_cancel_short_and_maximum(self):
        self.state.start()
        self.state.feed('音', 0.2)
        self.state.cancel()
        self.assertIsNone(self.state.finish())
        self.state.start()
        self.state.feed('短い音', 0.39)
        self.assertEqual(self.state.finish(), [])
        self.state.start()
        self.assertIsNone(self.state.feed('音', 299.9))
        self.assertEqual(self.state.feed('続き', 0.1), ['音', '続き'])
        self.assertFalse(self.state.recording)


class HandsFreeTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT))
        tree = ast.parse((ROOT / 'mic_stt.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'HandsFree')
        scope = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'mic_stt.py', 'exec'), scope)
        self.recorded, self.sent, self.stops = [], [], []
        self.state = scope['HandsFree'](lambda *job: self.recorded.append(job), self.sent.append,
                                        lambda: self.stops.append('停止'))
        self.n = 0

    def feed(self, count, speech):
        for _ in range(count):
            self.state.feed(self.n, 512 / 16000, speech)
            self.n += 1

    def utterance(self):
        self.feed(20, True)
        self.feed(38, False)
        return self.recorded[-1][0]

    def test_start_end_preroll_and_stop_once(self):
        self.feed(30, False)
        self.feed(7, True)
        self.assertIsNone(self.state.chunks)
        self.feed(1, True)
        self.assertIsNotNone(self.state.chunks)
        self.assertEqual(self.state.chunks[0], 11)
        self.assertEqual(self.stops, [])
        self.feed(30, True)
        self.assertEqual(self.stops, ['停止'])
        self.feed(37, False)
        self.assertEqual(self.recorded, [])
        self.feed(1, False)
        self.assertEqual(len(self.recorded), 1)
        self.assertEqual(self.recorded[0][1], list(range(11, 106)))

    def test_discard_cough_and_maximum(self):
        self.feed(9, True)
        self.feed(38, False)
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.stops, [])
        self.feed(3750, True)
        self.assertEqual(len(self.recorded), 1)
        self.assertEqual(len(self.stops), 1)

    def test_voice_minimum_and_custom_silence(self):
        self.state.end_silence = 0.32
        self.feed(10, True)
        self.feed(10, False)
        self.assertEqual(self.recorded, [])
        self.feed(11, True)
        self.feed(9, False)
        self.assertEqual(self.recorded, [])
        self.feed(1, False)
        self.assertEqual(len(self.recorded), 1)

    def test_join_and_expire(self):
        token = self.utterance()
        self.state.result(token, 'この部分だけど')
        self.feed(30, False)
        second = self.utterance()
        self.assertEqual(self.sent, [])
        self.state.result(second, '変更してください。')
        self.assertEqual(self.sent, ['この部分だけど変更してください。'])
        token = self.utterance()
        self.state.result(token, 'それから')
        self.feed(62, False)
        self.assertEqual(len(self.sent), 1)
        self.feed(1, False)
        self.assertEqual(self.sent[-1], 'それから')
        token = self.utterance()
        self.state.result(token, 'お願いします。')
        self.assertEqual(self.sent[-1], 'お願いします。')

    def test_speech_while_recognizing_and_cancel(self):
        first = self.utterance()
        self.feed(20, True)
        self.state.result(first, 'あの件ですが')
        self.feed(38, False)
        second = self.recorded[-1][0]
        self.state.result(second, 'どうですか？')
        self.assertEqual(self.sent, ['あの件ですがどうですか？'])
        token = self.utterance()
        self.state.cancel()
        self.state.result(token, '送らないでください')
        self.assertEqual(len(self.sent), 1)

    def test_continuation_starts_just_before_deadline(self):
        token = self.utterance()
        self.state.result(token, 'ここを')
        self.feed(60, False)
        self.feed(8, True)
        self.assertEqual(self.sent, [])
        self.feed(12, True)
        self.feed(38, False)
        self.state.result(self.recorded[-1][0], '直してください。')
        self.assertEqual(self.sent, ['ここを直してください。'])

    def test_independent_utterance_after_expiry(self):
        token = self.utterance()
        self.state.result(token, 'そのあと')
        self.feed(63, False)
        token = self.utterance()
        self.state.result(token, 'はい')
        self.assertEqual(self.sent, ['そのあと', 'はい'])

    def test_pause_resume_and_reset(self):
        self.feed(20, True)
        self.assertTrue(self.state.toggle())
        self.feed(100, True)
        self.assertEqual(self.recorded, [])
        self.assertIsNone(self.state.chunks)
        self.assertEqual(list(self.state.pre), [])
        self.assertFalse(self.state.toggle())
        token = self.utterance()
        self.state.result(token, 'はい')
        self.assertEqual(self.sent, ['はい'])
        self.assertEqual(len(self.stops), 2)

    def test_text_filter_and_unfinished(self):
        from voice_claude.handsfree import useful_text, unfinished
        for text in ('', '！？…', 'えー', 'あー', 'うーん', 'えっと',
                     'ご視聴ありがとうございました。', 'チャンネル登録お願いします。'):
            with self.subTest(text=text):
                self.assertFalse(useful_text(text))
        for text in ('はい', 'うん', 'いいえ', 'ご視聴ありがとうございましたと言うのはやめて'):
            self.assertTrue(useful_text(text))
        for text in ('けど', 'けれども', 'ので', 'から', 'とか', 'で', 'て', 'が', 'は',
                     'を', 'に', 'と', 'の', 'も', '、', 'えっと', 'なんか', 'あと'):
            self.assertTrue(unfinished('その話' + text))
        for text in ('いいです', '進めます。', 'ですが？', '本当ですか？'):
            self.assertFalse(unfinished(text))
        token = self.utterance()
        self.state.result(token, 'えー')
        self.feed(100, False)
        self.assertEqual(self.sent, [])

    def test_transcriber_does_not_block_recording(self):
        from voice_claude.handsfree import Transcriber
        entered, release = threading.Event(), threading.Event()
        def recognize(chunks):
            entered.set()
            release.wait(3)
            return 'はい'
        worker = Transcriber(recognize)
        self.addCleanup(worker.close)
        self.addCleanup(release.set)
        def submit(token, chunks):
            self.recorded.append((token, chunks))
            worker.submit(token, chunks)
        self.state.on_record = submit
        self.utterance()
        self.assertTrue(entered.wait(1))
        self.utterance()
        self.assertEqual(len(self.state.records), 2)
        release.set()
        worker.close()
        worker.thread.join(2)
        worker.drain(self.state)
        self.assertEqual(self.sent, ['はい', 'はい'])


class GateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ear-hold-')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / '印'
        self.gate = ear.InputGate(self.path)

    def mark(self, **event):
        with patch.dict(os.environ, {'CLAUDE_VOICE_HOLD': str(self.path)}):
            update_hold({'hook_event_name': 'PermissionRequest', **event})

    def test_hold_rejects_paste_and_enter(self):
        self.mark()
        with patch.object(ear.os, 'write') as write:
            for data in (b'\x1b[200~text\x1b[201~', b'\r'):
                pending = bytearray(data)
                self.assertFalse(ear.write_voice(1, pending, self.gate))
                self.assertEqual(pending, data)
            write.assert_not_called()

    def test_hold_appears_before_enter(self):
        def written(fd, data):
            self.mark()
            return len(data)
        with patch.object(ear.os, 'write', side_effect=written) as write:
            self.assertTrue(ear.write_voice(1, bytearray('文章'.encode()), self.gate))
            self.assertFalse(ear.write_voice(1, bytearray(b'\r'), self.gate))
            self.assertEqual(write.call_count, 1)

    def test_manual_keys_clear_and_typing_waits(self):
        for key in (b'\r', b'\n', b'\x1b', b'1', b'9', b'y', b'n'):
            self.mark()
            self.gate.key(key, 10)
            self.assertFalse(self.path.exists())
        self.mark()
        self.gate.key(b'a', 20)
        self.assertTrue(self.path.exists())
        self.assertFalse(self.gate.idle(21.499))
        self.assertTrue(self.gate.idle(21.5))

    def test_hooks_mark_subagent_and_clear(self):
        sys.path.insert(0, str(ROOT))
        from voice_claude.hook import event_request
        with patch.dict(os.environ, {'CLAUDE_VOICE_HOLD': str(self.path),
                                    'XDG_RUNTIME_DIR': self.temp.name, 'CLAUDE_VOICE_RUNTIME': self.temp.name, 'LOCALAPPDATA': str(Path(self.temp.name) / 'local'), 'APPDATA': str(Path(self.temp.name) / 'roaming'), 'CLAUDE_VOICE_NO_WATCH': '1'}):
            for name, tool in (('PermissionRequest', ''), ('Elicitation', ''),
                               ('PreToolUse', 'AskUserQuestion'), ('PreToolUse', 'ExitPlanMode')):
                event_request({'hook_event_name': name, 'tool_name': tool, 'agent_id': '下請け'})
                self.assertTrue(self.path.exists())
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o700)
                self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in self.path.iterdir()))
                shutil.rmtree(self.path)
            for name in ('PostToolUse', 'PostToolUseFailure', 'Stop', 'StopFailure',
                         'UserPromptSubmit', 'ElicitationResult', 'Interrupt'):
                self.mark()
                event_request({'hook_event_name': name, 'agent_id': '下請け'})
                self.assertFalse(self.path.exists())
            event_request({'hook_event_name': 'PreToolUse', 'tool_name': 'Read'})
            self.assertFalse(self.path.exists())


class DeliveryTests(unittest.TestCase):
    """ソケット禁止環境でも、本物の疑似端末と橋の処理を通す。"""

    def test_hold_wait_and_deadline_with_pipe_transport(self):
        bootstrap = r'''
import importlib.util, json, os, sys, threading, time
from pathlib import Path
spec = importlib.util.spec_from_file_location('ear', sys.argv[1])
ear = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ear)
root = Path(sys.argv[2])
class Client:
    def __init__(self):
        self.fd = os.open(root / 'reply', os.O_CREAT | os.O_RDWR, 0o600)
    def fileno(self): return self.fd
    def setblocking(self, value): pass
    def recv(self, size): return json.dumps({'op': 'say', 'text': '声です'}).encode()
    def send(self, data): return os.write(self.fd, data)
    def close(self):
        os.close(self.fd)
        (root / 'done').touch()
class Listener:
    def __init__(self): self.fd, self.other = os.pipe()
    def fileno(self): return self.fd
    def accept(self):
        os.read(self.fd, 1)
        return Client(), None
    def close(self):
        os.close(self.fd)
        os.close(self.other)
class Transport:
    def __init__(self):
        self.listener = Listener()
        self.clients = {}
    def start(self):
        def trigger():
            while not (root / 'trigger').exists(): time.sleep(0.005)
            os.write(self.listener.other, b'1')
        threading.Thread(target=trigger, daemon=True).start()
    def activate(self): pass
    def close(self): self.listener.close()
ear.EarSocket = Transport
child = r"""
import os, sys, tty
from pathlib import Path
tty.setraw(0)
root = Path(sys.argv[1])
import pathlib, shutil
shutil.rmtree(pathlib.Path(os.environ['CLAUDE_VOICE_HOLD']), ignore_errors=True)   # 会話が始まった (SessionStart)
(root / 'hold-path').write_text(os.environ['CLAUDE_VOICE_HOLD'])
(root / 'ready').touch()
data = b''
while True:
    chunk = os.read(0, 65536)
    data += chunk
    (root / 'bytes').write_bytes(data)
    if sys.argv[2] == 'late' and b'\x1b[201~' in data:
        from voice_claude.input_gate import update_hold
        update_hold({'hook_event_name': 'PermissionRequest'})
"""
sys.exit(ear.bridge([sys.executable, '-c', child, str(root), sys.argv[3]]))
'''
        for mode in ('hold', 'late', 'typing', 'queued', 'timeout', 'overlap'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory(prefix='ear-pipe-') as directory:
                root = Path(directory)
                master, slave = pty.openpty()
                proc = subprocess.Popen([sys.executable, '-c', bootstrap, str(BRIDGE), directory, mode],
                                        stdin=slave, stdout=slave, stderr=slave,
                                        env={**os.environ, 'XDG_RUNTIME_DIR': directory, 'CLAUDE_VOICE_RUNTIME': directory, 'LOCALAPPDATA': str(Path(directory) / 'local'), 'APPDATA': str(Path(directory) / 'roaming')})
                display = bytearray()
                def wait_for(cond, seconds=5):
                    deadline = time.monotonic() + seconds
                    while time.monotonic() < deadline:
                        if cond(): return
                        if proc.poll() is not None:
                            self.fail('試験用の橋が終了しました')
                        if select.select([master], [], [], 0.005)[0]:
                            display.extend(os.read(master, 65536))
                    self.fail('試験用の橋が時間内に応答しません')
                def content():
                    return (root / 'bytes').read_bytes() if (root / 'bytes').exists() else b''
                try:
                    wait_for(lambda: (root / 'ready').exists())
                    hold = Path((root / 'hold-path').read_text())
                    self.assertEqual(hold.parent, root)
                    self.assertEqual(hold.name, f'claude-voice-hold-{proc.pid}')
                    if mode == 'hold':
                        with patch.dict(os.environ, {'CLAUDE_VOICE_HOLD': str(hold)}):
                            update_hold({'hook_event_name': 'PermissionRequest'})
                    if mode in ('typing', 'queued', 'timeout'):
                        os.write(master, b'a')
                        wait_for(lambda: content() == b'a')
                    started = time.monotonic()
                    (root / 'trigger').touch()
                    if mode == 'overlap':
                        wait_for(lambda: b'\x1b[201~' in content())
                        os.write(master, b'a')
                    if mode == 'queued':
                        time.sleep(0.15)
                        with patch.dict(os.environ, {'CLAUDE_VOICE_HOLD': str(hold)}):
                            update_hold({'hook_event_name': 'PermissionRequest'})
                    if mode == 'typing':
                        time.sleep(0.3)
                        self.assertEqual(content(), b'a')
                        self.assertFalse((root / 'done').exists())
                    if mode == 'timeout':
                        while not (root / 'done').exists() and time.monotonic() - started < 5:
                            os.write(master, b'a')
                            time.sleep(0.2)
                    wait_for(lambda: (root / 'done').exists())
                    reply = json.loads((root / 'reply').read_bytes())
                    if mode in ('hold', 'late', 'queued'):
                        self.assertEqual(reply, {'ok': False, 'hold': True})
                        self.assertNotIn(b'\r', content())
                        if mode != 'late': self.assertNotIn(b'\x1b[200~', content())
                    elif mode == 'typing':
                        self.assertGreaterEqual(time.monotonic() - started, 1.5)
                        self.assertEqual(reply, {'ok': True})
                        self.assertEqual(content(), b'a\x1b[200~' + '声です'.encode() + b'\x1b[201~\r')
                    elif mode == 'timeout':
                        self.assertEqual(reply, {'ok': False, 'timeout': True})
                        time.sleep(1.6)
                        self.assertNotIn('声'.encode(), content())
                        self.assertNotIn(b'\r', content())
                    else:
                        self.assertEqual(reply, {'ok': False, 'typing': True})
                        wait_for(lambda: content().endswith(b'a'))
                        self.assertNotIn(b'\r', content())
                    if mode in ('hold', 'late', 'queued', 'timeout', 'overlap'):
                        wait_for(lambda: '今の言葉は届けていません。'.encode() in display)
                        self.assertIn('声です'.encode(), display)
                    if mode == 'hold':
                        os.write(master, b'n')
                        wait_for(lambda: not hold.exists())
                        self.assertNotIn('声'.encode(), content())
                finally:
                    if proc.poll() is None: proc.terminate()
                    proc.wait(timeout=3)
                    self.assertFalse([p for p in root.glob('claude-voice-hold-*') if p.is_dir()])
                    os.close(master)
                    os.close(slave)


class RequestTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT))

    def test_reply_preserved_and_default_timeout_unchanged(self):
        from voice_claude import speak_socket
        class Client:
            def __init__(self, reply):
                self.reply = [json.dumps(reply).encode(), b'']
                self.timeouts = []
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def settimeout(self, timeout): self.timeouts.append(timeout)
            def connect(self, path): pass
            def sendall(self, data): pass
            def shutdown(self, how): pass
            def recv(self, size): return self.reply.pop(0)
        for response in ({'ok': False, 'hold': True}, {'ok': False, 'timeout': True}):
            client = Client(response)
            with patch.object(speak_socket.ipc, 'read_json', return_value={'pid': os.getpid(), 'port': 1, 'token': '試験'}), patch.object(speak_socket.ipc.socket, 'create_connection', return_value=client):
                with self.assertRaises(speak_socket.RequestRejected) as raised:
                    speak_socket.send_request({'op': 'stop'}, path='/試験用')
            self.assertEqual(raised.exception.reply, response)
            self.assertIsInstance(raised.exception, ValueError)
            self.assertTrue(all(0 < t <= 1.0 for t in client.timeouts))
        client = Client({'ok': True})
        with patch.object(speak_socket.ipc, 'read_json', return_value={'pid': os.getpid(), 'port': 1, 'token': '試験'}), patch.object(speak_socket.ipc.socket, 'create_connection', return_value=client):
            self.assertIsNone(speak_socket.send_request({'op': 'say', 'text': 'はい'},
                                                       path='/試験用', timeout=6.0))
        self.assertTrue(all(5.5 < t <= 6.0 for t in client.timeouts))

    def test_hold_is_spoken_and_never_copied(self):
        import io
        from types import SimpleNamespace
        from voice_claude import speak_socket
        tree = ast.parse((ROOT / 'mic_stt.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'deliver_talk')
        copy = unittest.mock.Mock()
        scope = {'pyperclip': SimpleNamespace(copy=copy)}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'mic_stt.py', 'exec'), scope)
        deliver = scope['deliver_talk']
        for fallback in (False, True):
            with patch.object(speak_socket, 'send_request', side_effect=[
                    speak_socket.RequestRejected({'ok': False, 'hold': True}), None]) as send:
                with patch('sys.stdout', new_callable=io.StringIO) as output:
                    self.assertIn('確認待ち', deliver('はい', fallback=fallback))
                self.assertIn('はい', output.getvalue())
                self.assertEqual(send.call_args_list[1].args[0], {
                    'op': 'speak', 'text': '確認待ちなので、今の言葉は届けていません。画面で答えてください。'})
                copy.assert_not_called()
        with patch.object(speak_socket, 'send_request', side_effect=OSError):
            self.assertIn('画面', deliver('はい'))
            copy.assert_not_called()

    def test_hook_main_does_not_print_or_decide(self):
        with tempfile.TemporaryDirectory(prefix='ear-hook-') as directory:
            hold = Path(directory) / '印'
            env = {**os.environ, 'XDG_RUNTIME_DIR': directory, 'CLAUDE_VOICE_RUNTIME': directory, 'LOCALAPPDATA': str(Path(directory) / 'local'), 'APPDATA': str(Path(directory) / 'roaming'), 'XDG_STATE_HOME': directory,
                   'CLAUDE_VOICE_HOLD': str(hold), 'CLAUDE_VOICE_NO_WATCH': '1'}
            for name in ('PermissionRequest', 'Elicitation', 'PreToolUse'):
                result = subprocess.run([sys.executable, str(ROOT / 'voice_claude/hook.py')],
                    input=json.dumps({'hook_event_name': name, 'tool_name': 'AskUserQuestion',
                                      'agent_id': '下請け'}), text=True, capture_output=True, env=env)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
                self.assertTrue(hold.exists())
                shutil.rmtree(hold)

    def test_hook_settings_keep_marking_synchronous(self):
        settings = json.loads((ROOT / 'voice_claude/settings.json').read_text())['hooks']
        for name in ('PermissionRequest', 'Elicitation', 'PreToolUse'):
            groups = settings[name]
            if name == 'PreToolUse':
                groups = [g for g in groups if g.get('matcher') == 'AskUserQuestion|ExitPlanMode']
            self.assertEqual(len(groups), 1)
            self.assertTrue(all(not h.get('async') for g in groups for h in g['hooks']))
        for name in ('PostToolUse', 'PostToolUseFailure', 'Stop', 'StopFailure',
                     'UserPromptSubmit', 'ElicitationResult'):
            self.assertTrue(all(not h.get('async') for g in settings[name] for h in g['hooks']))


class StartupTests(unittest.TestCase):
    def test_voice_waits_until_session_starts(self):
        """フォルダの信頼確認は会話が始まる前に出る。キーを押しても、声は通さない。"""
        from voice_claude.input_gate import InputGate
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'hold'
            gate = InputGate(path)
            gate.begin()
            for key in (b'\r', b'1', b'\x1b'):
                gate.key(key, 0)
                self.assertTrue(gate.blocked())
            with unittest.mock.patch.dict(os.environ, {'CLAUDE_VOICE_HOLD': str(path)}):
                update_hold({'hook_event_name': 'PermissionRequest', 'tool_name': 'Bash', 'tool_input': {}})
                update_hold({'hook_event_name': 'SessionStart'})
                self.assertTrue(gate.blocked())   # ほかの確認の印は残る
                update_hold({'hook_event_name': 'Stop'})
            self.assertFalse(gate.blocked())


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__':
    unittest.main()
