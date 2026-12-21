"""共通の認証付きローカル通信、実行時ファイル、プロセス照会。"""
import contextlib
import ctypes
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
import time

MAX_BYTES = 64 * 1024
IS_WINDOWS = os.name == 'nt'


def runtime_dir():
    if os.environ.get("CLAUDE_VOICE_RUNTIME"):
        return Path(os.environ["CLAUDE_VOICE_RUNTIME"])
    if IS_WINDOWS:
        return Path((os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData/Local')) / 'claude-voice'
    return Path(os.environ['XDG_RUNTIME_DIR']) if os.environ.get('XDG_RUNTIME_DIR') else Path.home() / '.local/state/claude-voice'


def endpoint(name):
    variables = {'speak': 'CLIP_TTS_SOCK', 'ear': 'CLAUDE_VOICE_EAR_SOCK'}
    return Path(os.environ.get(variables.get(name, ''), '') or runtime_dir() / (name + '.json'))


def pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if IS_WINDOWS:
        from ctypes import wintypes
        api = ctypes.windll.kernel32
        api.OpenProcess.restype = wintypes.HANDLE
        api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = api.OpenProcess(0x1000, False, pid)
        if not handle:
            return api.GetLastError() == 5
        try:
            code = wintypes.DWORD()
            return not api.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value == 259
        finally:
            api.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        # 終了済みで親の回収待ちのプロセスは数えない。
        try:
            if Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] == 'Z':
                return False
        except OSError:
            pass
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(value, out, ensure_ascii=False)
        for attempt in range(6):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.02)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def read_json(path):
    return json.loads(Path(path).read_bytes().decode('utf-8'))


class FileLock:
    def __init__(self, path, blocking=True):
        self.path, self.blocking, self.file = Path(path), blocking, None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = open(self.path, 'a+b')
        try:
            if IS_WINDOWS:
                import msvcrt
                self.file.seek(0)
                if not self.file.read(1):
                    self.file.write(b'0')
                    self.file.flush()
                while True:
                    try:
                        self.file.seek(0)
                        msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if not self.blocking:
                            raise
                        time.sleep(0.02)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB))
        except BaseException:
            self.file.close()
            raise
        return self

    def __exit__(self, *args):
        if IS_WINDOWS:
            import msvcrt
            self.file.seek(0)
            msvcrt.locking(self.file.fileno(), msvcrt.LK_UNLCK, 1)
        self.file.close()


class Instance:
    """モデルを読む前から終了まで所有する二重起動防止。"""
    def __init__(self, name):
        self.path = runtime_dir() / (name + '.pid')
        self.lock = FileLock(str(self.path) + '.lock', blocking=False)

    def __enter__(self):
        self.lock.__enter__()
        atomic_json(self.path, os.getpid())
        return self

    def __exit__(self, *args):
        self.path.unlink(missing_ok=True)
        self.lock.__exit__(*args)


def receive(conn):
    deadline = time.monotonic() + 1
    data = bytearray()
    while True:
        conn.settimeout(max(0.001, deadline - time.monotonic()))
        part = conn.recv(min(4096, MAX_BYTES + 1 - len(data)))
        if not part:
            break
        data.extend(part)
        if len(data) > MAX_BYTES or time.monotonic() >= deadline:
            raise ValueError('要求が上限を超えています')
    value = json.loads(data.decode('utf-8'))
    if not isinstance(value, dict):
        raise ValueError('要求は辞書で指定してください')
    return value


def request(value, path, timeout=1):
    info = read_json(path)
    if (not isinstance(info, dict) or not isinstance(info.get('pid'), int)
            or not isinstance(info.get('port'), int) or not 0 < info['port'] < 65536
            or not isinstance(info.get('token'), str) or not info['token']):
        raise ValueError('受け口の情報が壊れています')
    if not pid_alive(info['pid']):
        raise OSError('受け口の持ち主が終了しています')
    payload = json.dumps(dict(value, token=info['token']), ensure_ascii=False).encode('utf-8')
    if len(payload) > MAX_BYTES:
        raise ValueError('要求が上限を超えています')
    deadline = time.monotonic() + timeout
    with socket.create_connection(('127.0.0.1', info['port']), timeout=timeout) as conn:
        conn.sendall(payload)
        conn.shutdown(socket.SHUT_WR)
        reply = bytearray()
        while True:
            conn.settimeout(max(0.001, deadline - time.monotonic()))
            part = conn.recv(4096)
            if not part:
                break
            reply.extend(part)
            if len(reply) > MAX_BYTES:
                raise ValueError('応答が上限を超えています')
        return json.loads(reply.decode('utf-8'))


class Server:
    def __init__(self, handler, path):
        self.handler, self.path = handler, Path(path)
        self.token = secrets.token_hex(32)
        self.closed = threading.Event()
        self.listener = None
        self.lock = FileLock(str(self.path) + '.server.lock', blocking=False)

    def start(self):
        self.lock.__enter__()
        try:
            # 生きた持ち主の情報は、応答が遅くても上書きしない。
            if self.path.exists():
                try:
                    info = read_json(self.path)
                except (ValueError, UnicodeError):
                    info = {}
                if isinstance(info, dict) and pid_alive(info.get('pid')):
                    raise OSError('受け口が既に動いています')
            self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.listener.bind(('127.0.0.1', 0))
            self.listener.listen(16)
            self.listener.settimeout(0.2)
            atomic_json(self.path, {'port': self.listener.getsockname()[1], 'token': self.token, 'pid': os.getpid()})
            threading.Thread(target=self._accept, daemon=True).start()
            return self
        except BaseException:
            if self.listener:
                self.listener.close()
            self.lock.__exit__()
            raise

    def _accept(self):
        while not self.closed.is_set():
            try:
                conn, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._client, args=(conn,), daemon=True).start()

    def _client(self, conn):
        with conn:
            try:
                value = receive(conn)
                token = value.pop('token', None)
                if not isinstance(token, str) or not hmac.compare_digest(token.encode('utf-8'), self.token.encode('ascii')):
                    return
                reply = self.handler(value)
                if reply is not None:
                    conn.sendall(json.dumps(reply, ensure_ascii=False).encode('utf-8'))
            except (OSError, ValueError, UnicodeError, KeyError):
                pass

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        if self.listener:
            self.listener.close()
        try:
            if read_json(self.path).get('token') == self.token:
                self.path.unlink()
        except (OSError, ValueError):
            pass
        self.lock.__exit__()


def process_created(pid):
    """PID の再利用を見分けるための、OS の作成時刻。読めなければ所有しない。"""
    try:
        if not IS_WINDOWS:
            return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
        from ctypes import wintypes
        api = ctypes.windll.kernel32
        api.OpenProcess.restype = wintypes.HANDLE
        api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        api.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = api.OpenProcess(0x1000, False, pid)
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if api.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
        finally:
            api.CloseHandle(handle)
    except (OSError, ValueError, IndexError):
        return None


def same_process(info):
    return bool(info.get('created') and info['created'] == process_created(info['pid']))
