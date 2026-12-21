"""Codex の画面で確定した冒頭を先に読み、会話記録で残りを補う。"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

if __package__:
    from . import ipc, hook, codex_screen
    from .speak_socket import send_request
else:
    import ipc, hook, codex_screen
    from speak_socket import send_request


def control_path(hold):
    return Path(str(hold) + '.watch.json')


def finish(hold):
    path = control_path(hold)
    with ipc.FileLock(str(path) + '.lock'):
        try:
            state = ipc.read_json(path)
            state['ended'] = True
            ipc.atomic_json(path, state)
        except FileNotFoundError:
            state = {}
        active = ipc.pid_alive(state.get('pid'))
    if not active:
        cleanup(hold)


def cleanup(hold):
    """終了した監視の状態だけを消す。実行中の監視のロックは残す。"""
    path = control_path(hold)
    with ipc.FileLock(str(path) + '.lock'):
        try:
            if ipc.pid_alive(ipc.read_json(path).get('pid')):
                return
        except FileNotFoundError:
            pass
        path.unlink(missing_ok=True)
        Path(str(hold) + '.codex.json').unlink(missing_ok=True)
    for suffix in ('.watch.json.lock', '.codex.json.lock', '.lock'):
        Path(str(hold) + suffix).unlink(missing_ok=True)


def select_transcript(event):
    """切替時点の末尾をフック内で確定し、監視起動の遅れで新しい返答を落とさない。"""
    hold = os.environ.get('CLAUDE_VOICE_HOLD')
    transcript = event.get('transcript_path')
    if not hold or not transcript:
        return
    path = control_path(hold)
    with ipc.FileLock(str(path) + '.lock'):
        try:
            state = ipc.read_json(path)
        except FileNotFoundError:
            state = {}
        if state.get('transcript') != transcript or state.get('ended'):
            try:
                with open(transcript, 'rb') as stream:
                    stream.seek(0, os.SEEK_END)
                    offset = stream.tell()
                    discard = False
                    if offset:
                        stream.seek(-1, os.SEEK_END)
                        discard = stream.read(1) != b'\n'
            except FileNotFoundError:
                offset, discard = 0, False
            state.update(transcript=transcript, offset=offset, discard=discard,
                         generation=time.time_ns(), ended=False)
        state['session'] = event.get('session_id')
        state['turn'] = event.get('turn_id', state.get('turn', ''))
        state['preview_id'] = (time.time_ns() if event.get('hook_event_name') == 'UserPromptSubmit'
                               else None)
        state.pop('preview', None)
        state['streaming'] = bool(state['preview_id'])
        state['owner'] = int(os.environ['CLAUDE_VOICE_BRIDGE_PID'])
        if os.environ.get('CLAUDE_VOICE_NO_WATCH') or os.environ.get('CLAUDE_VOICE_NO_SPEAK') == '1':
            ipc.atomic_json(path, state)
            return
        # このロック中に起動番号を保存するので、同時の二つのフックでも一つだけ。
        if not ipc.pid_alive(state.get('pid')):
            flags = {'creationflags': 0x08000200} if os.name == 'nt' else {'start_new_session': True}
            child = subprocess.Popen([sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), str(path)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, **flags)
            state['pid'] = child.pid
        ipc.atomic_json(path, state)


def end_session(event):
    hold = os.environ.get('CLAUDE_VOICE_HOLD')
    if not hold:
        return
    path = control_path(hold)
    with ipc.FileLock(str(path) + '.lock'):
        try:
            state = ipc.read_json(path)
        except FileNotFoundError:
            return
        if state.get('session') == event.get('session_id'):
            state['ended'] = True
            ipc.atomic_json(path, state)


def stop_preview(event):
    hold = os.environ.get('CLAUDE_VOICE_HOLD')
    if not hold:
        return
    path = control_path(hold)
    with ipc.FileLock(str(path) + '.lock'):
        try:
            state = ipc.read_json(path)
        except FileNotFoundError:
            return
        if (state.get('session') == event.get('session_id') and
                (not event.get('turn_id') or state.get('turn') == event['turn_id'])):
            state['streaming'] = False
            state.pop('preview', None)
            ipc.atomic_json(path, state)


class Preview:
    """橋から監視役へ冒頭だけを渡す。音声処理で端末の入出力を止めない。"""
    def __init__(self, hold):
        self.path = control_path(hold)
        self.prefix = ''
        self.token = None
        self.offered = ''

    def observe(self, lines):
        if os.environ.get('CLAUDE_VOICE_NO_SPEAK') == '1':
            return
        found = codex_screen.streaming_opening(lines)
        if not found:
            self.prefix = ''
            return
        head, ready = found
        try:
            if not self.prefix or not head.startswith(self.prefix):
                # 必ず同じ入力の中で、空行が付く前から見えていた文に限る。
                if ready:
                    self.prefix = ''
                    return
                state = ipc.read_json(self.path)
                self.token = state.get('preview_id') if state.get('streaming') else None
                self.prefix, self.offered = head, ''
                return
            if not ready:
                self.prefix = head
                return
            if (head == self.offered or not self.token or not 10 <= len(head) <= 200
                    or head[-1] not in '。！？!?' or not hook.is_japanese(head)
                    or hook.clean_markdown(head) != head):
                return
            with ipc.FileLock(str(self.path) + '.lock', blocking=False):
                state = ipc.read_json(self.path)
                if (state.get('streaming') and state.get('preview_id') == self.token
                        and not state.get('ended') and state.get('preview') != head):
                    state['preview'] = head
                    ipc.atomic_json(self.path, state)
                self.offered = head
        except (OSError, ValueError):
            # フックがない、または監視役が切替中なら会話記録に任せる。
            return


def message(line):
    try:
        entry = json.loads(line)
        payload = entry.get('payload', {})
        if (entry.get('type') != 'response_item' or payload.get('type') != 'message'
                or payload.get('role') != 'assistant'
                or payload.get('phase') not in ('commentary', 'final_answer')):
            return None
        text = '\n'.join(b['text'] for b in payload.get('content', [])
                         if isinstance(b, dict) and b.get('type') == 'output_text' and isinstance(b.get('text'), str))
        return payload.get('id') or entry.get('id'), payload['phase'], text
    except (ValueError, TypeError, AttributeError):
        return None


def speech(phase, text, spoken=''):
    cleaned = hook.without_code(text)
    head = hook.opening(cleaned, question=False) if spoken else ''
    matched = spoken and codex_screen.compact(head) == codex_screen.compact(spoken)
    if phase == 'final_answer' and os.environ.get('CLAUDE_VOICE_DETAIL') == '1':
        return hook.speak(hook.details(text, head if matched else ''))
    opening = hook.opening(cleaned, question=phase == 'final_answer')
    return hook.speak(opening[len(head):].lstrip(' 。') if matched else opening)


class Tail:
    def __init__(self):
        self.generation = None
        self.offset = 0
        self.rest = b''
        self.discard = False
        self.seen = set()
        self.preview_id = None
        self.spoken = ''
        self.completed = False
        self.announced = set()

    def preview(self, state):
        head = state.get('preview')
        if (head and state.get('streaming') and not self.completed and not self.spoken
                and codex_screen.compact(head) not in self.announced):
            return hook.speak(head)

    def read(self, state):
        if self.generation != state['generation'] or self.preview_id != state.get('preview_id'):
            self.preview_id = state.get('preview_id')
            self.spoken = ''
            self.completed = False
            self.announced.clear()
        if self.generation != state['generation']:
            self.generation = state['generation']
            self.offset = state['offset']
            self.discard = state.get('discard', False)
            self.rest = b''
            self.seen.clear()
        try:
            with open(state['transcript'], 'rb') as stream:
                stream.seek(self.offset)
                data = stream.read()
                self.offset = stream.tell()
        except FileNotFoundError:
            return []
        *lines, self.rest = (self.rest + data).split(b'\n')
        requests = []
        for line in lines:
            if self.discard:
                self.discard = False
                continue
            item = message(line)
            if item is None:
                continue
            identity, phase, text = item
            key = (state.get('turn'), identity or hashlib.sha256((phase + text).encode()).hexdigest())
            if key in self.seen:
                continue
            self.seen.add(key)
            if phase == 'final_answer':
                self.completed = True
            request = speech(phase, text, self.spoken)
            if request and request['text']:
                self.announced.add(codex_screen.compact(request['text']))
                requests.append(request)
        return requests


def main(path, poll=0.1):
    tail = Tail()
    while True:
        # 終了を決める瞬間も選択フックと同じロックを取る。
        # /new が終了と重なっても、終了予定の監視を再利用させない。
        with ipc.FileLock(str(path) + '.lock'):
            state = ipc.read_json(path)
            if not ipc.pid_alive(state['owner']) or state.get('ended'):
                state['pid'] = None
                ipc.atomic_json(path, state)
                ended = True
            else:
                ended = False
        if ended:
            cleanup(Path(str(path)[:-len('.watch.json')]))
            return
        requests = tail.read(state)
        early = tail.preview(state)
        if early:
            # 接続失敗時も短い間隔で再送し続けず、確定した記録で再試行する。
            tail.announced.add(codex_screen.compact(state['preview']))
            requests.append(early)
        for request in requests:
            latest = ipc.read_json(path)
            if (latest.get('ended') or latest['generation'] != state['generation']
                    or latest.get('preview_id') != state.get('preview_id')):
                break
            if request is early and not latest.get('streaming'):
                break
            try:
                send_request(hook.owned(request))
                if request is early:
                    tail.spoken = state['preview']
            except Exception as exc:
                hook.log_failure(exc)
        time.sleep(poll)


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except BaseException as exc:
        hook.log_failure(exc)
