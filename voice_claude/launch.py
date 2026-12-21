"""音声の起動、共有、後片付けを一つの入口にまとめる。"""
import json
import os
from pathlib import Path
import shutil
import shlex
import signal
import subprocess
import sys
import threading
import time

if __package__:
    from . import ipc
    from .japanese_args import Parser
    from . import voices
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from voice_claude import ipc
    from voice_claude.japanese_args import Parser
    from voice_claude import voices

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def utf8():
    os.environ['PYTHONUTF8'] = '1'
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass


def config_path():
    if os.name == 'nt':
        return Path(os.environ.get('APPDATA', Path.home() / 'AppData/Roaming')) / 'claude-voice/config.json'
    return Path.home() / '.config/claude-voice/config.json'


def settings(python=None, hook=None, windows=None):
    python, hook = str(python or sys.executable), str(hook or HERE / 'hook.py')
    windows = os.name == 'nt' if windows is None else windows
    # 引数を配列で渡し、空白・日本語・シェルの違いに依存させない。
    if windows:
        python, hook = python.replace('\\', '/'), hook.replace('\\', '/')
    value = json.loads((HERE / 'settings.json').read_text(encoding='utf-8'))
    for groups in value['hooks'].values():
        for group in groups:
            for item in group['hooks']:
                item['command'] = python
                item['args'] = ['-X', 'utf8', hook]
    return value


def claude_executable():
    if os.name == 'nt':
        return shutil.which('claude.exe') or shutil.which('claude.cmd') or shutil.which('claude')
    return shutil.which('claude')


LOCAL_AGENT = '~/ai-tools/claude-local/local_agent.sh'
LOCAL_PROMPT = """
必ず日本語だけで書いてください。中国語の文や中国の漢字、途中に英単語の混ざった日本語は書かないでください。
"""


def local_command(args, configured):
    """ローカル LLM につないだ Claude Code の起動役。従量課金の遮断や文脈窓の設定は、起動役の側が持っている。"""
    agent = configured or LOCAL_AGENT
    if not Path(agent).is_file():
        raise FileNotFoundError(agent)
    return [agent, *([args.local_model] if args.local_model else []), '--']


def wait_services(services, limit=60):
    """声と耳を先に VRAM へ載せる。ローカル LLM は空きをほとんど使うので、後から音声を載せられない。"""
    print('音声を先に準備しています（ローカル LLM より先に VRAM を確保します）…', flush=True)
    end = time.monotonic() + limit
    while time.monotonic() < end and not all(ready(n) or n in services.failures for n in services.names):
        time.sleep(0.2)


def claude_command(executable, args, voice_line=False):
    local = os.environ.get('CLAUDE_VOICE_LOCAL') == '1'
    prompt = HERE / ('prompt_line.txt' if voice_line else 'prompt_detail.txt' if os.environ.get('CLAUDE_VOICE_DETAIL') == '1' else 'prompt.txt')
    if local:
        merged = ipc.runtime_dir() / f'prompt-{os.getpid()}.txt'
        merged.parent.mkdir(parents=True, exist_ok=True)
        merged.write_text(prompt.read_text(encoding='utf-8') + LOCAL_PROMPT, encoding='utf-8')
        prompt = merged
    # 対応版のヘルプには --append-system-prompt[-file] の表記がある。
    help_result = subprocess.run([executable, '--help'], capture_output=True, encoding='utf-8', errors='replace', timeout=10)
    supports_file = '--append-system-prompt-file' in help_result.stdout or '--append-system-prompt[-file]' in help_result.stdout
    option = ['--append-system-prompt-file', str(prompt)] if supports_file else ['--append-system-prompt', prompt.read_text(encoding='utf-8')]
    if os.name == 'nt' and not supports_file and executable.lower().endswith('.cmd'):
        # 改行を含む引数は cmd.exe で壊れるため、旧版には一行の指示を渡す。
        option[1] = ' '.join(option[1].splitlines())
    setting_path = ipc.runtime_dir() / f'settings-{os.getpid()}.json'
    ipc.atomic_json(setting_path, settings())
    return [executable, '--settings', str(setting_path), *option, *args]


def conversation(args):
    return not any(a in ('-p', '--print', '-v', '--version', '--help', '-h') or a.startswith('--print=')
                   for a in args) and not (args and args[0] in (
                       'auth', 'doctor', 'install', 'update', 'upgrade', 'mcp', 'plugin', 'plugins',
                       'setup-token', 'agents', 'logs', 'stop', 'kill', 'rm', 'purge', 'gateway',
                       'accept-program', 'auto-mode', 'import', 'ultrareview'))


CODEX_EVENTS = ('SessionStart', 'UserPromptSubmit', 'PermissionRequest',
                'PostToolUse', 'Stop', 'Interrupt', 'SessionEnd')


def codex_executable():
    names = ('codex.exe', 'codex.cmd', 'codex') if os.name == 'nt' else ('codex',)
    return next((p for n in names if (p := shutil.which(n))), None)


def codex_conversation(args):
    # 値として渡された単語をサブコマンドと誤認しない。
    values = {'-c', '--config', '-m', '--model', '-p', '--profile', '-C', '--cd',
              '-a', '--ask-for-approval', '-s', '--sandbox', '-i', '--image',
              '--add-dir', '--enable', '--disable', '--remote'}
    commands = {'exec', 'e', 'review', 'login', 'logout', 'mcp', 'mcp-server', 'plugin',
                'app', 'app-server', 'completion', 'update', 'doctor', 'sandbox',
                'apply', 'a', 'cloud', 'features', 'debug', 'help'}
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg == '--':
            break
        if arg in ('--version', '-V', '--help', '-h'):
            return False
        if arg in values:
            skip = True
        elif not arg.startswith('-'):
            return arg not in commands
    return True


def codex_command(executable, args, prompt=None, windows=None):
    """信頼の対象になるコマンド文字列には、起動ごとの値を含めない。"""
    windows = os.name == 'nt' if windows is None else windows
    parts = [sys.executable, '-X', 'utf8', str(HERE / 'codex_hook.py')]
    command = subprocess.list2cmdline(parts) if windows else shlex.join(parts)
    quote = lambda text: json.dumps(text, ensure_ascii=False)
    options = []
    for name in CODEX_EVENTS:
        options += ['-c', f'hooks.{name}=[{{hooks=[{{type="command",command={quote(command)},timeout=3}}]}}]']
    if prompt is None:
        prompt = (HERE / ('prompt_detail.txt' if os.environ.get('CLAUDE_VOICE_DETAIL') == '1'
                          else 'prompt.txt')).read_text(encoding='utf-8')
    return [executable, *options, '-c', 'developer_instructions=' + quote(prompt), *args]


def service_pid(name):
    pid_file = ipc.runtime_dir() / ('clip_tts.pid' if name == 'speak' else 'mic_stt-talk.pid')
    try:
        value = ipc.read_json(pid_file)
        pid = value if isinstance(value, int) else value.get('pid') if isinstance(value, dict) else None
        if ipc.pid_alive(pid):
            return pid
    except (OSError, ValueError):
        pass
    try:
        value = ipc.read_json(ipc.endpoint(name))
        if isinstance(value, dict) and ipc.pid_alive(value.get('pid')):
            return value['pid']
    except (OSError, ValueError):
        pass
    return None


def ready(name):
    try:
        return ipc.request({'op': 'ping'}, ipc.endpoint(name), timeout=0.3)
    except (OSError, ValueError, KeyError):
        return None


def background_command(name, args):
    python = os.environ.get('CLIP_TTS_PYTHON' if name == 'speak' else 'STT_VENV_PYTHON', sys.executable)
    if name == 'speak':
        voice = [] if args.voice == 'sbv2' else ['-v', args.voice]
        return [python, str(ROOT / 'clip_tts.py'), *voice, '--speed', str(args.speed), *(['--cpu'] if args.cpu else [])]
    return [python, str(ROOT / 'mic_stt.py'), '--talk', *(['--auto'] if args.auto else []),
            *(['--cpu'] if getattr(args, 'no_vram', False) else [])]


def background_flags(windows=None):
    if os.name == 'nt' if windows is None else windows:
        return {'creationflags': 0x08000000 | 0x00000200}
    return {'start_new_session': True}


def force_stop(pid, group=None):
    """準備中に終了した場合も、自分の子として起こしたサーバーを残さない。"""
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    descendants = []
    def collect(parent):
        try:
            children = Path(f'/proc/{parent}/task/{parent}/children').read_text().split()
        except OSError:
            return
        for child in children:
            child = int(child)
            if child not in descendants:
                descendants.append(child)
                collect(child)
    collect(pid)
    for target in reversed(descendants):
        try:
            os.kill(target, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        if group:
            os.killpg(group, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def prepare_assets(services):
    from voice_claude import assets
    store = assets.Store()
    for service in list(services.names):
        shown = False
        def progress(message):
            nonlocal shown
            shown = True
            if sys.stdout.isatty():
                print('\r\033[2K' + message, end='', flush=True)
            else:
                print(message, flush=True)
        try:
            name = assets.selected_voice(services.args.voice) if service == 'speak' else assets.stt_name(services.args.no_vram)
            store.ensure(name, progress)
            services.environments[service] = dict(assets.environment(name, store), **{k: v for k, v in services.environments.get(service, {}).items() if k in ('CLIP_TTS_PYTHON', 'STT_VENV_PYTHON')})
        except (assets.AssetError, OSError, ValueError) as exc:
            services.names.remove(service)
            services.failures.append(service)
            if not hasattr(services, 'setup_errors'):
                services.setup_errors = {}
            services.setup_errors[service] = str(exc).strip().splitlines()[-1]
            print(f'\n{service} の準備に失敗しました: {exc}', file=sys.stderr)
        finally:
            if shown:
                print(flush=True)


class Services:
    def __init__(self, args, command=background_command):
        self.args, self.command = args, command
        self.root = ipc.runtime_dir()
        self.path = self.root / 'services.json'
        self.lock_path = self.root / 'services.lock'
        self.processes = {}
        self.environments = {}
        self.failures = []
        self.retried = set()
        self.closed = threading.Event()
        self.names = [name for name, disabled in [('speak', args.no_speak), ('mic', args.no_mic)] if not disabled]

    def _command(self, name):
        command = self.command(name, self.args)
        variable = 'CLIP_TTS_PYTHON' if name == 'speak' else 'STT_VENV_PYTHON'
        if self.command == background_command and variable in self.environments.get(name, {}):
            command[0] = self.environments[name][variable]
        return command

    def load(self, legacy=False):
        try:
            state = ipc.read_json(self.path)
            state['owned'] = {n: i for n, i in state['owned'].items() if legacy or ipc.same_process(i)}
            return state
        except FileNotFoundError:
            return {'users': [], 'owned': {}}

    def start(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with ipc.FileLock(self.lock_path):
            state = self.load()
            state['users'] = [p for p in state['users'] if ipc.pid_alive(p)]
            if not state['users']:
                state['keep'] = False
                state['announced'] = False
            if os.getpid() not in state['users']:
                state['users'].append(os.getpid())
            ipc.atomic_json(self.path, state)
            # 強制終了した起動元から、残ったサービスの所有を引き継ぐ。
            for name in self.names:
                owned = state['owned'].get(name)
                current = service_pid(name)
                if current or (owned and ipc.pid_alive(owned['pid'])):
                    if current and owned and not ipc.pid_alive(owned['pid']):
                        state['owned'][name] = {'pid': current, 'group': owned.get('group', owned['pid']), 'created': ipc.process_created(current)}
                    continue
                if name == 'speak':
                    from voice_claude import pending
                    with pending.lock():
                        pending.clear()
                log_path = self.root / ('clip_tts.log' if name == 'speak' else 'mic_stt.log')
                if log_path.exists():
                    os.replace(log_path, str(log_path) + '.1')
                try:
                    with log_path.open('w', encoding='utf-8') as log:
                        proc = subprocess.Popen(self._command(name), stdin=subprocess.DEVNULL,
                                                stdout=log, stderr=log,
                                                env=dict(self.environments.get(name, os.environ), PYTHONUTF8='1'), **background_flags())
                    self.processes[name] = proc
                    state['owned'][name] = {'pid': proc.pid, 'group': proc.pid, 'created': ipc.process_created(proc.pid)}
                    ipc.atomic_json(self.path, state)
                except OSError:
                    self.failures.append(name)
            ipc.atomic_json(self.path, state)
        self.monitor = threading.Thread(target=self._monitor, daemon=True)
        self.monitor.start()

    def _retry(self, name):
        """準備中に落ちたものを、1回だけ起動し直す。"""
        self.retried.add(name)
        log_path = self.root / ('clip_tts.log' if name == 'speak' else 'mic_stt.log')
        with ipc.FileLock(self.lock_path):
            if self.closed.is_set() or service_pid(name):
                return False
            if name == 'speak':
                from voice_claude import pending
                with pending.lock():
                    pending.clear()
            try:
                with log_path.open('a', encoding='utf-8') as log:
                    log.write(f'起動中に終了しました (コード {self.processes[name].returncode})。1回だけ起動し直します。\n')
                    log.flush()
                    proc = subprocess.Popen(self._command(name), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                            env=dict(self.environments.get(name, os.environ), PYTHONUTF8='1'), **background_flags())
            except OSError:
                return False
            self.processes[name] = proc
            state = self.load()
            state['owned'][name] = {'pid': proc.pid, 'group': proc.pid, 'created': ipc.process_created(proc.pid)}
            ipc.atomic_json(self.path, state)
        return True

    def _monitor(self):
        deadline = time.monotonic() + 180
        pending = set(self.names) - set(self.failures)
        while pending and not self.closed.wait(0.1):
            for name in list(pending):
                if ready(name):
                    pending.remove(name)
                elif name in self.processes and self.processes[name].poll() is not None:
                    if name not in self.retried and self._retry(name):
                        continue
                    self.failures.append(name)
                    pending.remove(name)
            if time.monotonic() >= deadline:
                self.failures.extend(sorted(pending))
                break
        if not self.closed.is_set():
            message = ('音声入力を起動できませんでした。キーボードでは、そのまま話せます。' if 'mic' in self.failures
                       else '音声の準備ができました。')
            if 'speak' in self.names:
                with ipc.FileLock(self.lock_path):
                    state = self.load()
                    if not state.get('announced') and not self.closed.is_set():
                        try:
                            ipc.request({'op': 'speak', 'text': message, 'wait': True, 'owner': 'startup-notice'}, ipc.endpoint('speak'))
                            state['announced'] = True
                            ipc.atomic_json(self.path, state)
                        except (OSError, ValueError, KeyError):
                            pass

        def notice(text, seconds):
            try:
                from voice_claude.ear import socket_path
                from voice_claude.speak_socket import send_request
                send_request({'op': 'notice', 'text': text, 'seconds': seconds}, path=socket_path(), timeout=.3)
            except (OSError, ValueError):
                pass

        if 'speak' in self.names and 'speak' in self.failures and not self.closed.is_set():
            # 起動の時点で落ちた (例: luna の係が落ちた)。声では知らせられないので画面で知らせる
            notice(f'読み上げを起動できませんでした。声なしで動いています。ログ: {self.root / "clip_tts.log"}', 15)
        silent_since = None
        while not self.closed.wait(.2):
            if 'speak' not in self.names or 'speak' in self.failures:
                continue
            if ready('speak'):
                silent_since = None
                continue
            # 読み上げの最中に一瞬答えないことがあるので、5 秒続けて答えないときだけ止まったとみなす
            silent_since = silent_since or time.monotonic()
            if time.monotonic() - silent_since >= 5:
                self.failures.append('speak')
                notice(f'読み上げが止まりました。ログ: {self.root / "clip_tts.log"}', 10)

    def close(self):
        self.closed.set()
        if hasattr(self, 'monitor'):
            self.monitor.join(2)
        with ipc.FileLock(self.lock_path):
            state = self.load()
            state['users'] = [p for p in state['users'] if p != os.getpid() and ipc.pid_alive(p)]
            if self.args.keep:
                state['keep'] = True
            if not state['users'] and not state.get('keep'):
                self._stop_owned(state)
            ipc.atomic_json(self.path, state)
        if self.failures:
            labels = {'speak': '読み上げ', 'mic': '音声入力'}
            failed = sorted(set(self.failures))
            names = '・'.join(labels[name] for name in failed)
            logs = ' / '.join(str(self.root / ('clip_tts.log' if name == 'speak' else 'mic_stt.log')) for name in failed)
            print(f'音声の起動に失敗しました（{names}）。ログ: {logs}', file=sys.stderr, flush=True)
            from voice_claude.windows_policy import explain
            for name in failed:
                path = self.root / ('clip_tts.log' if name == 'speak' else 'mic_stt.log')
                if path.exists():
                    message = explain(path.read_text(encoding='utf-8', errors='replace')[-16384:])
                    if message:
                        print(message, file=sys.stderr, flush=True)

    def _stop_owned(self, state, legacy=False):
        for name, info in list(state['owned'].items()):
            pid = info['pid']
            if (not legacy and not ipc.same_process(info)) or not ipc.pid_alive(pid):
                state['owned'].pop(name)
                continue
            try:
                ipc.request({'op': 'quit'}, ipc.endpoint(name))
            except (OSError, ValueError, KeyError):
                pass
            deadline = time.monotonic() + 10
            while ipc.pid_alive(pid) and (legacy or ipc.same_process(info)) and time.monotonic() < deadline:
                if name in self.processes:
                    self.processes[name].poll()
                time.sleep(0.05)
            if ipc.pid_alive(pid) and (legacy or ipc.same_process(info)):
                force_stop(pid, info.get('group'))
            if name in self.processes:
                self.processes[name].wait(timeout=3)
            state['owned'].pop(name)


def choose_voice(args, usual, error):
    """VRAM を減らすときは、CPU で話せる声に替える。利用者が選んだ声が CPU で話せなければ、替えずに知らせる。"""
    save = args.low_vram or args.no_vram or args.cpu
    chosen = args.voice
    args.voice = chosen or usual
    if not save:
        return
    if voices.known(args.voice) and voices.resolve(args.voice)[0] not in voices.CPU_BACKENDS:
        if chosen:
            able = '、'.join(v[0] for v in voices.VOICES if v[1] in voices.CPU_BACKENDS)
            error(f'{chosen} は GPU が要る声なので、VRAM を減らす設定と一緒には使えません。\n使える声: {able}')
        args.voice = 'ami'
    args.cpu = True


def available_keys():
    reply = ready('mic')
    if reply and reply.get('keys'):
        return reply['keys']
    if os.name != 'nt':
        return 'Super+Z=話す・送る、Super+X=取消'
    from voice_claude.controls import Hotkeys
    try:
        keys = Hotkeys(lambda *_: None).start()
        try:
            return ' / '.join(keys.keys)
        finally:
            keys.close()
    except OSError:
        return '登録できません（使用中のキーを --key で変更）'


def gpu_guide(program):
    """GPU に合わせた起動の選び方。Claude 用と Codex 用のヘルプで同じ文を使う。"""
    rows = [('GPU に余裕がある', '', '声は calm（GPU）。合計 約3.2GB'),
            ('GPU が小さい（4GB など）', ' --voice ami', '声は ami（GPU）。合計 約2.9GB。軽くて速い'),
            ('GPU をほかの事に空けたい', ' --low-vram', '声は ami（CPU）。合計 約1.2GB。声ができるのは遅くなる'),
            ('GPU を使わない・無い', ' --no-vram', '声も聞き取りも CPU。合計 0。どちらも遅くなり、聞き間違いも増える')]
    lines = ['  ' + voices.pad(when, 28) + voices.pad(program + option, 26) + note for when, option, note in rows]
    return '\n'.join(['どれで起動するか（GPU に合わせて選ぶ。合計は音声入力も含む VRAM）:', *lines,
        '  --low-vram は速くするためのものではありません。ゲームやローカル LLM と GPU を分け合うときに使います。',
        '  6 秒ほどの声を作る時間の例（VRAM 4GB の GPU）: ami 0.8秒、luna 2.5秒、calm 6.7秒、--low-vram 11.4秒',
        '  「VRAM 0 なら」が × の声は、--low-vram・--no-vram と一緒には使えません。'])


def help_text():
    return f'''Claude Code と声で話し、返答を読み上げます。
使い方:
  claude-voice                   押して話す（既定）
  claude-voice --auto            押さずに話す
  claude-voice --voice sun       声を変更
  claude-voice --voice ami       小さい GPU 向き。軽くて速い
  claude-voice --low-vram        声を CPU で作り、GPU を空ける（声は遅くなる）
  claude-voice --local --low-vram   ローカル LLM と話す
  claude-voice --no-mic          読み上げだけ
話すキー: {available_keys()}
  もう一度押すと送信。自動会話ではマイクの停止／再開。
  確認の画面には声で答えられません。画面で操作してください。
ローカル LLM と話す（Claude の枠を使わない。料金 0円）:
  --local              手元のモデルにつないだ Claude Code と話す
  --local-model 名前   モデルを選ぶ（既定は起動役の標準）
  空いている VRAM をほとんど使うので、--low-vram と一緒がおすすめです。
{gpu_guide('claude-voice')}
オプション（以下以外は claude へ渡します）:
  --voice 声     下の「声の一覧」から選ぶ（既定 calm）
  --speed 倍率   話す速さ（既定 1.0、0.5〜2.0）
  --auto         自動会話（既定 無効）
  --detail       返答を詳しく読む。表とコードは飛ばす（既定 無効）
  --no-mic       マイクを使わない（既定 無効）
  --no-speak     読み上げない（既定 無効）
  --keep         終了後も音声を残す（既定 無効）
  --voice-line   末尾の「【声】」を読む（既定 無効）
  --voices       声の一覧だけを表示
  --setup        選んだ声と聞き取りの環境・モデルを確認なしで導入して終了
  --status       起動状態・使えるキー・ログを表示
  --stop         裏の音声を停止
  -h, --help     この説明を表示
声の一覧:
{voices.table()}
設定ファイル（任意）: {config_path()}
  voice, speed, auto, local, local_model, local_command, low_vram, no_vram, detail, no_mic, no_speak, keep, voice_line, models_dir を指定。
ログ: {ipc.runtime_dir() / 'clip_tts.log'}
      {ipc.runtime_dir() / 'mic_stt.log'}（前回分は .1）
claude 自体のヘルプは claude --help
'''


def codex_help_text():
    return f'''Codex CLI と声で話し、返答を読み上げます。
使い方:
  codex-voice                    押して話す
  claude-voice --codex            同じ起動方法
  codex-voice --auto              押さずに話す
  codex-voice --voice sun         声を変更
  codex-voice --voice ami         小さい GPU 向き。軽くて速い
  codex-voice --low-vram          声を CPU で作り、GPU を空ける（声は遅くなる）
  codex-voice resume --last       会話を再開
  codex-voice fork --last         会話を分岐
初回の Hooks need review では「2. Trust all and continue」を選んでください。
  後から許可する場合は /hooks を使います。通常の入力欄が安定すると声が届きます。
  Windows も画面を読めれば最初から声が届きます（実機未確認）。
  Windows で画面を読めない場合は、最初の一言をキーボードで送ってください。
  許可画面には声で答えられません。画面で操作してください。
話すキー: {available_keys()}
オプション（以下以外は codex へ渡します）:
  --voice 声 / --speed 倍率       声と速さ（0.5〜2.0）
  --low-vram / --no-vram          GPU を空ける／使わない（下の「どれで起動するか」）
  --auto / --detail               自動会話／返答を詳しく読む
  --no-mic / --no-speak           マイク／読み上げを使わない
  --keep / --status / --stop      音声を残す／状態／停止
  --voices / --help               声の一覧／この説明
  --local と --voice-line は使えません。
exec・review・login などの管理操作と --version は音声を起動しません。
読み上げの指示は -c developer_instructions で渡し、同名の利用者設定を上書きします。
{gpu_guide('codex-voice')}
声の一覧:
{voices.table()}
Codex 自体の説明は codex --help
'''


def confirm_speak(services):
    args = services.args
    # 準備の段階 (実行環境・モデル) で失敗が分かったときだけ止めて聞く。係の起動を待たない
    # (calm や luna は準備に 30〜40 秒かかるので、待つとその間 Claude の画面が開かない)。
    # 起動した後に係が落ちたときは、端末の 1 行目で知らせる (Services の見張り)。
    if not args.no_speak:
        if 'speak' in services.failures:
            reason = getattr(services, 'setup_errors', {}).get('speak', '実行環境・モデル・読み上げの係を確認してください')
            print(f'\n【読み上げを起動できません】{reason}\nclaude-voice --setup --voice {args.voice} で準備できます。\nログ: {services.root / "clip_tts.log"}', file=sys.stderr, flush=True)
            if sys.stdin.isatty() and input('声なしで続けますか [y/N] ').strip().lower() != 'y':
                return False
    return True


def main(argv=None):
    utf8()
    argv = sys.argv[1:] if argv is None else argv
    target = 'codex' if '--codex' in argv else 'claude'
    argv = [a for a in argv if a != '--codex']
    if any(a in ('--help', '-h') for a in argv):
        print(codex_help_text() if target == 'codex' else help_text(), end='')
        return 0
    parser = Parser(description='Claude Code と声で話す', allow_abbrev=False)
    parser.add_argument('--voice', default=None, help='読み上げの声（既定 calm。--low-vram では ami）')
    parser.add_argument('--local-model', default=None, help='ローカル LLM の名前（--local と一緒に使う）')
    parser.add_argument('--speed', type=float, default=1.0, help='話す速さ')
    for name in ('auto', 'local', 'low-vram', 'no-vram', 'cpu', 'detail', 'no-mic', 'no-speak', 'keep', 'voice-line', 'voices', 'status', 'stop', 'setup'):
        parser.add_argument('--' + name, action='store_true', help='音声の設定・管理')
    try:
        defaults = ipc.read_json(config_path())
    except FileNotFoundError:
        defaults = {}
    except (OSError, ValueError) as exc:
        parser.error('設定ファイルを読めません: ' + str(exc))
    allowed = {'voice', 'speed', 'auto', 'local', 'local_model', 'local_command', 'low_vram', 'no_vram', 'cpu', 'detail', 'no_mic', 'no_speak', 'keep', 'voice_line', 'models_dir', 'envs_dir'}
    if not isinstance(defaults, dict) or set(defaults) - allowed:
        parser.error('設定ファイルの項目を確認してください')
    if 'voice' in defaults and not isinstance(defaults['voice'], str):
        parser.error('voice は声の名前を文字列で指定してください')
    if any(not isinstance(defaults[k], bool) for k in allowed - {'voice', 'speed', 'local_model', 'local_command', 'models_dir', 'envs_dir'} if k in defaults):
        parser.error('音声の切り替えは true または false で指定してください')
    if 'models_dir' in defaults and not isinstance(defaults['models_dir'], str):
        parser.error('models_dir は保存先の文字列で指定してください')
    defaults.pop('models_dir', None)
    if 'envs_dir' in defaults and not isinstance(defaults['envs_dir'], str):
        parser.error('envs_dir は保存先の文字列で指定してください')
    defaults.pop('envs_dir', None)
    usual_voice = defaults.pop('voice', 'calm')
    agent = defaults.pop('local_command', None)
    parser.set_defaults(**defaults)
    args, remaining = parser.parse_known_args(argv)
    if remaining[:1] == ['--']:
        remaining = remaining[1:]
    if target == 'codex' and (args.local or args.local_model or args.voice_line):
        parser.error('Codex では --local・--local-model・--voice-line は使えません')
    if not isinstance(args.speed, (int, float)) or not 0.5 <= args.speed <= 2:
        parser.error('話す速さは 0.5〜2.0 を指定してください')
    if args.voices:
        print(f'声の一覧（{target}-voice --voice 名前）:\n' + voices.table())
        return 0
    choose_voice(args, usual_voice, parser.error)
    if not voices.known(args.voice):
        parser.error(f'知らない声です: {args.voice}\n声の一覧:\n{voices.table()}')
    services = Services(args)
    if args.setup:
        from voice_claude import runtimes
        from voice_claude.windows_policy import state
        policy = state()
        print('スマート アプリ コントロール: ' + policy, flush=True)
        if policy == 'オン':
            print('注意: PyTorch の部品が止められ、声が動かない場合があります。voice_claude\\Windows手順書.md の「スマート アプリ コントロール」の節を参照してください。', flush=True)
        services.names = ['speak', 'mic']
        runtimes.prepare(services, setup=True)
        prepare_assets(services)
        for service, label in [('mic', 'stt'), ('speak', args.voice)]:
            print(label + ': ' + ('失敗 (' + getattr(services, 'setup_errors', {}).get(service, '上の説明を参照') + ')' if service in services.failures else 'そろった'), flush=True)
        return 1 if services.failures else 0
    if args.status:
        from voice_claude import runtimes
        for name in runtimes.manifest():
            python = runtimes.find(name)
            print(f'{name}: ' + (f'ある ({python})' if python else f'作りかけ ({runtimes.directory(name)}.partial)' if runtimes.directory(name).with_name(runtimes.directory(name).name + '.partial').exists() else '無い'))
        from voice_claude.assets import Store
        store = Store()
        for model in store.manifest['models']:
            needed = store.missing(model)
            print(f'{model}: ' + (f'足りない (あと {needed / 1e9:.2f} GB)' if needed else 'そろっている'))
        for name, label in [('speak', '読み上げ'), ('mic', '音声入力')]:
            print(f'{label}: ' + ('準備完了' if ready(name) else '起動中' if service_pid(name) else '停止中'))
        print('話すキー: ' + available_keys())
        print('ログ: ' + str(ipc.runtime_dir() / 'clip_tts.log') + ' / ' + str(ipc.runtime_dir() / 'mic_stt.log'))
        return 0
    if args.stop:
        with ipc.FileLock(services.lock_path):
            state = services.load(legacy=True)
            # 明示的な停止は、手で起動した受け口にも正常終了を要求する。
            for name in ('speak', 'mic'):
                if name not in state['owned'] and service_pid(name):
                    state['owned'][name] = {'pid': service_pid(name)}
            services._stop_owned(state, legacy=True)
            state['keep'] = False
            ipc.atomic_json(services.path, state)
        return 0
    executable = codex_executable() if target == 'codex' else claude_executable()
    if not executable:
        print(f'{target} が見つかりません。実行パスを確認してください。', file=sys.stderr)
        return 127
    if not (codex_conversation(remaining) if target == 'codex' else conversation(remaining)):
        return subprocess.call([executable, *remaining])
    if args.detail and args.voice_line:
        parser.error('--detail と --voice-line は一緒に使えません')
    os.environ['CLAUDE_VOICE_DETAIL'] = '1' if args.detail else '0'
    args.local = args.local or bool(args.local_model)
    os.environ['CLAUDE_VOICE_LOCAL'] = '1' if args.local else '0'
    command = (codex_command(executable, remaining) if target == 'codex'
               else claude_command(executable, remaining, args.voice_line))
    if args.local:
        try:
            command = local_command(args, agent) + command[1:]
        except FileNotFoundError as exc:
            print(f'ローカル LLM の起動役が見つかりません: {exc}\n設定ファイルの local_command に場所を書いてください。', file=sys.stderr)
            return 127
    os.environ['CLAUDE_VOICE_LINE'] = '1' if args.voice_line else '0'
    os.environ['CLAUDE_VOICE_NO_SPEAK'] = '1' if args.no_speak else '0'
    os.environ['CLAUDE_VOICE_BRIDGE_PID'] = str(os.getpid())
    from voice_claude import runtimes
    runtimes.prepare(services)
    prepare_assets(services)
    services.start()
    try:
        if not confirm_speak(services):
            return 1
        if args.local:
            wait_services(services)
        if not args.no_mic:
            print('話す・送る／取消のキー: ' + available_keys(), flush=True)
        if os.name == 'nt':
            from voice_claude.win_bridge import bridge
        else:
            from voice_claude.pty_bridge import bridge
        if args.no_mic:
            return bridge(command, target=target, mic=False)
        return bridge(command, target=target) if target == 'codex' else bridge(command)
    finally:
        services.close()
        for name in (f'settings-{os.getpid()}.json', f'prompt-{os.getpid()}.txt'):
            (ipc.runtime_dir() / name).unlink(missing_ok=True)


if __name__ == '__main__':
    sys.exit(main())
