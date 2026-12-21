"""録音開始時の送り先を、差し替え可能な窓ＡＰＩで選ぶ。"""
import ctypes
import os
import queue
import secrets
import threading
import time
from pathlib import Path
try:
    from . import ipc
except ImportError:
    import ipc


class WindowsAPI:
    def __init__(self):
        from ctypes import wintypes as w
        self.api = ctypes.windll.user32
        self.api.GetForegroundWindow.argtypes = []
        self.api.GetForegroundWindow.restype = w.HWND
        self.api.GetAncestor.argtypes = [w.HWND, w.UINT]
        self.api.GetAncestor.restype = w.HWND
        self.api.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
        self.api.GetWindowTextW.restype = ctypes.c_int

    def foreground(self):
        return self.api.GetForegroundWindow()

    def root(self, hwnd):
        return self.api.GetAncestor(hwnd, 3)

    def title(self, hwnd):
        text = ctypes.create_unicode_buffer(32768)
        self.api.GetWindowTextW(hwnd, text, len(text))
        return text.value


def owner_path(pid):
    link = ipc.endpoint('ear')
    return link.with_name(f'{link.stem}-{pid}.json')


def snapshot():
    try:
        return owner_path(ipc.read_json(ipc.endpoint('ear'))['pid'])
    except (OSError, ValueError, KeyError):
        return owner_path(0)


def activate(path):
    link = ipc.endpoint('ear')
    with ipc.FileLock(str(link) + '.lock', blocking=False):
        info = ipc.read_json(path)
        if ipc.pid_alive(info.get('pid')):
            ipc.atomic_json(link, info)


def parallel(paths, value, timeout):
    results = queue.Queue()
    def ask(path):
        try:
            results.put((path, ipc.request(value(path), path, timeout)))
        except (OSError, ValueError):
            pass
    for path in paths:
        threading.Thread(target=ask, args=(path,), daemon=True).start()
    deadline = time.monotonic() + timeout
    found = []
    while len(found) < len(paths):
        try:
            found.append(results.get(timeout=max(0, deadline - time.monotonic())))
        except queue.Empty:
            break
    return found


def select(api=None, fallback=None, foreground=None):
    fallback = snapshot() if fallback is None else fallback
    if api is None and os.name != 'nt':
        return fallback
    api = api or WindowsAPI()
    paths = []
    link = ipc.endpoint('ear')
    for path in link.parent.glob(link.stem + '-*.json'):
        try:
            if ipc.pid_alive(ipc.read_json(path).get('pid')):
                paths.append(path)
        except (OSError, ValueError):
            pass
    chosen = paths[0] if len(paths) == 1 else None
    if chosen is None and paths:
        hwnd = api.foreground() if foreground is None else foreground
        matches = []
        replies = parallel(paths, lambda p: {'op': 'identify'}, .10)
        for path, reply in replies:
            other = reply.get('hwnd')
            if hwnd and other and (other == hwnd or api.root(other) == hwnd or (api.root(other) and api.root(other) == api.root(hwnd))):
                matches.append(path)
        # 返事の無い橋が同じウィンドウの別タブかもしれないので、全員の返事がそろったときだけ決める。
        if len(matches) == 1 and len(replies) == len(paths):
            chosen = matches[0]
        else:
            markers = {p: '声窓' + secrets.token_hex(16) for p in paths}
            try:
                parallel(paths, lambda p: {'op': 'probe', 'marker': markers[p]}, .06)
                deadline = time.monotonic() + .24
                while time.monotonic() < deadline:
                    title = api.title(hwnd)
                    matches = [p for p in paths if markers[p] in title]
                    if len(matches) == 1:
                        chosen = matches[0]
                        break
                    time.sleep(.01)
            finally:
                parallel(paths, lambda p: {'op': 'probe', 'marker': ''}, .04)
    if chosen is not None:
        try:
            activate(chosen)
        except (OSError, ValueError):
            pass
    return chosen or fallback


class Selection:
    """音声の取り込みを待たせずに選択を開始する。"""
    def __init__(self):
        self.path = snapshot()
        self.lock = threading.Lock()
        self.fixed = False
        self.done = threading.Event()
        if os.name != 'nt':
            self.done.set()
            return
        try:
            api = WindowsAPI()
            hwnd = api.foreground()
        except (OSError, AttributeError):
            self.done.set()
            return
        def run():
            try:
                path = select(api, self.path, hwnd)
                with self.lock:
                    if not self.fixed:
                        self.path = path
            finally:
                self.done.set()
        threading.Thread(target=run, daemon=True).start()

    def result(self):
        # 一度答えた送り先は変えない (印と文字が別の窓へ分かれないように)。
        self.done.wait(.6)
        with self.lock:
            self.fixed = True
            return self.path
