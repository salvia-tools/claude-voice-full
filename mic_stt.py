"""
マイク音声→文字起こし→クリップボード転送ツール

Usage:
  python mic_stt.py
  python mic_stt.py --model large-v2
  python mic_stt.py --device 1          # マイクデバイス指定
  python mic_stt.py --list-devices      # デバイス一覧表示

キー操作:
  m  マイクミュート/ミュート解除
  q  終了

動作:
  1. マイクで音声を検知（VAD: 音声区間検出）
  2. 発話が終わったらfaster-whisperで文字起こし
  3. 認識結果をクリップボードにコピー
"""

import os
import sys
import subprocess
from pathlib import Path

# Windows の cp932 にないファイル名や記号でも、表示時に終了しないようにする。
if os.name == "nt":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

# PyTorchとctranslate2のOpenMPランタイム重複を回避
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

# --- 音声入力用の実行環境を優先して選ぶ ---
_REEXEC_FLAG = "_STT_RUNTIME_REEXEC"
_ROOT = Path(__file__).resolve().parent


def _runtime_env(python):
    env = os.environ.copy()
    if sys.platform.startswith("linux"):
        root = Path(python).absolute().parent.parent
        libs = sorted(str(p) for p in root.glob("lib/python*/site-packages/nvidia/*/lib") if p.is_dir())
        existing = env.get("LD_LIBRARY_PATH", "").split(os.pathsep)
        paths = list(dict.fromkeys(libs + [p for p in existing if p]))
        if paths:
            env["LD_LIBRARY_PATH"] = os.pathsep.join(paths)
    return env


def _select_runtime():
    candidates = [
        os.environ.get("STT_VENV_PYTHON"),
        _ROOT / ".venv" / "Scripts" / "python.exe" if os.name == "nt" else _ROOT / ".venv" / "bin" / "python",
        os.environ.get("SBV2_VENV_PYTHON"),
            Path.home() / "ai-tools" / "Style-Bert-VITS2" / "venv" / "bin" / "python",
        _ROOT / "Style-Bert-VITS2" / "venv" / "Scripts" / "python.exe",
        _ROOT / "Style-Bert-VITS2" / "venv" / "bin" / "python",
    ]
    from voice_claude import runtimes
    candidates.append(runtimes.python_at(runtimes.directory("stt")))
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            check = subprocess.run([str(candidate), "-c", "import faster_whisper"],
                                   env=_runtime_env(candidate), stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if check.returncode == 0:
            return str(candidate)
    return sys.executable


if __name__ == '__main__' and not any(a in sys.argv for a in ('--help', '-h')) and not os.environ.get(_REEXEC_FLAG):
    _python = _select_runtime()
    _env = _runtime_env(_python)
    # resolve() は venv のシンボリックリンクまで解決するため使わない。
    _same_python = os.path.normcase(os.path.abspath(_python)) == os.path.normcase(os.path.abspath(sys.executable))
    if not _same_python or _env.get("LD_LIBRARY_PATH") != os.environ.get("LD_LIBRARY_PATH"):
        _env[_REEXEC_FLAG] = "1"
        try:
            sys.exit(subprocess.run([_python, str(Path(__file__).resolve())] + sys.argv[1:], env=_env).returncode)
        except KeyboardInterrupt:
            sys.exit(0)

# --- .env読み込み ---
def _load_dotenv():
    env_file = Path(__file__).parent / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value

_load_dotenv()

# --- ここからvenv内で実行される ---

import argparse
import queue
import threading
import warnings

# faster-whisperの無害なWarningを抑制
warnings.filterwarnings("ignore", category=UserWarning, module="torch")
warnings.filterwarnings("ignore", message=".*TensorFloat-32.*")


# --- VAD (音声区間検出) ---

def load_vad_model():
    """照合済みの ONNX を CPU で使う。"""
    from voice_claude.assets import Store
    from voice_claude.vad import OnnxVAD
    store = Store()
    f = store.manifest['files']['vad']
    if not store.verified(store.target(f), f):
        raise RuntimeError('VAD が未準備です。claude-voice から起動してください')
    return OnnxVAD(store.target(f))


def is_speech(vad_model, audio_chunk, sample_rate=16000, threshold=0.5):
    """512サンプルごとの話している確率で、過半数を判定する。"""
    count = len(audio_chunk) // 512
    # 旧形式のモデルを渡す既存の呼び出しにも対応する。通常は ONNX のみ。
    if hasattr(vad_model, 'parameters'):
        import torch
        device = next(vad_model.parameters()).device
        with torch.inference_mode():
            return count > 0 and sum(vad_model(torch.from_numpy(audio_chunk[i*512:(i+1)*512]).float().to(device),
                                              sample_rate).item() > threshold for i in range(count)) > count / 2
    return count > 0 and sum(vad_model(audio_chunk[i*512:(i+1)*512], sample_rate) > threshold
                             for i in range(count)) > count / 2


def dedupe_repetitions(text):
    """繰り返しフレーズを1回に圧縮（Whisperのハルシネーション対策）"""
    import re
    prev = ""
    while prev != text:
        prev = text
        # 3文字以上のフレーズが連続2回以上繰り返されたら1回に圧縮
        text = re.sub(r"(.{3,}?)\1+", r"\1", text)
    return text


class TalkRecording:
    """音声装置に依存しない、押して話す録音の状態。"""

    def __init__(self, pre_seconds=0.5, minimum=0.4, maximum=300.0):
        self.pre_seconds = pre_seconds
        self.minimum = minimum
        self.maximum = maximum
        self.pre = []
        self.chunks = []
        self.recording = False
        self.duration = 0.0

    def start(self):
        self.chunks = [chunk for chunk, _ in self.pre]
        self.pre.clear()
        self.duration = 0.0
        self.recording = True

    def feed(self, chunk, seconds):
        if self.recording:
            self.chunks.append(chunk)
            self.duration += seconds
            if self.duration + 1e-6 >= self.maximum:
                return self.finish()
        else:
            self.pre.append((chunk, seconds))
            while self.pre and sum(duration for _, duration in self.pre) > self.pre_seconds + 1e-6:
                self.pre.pop(0)
        return None

    def finish(self):
        if not self.recording:
            return None
        result = self.chunks if self.duration + 1e-6 >= self.minimum else []
        self.recording = False
        self.chunks = []
        self.pre.clear()
        return result

    def cancel(self):
        self.recording = False
        self.chunks = []
        self.pre.clear()
        self.duration = 0.0


class HandsFree:
    """512サンプルごとの声の判定を受け、音の長さだけで発話を区切る。"""

    def __init__(self, on_record, on_send, on_stop, end_silence=1.2):
        from collections import deque
        self.pre = deque()
        self.window = deque()
        self.on_record, self.on_send, self.on_stop = on_record, on_send, on_stop
        self.end_silence = end_silence
        self.now = 0.0
        self.paused = False
        self.sequence = 0
        self.records = deque()
        self.pending = ''
        self.deadline = 0.0
        self.destination_factory = lambda: None
        self.destination = self.pending_destination = self.delivery_destination = None
        self.destinations = {}
        self._reset()

    def _reset(self):
        self.pre.clear()
        self.window.clear()
        self.chunks = None
        self.voice = self.silence = self.duration = 0.0
        self.stopped = False

    def cancel(self):
        self._reset()
        self.records.clear()
        self.destinations.clear()
        self.pending = ''

    def toggle(self):
        self.paused = not self.paused
        self.cancel()
        return self.paused

    def _flush(self):
        if self.pending:
            self.delivery_destination = self.pending_destination
            self.on_send(self.pending)
            self.pending = ''

    def _onset(self):
        at = self.now - sum(t for t, _ in self.window)
        for seconds, speech in self.window:
            if speech:
                return at
            at += seconds
        return None

    def _expire(self):
        onset = self._onset()
        if (self.pending and self.now + 1e-9 >= self.deadline and self.chunks is None
                and not self.records and (onset is None or onset > self.deadline)):
            self._flush()

    def feed(self, chunk, seconds, speech):
        self.now += seconds
        if self.paused:
            return
        if self.chunks is None:
            self.pre.append((chunk, seconds, speech))
            # 開始判定に使う0.4秒の手前にも、0.6秒分の音を残す。
            while self.pre and sum(x[1] for x in self.pre) - self.pre[0][1] >= 1.0 - 1e-9:
                self.pre.popleft()
            self.window.append((seconds, speech))
            while self.window and sum(x[0] for x in self.window) > 0.4 + 1e-9:
                self.window.popleft()
            if sum(t for t, v in self.window if v) + 1e-9 >= 0.25:
                onset = self._onset()
                if self.pending and onset > self.deadline:
                    self._flush()
                wanted = self.now - onset + 0.6
                while self.pre and sum(x[1] for x in self.pre) - self.pre[0][1] >= wanted - 1e-9:
                    self.pre.popleft()
                self.destination = self.destination_factory()
                self.chunks = [x[0] for x in self.pre]
                self.voice = sum(x[1] for x in self.pre if x[2])
                self.duration = sum(x[1] for x in self.pre)
                self.started = onset
                self.pre.clear()
                self.window.clear()
        else:
            self.chunks.append(chunk)
            self.duration += seconds
            self.voice += seconds if speech else 0
            self.silence = 0.0 if speech else self.silence + seconds
        if self.chunks is not None:
            if self.voice + 1e-9 >= 0.5 and not self.stopped:
                self.stopped = True
                self.on_stop()
            if self.silence + 1e-9 >= self.end_silence or self.duration + 1e-9 >= 120:
                chunks, voice, started = self.chunks, self.voice, self.started
                self._reset()
                if voice + 1e-9 >= 0.35:
                    self.sequence += 1
                    self.destinations[self.sequence] = self.destination
                    self.records.append([self.sequence, started, None])
                    self.on_record(self.sequence, chunks)
        self._expire()

    def result(self, token, text):
        from voice_claude.handsfree import useful_text, unfinished
        for record in self.records:
            if record[0] == token:
                record[2] = text
                break
        else:
            return
        while self.records and self.records[0][2] is not None:
            identity, started, text = self.records.popleft()
            destination = self.destinations.pop(identity, None)
            if not useful_text(text):
                continue
            if self.pending and started > self.deadline:
                self._flush()
            destination = self.pending_destination if self.pending else destination
            text = self.pending + text
            self.pending = ''
            if unfinished(text):
                self.pending_destination = destination
                self.pending = text
                self.deadline = self.now + 2.0
            else:
                self.delivery_destination = destination
                self.on_send(text)
        self._expire()


# 表示側は、知らせが 30 秒途切れると印を消す (mic_stt が落ちても印が残らないように)。
# 長く話している間も印が消えないよう、録音中は 10 秒おきに知らせ直す。
_NOTICE_REFRESH = 10.0
_last_notice = {"state": "end", "at": 0.0}


def recording_notice(state, destination=None):
    """表示先がなくても録音を続ける。通知の待ちは短く制限する。"""
    import time
    from voice_claude.speak_socket import send_request
    from voice_claude.ear import socket_path
    destination = destination.result() if hasattr(destination, 'result') else destination
    _last_notice["state"], _last_notice["at"] = state, time.monotonic()
    try:
        send_request({"op": "recording", "state": state}, path=destination if destination is not None else socket_path(), timeout=0.3)
    except (OSError, ValueError):
        pass


def rejected_notice(text, destination=None):
    from voice_claude.speak_socket import send_request
    from voice_claude.ear import socket_path
    destination = destination.result() if hasattr(destination, 'result') else destination
    try:
        send_request({'op': 'notice', 'text': text, 'seconds': 5}, path=destination if destination is not None else socket_path(), timeout=0.3)
    except (OSError, ValueError):
        pass


def refresh_recording_notice(destination=None):
    """録音中の印を出したままにする。録音中でなければ何もしない。"""
    import time
    if hasattr(destination, "done") and not destination.done.is_set():
        return
    if _last_notice["state"] == "start" and time.monotonic() - _last_notice["at"] >= _NOTICE_REFRESH:
        recording_notice("start", destination)


def deliver_talk(text, fallback=False, destination=None):
    """確認待ちは両方式で同じように扱い、許可を声で答えさせない。"""
    from voice_claude.speak_socket import send_request, RequestRejected
    from voice_claude.ear import socket_path
    destination = destination.result() if hasattr(destination, 'result') else destination
    try:
        send_request({"op": "say", "text": text}, path=destination if destination is not None else socket_path(), timeout=6.0)
        return "耳へ送信"
    except RequestRejected as exc:
        if isinstance(exc.reply, dict) and exc.reply.get("hold"):
            message = "確認待ちなので、今の言葉は届けていません。画面で答えてください。"
            print(f"「{text}」 {message}", flush=True)
            try:
                send_request({"op": "speak", "text": message})
            except (OSError, ValueError):
                pass
            return "確認待ちのため送信しません"
        message = "文字を打っている途中だったので、今の言葉は届けていません。"
        print(f"「{text}」 {message}", flush=True)
        try:
            send_request({"op": "speak", "text": message})
        except (OSError, ValueError):
            pass
        return message
    except (OSError, ValueError):
        if fallback:
            try:
                pyperclip.copy(text)
                return "耳に届かないためクリップボードへ保存"
            except Exception as exc:
                return f"耳への送信・クリップボード保存に失敗: {exc}"
        return "耳に届かないため画面に表示します"


def run_talk(args, whisper_model, vad_model, dictionary, recognition_hotwords):
    """シグナルと端末キーを、主スレッドの録音操作へ集約する。"""
    import time
    from voice_claude.speak_socket import send_request
    from voice_claude.input_gate import clean_text
    from voice_claude.controls import Controls
    from stt_dictionary import apply_dictionary

    from voice_claude.focus import Selection
    destination = None
    rate = 16000
    events = queue.SimpleQueue()
    audio = queue.Queue(maxsize=40)
    state = TalkRecording()
    control = Controls(events, args)
    saved = None
    handlers = {}

    def beep(frequency):
        if args.no_beep:
            return
        try:
            t = np.arange(int(rate * 0.08)) / rate
            wave = (0.035 * np.sin(2 * np.pi * frequency * t) * np.sin(np.pi * t / 0.08)).astype("float32")
            sd.play(wave, rate, blocking=True)
        except Exception as exc:
            print(f"合図音を再生できません: {exc}")

    def discard_audio():
        while True:
            try:
                audio.get_nowait()
            except queue.Empty:
                return

    def callback(indata, frames, time_info, status):
        try:
            audio.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    def recognize(chunks):
        recording_notice("busy", destination)
        try:
            return recognize_inner(chunks)
        finally:
            recording_notice("end", destination)

    def recognize_inner(chunks):
        beep(550)
        if not chunks:
            print("短すぎるため送信しません。", flush=True)
            rejected_notice("録音が短すぎたので送っていません。もう少し長く話してください", destination)
            beep(250)
            return
        data = np.concatenate(chunks)
        vad_model.reset_states()
        # 区間の一部にでも声があれば認識する。考えている間の無音は終了条件にしない。
        if not any(is_speech(vad_model, data[i:i + 512], rate, args.threshold)
                   for i in range(0, len(data) - 511, 512)):
            print("声がないため送信しません。", flush=True)
            rejected_notice("声が聞き取れなかったので送っていません (マイクが小さいかもしれません)", destination)
            beep(250)
            return
        started = time.monotonic()
        segments, _ = whisper_model.transcribe(
            data, hotwords=recognition_hotwords, beam_size=5, language=args.language,
            no_repeat_ngram_size=3, condition_on_previous_text=False,
            repetition_penalty=1.2, vad_filter=True, compression_ratio_threshold=2.0,
            log_prob_threshold=-0.8, no_speech_threshold=0.6,
        )
        text = clean_text(apply_dictionary(dedupe_repetitions(
            "".join(segment.text for segment in segments).strip()), dictionary))
        elapsed = time.monotonic() - started
        delivery = "認識できず"
        from voice_claude.handsfree import useful_text
        if text and not useful_text(text):
            # 声がほとんど無い録音から、聞き取りが「ご視聴ありがとうございました」のような決まり文句を作ることがある
            delivery = "決まり文句だけなので送りません"
            rejected_notice(f"「{text}」としか聞き取れなかったので送っていません。もう一度話してください", destination)
            beep(250)
        elif text:
            delivery = deliver_talk(text, fallback=True, destination=destination)
        print(f"{elapsed:.2f}秒 「{text}」 → {delivery}", flush=True)

    def request_exit(signum, frame):
        events.put("quit")

    try:
        control.__enter__()
        print("スペース=話す・送る（自動会話は停止／再開）、x=取消、q=終了", flush=True)
        from voice_claude.controls import ready_after_early_keys
        ready_after_early_keys()
        with sd.InputStream(samplerate=rate, channels=1, dtype="float32", blocksize=800,
                            device=args.device, callback=callback):
            while True:
                control.poll()
                refresh_recording_notice(destination)
                try:
                    action = events.get_nowait()
                except queue.Empty:
                    action = None
                if action == "quit":
                    break
                if action == "cancel":
                    state.cancel()
                    recording_notice("end", destination)
                    beep(400)
                    discard_audio()
                    print("録音を取り消しました。", flush=True)
                elif action == "toggle":
                    if state.recording:
                        # 終了操作までに届いた音声を取り込む。
                        chunks = None
                        while not audio.empty():
                            chunk = audio.get_nowait()
                            chunks = state.feed(chunk, len(chunk) / rate)
                            if chunks is not None:
                                break
                        if chunks is None:
                            chunks = state.finish()
                        recognize(chunks)
                        discard_audio()
                    else:
                        while not audio.empty():
                            chunk = audio.get_nowait()
                            state.feed(chunk, len(chunk) / rate)
                        # 窓の判定は裏で進める。読み上げと合図音が録音に混ざらないよう、
                        # 止めて、鳴らして、捨ててから録音を始める。
                        destination = Selection()
                        try:
                            send_request({"op": "stop"})
                        except (OSError, ValueError):
                            pass
                        beep(1000)
                        discard_audio()
                        state.start()
                        recording_notice("start", destination)
                        print("録音開始", flush=True)
                try:
                    chunk = audio.get(timeout=0.03)
                except queue.Empty:
                    continue
                chunks = state.feed(chunk, len(chunk) / rate)
                if chunks is not None:
                    recognize(chunks)
                    discard_audio()
    except KeyboardInterrupt:
        pass
    finally:
        recording_notice("end", destination)
        control.__exit__()


def run_auto(args, whisper_model, vad_model, dictionary, recognition_hotwords):
    """録音・声の判定、文字起こし、送信を分けて入力を止めない。"""
    import time
    from voice_claude.handsfree import Transcriber
    from voice_claude.speak_socket import send_request
    from voice_claude.input_gate import clean_text
    from voice_claude.controls import Controls
    from stt_dictionary import apply_dictionary

    from voice_claude.focus import Selection
    destination = None
    rate = 16000
    audio = queue.SimpleQueue()
    events = queue.SimpleQueue()
    outgoing = queue.SimpleQueue()
    controls = queue.SimpleQueue()
    handlers = {}
    saved = None
    control = Controls(events, args)
    closed = threading.Event()
    notices = queue.SimpleQueue()
    notice_at = 0

    def notice(state, destination):
        notices.put((state, destination))

    def notify():
        while True:
            value = notices.get()
            if value is None:
                return
            recording_notice(*value)

    notifier = threading.Thread(target=notify, daemon=True)
    notifier.start()


    def recognize(chunks):
        segments, _ = whisper_model.transcribe(
            np.concatenate(chunks), hotwords=recognition_hotwords, beam_size=5,
            language=args.language, no_repeat_ngram_size=3, condition_on_previous_text=False,
            repetition_penalty=1.2, vad_filter=True, compression_ratio_threshold=2.0,
            log_prob_threshold=-0.8, no_speech_threshold=0.6)
        return clean_text(apply_dictionary(dedupe_repetitions(
            "".join(segment.text for segment in segments).strip()), dictionary))

    worker = Transcriber(recognize)

    transmitting = threading.Event()

    def transmit():
        while not closed.is_set():
            request = outgoing.get()
            if request is None or closed.is_set():
                return
            if request["op"] == "say":
                text = request["text"]
                transmitting.set()
                try:
                    delivery = deliver_talk(text, fallback=True, destination=request["destination"])
                finally:
                    notice("end", request["destination"])
                    transmitting.clear()
                print(f"「{text}」 → {delivery}", flush=True)

    def interrupt():
        # 耳がキー入力の終了を待っていても、読み上げの停止は待たせない。
        while not closed.is_set():
            request = controls.get()
            if request is None or closed.is_set():
                return
            try:
                send_request(request)
            except (OSError, ValueError):
                pass

    sender = threading.Thread(target=transmit, daemon=True)
    sender.start()
    stopper = threading.Thread(target=interrupt, daemon=True)
    stopper.start()
    def submit(token, chunks):
        notice("busy", state.destinations.get(token))
        worker.submit(token, chunks)

    state = HandsFree(submit, lambda text: outgoing.put({"op": "say", "text": text, "destination": state.delivery_destination}),
                     lambda: controls.put({"op": "stop"}), args.end_silence)

    state.destination_factory = Selection

    def callback(indata, frames, time_info, status):
        audio.put(indata[:, 0].copy())

    def show_state():
        print("止めています" if state.paused else "聞いています", flush=True)

    def beep():
        if not args.no_beep:
            frequency = 400 if state.paused else 1000
            t = np.arange(int(rate * 0.08)) / rate
            wave = (0.035 * np.sin(2 * np.pi * frequency * t) * np.sin(np.pi * t / 0.08)).astype("float32")
            try:
                sd.play(wave, rate, blocking=False)
            except Exception as exc:
                print(f"合図音を再生できません: {exc}", flush=True)

    try:
        control.__enter__()
        print("スペース=話す・送る（自動会話は停止／再開）、x=取消、q=終了", flush=True)
        vad_model.reset_states()
        indicator_active = False
        show_state()
        with sd.InputStream(samplerate=rate, channels=1, dtype="float32", blocksize=512,
                            device=args.device, callback=callback):
            while True:
                control.poll()
                if indicator_active and time.monotonic() - notice_at >= 10:
                    notice('start', destination)
                    notice_at = time.monotonic()
                try:
                    action = events.get_nowait()
                except queue.Empty:
                    action = None
                if action == "quit":
                    break
                if action in ("toggle", "cancel"):
                    state.toggle() if action == "toggle" else state.cancel()
                    notice("end", destination)
                    vad_model.reset_states()
                    # 停止前に届いた音を、再開後の声として扱わない。
                    while not audio.empty():
                        audio.get_nowait()
                    if action == "toggle":
                        beep()
                        show_state()
                    else:
                        print("今の発話を取り消しました。", flush=True)
                worker.drain(state)
                if state.chunks is None and not state.records and not state.pending and outgoing.empty() and not transmitting.is_set():
                    if indicator_active:
                        notice("end", destination)
                        indicator_active = False
                    destination = None
                try:
                    chunk = audio.get(timeout=0.02)
                except queue.Empty:
                    continue
                speech = False if state.paused else is_speech(vad_model, chunk, rate, args.threshold)
                before = state.chunks
                state.feed(chunk, len(chunk) / rate, speech)
                if before is None and state.chunks is not None:
                    destination = state.destination
                    notice("start", destination)
                    notice_at = time.monotonic()
                    indicator_active = True
    finally:
        notice("end", destination)
        closed.set()
        notices.put(None)
        notifier.join(1)
        outgoing.put(None)
        controls.put(None)
        worker.close()
        control.__exit__()


def main():
    from voice_claude.japanese_args import Parser
    parser = Parser(description="マイク音声→文字起こし→クリップボード")
    parser.add_argument("--model", "-m", default=None,
                        help="Whisperモデル (default: large-v3-turbo。手元に無ければ large-v2。--cpu のときは small)")
    parser.add_argument("--cpu", action="store_true",
                        help="GPU を使わず CPU で文字にする。VRAM 0。話し終わってから2〜3秒かかり、聞き間違いは増える")
    parser.add_argument("--language", "-l", default="ja",
                        help="言語コード (default: ja)")
    parser.add_argument("--device", "-d", type=int, default=None,
                        help="マイクデバイスID（--list-devicesで確認）")
    parser.add_argument("--list-devices", action="store_true",
                        help="利用可能なオーディオデバイス一覧を表示")
    parser.add_argument("--threshold", "-t", type=float, default=0.7,
                        help="VAD閾値 (default: 0.7, 高いほど厳しい=雑音を弾く)")
    parser.add_argument("--silence", type=float, default=5.0,
                        help="発話終了と判定する無音秒数 (default: 5.0)")
    parser.add_argument("--talk", action="store_true", help="押して話して Claude Code へ送信")
    parser.add_argument("--auto", action="store_true", help="--talk と併用し、声で自動的に録音・送信")
    parser.add_argument("--end-silence", type=float, default=1.2, help="自動会話を区切る無音秒数（既定1.2）")
    parser.add_argument("--compute", default="int8_float16", choices=["int8_float16", "float16"],
                        help="計算の精度。float16 は VRAM を約2倍使う (default: int8_float16)")
    parser.add_argument("--no-beep", action="store_true", help="録音の合図音を消す")
    parser.add_argument('--key', help='話すキー（Windows の既定 Win+Z、失敗時 Ctrl+Alt+Z）')
    parser.add_argument('--cancel-key', help='取消キー（Windows の既定 Win+X、失敗時 Ctrl+Alt+X）')
    args = parser.parse_args()
    if args.auto and not args.talk:
        parser.error("--auto は --talk と一緒に指定してください")
    if args.end_silence <= 0:
        parser.error("--end-silence は正の秒数を指定してください")

    global np, sd, pyperclip
    import numpy as np
    import sounddevice as sd
    import pyperclip

    if args.list_devices:
        print(sd.query_devices())
        return

    SAMPLE_RATE = 16000
    CHUNK_DURATION = 0.5  # VAD判定の単位（秒）
    CHUNK_SIZE = int(SAMPLE_RATE * CHUNK_DURATION)
    SILENCE_TIMEOUT = args.silence  # 無音がこの秒数続いたら発話終了と判定
    MIN_SPEECH_DURATION = 0.5  # 最低発話時間（秒）短すぎるノイズを除外
    PRE_BUFFER_DURATION = 1.0  # 発話検知前のバッファ（秒）冒頭の切れ防止

    # 重いモデルの読み込み前から二重起動を防ぐ。
    if args.talk:
        from voice_claude.ipc import Instance
        import atexit
        from voice_claude.controls import ignore_early_keys
        ignore_early_keys('音声入力は、まだ準備中です。今話した言葉は録音していません。準備ができたら知らせます。')
        instance = Instance('mic_stt-talk')
        try:
            instance.__enter__()
        except OSError:
            print('既に音声入力が起動しています。', flush=True)
            return
        atexit.register(instance.__exit__)

    # Whisperモデル読み込み（GPUのVRAMに応じてcompute_typeを自動選択）
    # 既定は turbo。large-v2 より 2〜3 倍速く、VRAM は 1.84GB → 1.17GB、
    # large-v2 は長めの文の終わりを落とすことがあった (README の「VRAM と速さ」)。版とハッシュを確かめた手元の複製を使う
    from voice_claude.assets import snapshot
    turbo = snapshot("large-v3-turbo")
    args.model = args.model or (str(snapshot("small")) if args.cpu and (snapshot("small") / "model.bin").is_file() else "small" if args.cpu else str(turbo) if (turbo / "model.bin").is_file() else "large-v2")
    import site
    _dll_handles = []
    if os.name == 'nt':
        for _site in site.getsitepackages():
            for _dir in [Path(_site) / 'torch' / 'lib', *Path(_site).glob('nvidia/*/bin')]:
                if _dir.is_dir():
                    _dll_handles.append(os.add_dll_directory(str(_dir)))
        try:
            import torch
        except ImportError:
            pass
    from faster_whisper import WhisperModel
    if args.cpu:
        print(f"CPU で文字にします → {args.model} (int8)")
        whisper_model = WhisperModel(args.model, device="cpu", compute_type="int8",
                                     cpu_threads=max(1, (os.cpu_count() or 2) // 2))
    else:
        import torch
        gpu_props = torch.cuda.get_device_properties(0)
        # 既定は int8_float16。float16 と比べて聞き取りも速さも変わらず、VRAM は 3.5GB → 1.8GB (実測)
        print(f"GPU: {gpu_props.name} ({gpu_props.total_memory / (1024 ** 3):.1f}GB) → {args.compute}")
        print(f"Whisperモデル読み込み中 ({args.model})...")
        whisper_model = WhisperModel(args.model, device="cuda", compute_type=args.compute)

    from stt_dictionary import load_dictionary_map, apply_dictionary, hotwords
    dictionary = load_dictionary_map()
    recognition_hotwords = hotwords()
    if dictionary:
        print(f"辞書で表記を直します（{len(dictionary)}語）")

    # VADモデル読み込み
    print("VADモデル読み込み中...")
    vad_model = load_vad_model()

    if args.talk:
        runner = run_auto if args.auto else run_talk
        runner(args, whisper_model, vad_model, dictionary, recognition_hotwords)
        return

    # ミュート状態
    muted = False
    running = True

    # キー入力スレッド
    def key_listener():
        nonlocal muted, running
        while running:
            try:
                # Windows
                import msvcrt
                if msvcrt.kbhit():
                    key = msvcrt.getch().decode("utf-8", errors="ignore").lower()
                    if key == "m":
                        muted = not muted
                        status = "ミュート" if muted else "ミュート解除"
                        print(f"\n[{status}]")
                    elif key == "q":
                        running = False
                        return
            except ImportError:
                # Linux/Mac
                import select
                if select.select([sys.stdin], [], [], 0.1)[0]:
                    key = sys.stdin.read(1).lower()
                    if key == "m":
                        muted = not muted
                        status = "ミュート" if muted else "ミュート解除"
                        print(f"\n[{status}]")
                    elif key == "q":
                        running = False
                        return
            import time
            time.sleep(0.1)

    key_thread = threading.Thread(target=key_listener, daemon=True)
    key_thread.start()

    # 音声バッファ
    audio_queue = queue.Queue()

    def audio_callback(indata, frames, time_info, status):
        if not muted:
            audio_queue.put(indata[:, 0].copy())

    print()
    print("=== マイク音声 → クリップボード ===")
    print(f"モデル: {args.model} / 言語: {args.language}")
    print(f"キー: m=ミュート切替 q=終了")
    print("===================================")
    print()
    print("話しかけてください...")

    try:
        with sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=CHUNK_SIZE,
            device=args.device,
            callback=audio_callback,
        ):
            from collections import deque
            speech_buffer = []
            silence_chunks = 0
            is_speaking = False
            silence_limit = int(SILENCE_TIMEOUT / CHUNK_DURATION)
            min_speech_chunks = int(MIN_SPEECH_DURATION / CHUNK_DURATION)
            pre_buffer_size = int(PRE_BUFFER_DURATION / CHUNK_DURATION)
            pre_buffer = deque(maxlen=pre_buffer_size)

            while running:
                try:
                    chunk = audio_queue.get(timeout=0.5)
                except queue.Empty:
                    continue

                speech_detected = is_speech(vad_model, chunk, SAMPLE_RATE, args.threshold)

                if speech_detected:
                    if not is_speaking:
                        is_speaking = True
                        # 事前バッファを先頭に入れて冒頭の切れを防止
                        speech_buffer = list(pre_buffer)
                        silence_chunks = 0
                        print("* ", end="", flush=True)
                    speech_buffer.append(chunk)
                    silence_chunks = 0
                elif is_speaking:
                    # 発話中の無音 → バッファに追加しつつ無音カウント
                    speech_buffer.append(chunk)
                    silence_chunks += 1

                    if silence_chunks >= silence_limit:
                        # 発話終了 → 文字起こし
                        is_speaking = False
                        reset_states = getattr(vad_model, "reset_states", None)
                        if callable(reset_states):
                            reset_states()

                        if len(speech_buffer) < min_speech_chunks:
                            print("(短すぎるのでスキップ)")
                            continue

                        audio_data = np.concatenate(speech_buffer)
                        duration = len(audio_data) / SAMPLE_RATE
                        print(f"({duration:.1f}秒) → ", end="", flush=True)

                        # 文字起こし
                        segments, info = whisper_model.transcribe(
                            audio_data,
                            hotwords=recognition_hotwords,
                            beam_size=5,
                            language=args.language,
                            no_repeat_ngram_size=3,
                            condition_on_previous_text=False,
                            repetition_penalty=1.2,
                            vad_filter=True,
                            compression_ratio_threshold=2.0,
                            log_prob_threshold=-0.8,
                            no_speech_threshold=0.6,
                        )
                        text = "".join(seg.text for seg in segments).strip()
                        # ループ/繰り返しハルシネーションを圧縮
                        text = dedupe_repetitions(text)
                        # 辞書で表記を補正
                        text = apply_dictionary(text, dictionary)

                        if text:
                            pyperclip.copy(text)
                            print(f"「{text}」 → クリップボード")
                        else:
                            print("(認識できず)")
                else:
                    # 発話前の無音 → 事前バッファに蓄積
                    pre_buffer.append(chunk)

    except KeyboardInterrupt:
        pass

    running = False
    print("\n終了しました。")


if __name__ == "__main__":
    main()
