"""通知・記録の回帰試験。実サービスには接続しない。"""
import ast
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude.indicator import Indicator, ConsoleTitle
from voice_claude import hook

class Fixes(unittest.TestCase):
    def test_notice_expires_and_restores_screen(self):
        from types import SimpleNamespace
        now = [0]
        screen = SimpleNamespace(boundary=True, title='元の題', cols=100, lines=lambda: ['元の行'])
        indicator = Indicator(screen, clock=lambda: now[0])
        indicator.notice('送っていません', 5)
        self.assertIn('送っていません'.encode(), indicator.render())
        now[0] = 5
        self.assertIn('元の行'.encode(), indicator.render())

    def test_title_notice_expires(self):
        class Api:
            title = '元の題'
            def GetConsoleTitleW(self, buffer, length): buffer.value = self.title
            def SetConsoleTitleW(self, title): self.title = title
        api = Api(); now = [0]
        indicator = ConsoleTitle(api, clock=lambda: now[0])
        indicator.notice('読み上げが止まりました', 10)
        indicator.tick()
        self.assertIn('読み上げが止まりました', api.title)
        now[0] = 10; indicator.tick()
        self.assertEqual(api.title, '元の題')

    def test_failure_log_has_filename_and_function_without_message(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(hook, 'runtime_dir', return_value=Path(tmp)):
            try:
                raise FileNotFoundError(2, '秘密の本文', '/tmp/見つからない.json')
            except OSError as exc:
                hook.log_failure(exc)
            text = (Path(tmp) / 'claude-voice.log').read_text()
            self.assertIn('見つからない.json', text)
            self.assertIn('test_failure_log_has_filename_and_function_without_message', text)
            self.assertNotIn('秘密の本文', text)

    def test_missing_voice_defaults_to_stop_and_nonterminal_continues(self):
        from types import SimpleNamespace
        from voice_claude import launch
        import contextlib, io
        services = SimpleNamespace(args=SimpleNamespace(no_speak=False, voice='ami'), failures=['speak'], root=Path('/tmp'), setup_errors={'speak': 'モデルがありません'})
        for terminal, answer, expected in [(True, '', False), (True, 'y', True), (False, '', True)]:
            with patch.object(sys.stdin, 'isatty', return_value=terminal), patch('builtins.input', return_value=answer) as ask, contextlib.redirect_stderr(io.StringIO()) as output:
                self.assertEqual(launch.confirm_speak(services), expected)
                self.assertIn('claude-voice --setup --voice ami', output.getvalue())
                self.assertEqual(ask.called, terminal)

    def test_starting_voice_does_not_block_claude(self):
        """係がまだ準備中 (失敗ではない) なら、待たずにすぐ Claude へ進む。"""
        from types import SimpleNamespace
        from voice_claude import launch
        import time as _time
        services = SimpleNamespace(args=SimpleNamespace(no_speak=False, voice='calm'), failures=[], root=Path('/tmp'))
        with patch.object(launch, 'ready', return_value=None), patch('builtins.input') as ask:
            start = _time.monotonic()
            self.assertTrue(launch.confirm_speak(services))
            self.assertLess(_time.monotonic() - start, 1)
            self.assertFalse(ask.called)

    def test_setup_updates_own_environment_when_lock_changed(self):
        from voice_claude import runtimes
        with tempfile.TemporaryDirectory() as tmp, patch.dict('os.environ', {'CLAUDE_VOICE_ENVS': tmp}), \
             patch.object(runtimes.shutil, 'which', return_value='uv'), patch.object(runtimes.subprocess, 'run') as run:
            target = runtimes.directory('sbv2'); target.mkdir(parents=True)
            python = runtimes.python_at(target, 'venv')
            self.assertFalse(runtimes.update('sbv2', Path('/ほかの場所/python'), lambda m: None))   # ほかの場所の環境には触らない
            run.assert_not_called()
            self.assertTrue(runtimes.update('sbv2', python, lambda m: None))
            self.assertIn('--frozen', run.call_args_list[0].args[0])
            run.reset_mock()
            self.assertFalse(runtimes.update('sbv2', python, lambda m: None))                       # 2 回目は何もしない
            run.assert_not_called()

    def test_speech_queue_retains_acceptance_time(self):
        import threading
        from voice_claude.speak_socket import SpeakSocket
        accepted = []
        server = SpeakSocket(threading.Lock(), lambda text: '音.wav', lambda wav: setattr(server, 'closed', True), lambda: None, accepted=accepted.append)
        with patch('voice_claude.speak_socket.time.time', return_value=12.34):
            server._request({'op': 'speak', 'text': '読み上げの試験です'})
        server._work()
        self.assertEqual(accepted, [12.34])

    def test_timing_log_format_contains_no_text(self):
        from types import SimpleNamespace
        import contextlib, io
        tree = ast.parse(Path('clip_tts.py').read_text())
        node = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == '_timing_log')
        scope = {'time': SimpleNamespace(time=lambda: 20.126), 'asset_name': 'ami'}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<試験>', 'exec'), scope)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            scope['_timing_log'](10.126, 15.123, 8)
        text = output.getvalue()
        for expected in ('受付=10.13', '最初の音=15.12', '再生開始=20.13', '文字数=8', '声=ami'):
            self.assertIn(expected, text)
        self.assertEqual(len(text.splitlines()), 1)

    def test_stt_registers_dll_before_import(self):
        from voice_claude.selfcheck import STT
        self.assertLess(STT.index('os.add_dll_directory'), STT.index('from faster_whisper'))
        self.assertIn("'int8_float16'", STT)
        ast.parse(STT)
        tree = ast.parse(Path('mic_stt.py').read_text())
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        imports = [n.lineno for n in ast.walk(main) if isinstance(n, ast.ImportFrom) and n.module == 'faster_whisper']
        dll = [n.lineno for n in ast.walk(main) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'add_dll_directory']
        self.assertLess(dll[0], imports[0])

if __name__ == '__main__': unittest.main()
