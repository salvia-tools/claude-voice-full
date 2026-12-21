"""偽の Codex と一時フォルダだけを使う、引数・記録・入力制限の試験。"""
import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude.codex_screen import Screen, region, composer_empty, composer_holds, composer_typing
from voice_claude import codex_gate, codex_hook, codex_watch, ipc, launch, win_bridge


NORMAL = '› Ask Codex to do anything\r\n  GPT-6.1-Sol medium · /path\r\n  ← for agents · ? for shortcuts'
PERMISSION = '› 1. Yes, proceed (y)\r\n  2. Other\r\n  3. No, (esc)\r\n  Press enter to confirm or esc to cancel'
UPDATE = '› 1. Update now (0.172.0)\r\n  2. Skip\r\n  3. Skip until next version\r\n  enter continue · esc skip'
HOOKS = "  Hooks need review\r\n› 1. Review hooks\r\n  2. Trust all and continue\r\n  3. Continue without trusting (hooks won't run)\r\n  enter confirm · esc skip"
HOOK_LIST = '› PreToolUse  1 0 1\r\n  t trust all · enter review · esc close'


def painted(text):
    return ('\x1b[1;1H\x1b[J' + text).encode()


def write_whole(path, text):
    """書き終わってから見えるようにする。途中の空のファイルを、相手が読んで落ちることがあった。"""
    temporary = path.with_name('.' + path.name + '.writing')
    temporary.write_text(text)
    temporary.replace(path)


class Temporary(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='codex-声-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.hold = self.root / '印'
        self.env = dict(XDG_RUNTIME_DIR=self.temp.name, CLAUDE_VOICE_RUNTIME=self.temp.name, LOCALAPPDATA=str(Path(self.temp.name) / 'local'), APPDATA=str(Path(self.temp.name) / 'roaming'), XDG_STATE_HOME=self.temp.name,
                        CLAUDE_VOICE_HOLD=str(self.hold), CLAUDE_VOICE_BRIDGE_PID=str(os.getpid()),
                        CLAUDE_VOICE_NO_WATCH='1', CLAUDE_VOICE_NO_SPEAK='1',
                        CLAUDE_VOICE_DETAIL='0')
        self.patcher = patch.dict(os.environ, self.env)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def event(self, name, **extra):
        return codex_hook.event_request(dict(hook_event_name=name, session_id='会話', **extra))


class Arguments(Temporary):
    def test_toml_and_stable_commands(self):
        try:
            from tomllib import loads
        except ImportError:
            # Python 3.10 には TOML 読込器が無い。使用する構文を厳密に検査する。
            def loads(value):
                if value.startswith('developer_instructions='):
                    return {'developer_instructions': json.loads(value.split('=', 1)[1])}
                import re
                match = re.fullmatch(r'hooks\.(\w+)=\[\{hooks=\[\{type="command",command=(.*),timeout=3\}\]\}\]', value)
                self.assertIsNotNone(match, value)
                return {'hooks': {match[1]: [{'hooks': [{'command': json.loads(match[2]), 'timeout': 3}]}]}}
        text = '日本語の「指示」\n"引用" と \\ と空白\t次です。'
        args = ['resume', '--last', '-c', 'model="名前 空白"']
        command = launch.codex_command('codex', args, prompt=text)
        self.assertEqual(command[-len(args):], args)
        decoded = [loads(command[i + 1]) for i in range(1, len(command) - len(args), 2)]
        self.assertEqual(decoded[-1], {'developer_instructions': text})
        hooks = {}
        for value in decoded[:-1]: hooks.update(value['hooks'])
        self.assertEqual(set(hooks), set(launch.CODEX_EVENTS))
        self.assertNotIn('PreToolUse', hooks)
        for groups in hooks.values():
            item = groups[0]['hooks'][0]
            self.assertEqual(item['timeout'], 3)
            self.assertEqual(shlex.split(item['command']),
                             [sys.executable, '-X', 'utf8', str(launch.HERE / 'codex_hook.py')])
        with patch.object(launch.os, 'getpid', return_value=987654):
            self.assertEqual(command, launch.codex_command('codex', args, prompt=text))
        for windows in (False, True):
            with patch.object(launch.sys, 'executable', 'C:/日本 語/python.exe'), patch.object(launch, 'HERE', Path('/日本 語/声')):
                cmd = launch.codex_command('codex', [], prompt=text, windows=windows)
                item = loads(cmd[2])['hooks']['SessionStart'][0]['hooks'][0]
                self.assertIn('日本 語', item['command'])

    def test_nonconversation_and_forwarding(self):
        commands = ('exec', 'e', 'review', 'login', 'logout', 'mcp', 'plugin', 'app-server',
                    'completion', 'update', 'doctor', 'sandbox', 'apply', 'cloud', 'features', '--version', '-V')
        for name in commands:
            for args in ([name], ['-c', 'model="日本 語"', name]):
                self.assertFalse(launch.codex_conversation(args), args)
                with patch.object(launch, 'config_path', return_value=self.root / '設定'), patch.object(launch, 'codex_executable', return_value='偽codex'), patch.object(launch.subprocess, 'call', return_value=19) as call, patch.object(launch.Services, 'start') as start:
                    self.assertEqual(launch.main(['--codex', *args]), 19)
                    call.assert_called_once_with(['偽codex', *args])
                    start.assert_not_called()
        for args in ([], ['resume', '--last'], ['fork', '--last'], ['-m', 'review'],
                     ['--config', 'x="e"', 'resume'], ['--', 'exec'], ['日本語の指示']):
            self.assertTrue(launch.codex_conversation(args), args)

    def test_launch_bridge_and_rejections(self):
        from voice_claude import pty_bridge
        for args in ([], ['resume', '--last'], ['fork', '--last']):
            with patch.object(launch, 'config_path', return_value=self.root / '設定'), patch.object(launch, 'codex_executable', return_value='偽codex'), patch.object(launch, 'prepare_assets'), patch.object(launch.Services, 'start'), patch.object(launch, 'confirm_speak', return_value=True), patch.object(launch.Services, 'close'), patch.object(pty_bridge, 'bridge', return_value=7) as bridge:
                self.assertEqual(launch.main(['--codex', '--no-mic', *args]), 7)
                self.assertEqual(bridge.call_args.kwargs, {'target': 'codex', 'mic': False})
                self.assertEqual(bridge.call_args.args[0][-len(args):] if args else [], args)
        for arg in ('--local', '--voice-line', '--local-model=名前'):
            with patch.object(launch, 'config_path', return_value=self.root / '設定'), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                launch.main(['--codex', arg])

    def test_help(self):
        with patch.object(launch, 'available_keys', return_value='試験キー'), patch.object(launch.Services, 'start') as start, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(launch.main(['--codex', '--help']), 0)
        self.assertIn('codex-voice resume', out.getvalue())
        self.assertIn('/hooks', out.getvalue())
        self.assertIn('Windows', out.getvalue())
        start.assert_not_called()


class Gate(Temporary):
    def setUp(self):
        super().setUp()
        self.now = 0
        self.gate = codex_gate.CodexGate(self.hold, clock=lambda: self.now)
        self.gate.begin()

    def test_startup_screens_and_split_sequences(self):
        self.assertTrue(self.gate.blocked())
        for byte in painted(HOOKS):
            self.gate.output(bytes([byte]))
        self.assertTrue(self.gate.voice_blocked())
        self.gate.key(b'\r', 0)
        self.assertIsNone(self.gate.first)
        self.gate.output(painted(NORMAL))
        self.now = 1.99
        self.assertTrue(self.gate.blocked())
        self.gate.output(painted(UPDATE))
        self.now = 3
        self.assertTrue(self.gate.blocked())
        self.gate.output(painted(NORMAL))
        self.now = 5
        self.assertTrue(self.gate.ready_to_paste())
        for byte in painted(PERMISSION):
            self.gate.output(bytes([byte]))
        self.assertTrue(self.gate.voice_blocked())
        self.assertFalse(self.gate.ready_to_enter('送った言葉です'))
        self.gate.key(b'p', 5)
        self.assertTrue(self.gate.voice_blocked())

    def test_untrusted_deadline_and_recovery(self):
        self.gate.output(painted(NORMAL))
        self.now = 2
        self.assertTrue(self.gate.ready_to_paste())
        self.now = 0
        self.gate.submitted()
        self.now = 9.99
        self.assertFalse(self.gate.blocked())
        self.now = 10
        with patch.dict(os.environ, {'CLAUDE_VOICE_NO_SPEAK': '0'}), patch('voice_claude.speak_socket.send_request') as send, contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertTrue(self.gate.blocked())
            self.assertTrue(self.gate.blocked())
        send.assert_called_once_with({'op': 'speak', 'text': codex_gate.NOTICE})
        self.assertEqual(out.getvalue(), '')
        self.assertIsNotNone(self.gate.notice_pending)
        self.event('UserPromptSubmit')
        self.assertFalse(self.gate.blocked())

    def test_keyed_permissions_and_clear_events(self):
        self.event('SessionStart')
        for name in ('Stop', 'UserPromptSubmit', 'Interrupt'):
            self.event('PermissionRequest', tool_name='shell', tool_input={'command': '最初'})
            self.event('PermissionRequest', tool_name='read', tool_input={})
            self.event('PostToolUse', tool_name='unrelated')
            self.assertEqual(len(list(self.hold.iterdir())), 2)
            self.event('PostToolUse', tool_name='read', tool_input={})
            self.assertEqual(len(list(self.hold.iterdir())), 1)
            self.gate.output(painted(PERMISSION))
            self.event(name)
            self.assertFalse(self.gate.blocked())
        for key in (b'p', b'P', b'1', b'y', b'\x1b', b'\r'):
            self.event('PermissionRequest')
            self.gate.key(key, 1)
            self.assertFalse(self.gate.blocked())

    def test_fail_closed(self):
        self.event('SessionStart')
        for bad in (None, [], {}, {'trusted': 'yes'}):
            ipc.atomic_json(codex_gate.state_path(self.hold), bad)
            self.assertTrue(self.gate.blocked())
        codex_gate.state_path(self.hold).unlink()
        self.assertTrue(self.gate.blocked())
        with patch.object(Path, 'iterdir', side_effect=PermissionError()):
            self.assertTrue(self.gate.blocked())

    def test_windows_first_utterance_and_enter_guard(self):
        self.gate.reader = lambda: None
        console = Mock()
        result = win_bridge.deliver('最初の声', self.gate, console, idle=lambda: None)
        self.assertEqual(result, {'ok': False, 'hold': True})
        console.write.assert_not_called()
        self.event('UserPromptSubmit')
        def permission(_): self.event('PermissionRequest')
        result = win_bridge.deliver('許可しない声', self.gate, console, idle=lambda: None, sleep=permission)
        self.assertEqual(result, {'ok': False, 'hold': True})
        console.write.assert_called_once_with('\x1b[200~許可しない声\x1b[201~')

    def test_hook_silent_and_requests(self):
        with patch.dict(os.environ, {'CLAUDE_VOICE_NO_SPEAK': '0', 'CLAUDE_VOICE_BRIDGE_PID': '70'}):
            self.assertEqual(self.event('UserPromptSubmit'), {'op': 'stop', 'owner': 70})
            self.assertEqual(self.event('PermissionRequest')['text'], '確認待ちです。画面を見てください。')
        for name in launch.CODEX_EVENTS:
            result = subprocess.run([sys.executable, str(launch.HERE / 'codex_hook.py')],
                                    input=json.dumps({'hook_event_name': name, 'session_id': '会話'}),
                                    text=True, capture_output=True, env=dict(os.environ))
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))


def entry(text, phase='commentary', identity=None):
    return (json.dumps({'type': 'response_item', 'payload': {
        'type': 'message', 'role': 'assistant', 'phase': phase, 'id': identity,
        'content': [{'type': 'output_text', 'text': text}]}}, ensure_ascii=False) + '\n').encode()


class Watch(Temporary):
    def setUp(self):
        super().setUp()
        self.path = self.root / '記録.jsonl'
        self.path.write_bytes(entry('過去の一言です。'))
        self.tail = codex_watch.Tail()
        self.select(self.path)

    def select(self, path, session='会話', turn='一番'):
        codex_watch.select_transcript(dict(transcript_path=str(path), session_id=session, turn_id=turn))
        self.state = ipc.read_json(codex_watch.control_path(self.hold))

    def append(self, data, path=None):
        with (path or self.path).open('ab') as stream: stream.write(data)

    def read(self):
        return [r['text'] for r in self.tail.read(self.state)]

    def start_preview(self, turn='一番'):
        os.environ['CLAUDE_VOICE_NO_SPEAK'] = '0'
        with patch.object(codex_hook, 'send_request'):
            self.event('UserPromptSubmit', turn_id=turn, transcript_path=str(self.path))
        return codex_watch.control_path(self.hold)

    def frame(self, body, status='esc to interrupt'):
        return ['› 質問です', '', *body, '', '─' * 60, '› Ask Codex to do anything',
                '─' * 60, '  GPT-6.3-Astra high', '  ← for agents · ' + status]

    def test_screen_before_transcript_then_only_question(self):
        path = self.start_preview()
        gate = codex_gate.CodexGate(self.hold, rows=22, cols=60)
        def display(body):
            data = ('\033[2J\033[H' + '\r\n'.join(self.frame(body))).encode()
            gate.output(data[:29])
            gate.output(data[29:])
        display(['• 最初の段落を'])
        head = ['• 最初の段落を読みます。次の行は', '  折り返しです。']
        display(head)
        self.assertNotIn('preview', ipc.read_json(path))
        display(head + ['', '  詳しい話です。'])
        sent = []
        def tick(_):
            if not sent:
                self.fail('最初の段落が先に届いていません')
            if len(sent) == 1 and self.path.stat().st_size == self.state['offset']:
                self.append(entry('**最初の段落**を読みます。次の行は 折り返しです。\n\n詳しい話です。\n\n続けますか？', 'final_answer'))
            else:
                codex_watch.end_session({'session_id': '会話'})
        with patch.object(codex_watch, 'send_request', side_effect=lambda r: sent.append(r['text'])), \
                patch.object(codex_watch.time, 'sleep', side_effect=tick):
            codex_watch.main(path)
        self.assertEqual(sent, ['最初の段落を読みます。次の行は折り返しです。', '続けますか？'])

    def test_preview_interrupt_switch_and_screen_fallback(self):
        path = self.start_preview()
        head = '最初の段落を読みます。'
        first = self.frame(['• ' + head])
        full = self.frame(['• ' + head, '', '  続きです。'])
        gate = codex_gate.CodexGate(self.hold, reader=lambda: full)
        gate.observe()  # 開いた時から見えている履歴
        self.assertNotIn('preview', ipc.read_json(path))
        gate.reader = lambda: first
        gate.observe()
        self.start_preview('二番')
        gate.reader = lambda: full
        gate.observe()
        self.assertNotIn('preview', ipc.read_json(path))
        gate.reader = lambda: self.frame(['• ' + head], '? for shortcuts')
        gate.observe()
        gate.reader = lambda: first
        gate.observe()
        self.event('Interrupt', turn_id='二番')
        gate.reader = lambda: full
        gate.observe()
        self.assertNotIn('preview', ipc.read_json(path))
        self.start_preview('三番')
        gate.reader = lambda: None
        gate.observe()
        self.append(entry(head + '\n\n続きです。', 'final_answer'))
        self.assertEqual(self.tail.read(ipc.read_json(path))[0]['text'], head)

    def test_preview_detail_completed_and_commentary(self):
        path = self.start_preview()
        head = '最初の段落を読みます。'
        state = dict(ipc.read_json(path), preview=head)
        self.append(entry(head))
        self.assertEqual(self.tail.read(state)[0]['text'], head)
        self.assertIsNone(self.tail.preview(state))
        with patch.dict(os.environ, {'CLAUDE_VOICE_DETAIL': '1'}):
            req = codex_watch.speech('final_answer', head + '\n\n次の段落です。', head)
            self.assertEqual(req['text'], '次の段落です。')
        self.append(entry('確定した別の返事です。', 'final_answer'))
        self.assertEqual(self.tail.read(state)[0]['text'], '確定した別の返事です。')
        self.assertIsNone(self.tail.preview(dict(state, preview='遅れて届いた段落です。')))

    def test_preview_failed_delivery_retries_only_on_completion(self):
        path = self.start_preview()
        head = '先に送れなければあとで読みます。'
        preview = codex_watch.Preview(self.hold)
        preview.observe(self.frame(['• 先に送れ']))
        preview.observe(self.frame(['• ' + head, '', '  本文です。']))
        ticks = iter(range(3))
        def tick(_):
            n = next(ticks)
            if n == 1:
                self.append(entry(head + '\n\n本文です。', 'final_answer'))
                self.event('Stop', turn_id='一番')
            if n == 2:
                codex_watch.end_session({'session_id': '会話'})
        with patch.object(codex_watch, 'send_request', side_effect=[OSError(), None]) as send, \
                patch.object(codex_watch.hook, 'log_failure'), \
                patch.object(codex_watch.time, 'sleep', side_effect=tick):
            codex_watch.main(path)
        self.assertEqual([c.args[0]['text'] for c in send.call_args_list], [head, head])

    def test_commentary_final_partial_old_and_duplicates(self):
        self.assertEqual(self.read(), [])
        self.append(entry('これから原因を調べます。'))
        final = entry('直りました。次へ進めます。\n\n詳しい説明です。\n\n続けますか？', 'final_answer')
        self.append(final[:-4])
        self.assertEqual(self.read(), ['これから原因を調べます。'])
        self.assertEqual(self.read(), [])
        self.append(final[-4:])
        self.append(final)
        self.assertEqual(self.read(), ['直りました。次へ進めます。 続けますか？'])
        self.assertEqual(self.read(), [])
        self.select(self.path, turn='二番')
        self.append(final)
        self.assertEqual(self.read(), ['直りました。次へ進めます。 続けますか？'])

    def test_detail_languages_and_invalid(self):
        self.append(b'!\n[]\n' + entry('Only English.') + entry('我可以幫你。'))
        self.append(entry('直りました。问题已经解决。次へ進みます。', 'final_answer'))
        got = self.read()
        self.assertEqual(len(got), 2)
        self.assertIn('中国語', got[0])
        self.assertIn('次へ進みます。', got[1])
        self.assertNotIn('问题', got[1])
        with patch.dict(os.environ, {'CLAUDE_VOICE_DETAIL': '1'}):
            self.append(entry('修正が終わりました。\n\n- 詳しい説明です\n\n```\n秘密です\n```\n\n|表です|\n\nEnglish only.', 'final_answer'))
            got = self.read()[0]
        self.assertIn('詳しい説明です', got)
        self.assertNotIn('秘密', got)
        self.assertNotIn('表です', got)
        self.assertNotIn('English', got)

    def test_switch_skips_history_and_discards_partial(self):
        self.append(entry('古い側の書きかけです。')[:-2])
        self.assertEqual(self.read(), [])
        new = self.root / '新しい記録.jsonl'
        new.write_bytes(entry('新しい会話の過去です。') + entry('昔の書きかけです。')[:-2])
        self.select(new, session='新しい会話')
        self.append(b'}\n' + entry('新しい会話の返答です。', 'final_answer'), path=new)
        self.append(b'}\n' + entry('古い側は読みません。'))
        self.assertEqual(self.read(), ['新しい会話の返答です。'])
        codex_watch.end_session({'session_id': '会話'})
        self.assertFalse(ipc.read_json(codex_watch.control_path(self.hold))['ended'])
        codex_watch.end_session({'session_id': '新しい会話'})
        self.assertTrue(ipc.read_json(codex_watch.control_path(self.hold))['ended'])

    def test_single_watcher_and_lifecycle(self):
        with patch.dict(os.environ, {'CLAUDE_VOICE_NO_WATCH': '', 'CLAUDE_VOICE_NO_SPEAK': '0'}), patch.object(codex_watch.subprocess, 'Popen', return_value=Mock(pid=os.getpid())) as popen:
            self.select(self.path)
            self.select(self.path)
            self.assertEqual(popen.call_count, 1)
            new = self.root / '切替.jsonl'
            new.touch()
            self.select(new)
            self.assertEqual(popen.call_count, 1)
        self.append(entry('監視中の一言です。'), path=new)
        sent = []
        def sleep(_): codex_watch.finish(self.hold)
        with patch.object(codex_watch, 'send_request', side_effect=sent.append), patch.object(codex_watch.time, 'sleep', side_effect=sleep):
            codex_watch.main(codex_watch.control_path(self.hold))
        self.assertEqual(sent[0]['text'], '監視中の一言です。')
        self.assertFalse(codex_watch.control_path(self.hold).exists())
        state = dict(self.state)
        state['ended'] = False
        state['owner'] = 99999999
        ipc.atomic_json(codex_watch.control_path(self.hold), state)
        with patch.object(codex_watch, 'send_request') as send:
            codex_watch.main(codex_watch.control_path(self.hold))
            send.assert_not_called()

    def test_watcher_process_switch_and_exit(self):
        script = r'''
import json, pathlib, sys
from voice_claude import codex_watch
root = pathlib.Path(sys.argv[1])
def send(value):
    with (root / '読み上げ.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + '\n')
codex_watch.send_request = send
(root / '監視準備').touch()
codex_watch.main(sys.argv[2], poll=0.01)
'''
        process = subprocess.Popen([sys.executable, '-c', script, str(self.root),
                                    str(codex_watch.control_path(self.hold))],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=dict(os.environ))
        def wait(predicate):
            deadline = time.monotonic() + 3
            while not predicate():
                if process.poll() is not None:
                    self.fail('試験用の監視が早く終了しました: ' + process.communicate()[1].decode())
                if time.monotonic() > deadline:
                    self.fail('試験用の監視が応答しません')
                time.sleep(0.01)
        def texts():
            path = self.root / '読み上げ.jsonl'
            return [json.loads(line)['text'] for line in path.read_text().splitlines()] if path.exists() else []
        try:
            wait(lambda: (self.root / '監視準備').exists())
            self.append(entry('実際の監視中の一言です。'))
            wait(lambda: len(texts()) == 1)
            new = self.root / '別の記録.jsonl'
            new.write_bytes(entry('切替先の過去は読みません。'))
            self.select(new, session='切替先')
            self.append(entry('古い側の追記は読みません。'))
            self.append(entry('切替先の新しい返答です。', 'final_answer'), path=new)
            wait(lambda: len(texts()) == 2)
            codex_watch.end_session({'session_id': '切替先'})
            self.assertEqual(process.wait(timeout=3), 0)
            self.assertEqual(texts(), ['実際の監視中の一言です。', '切替先の新しい返答です。'])
            self.assertFalse(codex_watch.control_path(self.hold).exists())
        finally:
            if process.poll() is None:
                process.terminate()
            process.communicate(timeout=3)

# パイプを通信の代役にし、ローカル通信禁止の環境でも疑似端末を実測する。
BOOTSTRAP = r'''
import json, os, queue, sys, threading, time
from pathlib import Path
from voice_claude import pty_bridge, codex_gate
root = Path(sys.argv[1])
class Client:
    def __init__(self, number):
        self.number = number
        self.fd = os.open(root / ('reply-' + str(number)), os.O_CREAT | os.O_RDWR, 0o600)
    def fileno(self): return self.fd
    def setblocking(self, value): pass
    def recv(self, size): return (root / ('request-' + str(self.number))).read_bytes()
    def send(self, data): return os.write(self.fd, data)
    def close(self):
        os.close(self.fd)
        (root / ('done-' + str(self.number))).touch()
class Listener:
    def __init__(self):
        self.fd, self.other = os.pipe()
        self.pending = queue.SimpleQueue()
    def fileno(self): return self.fd
    def accept(self):
        os.read(self.fd, 1)
        return Client(self.pending.get()), None
    def close(self):
        os.close(self.fd)
        os.close(self.other)
class Transport:
    def __init__(self):
        self.listener = Listener()
        self.clients = {}
    def start(self):
        def trigger():
            number = 0
            while True:
                if (root / ('request-' + str(number))).exists():
                    self.listener.pending.put(number)
                    os.write(self.listener.other, b'1')
                    number += 1
                time.sleep(0.005)
        threading.Thread(target=trigger, daemon=True).start()
    def activate(self): pass
    def close(self): self.listener.close()
pty_bridge.EarSocket = Transport
# 未信頼時の通知は音声サーバーへ送らずファイルに残す。
from voice_claude import speak_socket
speak_socket.send_request = lambda value: (root / 'notice').write_text(json.dumps(value, ensure_ascii=False))
os.environ['CLAUDE_VOICE_NO_SPEAK'] = '0'
os.environ['CLAUDE_VOICE_BRIDGE_PID'] = str(os.getpid())
sys.exit(pty_bridge.bridge([sys.executable, '-c', sys.argv[2], str(root)], target='codex'))
'''

FAKE_CODEX = r'''
import json, os, select, sys, time, tty
from pathlib import Path
from voice_claude import codex_hook
root = Path(sys.argv[1])
tty.setraw(0)
(root / 'hold').write_text(os.environ['CLAUDE_VOICE_HOLD'])
(root / 'ready').touch()
number = 0
data = b''
while True:
    instruction = root / ('action-' + str(number))
    if instruction.exists():
        value = json.loads(instruction.read_text())
        if 'output' in value: os.write(1, value['output'].encode())
        if 'event' in value:
            codex_hook.event_request({'hook_event_name': value['event'], 'session_id': '試験'})
        if value.get('quit'): sys.exit(23)
        (root / ('acted-' + str(number))).touch()
        number += 1
    if select.select([0], [], [], 0.005)[0]:
        chunk = os.read(0, 65536)
        data += chunk
        (root / 'bytes').write_bytes(data)
        if b'\x1b[201~' in chunk:
            text = chunk.split(b'\x1b[200~')[-1].split(b'\x1b[201~')[0]
            os.write(1, b'\x1b[1;1H\x1b[J' + '› '.encode() + text + '\r\n  GPT-6.1-Sol medium · /path'.encode())
        if b'\r' in chunk:
            os.write(1, b'\x1b[1;1H\x1b[J' + '› Ask Codex to do anything\r\n  GPT-6.1-Sol medium · /path\r\n  ? for shortcuts'.encode())
'''


@unittest.skipIf(os.name == 'nt', '疑似端末の実測は Linux 用です')
class PseudoTerminal(Temporary):
    def setUp(self):
        super().setUp()
        import pty
        self.master, self.slave = pty.openpty()
        self.proc = subprocess.Popen([sys.executable, '-c', BOOTSTRAP, self.temp.name, FAKE_CODEX],
                                     stdin=self.slave, stdout=self.slave, stderr=self.slave,
                                     env=dict(os.environ))
        self.addCleanup(self.close)
        self.display = bytearray()
        self.actions = self.requests = 0
        self.wait(lambda: (self.root / 'ready').exists())
        self.live_hold = Path((self.root / 'hold').read_text())

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait(timeout=3)
        os.close(self.master)
        os.close(self.slave)

    def wait(self, predicate, seconds=5):
        import select
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate(): return
            if select.select([self.master], [], [], 0.01)[0]:
                try: self.display.extend(os.read(self.master, 65536))
                except OSError: pass
            if self.proc.poll() is not None:
                self.fail('試験用の橋が終了しました: ' + self.display.decode('utf-8', 'replace'))
        self.fail('試験用の橋が時間内に応答しません: ' + self.display.decode('utf-8', 'replace'))

    def action(self, **value):
        number = self.actions
        self.actions += 1
        write_whole(self.root / ('action-' + str(number)), json.dumps(value))
        self.wait(lambda: (self.root / ('acted-' + str(number))).exists())

    def request(self, text='声の指示です。', op='say'):
        number = self.requests
        self.requests += 1
        write_whole(self.root / ('request-' + str(number)), json.dumps({'op': op, 'text': text}))
        self.wait(lambda: (self.root / ('done-' + str(number))).exists())
        return json.loads((self.root / ('reply-' + str(number))).read_bytes())

    def content(self):
        path = self.root / 'bytes'
        return path.read_bytes() if path.exists() else b''

    def test_startup_trust_split_permission_and_key(self):
        self.assertEqual(self.request(), {'ok': False, 'hold': True})
        self.action(output='\x1b[1;1H\x1b[J' + HOOKS)
        self.assertEqual(self.request(), {'ok': False, 'hold': True})
        os.write(self.master, b'\r')
        self.wait(lambda: self.content() == b'\r')
        self.action(output='\x1b[1;1H\x1b[J' + NORMAL)
        self.wait(lambda: not self.live_hold.exists())
        self.assertEqual(self.request(), {'ok': True})
        self.wait(lambda: self.content().endswith(b'\x1b[201~\r'))
        self.action(event='UserPromptSubmit')
        before = self.content()
        # 空白を文字で送らず、カーソル移動で飛ばす差分描画。
        self.action(output='\x1b[1;1H\x1b[J› 1. Yes, proceed (y)\x1b[4;3HPress')
        for char in ' enter to confirm or esc to cancel':
            self.action(output=char)
        self.assertEqual(self.request(), {'ok': False, 'hold': True})
        self.assertEqual(self.content(), before)
        os.write(self.master, b'p')
        self.action(output='\x1b[1;1H\x1b[J' + NORMAL)
        self.assertEqual(self.request('次の指示です。'), {'ok': True})
        self.action(event='PermissionRequest')
        self.assertEqual(self.request(), {'ok': False, 'hold': True})
        self.action(event='PostToolUse')
        self.assertEqual(self.request('完了しました。'), {'ok': True})

    def test_untrusted_hook_timeout_and_recovery(self):
        self.action(output='\x1b[1;1H\x1b[J' + NORMAL)
        self.wait(lambda: not self.live_hold.exists())
        self.assertEqual(self.request(), {'ok': True})
        self.wait(lambda: (self.root / 'notice').exists(), seconds=12)
        notice = json.loads((self.root / 'notice').read_text())
        self.assertEqual(notice['text'], codex_gate.NOTICE)
        before = self.content()
        self.assertEqual(self.request(), {'ok': False, 'hold': True})
        self.assertEqual(self.content(), before)
        self.action(event='SessionStart')
        self.assertEqual(self.request('解除後の指示です。'), {'ok': True})

    def test_transient_startup_update_and_conversation_words(self):
        self.action(output='\x1b[1;1H\x1b[J' + NORMAL)
        self.action(output='\x1b[1;1H\x1b[J' + UPDATE)
        self.assertEqual(self.request(), {'ok': False, 'hold': True})
        self.assertEqual(self.content(), b'')
        self.action(output='\x1b[1;1H\x1b[J› 過去の発言 trust Press enter to confirm\r\n' + NORMAL)
        self.wait(lambda: not self.live_hold.exists())
        self.assertEqual(self.request(), {'ok': True})
        self.action(event='UserPromptSubmit')
        self.action(output='\x1b[1;1H\x1b[J› 利用者の書きかけ\r\n  GPT-6.1-Sol · /path')
        before = self.content()
        self.assertEqual(self.request(op='hold'), {'ok': True, 'hold': True})
        self.assertEqual(self.request(), {'ok': False, 'typing': True})
        self.assertEqual(self.content(), before)

    def test_permission_between_paste_and_enter(self):
        # 貼り付けを検知した偽物が、Enter までの間に確認画面を表示する。
        self.action(output='\x1b[1;1H\x1b[J' + NORMAL)
        self.action(event='SessionStart')
        number = self.requests
        self.requests += 1
        write_whole(self.root / ('request-' + str(number)), json.dumps({'op': 'say', 'text': '許可しません。'}))
        self.wait(lambda: b'\x1b[201~' in self.content())
        self.action(output='\x1b[1;1H\x1b[J' + PERMISSION)
        self.wait(lambda: (self.root / ('done-' + str(number))).exists())
        reply = json.loads((self.root / ('reply-' + str(number))).read_bytes())
        self.assertEqual(reply, {'ok': False, 'hold': True})
        self.assertNotIn(b'\r', self.content())


class MixedConversations(Temporary):
    def test_ear_selection_and_fallback(self):
        from voice_claude.ear import EarSocket
        # 受信部分は既存試験が検査する。ここでは実際の共有先の切替を検査する。
        with patch.object(ipc.Server, 'start', lambda server: server.lock.__enter__()):
            claude, codex = EarSocket(), EarSocket()
            # 実際は別プロセスなので別の番号になる。
            codex.path = codex.path.with_name(codex.path.stem + '-2.json')
            codex.server.path = codex.path
            codex.server.lock = ipc.FileLock(str(codex.path) + '.server.lock', blocking=False)
            try:
                for ear in (claude, codex):
                    ipc.atomic_json(ear.path, {'pid': os.getpid(), 'port': 1, 'token': ear.server.token})
                    ear.start()
                self.assertEqual(ipc.read_json(ipc.endpoint('ear'))['token'], codex.server.token)
                claude.activate()
                self.assertEqual(ipc.read_json(ipc.endpoint('ear'))['token'], claude.server.token)
                claude.close()
                self.assertEqual(ipc.read_json(ipc.endpoint('ear'))['token'], codex.server.token)
            finally:
                codex.close()
            self.assertFalse(ipc.endpoint('ear').exists())

class ScreenTests(unittest.TestCase):
    def screen(self, text, cols=110):
        screen = Screen(40, cols)
        for byte in painted(text):
            screen.feed(bytes([byte]))
        return screen

    def test_actual_composers_and_dialogs(self):
        for cols in (60, 110):
            with self.subTest(cols=cols):
                for text in (NORMAL, NORMAL.replace('/path', '/' + '長い道' * 20), NORMAL + '  Plan mode (shift+tab to cycle)',
                             '› 過去の発言 trust Press enter to confirm\r\n' + NORMAL):
                    self.assertTrue(composer_empty(self.screen(text, cols).lines()))
                for text in (PERMISSION, HOOKS, UPDATE, HOOK_LIST, ''):
                    lines = self.screen(text, cols).lines()
                    self.assertFalse(composer_empty(lines))
                    self.assertFalse(composer_holds(lines, '声で送った言葉です。'))
                text = '貼り付けた文です'
                lines = self.screen('› ' + text + '\r\n  GPT-6.1-Sol medium · /path', cols).lines()
                self.assertTrue(composer_holds(lines, text))
                self.assertTrue(composer_typing(lines))
                self.assertFalse(composer_empty(lines))
                self.assertTrue(composer_holds(self.screen('› [Pasted Content #1]\r\n  GPT-6.1-Sol · /path', cols).lines(), text))
                self.assertFalse(composer_holds(self.screen('› ' + text + '\r\n  enter review · esc close', cols).lines(), text))
                self.assertTrue(composer_holds(self.screen('› Press enter to confirm\r\n  GPT-6.1-Sol · /path', cols).lines(), 'Press enter to confirm'))
                self.assertTrue(composer_holds(self.screen('› 長い文章です\r\n  Press enter to confirm\r\n  GPT-6.1-Sol · /path', cols).lines(), '長い文章です Press enter to confirm'))
                self.assertFalse(composer_holds(self.screen('› 短\r\n  GPT-6.1-Sol · /path', cols).lines(), text))
                self.assertIsNone(region(['  › 字下げ']))
                self.assertFalse(composer_empty(['› 1. Yes', '  ? for shortcuts']))
                self.assertFalse(composer_empty(['› 普段', '  ? for shortcuts', '  e n t e r  c o n f i r m']))

    def test_incremental_utf8_sequences_and_wide_overwrite(self):
        screen = self.screen('日本語e\u0301')
        self.assertTrue(screen.lines()[0].startswith('日本語e\u0301'))
        screen.feed(b'\x1b[1;2HX')
        self.assertEqual(screen.lines()[0][:4], ' X本語')
        screen.feed(b'\x1b[1;3HY')
        self.assertEqual(screen.lines()[0][:5], ' XY 語')
        screen.feed(b'\x1b[1;1H\x1b[Jabc\x1b[2D\x1b[@')
        self.assertEqual(screen.lines()[0], 'a bc')
        screen.feed(b'\x1b[P')
        self.assertEqual(screen.lines()[0], 'abc')
        screen.feed(b'\x1b[2X')
        self.assertEqual(screen.lines()[0], 'a')
        screen.feed(b'\x1b[>7u\x1b[?u')
        self.assertEqual((screen.y, screen.x), (0, 1))
        for code in (b'\x1b]title', b'\x1bPdata', b'\x1b_secret', b'\x1b^secret'):
            screen.feed(code)
            self.assertFalse(screen.boundary)
            screen.feed(b'\x1b\\')
            self.assertTrue(screen.boundary)
        self.assertEqual(screen.lines()[0], 'a')
        screen.feed(b'\x1b[?1049hother\x1b[?1049l')
        self.assertEqual(screen.lines()[0], 'a')
        screen.resize(5, 3)
        self.assertEqual(len(screen.lines()), 5)
        screen.feed(b'\x1b[1;1H1234')
        self.assertEqual(screen.lines()[:2], ['123', '4'])

    def test_cursor_scroll_erase_and_saved_positions(self):
        screen = Screen(4, 8)
        screen.feed(b'abcdefgh\r\nsecond\r\nthird\r\nfourth')
        screen.feed(b'\x1b[2;1H\x1b[L')
        self.assertEqual(screen.lines(), ['abcdefgh', '', 'second', 'third'])
        screen.feed(b'\x1b[M')
        self.assertEqual(screen.lines(), ['abcdefgh', 'second', 'third', ''])
        screen.feed(b'\x1b[2;3r\x1b[3;1H\x1bD')
        self.assertEqual(screen.lines(), ['abcdefgh', 'third', '', ''])
        screen.feed(b'\x1bM')
        self.assertEqual(screen.y, 1)
        screen.feed(b'\x1bM')
        self.assertEqual(screen.lines()[2], 'third')
        screen.feed(b'\x1b[1;1H\x1b7\x1b[4;8H\x1b8Z')
        self.assertEqual(screen.lines()[0], 'Zbcdefgh')
        screen.feed(b'\x1b[s\x1b[4;2H\x1b[uQ')
        self.assertEqual(screen.lines()[0], 'ZQcdefgh')
        screen.feed(b'\r\t\b!')
        self.assertEqual(screen.lines()[0], 'ZQcdef!h')
        screen.feed(b'\x1b[2J\x1b[1;1Habc\x1b[2G\x1b[K')
        self.assertEqual(screen.lines()[0], 'a')
        screen.feed(b'\x1bc')
        self.assertEqual(screen.lines(), ['', '', '', ''])


class ScreenGate(Temporary):
    def setUp(self):
        super().setUp()
        self.now = 0
        self.gate = codex_gate.CodexGate(self.hold, clock=lambda: self.now, rows=40, cols=110)
        self.gate.begin()

    def normal(self):
        self.gate.output(painted(NORMAL))
        self.now += 2
        self.assertTrue(self.gate.ready_to_paste())

    def test_transient_normal_then_update_never_pastes(self):
        self.gate.output(painted(NORMAL))
        self.now = 0.1
        self.gate.output(painted(UPDATE))
        self.now = 9
        self.assertFalse(self.gate.ready_to_paste())
        console = Mock()
        self.assertEqual(win_bridge.deliver('声', self.gate, console), {'ok': False, 'hold': True})
        console.write.assert_not_called()

    def test_differential_confirmations_never_enter(self):
        self.normal()
        for _ in range(3):
            self.gate.output(painted('› 声の指示です\r\n  GPT-6.1-Sol · /path'))
            self.assertTrue(self.gate.ready_to_enter('声の指示です'))
            data = ('\x1b[1;1H\x1b[J› 1. Yes, proceed (y)'
                    '\x1b[29;3HEnvironment:\x1b[29;16Hlocal'
                    '\x1b[38;3HPress\x1b[38;10Henter\x1b[38;16Hto'
                    '\x1b[38;20Hconfirm\x1b[38;29Hor esc to cancel').encode()
            for byte in data:
                self.gate.output(bytes([byte]))
            self.assertFalse(self.gate.ready_to_enter('声の指示です'))
            self.assertTrue(self.gate.voice_blocked())
            # 古い画面が何バイト流れても判定の履歴を持ち越さない。
            self.gate.output(b'\x1b[1;1H' + b'x' * 40000)
            self.normal()

    def test_personal_enter_only_counts_composer_noncommand(self):
        for text in (HOOKS, UPDATE, HOOK_LIST, PERMISSION,
                     '› /model\r\n  GPT-6.1-Sol · /path', NORMAL):
            self.gate.output(painted(text))
            self.gate.key(b'\r', self.now)
            self.assertIsNone(self.gate.first)
        self.now = 20
        self.gate.blocked()
        self.assertFalse(self.gate.warned)
        self.gate.output(painted('› 利用者の発言です\r\n  GPT-6.1-Sol · /path'))
        self.gate.key(b'\r', self.now)
        self.assertEqual(self.gate.first, 20)

    def test_notice_without_newline_restores_latest_first_row(self):
        self.gate.output('最初の画面'.encode())
        self.gate.notice('知らせです' * 100)
        self.gate.output(b'\x1b[')
        self.assertEqual(self.gate.notice_bytes(), b'')
        self.gate.output(b'1;1H')
        notice = self.gate.notice_bytes()
        self.assertNotIn(b'\n', notice)
        self.assertNotIn(b'\r', notice)
        self.assertTrue(notice.startswith(b'\x1b7\x1b[1;1H\x1b[7m'))
        self.gate.output(painted('現在の画面'))
        self.now = 6
        restore = self.gate.notice_bytes()
        self.assertEqual(restore, '\x1b7\x1b[1;1H現在の画面\x1b[K\x1b8'.encode())
        self.assertEqual(self.gate.screen.lines()[0], '現在の画面')

    def test_no_echo_never_enters_and_waits(self):
        self.normal()
        console = Mock()
        def sleep(delta): self.now += delta
        reply = win_bridge.deliver('まだ現れません', self.gate, console,
                                   idle=lambda: None, sleep=sleep, clock=lambda: self.now)
        self.assertEqual(reply, {'ok': False, 'hold': True})
        console.write.assert_called_once_with('\x1b[200~まだ現れません\x1b[201~')
        self.assertGreaterEqual(self.now, 3.5)

    def test_paste_stability_and_typing_and_enter_race(self):
        self.normal()
        self.gate.output(painted(PERMISSION))
        self.gate.output(painted(NORMAL))
        self.assertFalse(self.gate.ready_to_paste())
        self.now += 0.31
        self.assertTrue(self.gate.ready_to_paste())
        self.gate.output(painted('› 自分の書きかけ\r\n  GPT-6.1-Sol · /path'))
        console = Mock()
        self.assertEqual(win_bridge.deliver('声', self.gate, console), {'ok': False, 'typing': True})
        console.write.assert_not_called()
        self.gate.output(painted(NORMAL))
        self.now += 0.31
        def changed(_): self.gate.output(painted(PERMISSION))
        self.assertEqual(win_bridge.deliver('声', self.gate, console, idle=lambda: None, sleep=changed), {'ok': False, 'hold': True})
        console.write.assert_called_once_with('\x1b[200~声\x1b[201~')

    def test_windows_fake_visible_console(self):
        import ctypes
        from types import SimpleNamespace
        from voice_claude.test_windows import Function
        rows = ['日本'] + NORMAL.split('\r\n')
        # 全角の後半を含む実際のセル配列を用意する。
        screen = Screen(4, 110)
        screen.feed(('\r\n'.join(rows)).encode())
        def info(handle, out):
            out._obj.window = win_bridge.Rect(3, 7, 112, 10)
            return True
        def read(handle, buffer, size, origin, rect):
            y = rect._obj.top - 7
            for i, cell in enumerate(screen.cells[y]):
                buffer[i].char = ord(cell) if cell is not None else ord('本')
                buffer[i].attributes = 0 if cell is not None else 0x0200
            return True
        kernel = SimpleNamespace(CreateFileW=Function(lambda *a: 123),
            GetConsoleScreenBufferInfo=Function(info), ReadConsoleOutputW=Function(read),
            CloseHandle=Function(lambda *a: True))
        with patch.object(ctypes, 'windll', SimpleNamespace(kernel32=kernel), create=True):
            console_screen = win_bridge.ConsoleScreen()
            self.assertEqual(console_screen.read()[0].strip(), '日本')
            gate = codex_gate.CodexGate(self.hold, clock=lambda: self.now, reader=console_screen.read)
            gate.begin()
            self.assertFalse(gate.ready_to_paste())
            self.now += 2
            self.assertTrue(gate.ready_to_paste())
            def echo(text):
                if text != '\r': screen.feed(painted('› 声の指示です\r\n  GPT-6.1-Sol · /path'))
            console = Mock(write=Mock(side_effect=echo))
            self.assertEqual(win_bridge.deliver('声の指示です', gate, console, idle=lambda: None, sleep=lambda _: None), {'ok': True})
            screen.feed(painted(UPDATE))
            self.assertTrue(gate.voice_blocked())
            console_screen.close()

    def test_reader_notice_does_not_replace_original_row(self):
        rows = ['元の1行目です', *NORMAL.split('\r\n')]
        gate = codex_gate.CodexGate(self.hold, clock=lambda: self.now, reader=lambda: list(rows))
        gate.observe()
        gate.notice('知らせです')
        gate.notice_bytes()
        rows[0] = gate.notice_text
        gate.observe()
        self.now = 6
        self.assertIn('元の1行目です'.encode(), gate.notice_bytes())

    def test_reader_failure_keeps_first_utterance_keyboard_only(self):
        rows = NORMAL.split('\r\n')
        gate = codex_gate.CodexGate(self.hold, clock=lambda: self.now, reader=lambda: rows)
        gate.begin()
        gate.observe()
        self.now = 2
        self.assertTrue(gate.ready_to_paste())
        rows = None
        self.assertFalse(gate.ready_to_paste())
        self.event('UserPromptSubmit')
        self.assertTrue(gate.ready_to_paste())

    def test_cleanup_preserves_live_watcher(self):
        path = codex_watch.control_path(self.hold)
        ipc.atomic_json(path, {'pid': os.getpid()})
        codex_watch.finish(self.hold)
        self.assertTrue(path.exists())
        self.assertTrue(codex_gate.state_path(self.hold).exists())
        ipc.atomic_json(path, {'pid': None})
        codex_watch.cleanup(self.hold)
        for suffix in ('.watch.json', '.watch.json.lock', '.codex.json', '.lock'):
            self.assertFalse(Path(str(self.hold) + suffix).exists())


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__':
    unittest.main()
