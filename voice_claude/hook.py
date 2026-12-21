"""Claude Code の返答から耳で聞く要約を取り出す。標準ライブラリのみ。"""

import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if __package__:
    from .speak_socket import send_request
else:
    from speak_socket import send_request


def without_code(text):
    lines = []
    fence = None
    for line in text.splitlines():
        match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if match:
            marker = match.group(1)
            if fence is None:
                fence = marker
            elif marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None
            continue
        if fence is None and not re.match(r"^(?: {4}|\t)", line):
            lines.append(line)
    return re.sub(r"(`+)(.*?)\1", inline_code, "\n".join(lines), flags=re.S)


def inline_code(match):
    """行内コードは消すと主語が抜けるので中身を残す。パスは最後の名前だけにする。"""
    text = match.group(2).strip()
    if "/" in text and " " not in text and "://" not in text:
        text = text.rstrip("/").rsplit("/", 1)[-1]
    return text


def clean_markdown(text):
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(?m)^\s*\[[^\]]+\]:.*$", "", text)
    text = re.sub(r"https?://[^\s<>\u3000、。！？]+", "", text)
    text = re.sub(r"<[^>]*>", "", text)
    text = re.sub(r"(?m)^\s*(?:#{1,6}\s*|>\s*|[-+*]\s+|\d+[.)]\s+)", "", text)
    # 「_」は強調の印だけ消し、clip_tts のような名前の途中のものは残す
    text = re.sub(r"[*~#|\\]|(?<!\w)_+|_+(?!\w)", "", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def at_sentence(text, limit):
    if len(text) <= limit:
        return text
    prefix = text[:limit]
    ends = list(re.finditer(r"[。！？!?]|\.(?=\s|$)", prefix))
    return prefix[:ends[-1].end()].strip() if ends else prefix.rstrip()


def is_plain(paragraph):
    """見出し・表・箇条書き・区切り線ではない、普通の文の段落か"""
    return not re.match(r"\s*(?:#{1,6}\s|\||>|[-+*]\s|\d+[.)]\s|[-*_]{3,}\s*$)", paragraph)


def opening(message, question=True):
    """返答の書き出しと、最後に質問があればその一文。本文と同じ言葉のまま返す。"""
    paragraphs = [p for p in re.split(r"\n\s*\n", message) if p.strip()]
    plain = [t for t in (clean_markdown(p) for p in paragraphs if is_plain(p)) if t]
    if not plain:
        return at_sentence(clean_markdown(message), 200)
    text = plain[0]
    # 「はい。」だけのような短い書き出しは、次の段落まで読む
    if len(text) < 10 and len(plain) > 1:
        text += (" " if text[-1] in "。！？!?" else "。") + plain[1]
    text = at_sentence(text, 200)
    asked = re.findall(r"[^。！？!?]+[？?]$", plain[-1]) if question else []
    if asked and asked[0].strip() not in text:
        text += (" " if text[-1] in "。！？!?" else "。") + asked[0].strip()
    return text


def details(message, spoken=""):
    """詳しく読むモード。表・コード・区切り線・英語だけの行を除き、まだ声にしていない文を順に返す。"""
    units, paragraph = [], []

    def flush():
        if paragraph:
            units.append(" ".join(paragraph))
            paragraph.clear()

    for line in without_code(message).splitlines():
        if not line.strip() or re.match(r"\s*(?:\||[-*_]{3,}\s*$|【声】)", line):
            flush()
        elif re.match(r"\s*(?:#{1,6}\s|[-+*]\s|\d+[.)]\s)", line):   # 見出しと箇条書きは1行で1つ
            flush()
            units.append(line)
        else:
            paragraph.append(line)
    flush()
    result = []
    for unit in units:
        # 「**使い方:** …」の区切りは、読点にして一息入れる
        text = re.sub(r"[:：](?=\s|$)", "、", clean_markdown(unit)).strip()
        plain = clean_markdown(unit)
        if spoken and plain in spoken:
            continue
        if spoken and plain.startswith(spoken):   # 長い書き出しの、読み残した部分
            text = plain[len(spoken):].strip()
        text = text.rstrip("、")
        if text and is_japanese(text):
            result.append(text if text[-1] in "。！？!?" else text + "。")
    return "\n".join(result)


def extract_speech(message):
    if not isinstance(message, str):
        return ""
    message = without_code(message)
    markers = list(re.finditer(r"(?m)^【声】", message))
    if markers:   # claude-voice --voice-line のとき
        return at_sentence(clean_markdown(message[markers[-1].end():]), 300)
    return opening(message)


def is_japanese(text):
    """英語の文章や検索語は声にしない。かなが無いか、英字の方がずっと多ければ英語とみなす。"""
    kana = len(re.findall(r"[ぁ-ゖァ-ヺ]", text))
    return kana > 0 and len(re.findall(r"[A-Za-z]", text)) <= 4 * kana



def state_file(event):
    """画面に出ている途中の文章と、もう声にした発言の番号を置くファイル"""
    session = re.sub(r"[^A-Za-z0-9-]", "", str(event.get("session_id", "")))[:64] or "unknown"
    return runtime_dir() / f"claude-voice-{session}.json"


def load_state(event):
    try:
        return json.loads(state_file(event).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(event, state):
    path = state_file(event)
    atomic_json(path, state)


def first_part_ready(text):
    """書き出しの段落が書き終わったか (後ろに空行があるか)。"""
    plain = [m for m in re.finditer(r"(?s)(.+?)\n[ \t]*\n", text) if is_plain(m[1]) and clean_markdown(m[1])]
    return bool(plain) and (len(clean_markdown(plain[0][1])) >= 10 or len(plain) > 1)


def owned(request):
    if request is not None:
        try:
            request['owner'] = int(os.environ['CLAUDE_VOICE_BRIDGE_PID'])
        except (KeyError, ValueError):
            pass
    return request


def activate_prompt(event):
    if os.name == 'nt' and event.get('hook_event_name') == 'UserPromptSubmit' and not event.get('agent_id'):
        try:
            if __package__:
                from .focus import activate, owner_path
            else:
                from focus import activate, owner_path
            activate(owner_path(int(os.environ['CLAUDE_VOICE_BRIDGE_PID'])))
        except (OSError, ValueError, KeyError):
            pass


def speak(text):
    text = without_chinese(text)
    return owned({"op": "speak", "text": text, "wait": True}) if is_japanese(text) else None


def on_display(event):
    """画面に出た文章 (MessageDisplay)。書き出しの段落ができた時点で、続きを待たずに声にする。"""
    state = load_state(event)
    if state.get("message_id") != event.get("message_id"):
        state = {"message_id": event.get("message_id"), "text": "", "spoken": None}
    state["text"] += event.get("delta") or ""
    request = None
    if state["spoken"] is None and (event.get("final") or first_part_ready(state["text"])):
        text = opening(without_code(state["text"]), question=bool(event.get("final")))
        if "【声】" not in state["text"] and os.environ.get("CLAUDE_VOICE_LINE") != "1":
            state["spoken"] = text
            request = speak(text)
    save_state(event, state)
    return request


def on_stop(event):
    """返答の終わり。書き出しはもう声にしたので、最後の質問だけを足す。"""
    message = event.get("last_assistant_message") or ""
    spoken = load_state(event).get("spoken")
    state_file(event).unlink(missing_ok=True)
    if os.environ.get("CLAUDE_VOICE_DETAIL") == "1" and is_japanese(message):
        rest = details(message, spoken or "")
        return speak(rest) if rest else None
    text = extract_speech(message)
    if spoken:
        head = opening(without_code(message), question=False)
        if head == spoken:
            text = text[len(head):].lstrip(" 。")
    if text and not is_japanese(text) and not spoken:
        text = "返答は英語です。画面を見てください。"
    return speak(text) if text else None


def claude_pid():
    """フックを起動した claude 本体の PID。間にシェルが挟まると、直接の親はすぐ消えてしまう。"""
    bridge_pid = os.environ.get('CLAUDE_VOICE_BRIDGE_PID')
    if bridge_pid:
        return int(bridge_pid)
    pid = os.getppid()
    if os.name == 'nt':
        return pid
    for _ in range(5):
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            break
        name, rest = stat[stat.index("(") + 1:stat.rindex(")")], stat[stat.rindex(")") + 2:].split()
        if name not in ("sh", "bash", "dash", "zsh"):
            break
        pid = int(rest[1])
    return pid


def start_watcher(event):
    """途中の一言には、普通の発言ではない形 (narration) で届くものがあり、MessageDisplay が来ない。
    会話の記録を見張る watch.py を、会話ごとに1つだけ動かす。"""
    path = event.get("transcript_path")
    if not path or os.environ.get("CLAUDE_VOICE_NO_WATCH"):
        return
    subprocess.Popen([sys.executable, str(Path(__file__).with_name("watch.py")), path, str(claude_pid())],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     **({'creationflags': subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == 'nt' else {'start_new_session': True}))


def event_request(event):
    activate_prompt(event)
    return owned(_event_request(event))


def _event_request(event):
    name = event.get("hook_event_name")
    update_hold(event)
    if os.environ.get("CLAUDE_VOICE_NO_SPEAK") == "1":
        return None
    if event.get("agent_id"):   # 下請けの Claude の発言は読まない
        return None
    if name == "MessageDisplay":
        return on_display(event)
    if name == "UserPromptSubmit":
        state_file(event).unlink(missing_ok=True)
        start_watcher(event)
        return {"op": "stop"}
    if name == "Stop":
        return on_stop(event)
    if name == "Notification" and event.get("notification_type") == "permission_prompt":
        return {"op": "speak", "text": "確認待ちです。画面を見てください。"}
    if name == "StopFailure":
        state_file(event).unlink(missing_ok=True)
        return {"op": "speak", "text": "エラーで止まりました。画面を見てください。"}
    return None


try:
    from .input_gate import update_hold
    from .ipc import runtime_dir, atomic_json
    from .foreign import without_chinese
except ImportError:
    from input_gate import update_hold
    from ipc import runtime_dir, atomic_json
    from foreign import without_chinese


def log_failure(exc):
    # 読み上げを止めている間は受け口 (speak.json) が無い。よくあることなので記録しない
    if isinstance(exc, FileNotFoundError) and str(getattr(exc, 'filename', '')).replace('\\', '/').endswith('/speak.json'):
        return
    try:
        root = runtime_dir()
        root.mkdir(parents=True, exist_ok=True)
        # 本文・引数・ローカル変数は記録しない。
        import traceback
        frames = traceback.extract_tb(exc.__traceback__)
        function = frames[-1].name if frames else '不明'
        filename = getattr(exc, 'filename', None)
        filename = str(filename).replace('\\', '/').rsplit('/', 1)[-1] if filename else '不明'
        filename = ''.join(c for c in filename if c.isprintable())
        with (root / "claude-voice.log").open("a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {type(exc).__name__} ファイル={filename} 関数={function}\n")
    except Exception:
        pass


def main():
    try:
        request = event_request(json.loads(sys.stdin.buffer.read().decode('utf-8')))
        if request:
            send_request(request)
    except BaseException as exc:
        log_failure(exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
