"""録音状態の表示。子の画面とタイトルは表示とは別に保持する。"""
import time
import threading
from .codex_screen import clipped


class Indicator:
    def __init__(self, screen, clock=time.monotonic):
        self.screen, self.clock = screen, clock
        self.state = 'end'
        self.updated = 0
        self.title = ''
        self.last = (None, '')
        self.dirty = False
        self.keys = 'Super+Z=話す・送る、Super+X=取消'

    def notice(self, text, seconds=5):
        self.notice_text = ''.join(c for c in str(text) if ord(c) >= 32 and not 127 <= ord(c) <= 159)
        self.notice_until = self.clock() + min(10, max(0, float(seconds)))

    def recording(self, state):
        if state not in ('start', 'busy', 'end'):
            return
        self.state, self.updated = state, self.clock()
        self.dirty = True

    def render(self, notice=None):
        if not self.screen.boundary:
            return b''
        now = self.clock()
        if now < getattr(self, "notice_until", 0):
            notice = self.notice_text
        if self.state != 'end' and now - self.updated >= 30:
            self.recording('end')
        if self.state == 'end' and notice is None and self.last[0] is None:
            self.dirty = False
            return b''
        dot = '●' if int((now - self.updated) / .5) % 2 == 0 else ' '
        text = None
        if self.state == 'start':
            import re
            names = re.findall(r'(?:[A-Za-z]+\+)+[A-Za-z0-9]+', self.keys)
            talk, cancel = (names + ['Super+Z', 'Super+X'])[:2]
            text = f'{dot} 録音中  話し終えたら {talk} で送る / {cancel} で取消'
        elif self.state == 'busy':
            text = '… 文字にしています'
        if notice is not None:
            text = notice
        title = ('● 録音中 ' if self.state == 'start' else '') + self.screen.title
        current = (text, title)
        if current == self.last and not self.dirty:
            return b''
        self.last, self.dirty = current, False
        line = clipped(text if text is not None else self.screen.lines()[0], self.screen.cols - 1)
        return ('\x1b7\x1b[1;1H' + ('\x1b[7m' if text is not None else '') + line +
                '\x1b[0m\x1b[K\x1b8\x1b]2;' + title + '\x07').encode()


class ConsoleTitle:
    """コンソールＡＰＩは試験用の代役に差し替えられる。"""
    def __init__(self, api, clock=time.monotonic):
        self.api, self.clock = api, clock
        self.state, self.saved, self.last = 'end', None, None
        self.updated = 0
        self.marker = ""
        self.probe_until = 0
        self.lock = threading.RLock()

    def notice(self, text, seconds=5):
        self.notice_text = ''.join(c for c in str(text) if ord(c) >= 32 and not 127 <= ord(c) <= 159)
        self.notice_until = self.clock() + min(10, max(0, float(seconds)))

    def recording(self, state):
        if state not in ('start', 'busy', 'end'):
            return
        self.state, self.updated = state, self.clock()
        self.tick()

    def probe(self, marker):
        with self.lock:
            self.marker = str(marker)
            self.probe_until = self.clock() + .4 if marker else 0
            self.tick()

    def tick(self):
        with self.lock:
            self._tick()

    def _tick(self):
        import ctypes
        try:
            if self.clock() - self.updated >= 30:
                self.state = 'end'
            probing = self.clock() < self.probe_until
            if probing or self.state == 'start' or self.clock() < getattr(self, 'notice_until', 0):
                if self.saved is None:
                    buffer = ctypes.create_unicode_buffer(32768)
                    self.api.GetConsoleTitleW(buffer, len(buffer))
                    self.saved = buffer.value
                dot = '●' if int((self.clock() - self.updated) / .5) % 2 == 0 else ' '
                title = (self.notice_text if self.clock() < getattr(self, 'notice_until', 0) else (dot + ' 録音中 ' if self.state == 'start' else '')) + self.saved
                if probing:
                    title = self.marker + title
            elif self.saved is not None:
                title = self.saved
                self.saved = None
            else:
                return
            if title != self.last or probing or self.saved is not None:
                self.api.SetConsoleTitleW(title)
                self.last = title
        except Exception:
            pass
