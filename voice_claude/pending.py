"""読み上げの起動中だけ使う、短命な預かり箱。"""
import contextlib
import os
import time

try:
    from . import ipc
except ImportError:
    import ipc


@contextlib.contextmanager
def lock(timeout=None):
    root = ipc.runtime_dir()
    root.mkdir(parents=True, exist_ok=True)
    if os.name != 'nt':
        root.chmod(0o700)
    guard = ipc.FileLock(root / 'pending.lock', blocking=timeout is None)
    deadline = time.monotonic() + (timeout or 0)
    while True:
        try:
            guard.__enter__()
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.005)
    try:
        yield
    finally:
        guard.__exit__()


def path():
    return ipc.runtime_dir() / 'pending.json'


def clear():
    # 読み書きのハンドルを閉じてから削除する（Windows 対応）。
    path().unlink(missing_ok=True)


def service():
    try:
        info = ipc.read_json(ipc.runtime_dir() / 'services.json')['owned']['speak']
        return info if ipc.pid_alive(info['pid']) and ipc.same_process(info) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def items():
    try:
        data = ipc.read_json(path())
    except (OSError, ValueError):
        return []
    now = time.time()
    return [x for x in data if now - x['at'] <= 120 and
            (x['request'].get('owner') is None or ipc.pid_alive(x['request']['owner']))]


def put(request):
    if os.environ.get('CLAUDE_VOICE_NO_SPEAK') == '1':
        return
    current = service()
    if not current:
        clear()
        return
    data = [x for x in items() if x['service'] == current]
    owner = request.get('owner')
    op = request.get('op')
    if op not in ('stop', 'speak'):
        return
    if op == 'stop' or not request.get('wait'):
        data = [x for x in data if owner is not None and x['request'].get('owner') != owner]
    if op == 'speak' and isinstance(request.get('text'), str) and request['text'].strip():
        data.append({'at': time.time(), 'service': current, 'request': request})
        matching = [i for i, x in enumerate(data) if x['request'].get('owner') == owner]
        data = [x for i, x in enumerate(data) if i not in matching[:-2]]
    if data:
        ipc.atomic_json(path(), data)
    else:
        clear()


def drain(handler):
    current = service()
    data = items()
    clear()
    for item in data:
        if item['service'] == current:
            handler(dict(item['request'], _pending_at=item['at']))
