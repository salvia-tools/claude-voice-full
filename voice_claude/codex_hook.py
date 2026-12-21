"""Codex のフック。標準出力を使わず、許可の判断には介入しない。"""
import json
import os
import sys

if __package__:
    from . import codex_gate, codex_watch, hook
    from .speak_socket import send_request
else:
    import codex_gate, codex_watch, hook
    from speak_socket import send_request


def event_request(event):
    hook.activate_prompt(event)
    return hook.owned(_event_request(event))


def _event_request(event):
    codex_gate.update(event)
    name = event.get('hook_event_name')
    if name in ('SessionStart', 'UserPromptSubmit'):
        codex_watch.select_transcript(event)
    elif name in ('Stop', 'Interrupt'):
        codex_watch.stop_preview(event)
    elif name == 'SessionEnd':
        codex_watch.end_session(event)
    if os.environ.get('CLAUDE_VOICE_NO_SPEAK') == '1':
        return None
    if name in ('UserPromptSubmit', 'Interrupt'):
        return {'op': 'stop'}
    if name == 'PermissionRequest':
        return {'op': 'speak', 'text': '確認待ちです。画面を見てください。'}
    return None


def main():
    try:
        request = event_request(json.loads(sys.stdin.buffer.read().decode('utf-8')))
        if request:
            send_request(request)
    except BaseException as exc:
        hook.log_failure(exc)
    return 0


if __name__ == '__main__':
    sys.exit(main())
