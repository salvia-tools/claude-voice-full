"""モデルに依存しない、読み上げ専用の認証付き受け口。"""

import errno
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import threading
import time

MAX_BYTES = 64 * 1024
MAX_WAITING = 2      # 鳴っている声のほかに待たせておく件数
MIN_SENTENCE = 12    # これより短い文は前後とつなげる (短すぎる文は声が不安定になる)
GROUP_LIMIT = 90     # 一度に合成する長さの目安。clip_tts の IRODORI_CHUNK (90) と同じ


def split_for_speech(text, limit=None):
    """文の終わりで、GROUP_LIMIT 字までまとめて分ける。

    一文ずつ合成すると、短い文ほど早口や詰まりが出て、文ごとに調子も変わる。普段の clip_tts は
    まとめて合成するので起きず、claude-voice だけブツブツ聞こえていた。"""
    parts, current = [], ""
    for piece in re.findall(r"[^。！？!?\n]*[。！？!?\n]+|[^。！？!?\n]+$", text):
        if current.strip() and len((current + piece).strip()) > (GROUP_LIMIT if limit is None else limit):
            parts.append(current.strip())
            current = ""
        current += piece
    if current.strip():
        # 最後に短い切れ端だけが残ったら、前とつなげる
        if parts and len(current.strip()) < MIN_SENTENCE:
            parts[-1] += current.rstrip()
        else:
            parts.append(current.strip())
    return parts


try:
    from . import ipc, pending
except ImportError:
    import ipc
    import pending


def pace(parts):
    """CPU で声を作るとき用。短い文の次が長い文だと、合成が間に合わず 1〜4 秒黙ってしまう。
    前の文の約2倍を超える文は読点で分け、前の声が鳴っている間に次ができるようにする。"""
    result, rest = [], list(parts)
    while rest:
        part = rest.pop(0)
        limit = int(len(result[-1]) * 2.2) if result else len(part)
        cuts = [m.end() for m in re.finditer("、", part) if 8 <= m.end() <= max(limit, 8) and len(part) - m.end() >= 8]
        if len(part) > limit and cuts:
            rest.insert(0, part[cuts[-1]:])
            part = part[:cuts[-1]]
        result.append(part)
    return result


def socket_path():
    return str(ipc.endpoint('speak'))


class RequestRejected(ValueError):
    """既存の例外処理を保ったまま、拒否の理由を呼び元へ渡す。"""

    def __init__(self, reply):
        super().__init__("受理されませんでした")
        self.reply = reply


def send_request(request, path=None, timeout=1.0):
    """既定は全体で1秒。耳への入力待ちだけ呼び元が延長する。"""
    started = time.monotonic()
    target = path or socket_path()
    try:
        response = ipc.request(request, target, timeout)
    except FileNotFoundError:
        if Path(target) != Path(socket_path()):
            raise
        # 公開と回収も同じロックを使う。公開済みなら通常送信へ戻す。
        with pending.lock(timeout=.4):
            if not Path(target).exists():
                pending.put(request)
                return
        response = ipc.request(request, target, max(.001, timeout - (time.monotonic() - started)))
    if response != {"ok": True}:
        raise RequestRejected(response)


class SpeakSocket:
    def __init__(self, synth_lock, synthesize, play, stop, path=None, busy=lambda: False, quit=lambda: None, group_limit=None, slow=False, accepted=lambda at: None):
        self.accepted = accepted
        self.slow = slow   # CPU で作る声か (pace を使う)
        # 一度に合成する長さ。None なら GROUP_LIMIT。SBV2 と Kitten は元から一文ずつ合成する作りなので、
        # 小さくすると声は変わらずに、話し始めだけが早くなる (Irodori は小さくすると詰まるので変えない)
        self.group_limit = group_limit
        self.path = path or socket_path()
        self.quit = quit
        self.synth_lock = synth_lock
        self.synthesize = synthesize
        self.play = play
        self.stop = stop
        self.busy = busy          # 再生中か。途中経過の声を、次の声で切らないために見る
        self.condition = threading.Condition()
        self.generation = 0
        self.owners = {}
        self.pending_generations = set()
        self.playing_owner = None
        self.queue = []
        self.closed = False
        self.listener = None
        self.identity = None

    def start(self):
        with pending.lock():
            with self.condition:
                self.server = ipc.Server(self._request, self.path).start()
                pending.drain(self._request)
        self.worker = threading.Thread(target=self._work, daemon=True)
        self.worker.start()
        return self

    def close(self):
        with self.condition:
            self.closed = True
            self.generation += 1
            self.queue.clear()
            self.stop()
            self.condition.notify_all()
        self.server.close()

    def _request(self, request):
        op = request.get('op')
        if op == 'ping':
            return {'ok': True}
        if op == 'quit':
            self.quit()
            return {'ok': True}
        if op not in ('speak', 'stop') or (op == 'speak' and not isinstance(request.get('text'), str)):
            return None
        with self.condition:
            if self.closed:
                return None
            if op == 'stop' or not request.get('wait'):
                owner = request.get('owner')
                if owner is None:
                    self.generation += 1
                    self.queue.clear()
                    self.stop()
                else:
                    self.owners[owner] = self.owners.get(owner, 0) + 1
                    self.queue[:] = [item for item in self.queue if item[0][1] != owner]
                    if self.playing_owner == owner:
                        self.stop()
            if op == 'speak' and request['text'].strip():
                owner = request.get('owner')
                generation = (self.generation, owner, self.owners.get(owner, 0))
                if '_pending_at' in request:
                    self.pending_generations.add(generation)
                self.queue.append((generation, request['text'], request.get('_pending_at', time.time())))
                matching = [i for i, item in enumerate(self.queue) if owner is None or item[0][1] == owner]
                for i in reversed(matching[:-MAX_WAITING]):
                    del self.queue[i]
            self.condition.notify_all()
        return {'ok': True}

    def _work(self):
        """待ち行列から1件ずつ、一文ごとに合成して鳴らす。鳴っている間に次の文を合成しておく。"""
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.queue)
                if self.closed:
                    return
                generation, text, accepted = self.queue.pop(0)
            if generation in self.pending_generations and time.time() - accepted > 120:
                continue
            self.accepted(accepted)
            parts = split_for_speech(text, self.group_limit)
            for sentence in pace(parts) if self.slow else parts:
                try:
                    with self.synth_lock:
                        if self._stale(generation):
                            break
                        wav = self.synthesize(sentence)
                    with self.condition:
                        while not self._stale(generation) and self.busy():
                            self.condition.wait(0.02)
                        # 確認と再生開始を、次の要求の受理に対して不可分にする。
                        if self._stale(generation):
                            break
                        if wav:
                            self.playing_owner = generation[1]
                            self.play(wav)
                except Exception:
                    # 合成・再生の失敗後も次の文や次の要求を続ける。
                    continue

    def _stale(self, generation):
        return (self.closed or (generation in self.pending_generations and isinstance(generation[1], int)
                                and not ipc.pid_alive(generation[1]))
                or generation[0] != self.generation
                or generation[2] != self.owners.get(generation[1], 0))
