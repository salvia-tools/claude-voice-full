"""端末キーとＯＳごとの共通操作。"""
import ctypes
from ctypes import wintypes
import os
import signal
import sys
import threading

from . import ipc


def ignore_early_keys(message):
    """準備が終わる前にキーが押されても落ちないようにする (Linux)。

    GNOME のキーはシグナルで届く。受け取る用意ができる前に届くと、何も記録せずに終了してしまう。
    PID ファイルを書く前 (= キーが届くようになる前) に呼ぶこと。実際の起動で発生。"""
    if os.name == 'nt':
        return
    told = EARLY_KEYS

    def wait(*_):
        print(message, flush=True)
        if not told:
            told.append(True)
            # 読み上げも準備中なら鳴らないだけ。シグナルの処理を待たせないよう別に送る。
            threading.Thread(target=_tell, args=(message,), daemon=True).start()
    for sig in (signal.SIGUSR1, signal.SIGUSR2):
        signal.signal(sig, wait)


# 準備中にキーが押されたか。準備ができたら知らせ直すために覚えておく。
EARLY_KEYS = []


def _tell(message, seconds=10):
    """声と、会話の窓の1行目の両方で知らせる。読み上げも準備中だと声は鳴らないので、窓の方が頼り
    (準備中に押して話した文は録音されず、使う人が気づけないことがあった)。"""
    for value, name in (({'op': 'speak', 'text': message}, 'speak'),
                        ({'op': 'notice', 'text': message, 'seconds': seconds}, 'ear')):
        try:
            ipc.request(value, ipc.endpoint(name), timeout=0.5)
        except (OSError, ValueError, KeyError):
            pass


def ready_after_early_keys():
    """準備中に押されていたら、準備ができたことを知らせる。"""
    if EARLY_KEYS:
        print('音声入力の準備ができました。もう一度キーを押して話してください。', flush=True)
        threading.Thread(target=_tell, args=('音声入力の準備ができました。もう一度キーを押して話してください。',),
                         daemon=True).start()


def parse_hotkey(text):
    parts = text.lower().split('+')
    mods = 0x4000
    names = {'alt': 1, 'ctrl': 2, 'shift': 4, 'win': 8, 'super': 8}
    for part in parts[:-1]:
        if part not in names:
            raise ValueError('キーの修飾を確認してください')
        mods |= names[part]
    if len(parts[-1]) != 1 or not parts[-1].isascii() or not parts[-1].isalnum():
        raise ValueError('キーは英字か数字１文字を指定してください')
    return mods, ord(parts[-1].upper())


class Hotkeys:
    def __init__(self, callback, key=None, cancel_key=None):
        self.callback = callback
        self.requested = [key, cancel_key]
        self.keys = []
        self.error = None
        self.ready = threading.Event()
        self.thread_id = None

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        if not self.ready.wait(3):
            raise OSError('キー登録が時間切れになりました')
        if self.error:
            raise self.error
        return self

    def _run(self):
        user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
        self.thread_id = kernel.GetCurrentThreadId()
        registered = []
        try:
            for index, (requested, letter) in enumerate(zip(self.requested, ('z', 'x')), 1):
                choices = [requested] if requested else ['win+' + letter, 'ctrl+alt+' + letter]
                for text in choices:
                    if user.RegisterHotKey(None, index, *parse_hotkey(text)):
                        registered.append(index)
                        self.keys.append(text)
                        break
                else:
                    raise OSError('話すキーを登録できません: ' + ' / '.join(choices))
            self.ready.set()
            message = wintypes.MSG()
            while user.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
                if message.message == 0x312:
                    self.callback('toggle' if message.wParam == 1 else 'cancel')
        except Exception as exc:
            self.error = exc
            self.ready.set()
        finally:
            for index in registered:
                user.UnregisterHotKey(None, index)

    def close(self):
        if self.thread_id:
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, 0x12, 0, 0)
            self.thread.join(2)


class Controls:
    def __init__(self, events, args):
        self.events, self.args = events, args
        self.saved, self.handlers, self.hotkeys = None, {}, None
        self.server = None

    def __enter__(self):
        try:
            if os.name == 'nt':
                self.hotkeys = Hotkeys(self.events.put, self.args.key, self.args.cancel_key).start()
                self.keys = ' / '.join(self.hotkeys.keys)
            else:
                for sig, action in ((signal.SIGUSR1, 'toggle'), (signal.SIGUSR2, 'cancel')):
                    self.handlers[sig] = signal.signal(sig, lambda s, f, a=action: self.events.put(a))
                self.keys = 'Super+Z / Super+X'
                if self.args.key or self.args.cancel_key:
                    print('Linux のキー変更: bin/claude_voice_hotkey.sh を参照し、GNOME のショートカットからシグナルを送ってください。', flush=True)
                if sys.stdin.isatty():
                    import termios
                    import tty
                    self.saved = termios.tcgetattr(sys.stdin.fileno())
                    tty.setcbreak(sys.stdin.fileno())
            signals = [signal.SIGINT, signal.SIGTERM]
            if os.name != 'nt':
                signals.append(signal.SIGHUP)
            for sig in signals:
                self.handlers[sig] = signal.signal(sig, lambda *_: self.events.put('quit'))
            self.server = ipc.Server(self._request, ipc.endpoint('mic')).start()
            print('話す・送る／取消のキー: ' + self.keys, flush=True)
            return self
        except BaseException:
            self.__exit__()
            raise

    def _request(self, value):
        if value.get('op') == 'quit':
            self.events.put('quit')
        if value.get('op') in ('quit', 'ping'):
            return {'ok': True, 'keys': self.keys}
        return None

    def poll(self):
        key = None
        if os.name == 'nt':
            import msvcrt
            if msvcrt.kbhit():
                key = msvcrt.getwch().lower()
        elif self.saved is not None:
            import select
            if select.select([sys.stdin], [], [], 0)[0]:
                key = os.read(sys.stdin.fileno(), 1).decode(errors='ignore').lower()
        if key in (' ', 'x', 'q'):
            self.events.put({' ': 'toggle', 'x': 'cancel', 'q': 'quit'}[key])

    def __exit__(self, *args):
        if self.server:
            self.server.close()
        if self.hotkeys:
            self.hotkeys.close()
        if self.saved is not None:
            import termios
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW, self.saved)
        for sig, handler in self.handlers.items():
            signal.signal(sig, handler)
