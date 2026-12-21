"""Codex の起動画面・許可画面・フックの信頼を確認する入力制限。"""
import os
from pathlib import Path
import time

try:
    from . import ipc, codex_watch
    from .input_gate import InputGate, hold_key, terminal_notice
    from .codex_screen import Screen, region, composer_empty, composer_holds, composer_typing, clipped, width
except ImportError:
    import ipc, codex_watch
    from input_gate import InputGate, hold_key, terminal_notice
    from codex_screen import Screen, region, composer_empty, composer_holds, composer_typing, clipped, width

NOTICE = 'Codex のフックがまだ許可されていません。初回は 2. Trust all and continue、後からなら /hooks で許可してください。'


def state_path(hold):
    return Path(str(hold) + '.codex.json')


def remove_marks(path, names=None):
    if path.exists():
        for item in path.iterdir():
            if names is None or item.name in names:
                item.unlink(missing_ok=True)
        if not list(path.iterdir()):
            path.rmdir()


def update(event):
    location = os.environ.get('CLAUDE_VOICE_HOLD')
    if not location:
        raise ValueError('入力制限の印の場所がありません')
    path = Path(location)
    name = event.get('hook_event_name')
    with ipc.FileLock(str(path) + '.lock'):
        if name in ('SessionStart', 'UserPromptSubmit'):
            ipc.atomic_json(state_path(path), {'trusted': True})
        if name == 'SessionStart':
            remove_marks(path, {'startup.json', 'untrusted.json'})
        elif name in ('Stop', 'UserPromptSubmit', 'Interrupt'):
            remove_marks(path)
        elif name == 'PermissionRequest':
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            ipc.atomic_json(path / (hold_key(event) + '.json'),
                            {'kind': 'permission', 'created': time.time_ns()})
        elif name == 'PostToolUse':
            remove_marks(path, {hold_key(event) + '.json'})


class CodexGate(InputGate):
    def __init__(self, hold, clock=time.monotonic, rows=24, cols=80, reader=None):
        super().__init__(hold)
        self.clock = clock
        self.first = None
        self.warned = False
        self.failed = False
        self.screen = Screen(rows, cols)
        self.reader = reader
        self.screen_available = reader is None
        self.visible = self.screen.lines()
        self.preview = codex_watch.Preview(hold)
        self.empty_since = None
        self.notice_text = None
        self.notice_until = None
        self.notice_pending = None

    def begin(self):
        super().begin()
        ipc.atomic_json(state_path(self.hold), {'trusted': False})

    def submitted(self):
        if self.first is None:
            self.first = self.clock()

    def observe(self):
        if self.reader is not None:
            try:
                lines = self.reader()
            except (OSError, AttributeError, ValueError):
                lines = None
            self.screen_available = lines is not None
            # 自分が重ねた通知を、子が描いた1行目として記録しない。
            if (lines and self.notice_text is not None and self.visible and
                    lines[0].rstrip() == self.notice_text.rstrip()):
                lines = [self.visible[0], *lines[1:]]
            self.visible = lines or []
            if lines:
                rows, cols = len(lines), max(sum(width(c) for c in line) for line in lines)
                if rows != self.screen.rows or cols != self.screen.cols:
                    self.screen.resize(rows, cols or 1)
        else:
            self.visible = self.screen.lines()
        if self.screen_available and self.screen.boundary and self.visible:
            self.preview.observe(self.visible)
        empty = self.screen_available and composer_empty(self.visible)
        now = self.clock()
        if empty:
            if self.empty_since is None:
                self.empty_since = now
            if now - self.empty_since >= 2:
                try:
                    with ipc.FileLock(str(self.hold) + '.lock'):
                        remove_marks(self.hold, {'startup.json'})
                except OSError:
                    self.failed = True
        else:
            self.empty_since = None

    def blocked(self):
        self.observe()
        try:
            state = ipc.read_json(state_path(self.hold))
            if not isinstance(state.get('trusted'), bool):
                return True
            if not state['trusted'] and self.first is not None and self.clock() - self.first >= 10:
                if not self.warned:
                    self.warned = True
                    self.notice(NOTICE)
                    if os.environ.get('CLAUDE_VOICE_NO_SPEAK') != '1':
                        try:
                            try:
                                from .speak_socket import send_request
                            except ImportError:
                                from speak_socket import send_request
                            send_request({'op': 'speak', 'text': NOTICE})
                        except Exception:
                            pass
                return True
            if self.reader is not None and not self.screen_available and not state['trusted']:
                return True
            return self.failed or super().blocked()
        except (OSError, ValueError, TypeError, AttributeError):
            return True

    def hold_reason(self):
        if self.blocked():
            return 'hold'
        if not self.screen_available:
            return None
        if composer_empty(self.visible):
            return None
        return 'typing' if composer_typing(self.visible) else 'hold'

    def voice_blocked(self):
        return self.hold_reason() is not None

    def ready_to_paste(self):
        if self.blocked():
            return False
        return (not self.screen_available or
                (self.screen.boundary and self.empty_since is not None and self.clock() - self.empty_since >= 0.3))

    def ready_to_enter(self, text):
        return not self.blocked() and (not self.screen_available or (self.screen.boundary and composer_holds(self.visible, text)))

    def count_enter(self, data):
        self.observe()
        area = region(self.visible)
        if (b'\r' in data or b'\n' in data) and composer_typing(self.visible) and area and not area[0][1:].lstrip().startswith('/'):
            self.submitted()

    def key(self, data, now, count=True):
        if terminal_notice(data):
            return
        if count:
            self.count_enter(data)
        if data in (b'p', b'P'):
            data = b'y'
        super().key(data, now)

    def output(self, data):
        self.screen.feed(data)
        self.observe()

    def resize(self, rows, cols):
        self.screen.resize(rows, cols)
        self.empty_since = None
        self.observe()

    def notice(self, text):
        self.notice_pending = ''.join(c for c in text if ord(c) >= 32 and not 127 <= ord(c) <= 159)

    def notice_bytes(self):
        """子のエスケープ列の切れ目でだけ、画面を流さず通知する。"""
        if not self.screen.boundary or (self.reader is not None and not self.screen_available):
            return b''
        now = self.clock()
        if self.notice_pending is not None:
            text = clipped(self.notice_pending, max(0, self.screen.cols-1))
            self.notice_pending = None
            self.notice_text = text
            self.notice_until = now + 6
            return ('\x1b7\x1b[1;1H\x1b[7m' + text + '\x1b[0m\x1b[K\x1b8').encode()
        if self.notice_until is not None and now >= self.notice_until:
            self.notice_until = None
            self.notice_text = None
            line = self.visible[0] if self.visible else ''
            if sum(width(c) for c in line) >= self.screen.cols:
                return ('\x1b7\x1b[1;1H\x1b[K' + line + '\x1b8').encode()
            return ('\x1b7\x1b[1;1H' + line + '\x1b[K\x1b8').encode()
        return b''
