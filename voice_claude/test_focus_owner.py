"""複数窓の送り先と取消を、実サービスから隔離して検証する。"""
import ast
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock
import sys
from pathlib import Path as _Path

sys.path.insert(0, str(_Path(__file__).resolve().parents[1]))   # 直接起動でも読めるように
from voice_claude import focus, ipc
from voice_claude.indicator import ConsoleTitle
from voice_claude.speak_socket import SpeakSocket


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {'CLAUDE_VOICE_RUNTIME': self.tmp.name})
        self.env.start()
        self.paths = [focus.owner_path(i) for i in (11, 22, 33)]
        for i, p in enumerate(self.paths):
            ipc.atomic_json(p, {'pid': (i + 1) * 11, 'token': str(i), 'port': 1234})
        ipc.atomic_json(ipc.endpoint('ear'), ipc.read_json(self.paths[0]))
        self.alive = patch.object(ipc, 'pid_alive', return_value=True)
        self.alive.start()

    def tearDown(self):
        self.alive.stop()
        self.env.stop()
        self.tmp.cleanup()

    def choose(self, handles, roots=None, tab=None, stalled=False):
        api = Mock()
        api.foreground.return_value = 200
        api.root.side_effect = lambda h: (roots or {}).get(h, h)
        markers = {}
        api.title.side_effect = lambda h: markers.get(tab, '')
        def request(value, path, timeout):
            if stalled and path == self.paths[2]:
                time.sleep(.8)
                raise OSError()
            if value['op'] == 'identify':
                return {'hwnd': handles[self.paths.index(path)]}
            markers[path] = value['marker']
            return {'ok': True}
        with patch.object(ipc, 'request', side_effect=request):
            at = time.monotonic()
            result = focus.select(api)
            self.assertLess(time.monotonic() - at, .65)
            return result

    def test_hwnd(self):
        self.assertEqual(self.choose([100, 200, 300]), self.paths[1])

    def test_root(self):
        self.assertEqual(self.choose([100, 201, 300], {201: 200}), self.paths[1])

    def test_tab(self):
        self.assertEqual(self.choose([201, 202, 203], {201: 200, 202: 200, 203: 200}, self.paths[1]), self.paths[1])

    def test_other_and_stalled(self):
        self.assertEqual(self.choose([100, 300, 400], stalled=True), self.paths[0])

    def test_title_restore(self):
        class API:
            title = '元の題名'
            def GetConsoleTitleW(self, buffer, size): buffer.value = self.title
            def SetConsoleTitleW(self, title): self.title = title
        for recording in (False, True):
            api = API()
            now = [0]
            indicator = ConsoleTitle(api, lambda: now[0])
            if recording: indicator.recording('start')
            indicator.probe('乱数目印')
            api.title = 'Claude の書き換え'
            indicator.tick()
            self.assertIn('乱数目印', api.title)
            now[0] = .5
            indicator.tick()
            indicator.recording('end')
            self.assertEqual(api.title, '元の題名')

    def test_pinned_and_closed(self):
        tree = ast.parse((Path(__file__).resolve().parent.parent / 'mic_stt.py').read_text(encoding='utf-8'))
        names = ('recording_notice', 'rejected_notice', 'refresh_recording_notice', 'deliver_talk')
        scope = {'_last_notice': {}, '_NOTICE_REFRESH': 10}
        exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names], type_ignores=[]), 'mic_stt.py', 'exec'), scope)
        first = focus.snapshot()
        ipc.atomic_json(ipc.endpoint('ear'), ipc.read_json(self.paths[1]))
        with patch('voice_claude.speak_socket.send_request') as send:
            scope['recording_notice']('start', first)
            scope['_last_notice']['at'] = -100
            scope['refresh_recording_notice'](first)
            scope['rejected_notice']('知らせ', first)
            scope['deliver_talk']('文字', destination=first)
            self.assertTrue(all(c.kwargs['path'] == first for c in send.call_args_list))
        self.paths[0].unlink()
        clipboard = Mock()
        with patch.dict('sys.modules', {'pyperclip': clipboard}):
            scope['pyperclip'] = clipboard
            self.assertIn('クリップボード', scope['deliver_talk']('文字', fallback=True, destination=first))
            clipboard.copy.assert_called_once_with('文字')

    def test_selected_gate_still_blocks(self):
        from .win_bridge import deliver
        chosen = self.choose([100, 200, 300])
        gate = Mock(spec=['blocked'])
        gate.blocked.return_value = True
        console = Mock()
        tree = ast.parse((Path(__file__).resolve().parent.parent / 'mic_stt.py').read_text(encoding='utf-8'))
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'deliver_talk')
        scope = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'mic_stt.py', 'exec'), scope)
        def request(value, path, timeout):
            if value['op'] == 'say':
                self.assertEqual(path, chosen)
                return deliver(value['text'], gate, console)
            return {'ok': True}
        with patch.object(ipc, 'request', side_effect=request):
            self.assertIn('確認待ち', scope['deliver_talk']('許可します', destination=chosen))
        console.write.assert_not_called()


class OwnerTests(unittest.TestCase):
    def test_cancel_queue(self):
        stop = Mock()
        server = SpeakSocket(threading.Lock(), Mock(), Mock(), stop)
        server.playing_owner = 1
        for owner in (1, 2, 1, 2):
            server._request({'op': 'speak', 'text': '声', 'owner': owner, 'wait': True})
        generation = server.queue[0][0]
        server._request({'op': 'stop', 'owner': 2})
        stop.assert_not_called()
        self.assertFalse(server._stale(generation))
        self.assertEqual(len(server.queue), 2)
        server._request({'op': 'speak', 'owner': 2, 'text': '確認待ち'})
        stop.assert_not_called()
        self.assertEqual([x[0][1] for x in server.queue], [1, 1, 2])
        server._request({'op': 'stop', 'owner': 1})
        self.assertTrue(server._stale(generation))
        self.assertEqual([x[0][1] for x in server.queue], [2])
        server._request({'op': 'stop'})
        self.assertEqual(server.queue, [])
        self.assertEqual(stop.call_count, 2)

    def test_playback_other_owner_and_stale_synthesis(self):
        active = threading.Event()
        played = []
        synthesized = threading.Event()
        release = threading.Event()
        def synth(text):
            if text == '古い声':
                synthesized.set()
                release.wait(1)
            return text
        def play(wav):
            played.append(wav)
            active.set()
        def stop(): active.clear()
        server = SpeakSocket(threading.Lock(), synth, play, stop, busy=active.is_set)
        worker = threading.Thread(target=server._work, daemon=True)
        worker.start()
        def wait_for(predicate):
            until = time.monotonic() + 1
            while not predicate() and time.monotonic() < until:
                time.sleep(.005)
            self.assertTrue(predicate())
        def request(owner, text, wait=True):
            server._request({'op': 'speak', 'owner': owner, 'text': text, 'wait': wait})
        try:
            request(1, '窓Ａ')
            wait_for(lambda: played == ['窓Ａ'])
            request(1, '窓Ａの続き')
            server._request({'op': 'stop', 'owner': 2})
            self.assertTrue(active.is_set())
            request(2, '確認待ち', False)
            time.sleep(.04)
            self.assertEqual(played, ['窓Ａ'])
            active.clear()
            wait_for(lambda: len(played) == 2)
            self.assertEqual(played[-1], '窓Ａの続き')
            active.clear()
            wait_for(lambda: len(played) == 3)
            self.assertEqual(played[-1], '確認待ち')
            active.clear()
            request(1, '古い声')
            self.assertTrue(synthesized.wait(1))
            server._request({'op': 'stop', 'owner': 1})
            release.set()
            time.sleep(.04)
            self.assertNotIn('古い声', played)
        finally:
            release.set()
            with server.condition:
                server.closed = True
                server.condition.notify_all()
            worker.join(1)


class AutoDestinationTests(unittest.TestCase):
    def test_results_keep_each_onset(self):
        tree = ast.parse((Path(__file__).resolve().parent.parent / 'mic_stt.py').read_text(encoding='utf-8'))
        node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'HandsFree')
        scope = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'mic_stt.py', 'exec'), scope)
        records, sent = [], []
        state = scope['HandsFree'](lambda token, chunks: records.append(token),
                                  lambda text: sent.append((text, state.delivery_destination)), lambda: None)
        choices = iter(['窓Ａ', '窓Ｂ'])
        state.destination_factory = lambda: next(choices)
        for _ in range(2):
            for i in range(25): state.feed(i, .032, True)
            for i in range(45): state.feed(i, .032, False)
        self.assertEqual(len(records), 2)
        state.result(records[1], '二番目の発話です。')
        state.result(records[0], '最初の発話です。')
        self.assertEqual(sent, [('最初の発話です。', '窓Ａ'), ('二番目の発話です。', '窓Ｂ')])
