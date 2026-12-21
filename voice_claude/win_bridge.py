"""Windows の同じコンソールへ、貼り付けとして文字を届ける。"""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

try:
    from . import ipc
    from .input_gate import InputGate, clean_text
except ImportError:
    import ipc
    from input_gate import InputGate, clean_text


# Ｗｉｎ３２の構造体は、試験するＯＳのＣの型幅に依存させない。
WORD, DWORD, BOOL = ctypes.c_uint16, ctypes.c_uint32, ctypes.c_int32


class KeyEvent(ctypes.Structure):
    _fields_ = [('down', BOOL), ('repeat', WORD), ('vk', WORD), ('scan', WORD),
                ('char', ctypes.c_uint16), ('control', DWORD)]


class EventUnion(ctypes.Union):
    _fields_ = [('key', KeyEvent), ('padding', ctypes.c_byte * 16)]


class InputRecord(ctypes.Structure):
    _fields_ = [('kind', WORD), ('event', EventUnion)]


def key_records(text):
    raw = text.encode('utf-16-le', 'surrogatepass')
    records = []
    for index in range(0, len(raw), 2):
        unit = int.from_bytes(raw[index:index + 2], 'little')
        for down in (1, 0):
            record = InputRecord()
            record.kind = 1
            record.event.key = KeyEvent(down, 1, 13 if unit == 13 else 0, 0, unit, 0)
            records.append(record)
    return records


class Console:
    def __init__(self):
        self.api = ctypes.windll.kernel32
        self.api.CreateFileW.argtypes = [wintypes.LPCWSTR, DWORD, DWORD, ctypes.c_void_p, DWORD, DWORD, wintypes.HANDLE]
        self.api.CreateFileW.restype = wintypes.HANDLE
        self.api.WriteConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.POINTER(InputRecord), DWORD, ctypes.POINTER(DWORD)]
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.api.CreateFileW('CONIN$', 0xC0000000, 3, None, 3, 0, None)
        if self.handle in (None, ctypes.c_void_p(-1).value):
            raise OSError('コンソール入力を開けません')

    def write(self, text):
        records = key_records(text)
        while records:
            chunk = records[:256]
            count = DWORD()
            if not self.api.WriteConsoleInputW(self.handle, (InputRecord * len(chunk))(*chunk), len(chunk), ctypes.byref(count)) or not count.value:
                raise OSError('コンソール入力に失敗しました')
            del records[:count.value]

    def close(self):
        self.api.CloseHandle(self.handle)


class Coord(ctypes.Structure):
    _fields_ = [('x', ctypes.c_int16), ('y', ctypes.c_int16)]


class Rect(ctypes.Structure):
    _fields_ = [('left', ctypes.c_int16), ('top', ctypes.c_int16),
                ('right', ctypes.c_int16), ('bottom', ctypes.c_int16)]


class BufferInfo(ctypes.Structure):
    _fields_ = [('size', Coord), ('cursor', Coord), ('attributes', WORD),
                ('window', Rect), ('maximum', Coord)]


class CharInfo(ctypes.Structure):
    _fields_ = [('char', ctypes.c_uint16), ('attributes', WORD)]


class ConsoleScreen:
    """見えている窓だけを読む。読めない端末では従来のフックへ戻す。"""
    def __init__(self):
        self.api = ctypes.windll.kernel32
        self.api.CreateFileW.restype = wintypes.HANDLE
        self.api.CreateFileW.argtypes = [wintypes.LPCWSTR, DWORD, DWORD, ctypes.c_void_p, DWORD, DWORD, wintypes.HANDLE]
        self.api.GetConsoleScreenBufferInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(BufferInfo)]
        self.api.ReadConsoleOutputW.argtypes = [wintypes.HANDLE, ctypes.POINTER(CharInfo), Coord, Coord, ctypes.POINTER(Rect)]
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.api.CreateFileW('CONOUT$', 0x80000000, 3, None, 3, 0, None)
        if self.handle in (None, ctypes.c_void_p(-1).value):
            raise OSError('コンソール画面を開けません')

    def read(self):
        info = BufferInfo()
        if not self.api.GetConsoleScreenBufferInfo(self.handle, ctypes.byref(info)):
            raise OSError('コンソールの範囲を読めません')
        window = info.window
        cols = window.right-window.left+1
        rows = window.bottom-window.top+1
        if not (0 < cols <= 32767 and 0 < rows <= 32767):
            raise OSError('コンソールの範囲が不正です')
        lines = []
        for y in range(window.top, window.bottom+1):
            data = (CharInfo * cols)()
            rect = Rect(window.left, y, window.right, y)
            if not self.api.ReadConsoleOutputW(self.handle, data, Coord(cols, 1), Coord(0, 0), ctypes.byref(rect)):
                raise OSError('コンソールの行を読めません')
            raw = b''.join(int(cell.char or 32).to_bytes(2, 'little') for cell in data
                           if not cell.attributes & 0x0200)
            lines.append(raw.decode('utf-16-le', 'replace'))
        # 読み取り中に窓やカーソルが動いた結果を、安定した画面と扱わない。
        after = BufferInfo()
        if not self.api.GetConsoleScreenBufferInfo(self.handle, ctypes.byref(after)) or bytes(info) != bytes(after):
            raise OSError('読み取り中に画面が変わりました')
        return lines

    def close(self):
        self.api.CloseHandle(self.handle)


def deliver_codex(text, gate, console, idle, sleep, clock):
    deadline = clock() + 4
    while True:
        reason = gate.hold_reason()
        if reason:
            return {'ok': False, reason: True}
        age = idle()
        if (age is None or age >= 1.5) and gate.ready_to_paste():
            break
        if clock() >= deadline:
            return {'ok': False, 'timeout': True}
        sleep(0.02)
    if not gate.ready_to_paste():
        return {'ok': False, 'hold': True}
    console.write('\x1b[200~' + text + '\x1b[201~')
    sleep(0.15)
    end = clock() + 1.35
    while not gate.ready_to_enter(text):
        if gate.hold_reason() == 'hold' or clock() >= end:
            return {'ok': False, 'hold': True}
        sleep(0.02)
    age = idle()
    if age is not None and age < 0.15:
        return {'ok': False, 'typing': True}
    if not gate.ready_to_enter(text):
        return {'ok': False, 'hold': True}
    console.write('\r')
    gate.submitted()
    return {'ok': True}


def last_input():
    """判定できなければ不明を返す。端末設定は変更しない。"""
    class LastInput(ctypes.Structure):
        _fields_ = [('size', DWORD), ('tick', DWORD)]
    try:
        user, kernel = ctypes.windll.user32, ctypes.windll.kernel32
        user.GetForegroundWindow.restype = wintypes.HWND
        kernel.GetConsoleWindow.restype = wintypes.HWND
        foreground, console = user.GetForegroundWindow(), kernel.GetConsoleWindow()
        if not foreground or not console:
            return None
        # Windows Terminal の擬似コンソールは別ウィンドウなので判定不能。
        if foreground != console:
            return None
        info = LastInput(ctypes.sizeof(LastInput), 0)
        if not user.GetLastInputInfo(ctypes.byref(info)):
            return None
        return ((kernel.GetTickCount() - info.tick) & 0xffffffff) / 1000
    except (AttributeError, OSError):
        return None


def deliver(text, gate, console, idle=last_input, sleep=time.sleep, clock=time.monotonic):
    text = clean_text(text)
    if not text:
        return None
    if hasattr(gate, 'ready_to_paste'):
        return deliver_codex(text, gate, console, idle, sleep, clock)
    deadline = clock() + 4
    while True:
        if gate.blocked():
            return {'ok': False, 'hold': True}
        age = idle()
        if age is None or age >= 1.5:
            break
        if clock() >= deadline:
            return {'ok': False, 'timeout': True}
        sleep(0.02)
    if gate.blocked():
        return {'ok': False, 'hold': True}
    console.write('\x1b[200~' + text + '\x1b[201~')
    sleep(0.15)
    if gate.blocked():
        return {'ok': False, 'hold': True}
    age = idle()
    if age is not None and age < 0.15:
        return {'ok': False, 'typing': True}
    console.write('\r')
    if hasattr(gate, 'submitted'):
        gate.submitted()
    return {'ok': True}


def bridge(command, target='claude', mic=True):
    hold = ipc.runtime_dir() / f'claude-voice-hold-{os.getpid()}'
    env = dict(os.environ, CLAUDE_VOICE_HOLD=str(hold), PYTHONUTF8='1')
    gate, console, lock = InputGate(hold), Console(), threading.Lock()
    from voice_claude.indicator import ConsoleTitle
    indicator = ConsoleTitle(getattr(getattr(ctypes, 'windll', None), 'kernel32', None))
    screen = None
    stop = threading.Event()
    observer = None
    if target == 'codex':
        from .codex_gate import CodexGate
        try:
            screen = ConsoleScreen()
        except (OSError, AttributeError):
            pass
        gate = CodexGate(hold, reader=screen.read if screen else lambda: None)
    try:
        from .ear import EarSocket
    except ImportError:
        from ear import EarSocket
    # Ｗｉｎｄｏｗｓ側は認証済み要求を直接扱い、利用者のキーでは印を消さない。
    ear = EarSocket()
    def receive(value):
        if value.get('op') == 'identify':
            api = ctypes.windll.kernel32
            api.GetConsoleWindow.argtypes = []
            api.GetConsoleWindow.restype = ctypes.c_void_p
            return {'ok': True, 'hwnd': api.GetConsoleWindow()}
        if value.get('op') == 'probe':
            indicator.probe(value.get('marker', ''))
            return {'ok': True}
        if value.get('op') == 'notice':
            indicator.notice(value.get('text', ''), value.get('seconds', 5))
            return {'ok': True}
        if value.get('op') == 'recording':
            if mic:
                indicator.recording(value.get('state'))
            return {'ok': True}
        if value.get('op') == 'ping':
            return {'ok': True}
        if value.get('op') == 'hold':
            return {'ok': True, 'hold': gate.voice_blocked() if target == 'codex' else gate.blocked()}
        if value.get('op') == 'say' and isinstance(value.get('text'), str):
            with lock:
                reply = deliver(value['text'], gate, console)
                if reply and not reply.get('ok'):
                    message = ('確認待ちなので、今の言葉は届けていません。画面で答えてください。'
                               if reply.get('hold') else '文字を打っている途中だったので、今の言葉は届けていません。')
                    if target == 'codex':
                        gate.notice(f"「{clean_text(value['text'])}」 {message}")
                    else:
                        print(f"\n「{clean_text(value['text'])}」 {message}", flush=True)
                return reply
        return None
    ear.server.handler = receive
    old = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        gate.begin()
        ear.start()
        child = subprocess.Popen(command, env=env)
        # タイトルの探索期限はマイク無効時にも監視する。
        if indicator is not None:
            def observe():
                while not stop.wait(0.05):
                    indicator.tick()
                    if target != 'codex':
                        continue
                    with lock:
                        gate.blocked()
                        notice = gate.notice_bytes()
                        if notice:
                            sys.stdout.write(notice.decode('utf-8'))
                            sys.stdout.flush()
            observer = threading.Thread(target=observe, daemon=True)
            observer.start()
        while True:
            try:
                return child.wait()
            except KeyboardInterrupt:
                continue
    finally:
        stop.set()
        indicator.probe('')
        indicator.recording('end')
        if observer is not None:
            observer.join()
        if screen is not None:
            screen.close()
        signal.signal(signal.SIGINT, old)
        ear.close()
        console.close()
        if hold.exists():
            import shutil
            shutil.rmtree(hold)
        if target == 'codex':
            from .codex_watch import finish
            finish(hold)
