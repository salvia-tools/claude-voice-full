"""音声入力の受け口と、最後に操作した会話への切り替え。"""
import json
import os
from pathlib import Path
import queue
import socket
import threading

try:
    from . import ipc
    from .input_gate import InputGate, clean_text
except ImportError:
    import ipc
    from input_gate import InputGate, clean_text


def socket_path():
    return str(ipc.endpoint('ear'))


class Listener:
    """認証後の要求だけを疑似端末の選択ループへ渡す。"""
    def __init__(self):
        self.read, self.write = socket.socketpair()
        self.pending = queue.SimpleQueue()

    def fileno(self):
        return self.read.fileno()

    def accept(self):
        self.read.recv(1)
        return self.pending.get(), None

    def close(self):
        self.read.close()
        self.write.close()
        while not self.pending.empty():
            self.pending.get().close()


class EarSocket:
    def __init__(self):
        self.link = Path(socket_path()).absolute()
        self.path = self.link.with_name(f'{self.link.stem}-{os.getpid()}.json')
        self.listener = Listener()
        self.clients = {}
        self.server = ipc.Server(self._request, self.path)

    def _request(self, value):
        a, b = socket.socketpair()
        with a:
            a.settimeout(6)
            b.setblocking(False)
            self.listener.pending.put(b)
            a.sendall(json.dumps(value, ensure_ascii=False).encode('utf-8'))
            a.shutdown(socket.SHUT_WR)
            self.listener.write.sendall(b'1')
            return json.loads(a.recv(ipc.MAX_BYTES))

    def activate(self):
        with ipc.FileLock(str(self.link) + '.lock'):
            ipc.atomic_json(self.link, ipc.read_json(self.path))

    def start(self):
        with ipc.FileLock(str(self.link) + '.lock'):
            for path in self.link.parent.glob(self.link.stem + '-*.json'):
                try:
                    if not ipc.pid_alive(ipc.read_json(path).get('pid')):
                        path.unlink()
                except (OSError, ValueError):
                    continue
        self.server.start()
        self.activate()

    def close(self):
        for client in self.clients:
            client.close()
        self.listener.close()
        with ipc.FileLock(str(self.link) + '.lock'):
            try:
                if ipc.read_json(self.link).get('token') == self.server.token:
                    self.link.unlink()
                    # 終了した会話が選択中なら、残っている会話へ戻す。
                    for path in sorted(self.link.parent.glob(self.link.stem + '-*.json'), reverse=True):
                        info = ipc.read_json(path)
                        if path != self.path and ipc.pid_alive(info.get('pid')):
                            ipc.atomic_json(self.link, info)
                            break
            except FileNotFoundError:
                pass
        self.server.close()
