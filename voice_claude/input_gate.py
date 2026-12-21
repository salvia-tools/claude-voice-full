"""確認ごとの印と、両ＯＳで共通の音声入力の制限。"""
import hashlib
import json
import os
from pathlib import Path
import re
import time

try:
    from .ipc import FileLock, atomic_json
except ImportError:
    from ipc import FileLock, atomic_json


def hold_key(event):
    body = [event.get('tool_name', ''), event.get('tool_input', {})]
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def update_hold(event):
    location = os.environ.get('CLAUDE_VOICE_HOLD')
    if not location:
        return
    path = Path(location)
    name, tool = event.get('hook_event_name'), event.get('tool_name')
    create = name in ('PermissionRequest', 'Elicitation') or (
        name == 'PreToolUse' and tool in ('AskUserQuestion', 'ExitPlanMode')) or (
        name == 'Notification' and event.get('notification_type') == 'permission_prompt')
    with FileLock(str(path) + '.lock'):
        if create:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
            key = hold_key(event)
            target = path / (key + '.json')
            # 通知に道具の情報が無い場合は、既存の許可待ちを重複登録しない。
            if name == 'Notification' and 'tool_input' not in event:
                if any((v := json.loads(p.read_text(encoding='utf-8'))).get('kind') == 'permission'
                       and (not tool or v.get('tool') == tool) for p in path.iterdir()):
                    return
            if not target.exists():
                kind = 'question' if name == 'Elicitation' or tool in ('AskUserQuestion', 'ExitPlanMode') else 'permission'
                atomic_json(target, {'kind': kind, 'created': time.time_ns(), 'key': key, 'tool': tool})
        elif name == 'SessionStart':
            # 起動直後のフォルダの信頼確認などが終わり、会話が始まった
            (path / 'startup.json').unlink(missing_ok=True)
            if path.exists() and not list(path.iterdir()):
                path.rmdir()
        elif name in ('Stop', 'StopFailure', 'UserPromptSubmit', 'Interrupt'):
            if path.exists():
                for item in path.iterdir():
                    item.unlink()
                path.rmdir()
        elif name in ('PostToolUse', 'PostToolUseFailure', 'ElicitationResult'):
            if path.exists():
                (path / (hold_key(event) + '.json')).unlink(missing_ok=True)
                if not list(path.iterdir()):
                    path.rmdir()


def clean_text(text):
    return ''.join(' ' if c in '\r\n' else c for c in text
                   if c in '\t\r\n' or (ord(c) >= 32 and not 127 <= ord(c) <= 159)).strip()


def terminal_notice(data):
    """フォーカス、マウス、端末の応答だけなら利用者の入力に数えない。"""
    pattern = rb'(?:\x1b\[(?:[IO]|<\d+;\d+;\d+[mM]|[?=>]?[\d;]*[cRn])|\x1b\[M[\s\S]{3})+'
    return re.fullmatch(pattern, data) is not None


class InputGate:
    def __init__(self, hold):
        self.hold = Path(hold)
        self.last_key = float('-inf')

    def begin(self):
        """会話が始まる (SessionStart) まで届けない。信頼確認の画面を声で承諾させないため。"""
        with FileLock(str(self.hold) + '.lock'):
            self.hold.mkdir(parents=True, exist_ok=True, mode=0o700)
            atomic_json(self.hold / 'startup.json', {'kind': 'startup', 'created': time.time_ns()})

    def key(self, data, now):
        if terminal_notice(data):
            return
        self.last_key = now
        if data not in (b'\r', b'\n', b'\x1b', *[bytes([n]) for n in b'0123456789yYnN']):
            return
        try:
            with FileLock(str(self.hold) + '.lock'):
                items = [(json.loads(p.read_text(encoding='utf-8')), p) for p in self.hold.iterdir()]
                permissions = [(v['created'], p) for v, p in items if v['kind'] == 'permission']
                if permissions:
                    min(permissions)[1].unlink()
                if not list(self.hold.iterdir()):
                    self.hold.rmdir()
        except (OSError, ValueError, KeyError):
            pass

    def blocked(self):
        try:
            list(self.hold.iterdir())
            return True
        except FileNotFoundError:
            return False
        except OSError:
            return True

    def idle(self, now):
        return now - self.last_key >= 1.5
