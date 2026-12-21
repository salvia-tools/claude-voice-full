"""会話の記録 (transcript) を見張り、道具の合間の一言 (narration) が書かれたらすぐ声にする。

Claude Code は、道具の合間の一言を普通の発言 (text) ではなく、署名に narration と入った
thinking の形で記録することがある。この形ではフックの MessageDisplay が動かない。
中身のある thinking でも、narration 以外 (考えごと) は読まない。
使い方: watch.py <記録ファイル> <claude の PID>  … hook.py が会話ごとに1つだけ起動する
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hook import log_failure, opening, runtime_dir, speak, without_code
from speak_socket import send_request


def is_narration(block):
    if block.get("type") != "thinking" or not block.get("thinking"):
        return False
    head = str(block.get("signature") or "")[:80]
    try:
        return b"narration" in base64.b64decode(head[:len(head) // 4 * 4])
    except ValueError:
        return False


def narrations(line):
    """記録の1行から、声にする一言を取り出す"""
    try:
        entry = json.loads(line)
    except ValueError:
        return []
    if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain"):
        return []
    content = (entry.get("message") or {}).get("content")
    return [b["thinking"] for b in content if isinstance(b, dict) and is_narration(b)] if isinstance(content, list) else []


from ipc import pid_alive as alive, FileLock


def main(path, pid, poll=0.1):
    name = hashlib.sha256(path.encode()).hexdigest()[:16]
    lock_path = runtime_dir() / f"claude-voice-watch-{name}.lock"
    lock = FileLock(lock_path, blocking=False)
    try:
        lock.__enter__()
    except OSError:
        return   # もう見張っている
    try:
        while not os.path.exists(path):
            if not alive(pid):
                return
            time.sleep(poll)
        with open(path, "rb") as log:
            log.seek(0, os.SEEK_END)
            rest = b""
            while alive(pid):
                data = log.read()
                if not data:
                    time.sleep(poll)
                    continue
                *lines, rest = (rest + data).split(b"\n")
                for line in lines:
                    for text in narrations(line.decode("utf-8", "replace")):
                        request = speak(opening(without_code(text), question=False))
                        if request:
                            try:
                                send_request(request)
                            except Exception as exc:
                                log_failure(exc)
    finally:
        lock.__exit__()


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
