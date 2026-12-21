#!/usr/bin/env python3
"""Kitten TTS 2 Mini を CPU で常駐させる小さなサーバ。

**Irodori サーバ (irodori_server.py, :5001) と同じ口**にしてあるので、
`clip_tts.py` からは URL を差し替えるだけで使える。

    POST /synth   {"text": "...", "style": "声の名前"}  → WAV のバイト列
    GET  /styles  → {"声の名前": "説明", ...}
    GET  /health  → {"ok": true, ...}

**なぜ足したか**: Irodori (GPU) は画像や動画の生成と VRAM を取り合う。
Kitten は **CPU だけで実時間の約 3 倍速**なので、GPU が塞がっていても読み上げられる
(いずれも実測)。

起動:
    ~/ai-tools/kitten-tts/.venv/bin/python kitten_server.py [--port 5002]

⚠ 読み込みに 40 秒ほどかかる (モデルは HF キャッシュから)。常駐させて使う前提。
"""
import argparse
import io
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


SR = 24000
_model = None
_voices = {}
_lock = threading.Lock()


def load():
    """モデルを読む。日本語の声の一覧も作る。"""
    global _model, _voices
    from kittenml import KittenTTS  # 重いので遅延読み込み
    t0 = time.monotonic()
    _model = KittenTTS("KittenML/kitten-tts-2-mini", weights="int8")
    try:
        _voices = {v["name"]: v.get("description", "") for v in _model.voices("ja")}
    except Exception:
        _voices = {n: "" for n in getattr(_model, "available_voices", [])}
    print(f"[kitten] 読み込み {time.monotonic() - t0:.1f} 秒 / 声 {list(_voices)}", flush=True)


def synth(text, style):
    import numpy as np
    import soundfile as sf
    name = style if style in _voices else (next(iter(_voices)) if _voices else None)
    with _lock:                       # ONNX は並行に叩かない
        audio = _model.generate(text, voice=name)
    buf = io.BytesIO()
    sf.write(buf, np.asarray(audio), SR, format="WAV", subtype="PCM_16")
    return buf.getvalue()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/") in ("/styles", "/voices"):
            self._send(200, json.dumps(_voices, ensure_ascii=False).encode())
        elif self.path.rstrip("/") == "/health":
            self._send(200, json.dumps({"ok": _model is not None}).encode())
        else:
            self._send(404, b'{"error":"not found"}')

    def do_POST(self):
        if self.path.rstrip("/") != "/synth":
            return self._send(404, b'{"error":"not found"}')
        n = int(self.headers.get("Content-Length") or 0)
        try:
            d = json.loads(self.rfile.read(n) or b"{}")
            wav = synth(d.get("text", ""), d.get("style", ""))
        except Exception as e:
            return self._send(500, json.dumps({"error": str(e)}, ensure_ascii=False).encode())
        self._send(200, wav, "audio/wav")

    def log_message(self, fmt, *a):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5002)
    ap.add_argument("--host", default="127.0.0.1")
    a = ap.parse_args()
    load()
    print(f"[kitten] http://{a.host}:{a.port} で待機", flush=True)
    try:
        ThreadingHTTPServer((a.host, a.port), H).serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)
