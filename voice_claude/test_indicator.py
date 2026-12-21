"""実物の音声装置を使わない録音表示の試験。"""
import ast
import os
from pathlib import Path
import pty
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude.codex_screen import Screen
from voice_claude.indicator import Indicator, ConsoleTitle


class IndicatorTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.screen = Screen(24, 120)
        self.indicator = Indicator(self.screen, lambda: self.now)

    def test_child_bytes(self):
        # 偽の子の出力を一バイトずつ処理して割り込みを試す。
        master, slave = pty.openpty()
        child = subprocess.Popen([sys.executable, '-c',
            "import os; os.write(1, '\\x1b[1;1H子の一行目\\x1b]2;子の題名\\x1b\\\\'.encode())"], stdout=slave)
        os.close(slave)
        try:
            data = bytearray()
            while True:
                try:
                    part = os.read(master, 1)
                except OSError:
                    break
                if not part:
                    break
                data.extend(part)
            self.assertEqual(child.wait(), 0)
        finally:
            os.close(master)
            child.wait()
        self.indicator.recording('start')
        for byte in data:
            self.screen.feed(bytes([byte]))
            result = self.indicator.render()
            if not self.screen.boundary:
                self.assertEqual(result, b'')
        self.indicator.dirty = True
        result = self.indicator.render().decode()
        self.assertIn('● 録音中', result)
        self.assertIn('\x1b]2;● 録音中 子の題名\x07', result)
        self.now = .5
        blink = self.indicator.render().decode()
        self.assertIn('  録音中', blink)
        self.assertNotIn('●', blink.split('\x1b]2;')[0])
        self.indicator.recording('busy')
        self.assertIn('文字にしています', self.indicator.render().decode())
        self.indicator.recording('end')
        result = self.indicator.render().decode()
        self.assertIn('子の一行目', result)
        self.assertIn('\x1b]2;子の題名\x07', result)

    def test_timeout_and_notice(self):
        self.screen.feed('元の画面'.encode())
        self.indicator.recording('start')
        self.indicator.render()
        self.assertIn('新しい通知', self.indicator.render('新しい通知').decode())
        self.now = 30
        self.assertIn('元の画面', self.indicator.render().decode())
        self.assertEqual(self.indicator.state, 'end')

    def test_windows(self):
        class Console:
            title = '元の題名'
            def GetConsoleTitleW(self, buffer, size):
                buffer.value = self.title
            def SetConsoleTitleW(self, title):
                self.title = title
        api = Console()
        title = ConsoleTitle(api, lambda: self.now)
        title.recording('start')
        self.assertEqual(api.title, '● 録音中 元の題名')
        self.now = .5
        title.tick()
        self.assertEqual(api.title, '  録音中 元の題名')
        title.recording('end')
        self.assertEqual(api.title, '元の題名')
        title.recording('start')
        self.now = 31
        title.tick()
        self.assertEqual(api.title, '元の題名')

    def test_talk_order(self):
        import queue
        from types import SimpleNamespace
        tree = ast.parse((Path(__file__).resolve().parent.parent / 'mic_stt.py').read_text())
        nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
                 and n.name in ('TalkRecording', 'run_talk')]
        for actions, expected in [(['toggle', 'toggle', 'quit'], ['start','busy','end','end']),
                                  (['toggle','cancel','quit'], ['start','end','end'])]:
            notices = []
            class Controls:
                def __init__(self, events, args):
                    self.events, self.actions = events, iter(actions)
                def __enter__(self):
                    return self
                def __exit__(self):
                    pass
                def poll(self):
                    self.events.put(next(self.actions))
            class Stream:
                def __init__(self, **kwargs):
                    pass
                def __enter__(self):
                    pass
                def __exit__(self, *args):
                    pass
            rejected = []
            scope = dict(rejected_notice=lambda text, destination=None: rejected.append(text), queue=queue, recording_notice=lambda state, destination=None: notices.append(state), refresh_recording_notice=lambda destination=None: None,
                         sd=SimpleNamespace(InputStream=Stream))
            exec(compile(ast.Module(body=nodes, type_ignores=[]), 'mic_stt.py', 'exec'), scope)
            args = SimpleNamespace(no_beep=True, device=None)
            with patch('voice_claude.controls.Controls', Controls), patch('voice_claude.speak_socket.send_request'):
                scope['run_talk'](args, None, None, None, None)
            self.assertEqual(notices, expected)
            self.assertEqual(bool(rejected), 'busy' in expected)
            if rejected:
                self.assertIn('短すぎ', rejected[0])

    def test_auto_order(self):
        import queue
        import threading
        from types import SimpleNamespace
        tree = ast.parse((Path(__file__).resolve().parent.parent / 'mic_stt.py').read_text())
        nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))
                 and n.name in ('HandsFree', 'run_auto')]
        for cancel, expected in [(False, ['start', 'busy', 'end']), (True, ['start', 'end'])]:
            notices = []
            class Controls:
                def __init__(self, events, args):
                    self.events, self.count = events, 0
                def __enter__(self):
                    pass
                def __exit__(self):
                    pass
                def poll(self):
                    self.count += 1
                    if cancel and self.count == 13:
                        self.events.put('cancel')
                    if self.count == 85:
                        self.events.put('quit')
            class Data:
                def __init__(self, speech):
                    self.speech = speech
                def __getitem__(self, key):
                    return self
                def copy(self):
                    return self
                def __len__(self):
                    return 512
            class Stream:
                def __init__(self, callback, **kwargs):
                    self.callback = callback
                def __enter__(self):
                    for speech in [True]*20 + [False]*60:
                        self.callback(Data(speech), None, None, None)
                def __exit__(self, *args):
                    pass
            class Worker:
                def __init__(self, recognize):
                    self.jobs = []
                def submit(self, token, chunks):
                    self.jobs.append(token)
                def drain(self, state):
                    for token in self.jobs:
                        state.result(token, '')
                    self.jobs.clear()
                def close(self):
                    pass
            scope = dict(rejected_notice=lambda text: None, queue=queue, threading=threading, recording_notice=lambda state, destination=None: notices.append(state), refresh_recording_notice=lambda destination=None: None,
                         is_speech=lambda model, chunk, rate, threshold: chunk.speech,
                         sd=SimpleNamespace(InputStream=Stream))
            exec(compile(ast.Module(body=nodes, type_ignores=[]), 'mic_stt.py', 'exec'), scope)
            args = SimpleNamespace(no_beep=True, device=None, threshold=.7, end_silence=1.2)
            vad = SimpleNamespace(reset_states=lambda: None)
            with patch('voice_claude.controls.Controls', Controls), patch('voice_claude.handsfree.Transcriber', Worker), patch('voice_claude.speak_socket.send_request'):
                scope['run_auto'](args, None, vad, None, None)
            # 終了時の再通知は同じ状態なのでまとめて比較する。
            distinct = [v for i, v in enumerate(notices) if i == 0 or notices[i-1] != v]
            self.assertEqual(distinct, expected)

    def test_missing_receiver(self):
        tree = ast.parse((Path(__file__).resolve().parent.parent / 'mic_stt.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'recording_notice')
        scope = {'_last_notice': {'state': 'end', 'at': 0.0}}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'mic_stt.py', 'exec'), scope)
        with patch('voice_claude.speak_socket.send_request', side_effect=OSError) as send:
            for state in ('start', 'busy', 'end', 'start', 'end'):
                scope['recording_notice'](state)
        self.assertEqual([c.args[0]['state'] for c in send.call_args_list], ['start','busy','end','start','end'])
        self.assertTrue(all(c.kwargs['timeout'] == .3 for c in send.call_args_list))


    def test_long_recording_keeps_indicator(self):
        """30 秒より長く話しても、録音中は 10 秒おきに知らせ直すので印が消えない。"""
        from types import SimpleNamespace
        tree = ast.parse((Path(__file__).resolve().parent.parent / 'mic_stt.py').read_text())
        names = ('recording_notice', 'refresh_recording_notice')
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        nodes += [n for n in tree.body if isinstance(n, ast.Assign) and n.targets[0].id in ('_NOTICE_REFRESH', '_last_notice')]
        scope = {}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'mic_stt.py', 'exec'), scope)
        now = [100.0]
        with patch('time.monotonic', lambda: now[0]), \
             patch('voice_claude.speak_socket.send_request') as send:
            scope['recording_notice']('start')
            for _ in range(60):          # 60 秒話し続ける (1 秒ごとに見回る)
                now[0] += 1
                scope['refresh_recording_notice']()
            starts = sum(1 for c in send.call_args_list if c.args[0]['state'] == 'start')
            scope['recording_notice']('busy')
            now[0] += 60
            scope['refresh_recording_notice']()   # 録音中でなければ知らせ直さない
        self.assertEqual(starts, 7)              # 最初 + 10 秒おきに 6 回
        self.assertEqual(send.call_args_list[-1].args[0]['state'], 'busy')
        # 表示側から見て、知らせの間隔が 30 秒に届かない
        clock = [0.0]
        indicator = Indicator(SimpleNamespace(boundary=True, title='', cols=80, lines=lambda: ['x']), clock=lambda: clock[0])
        indicator.recording('start')
        for second in range(1, 61):
            clock[0] = second
            if second % 10 == 0:
                indicator.recording('start')
            indicator.render()
            self.assertEqual(indicator.state, 'start')

# 実通信が禁止された環境でも、試験自体は残す。
from voice_claude import test_ear


class RecordingBridgeTests(test_ear.BridgeTests):
    def test_recording_notice(self):
        import select
        import time
        item = self.start()
        master = item[1]
        def collect(seconds):
            result = bytearray()
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                if select.select([master], [], [], .02)[0]:
                    result.extend(os.read(master, 65536))
            return result.decode('utf-8', 'replace')
        collect(.1)
        self.request({'op': 'recording', 'state': 'start'})
        output = collect(.65)
        self.assertIn('● 録音中', output)
        self.assertIn('  録音中', output)
        self.request({'op': 'recording', 'state': 'busy'})
        self.assertIn('文字にしています', collect(.1))
        self.request({'op': 'recording', 'state': 'end'})
        self.assertIn('準備完了', collect(.1))


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__':
    unittest.main()
