"""端末と音声入力を、同じ疑似端末の子プロセスへ届ける。"""

import collections
import contextlib
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import signal
import socket
import stat
import struct
import sys
import termios
import time
import tty

MAX_BYTES = 64 * 1024


if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude.ear import EarSocket, socket_path, InputGate, clean_text
from voice_claude.ipc import runtime_dir
from voice_claude.input_gate import terminal_notice


def write_pending(fd, pending):
    """部分書き込みと、次の書き込み可能通知までの待ちを扱う。"""
    try:
        count = os.write(fd, pending)
        del pending[:count]
    except (BlockingIOError, InterruptedError):
        pass


def write_voice(fd, pending, gate):
    """貼り付けでも Enter でも、実際の書き込み直前に印を見る。"""
    if gate.blocked():
        return False
    write_pending(fd, pending)
    return True


def bridge(command, target='claude', mic=True):
    if not (os.isatty(0) and os.isatty(1)):
        import subprocess
        return subprocess.call(command)
    saved = termios.tcgetattr(0)
    handlers = {}
    ear = EarSocket()
    pid = master = None
    output = bytearray()
    keys = bytearray()
    jobs = collections.deque()
    current = None
    replies = {}
    utterances = {}
    status = None
    eof = False
    old_stdout_flags = fcntl.fcntl(1, fcntl.F_GETFL)
    hold = runtime_dir() / f'claude-voice-hold-{os.getpid()}'
    gate = InputGate(hold)
    if target == 'codex':
        from voice_claude.codex_gate import CodexGate
        gate = CodexGate(hold)

    from voice_claude.codex_screen import Screen
    from voice_claude.indicator import Indicator
    screen = gate.screen if target == 'codex' else Screen(24, 80)
    indicator = Indicator(screen)

    def reject(client, reason):
        replies[client] = bytearray(json.dumps({'ok': False, reason: True}).encode('utf-8'))
        text = utterances.pop(client, '')
        if text:
            message = ('確認待ちなので、今の言葉は届けていません。画面で答えてください。'
                       if reason == 'hold' else '文字を打っている途中だったので、今の言葉は届けていません。')
            if target == 'codex':
                gate.notice(f'「{text}」 {message}')
            else:
                output.extend(f'\r\n「{text}」 {message}\r\n'.encode('utf-8'))

    def resize(*_):
        if master is not None:
            size = fcntl.ioctl(0, termios.TIOCGWINSZ, struct.pack('HHHH', 0, 0, 0, 0))
            fcntl.ioctl(master, termios.TIOCSWINSZ, size)
            rows, cols, _, _ = struct.unpack('HHHH', size)
            screen.resize(rows or 24, cols or 80)
            indicator.dirty = True
            if target == 'codex':
                gate.resize(rows or 24, cols or 80)

    def terminate(signum, _):
        raise SystemExit(128 + signum)

    try:
        if hold.is_dir():
            import shutil
            shutil.rmtree(hold)
        else:
            hold.unlink(missing_ok=True)
        # ハンドラは端末設定を変更する前に用意する。
        for sig in (signal.SIGTERM, signal.SIGHUP):
            handlers[sig] = signal.signal(sig, terminate)
        gate.begin()
        ear.start()
        pid, master = pty.fork()
        if pid == 0:
            os.environ['CLAUDE_VOICE_HOLD'] = str(hold)
            for sig in (signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, signal.SIG_DFL)
            try:
                os.execvp(command[0], command)
            except OSError as exc:
                os.write(2, f"起動できません: {exc}\n".encode())
                os._exit(127)
        handlers[signal.SIGWINCH] = signal.signal(signal.SIGWINCH, resize)
        handlers[signal.SIGINT] = signal.signal(signal.SIGINT, lambda *_: keys.extend(b'\x03'))
        resize()
        tty.setraw(0)
        os.set_blocking(master, False)
        os.set_blocking(1, False)
        while True:
            now = time.monotonic()
            if target == 'codex':
                gate.blocked()  # 入力が来なくても、未信頼の期限を調べる。
                if gate.notice_pending is not None:
                    indicator.recording('end')
                notice = gate.notice_bytes()
                if notice:
                    output.extend(notice)
                    indicator.last = (gate.notice_text, screen.title)
            try:
                if mic:
                    output.extend(indicator.render(gate.notice_text if target == 'codex' else None))
            except Exception:
                pass
            if status is None:
                waited, value = os.waitpid(pid, os.WNOHANG)
                if waited:
                    status = value
            if status is not None and eof and not output:
                return os.waitstatus_to_exitcode(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)
            # 応答は入力完了後。橋の4秒上限を、送信側の6秒より短くする。
            for job in list(jobs):
                reason = gate.hold_reason() if target == 'codex' else ('hold' if gate.blocked() else None)
                if reason or now >= job[2]:
                    reject(job[1], reason or 'timeout')
                    jobs.remove(job)
            if target == 'codex' and current and not current[4]:
                reason = gate.hold_reason()
                if reason:
                    reject(current[1], reason)
                    current = None
            if current and (gate.blocked() or now >= current[3]):
                reject(current[1], 'hold' if gate.blocked() else 'timeout')
                current = None
            if current is None and jobs and not keys and gate.idle(now) and (target != 'codex' or gate.ready_to_paste()):
                payload, client, deadline = jobs.popleft()
                current = [bytearray(b'\x1b[200~' + payload + b'\x1b[201~'), client, None, deadline, False, payload.decode('utf-8')]
            if current and not current[0]:
                if current[2] is None:
                    current[2] = now + 0.15
                elif now >= current[2]:
                    if target != 'codex' or gate.ready_to_enter(current[5]):
                        current[0].extend(b'\r')
                        current[2] = -1
                    elif gate.hold_reason() == 'hold' or now >= current[2] + 1.35:
                        reject(current[1], 'hold')
                        current = None
            readers = [ear.listener, *ear.clients]
            if not eof:
                readers.extend([0, master])
            writers = ([1] if output else []) + list(replies)
            if not eof and ((keys and current is None) or (current and current[0])):
                writers.append(master)
            ready, writable, _ = select.select(readers, writers, [], 0.02)
            for fd in ready:
                if fd == ear.listener:
                    conn, _ = ear.listener.accept()
                    conn.setblocking(False)
                    ear.clients[conn] = [bytearray(), now + 2]
                elif fd == 0:
                    data = os.read(0, 65536)
                    if not data:
                        raise SystemExit(0)
                    ear.activate()
                    if target == 'codex':
                        gate.key(data, time.monotonic(), count=False)
                    else:
                        gate.key(data, time.monotonic())
                    # 入力を始める直前に利用者が打った場合は、順番を戻して利用者を通す。
                    if current and not terminal_notice(data):
                        if not current[4]:
                            jobs.appendleft((bytes(current[0][6:-6]), current[1], current[3]))
                        else:
                            # 貼り付け後に利用者が入力した場合も、自動の Enter で確定しない。
                            reject(current[1], 'typing')
                        current = None
                    keys.extend(data)
                elif fd == master:
                    try:
                        data = os.read(master, 65536)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            data = b''
                        elif exc.errno == errno.EAGAIN:
                            continue
                        else:
                            raise
                    output.extend(data)
                    if target == 'codex':
                        gate.output(data)
                    else:
                        screen.feed(data)
                    indicator.dirty = True
                    eof = not data
                else:
                    buffer, deadline = ear.clients[fd]
                    try:
                        data = fd.recv(MAX_BYTES + 1 - len(buffer))
                        buffer.extend(data)
                        if len(buffer) > MAX_BYTES:
                            raise ValueError()
                        # JSON が完成した時点で受理する。送信側の半閉鎖も扱う。
                        try:
                            request = json.loads(buffer)
                        except (ValueError, UnicodeError):
                            if data:
                                continue
                            raise ValueError()
                        if not isinstance(request, dict):
                            raise ValueError()
                        if request.get('op') == 'ping':
                            replies[fd] = bytearray(b'{"ok":true}')
                        elif request.get('op') == 'notice':
                            indicator.notice(request.get('text', ''), request.get('seconds', 5))
                            replies[fd] = bytearray(b'{"ok":true}')
                        elif request.get('op') == 'recording':
                            if not mic:
                                replies[fd] = bytearray(b'{"ok":true}')
                                del ear.clients[fd]
                                continue
                            if request.get('state') in ('start', 'busy') and target == 'codex':
                                gate.notice_pending = gate.notice_text = gate.notice_until = None
                            if request.get('state') == 'start':
                                try:
                                    from voice_claude.launch import available_keys
                                    indicator.keys = available_keys()
                                except Exception:
                                    pass
                            indicator.recording(request.get('state'))
                            replies[fd] = bytearray(b'{"ok":true}')
                        elif request.get('op') == 'hold':
                            replies[fd] = bytearray(json.dumps({'ok': True, 'hold': gate.voice_blocked() if target == 'codex' else gate.blocked()}).encode())
                        elif request.get('op') == 'say' and isinstance(request.get('text'), str):
                            text = clean_text(request['text'])
                            if not text:
                                raise ValueError()
                            utterances[fd] = text
                            reason = gate.hold_reason() if target == 'codex' else ('hold' if gate.blocked() else None)
                            if reason:
                                reject(fd, reason)
                            else:
                                jobs.append((text.encode('utf-8'), fd, now + 4.0))
                        else:
                            raise ValueError()
                        del ear.clients[fd]
                    except (OSError, ValueError):
                        fd.close()
                        ear.clients.pop(fd, None)
            for client, (_, deadline) in list(ear.clients.items()):
                if now >= deadline:
                    client.close()
                    del ear.clients[client]
            for client in list(replies):
                if client in writable:
                    try:
                        count = client.send(replies[client])
                        del replies[client][:count]
                    except (BlockingIOError, InterruptedError):
                        continue
                    except OSError:
                        replies[client].clear()
                    if not replies[client]:
                        client.close()
                        utterances.pop(client, None)
                        del replies[client]
            if 1 in writable:
                write_pending(1, output)
            if master in writable:
                if current and current[0]:
                    # select 中にも同期フックが印を作れる。Enter を含む全書き込み直前に見る。
                    if gate.blocked() or time.monotonic() >= current[3]:
                        reject(current[1], 'hold' if gate.blocked() else 'timeout')
                        current = None
                        continue
                    try:
                        if not gate.idle(time.monotonic()):
                            continue
                        if target == 'codex':
                            if current[2] == -1 and not gate.ready_to_enter(current[5]):
                                reject(current[1], 'hold')
                                current = None
                                continue
                            if not current[4] and not gate.ready_to_paste():
                                continue
                        before = len(current[0])
                        if not write_voice(master, current[0], gate):
                            reject(current[1], 'hold')
                            current = None
                            continue
                        if len(current[0]) != before:
                            current[4] = True
                    except OSError as exc:
                        if exc.errno != errno.EIO:
                            raise
                        eof = True
                        continue
                    if not current[0] and current[2] == -1:
                        if target == 'codex':
                            gate.submitted()
                        replies[current[1]] = bytearray(b'{"ok":true}')
                        current = None
                elif current is None:
                    try:
                        if target == 'codex' and keys:
                            # 実際に届けた部分の Enter だけを、直前の画面で数える。
                            payload = bytes(keys)
                            before = len(keys)
                            write_pending(master, keys)
                            if len(keys) < before:
                                gate.count_enter(payload[:before-len(keys)])
                        else:
                            write_pending(master, keys)
                    except OSError as exc:
                        if exc.errno != errno.EIO:
                            raise
                        eof = True
    finally:
        termios.tcsetattr(0, termios.TCSANOW, saved)
        fcntl.fcntl(1, fcntl.F_SETFL, old_stdout_flags)
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        ear.close()
        if hold.is_dir():
            import shutil
            shutil.rmtree(hold)
        else:
            hold.unlink(missing_ok=True)
        if target == 'codex':
            from voice_claude.codex_watch import finish
            finish(hold)
        for client in replies:
            client.close()
        for _, client, _ in jobs:
            client.close()
        if current:
            current[1].close()
        if master is not None:
            os.close(master)
        if pid and status is None:
            try:
                os.kill(pid, signal.SIGHUP)
                os.waitpid(pid, 0)
            except ChildProcessError:
                pass


if __name__ == '__main__':
    args = sys.argv[1:]
    if args[:1] == ['--']:
        args = args[1:]
    if not args:
        sys.exit('起動するコマンドを指定してください')
    sys.exit(bridge(args))
