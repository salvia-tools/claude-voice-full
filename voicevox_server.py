#!/usr/bin/env python3
"""VOICEVOX core 0.17.1 の CPU 専用サーバー。許可した声だけを提供する。"""
import argparse
import array
import functools
import io
import json
import math
import os
from pathlib import Path
import sys
import threading
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from voice_claude.voices import VOICEVOX
from voice_claude import assets

_model = None
_loaded = set()
_lock = threading.Lock()
DEFAULT_STYLE = os.environ.get('VOICEVOX_STYLE', 'nemo1')


# 声ごとの平均の大きさ (dB)。10 文で実測。calm は約 -14 で、そのままだと VOICEVOX だけ小さい。
LEVELS = {'nemo1': -20.7, 'nemo2': -21.7, 'nemo3': -22.5, 'nemo4': -20.8, 'nemo5': -22.8, 'nemo6': -22.8,
          'nemo-m1': -21.7, 'nemo-m2': -22.1, 'nemo-m3': -22.2, 'zundamon': -24.6, 'metan': -23.6,
          'tsumugi': -22.8, 'sora': -22.3, 'himari': -22.2}
TARGET = -15.5


@functools.lru_cache(maxsize=None)
def _gain_table(gain):
    """16 ビットの値ごとの行き先。大きい山だけ丸めて、音割れを防ぐ。"""
    table = []
    for value in range(-32768, 32768):
        x = abs(value) / 32768 * gain
        if x > 0.75:
            x = 0.75 + 0.22 * math.tanh((x - 0.75) / 0.22)
        table.append(int(math.copysign(x * 32767, value)))
    return table


def louder(data, level):
    """文ごとでなく声ごとに決まった倍率で持ち上げる (文によって大きさが変わらないように)。"""
    table = _gain_table(10 ** ((TARGET - level) / 20))
    with wave.open(io.BytesIO(data)) as source:
        params, frames = source.getparams(), array.array('h', source.readframes(source.getnframes()))
    if sys.byteorder == 'big':
        frames.byteswap()
    frames = array.array('h', [table[value + 32768] for value in frames])
    if sys.byteorder == 'big':
        frames.byteswap()
    result = io.BytesIO()
    with wave.open(result, 'wb') as target:
        target.setparams(params)
        target.writeframes(frames.tobytes())
    return result.getvalue()


def style_info(style):
    if style.startswith('voicevox:'):
        style = style.split(':', 1)[1]
    if style not in VOICEVOX:
        raise ValueError('unknown style')
    return style, VOICEVOX[style]


def ensure_model(style):
    name, (_, model, _) = style_info(style)
    if model in _loaded:
        return
    from voicevox_core.blocking import VoiceModelFile
    directory = os.environ.get('VOICEVOX_MODELS_DIR')
    if not directory:
        assets.ensure(name)
        directory = assets.models_dir() / 'voicevox/models'
    path = Path(directory) / (model + '.vvm')
    if not path.is_file() and Path(directory) == assets.models_dir() / 'voicevox/models':
        assets.ensure(name)
    with VoiceModelFile.open(str(path)) as f:
        _model.load_voice_model(f)
    _loaded.add(model)


def load(style=DEFAULT_STYLE):
    global _model
    from voicevox_core.blocking import Onnxruntime, OpenJtalk, Synthesizer
    style_info(style)
    env = assets.environment(style)
    ort = os.environ.get('VOICEVOX_ONNXRUNTIME', env['VOICEVOX_ONNXRUNTIME'])
    dic = os.environ.get('VOICEVOX_DICT_DIR', env['VOICEVOX_DICT_DIR'])
    if not os.environ.get('VOICEVOX_MODELS_DIR'):
        assets.ensure(style)
    try:
        count = len(os.sched_getaffinity(0))
    except AttributeError:
        count = os.cpu_count() or 1
    _model = Synthesizer(Onnxruntime.load_once(filename=ort), OpenJtalk(dic),
                         acceleration_mode='CPU', cpu_num_threads=max(1, min(6, count)))
    ensure_model(style)
    print('使用する声: ' + VOICEVOX[style][2], flush=True)


def synth(text, style, speed=1.0):
    name, (sid, _, _) = style_info(style)
    with _lock:
        ensure_model(name)
        query = _model.create_audio_query(text, sid)
        query.speed_scale = speed
        # core の synthesis は WAV PCM16 を返す。
        return louder(_model.synthesis(query, sid), LEVELS[name])


class Handler(BaseHTTPRequestHandler):
    def send_body(self, body, ctype='application/json'):
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == '/health':
            self.send_body(json.dumps({'ok': _model is not None}).encode())
        elif self.path == '/styles':
            self.send_body(json.dumps({'styles': {n: v[2] for n, v in VOICEVOX.items()},
                                       'default': DEFAULT_STYLE, 'speed': True}, ensure_ascii=False).encode())
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != '/synth':
            self.send_error(404)
            return
        try:
            data = json.loads(self.rfile.read(int(self.headers.get('Content-Length', 0))) or b'{}')
            text = (data.get('text') or '').strip()
            speed = data.get('speed', 1.0)
            if not text:
                self.send_error(400, 'text required')
                return
            if isinstance(speed, bool) or not isinstance(speed, (int, float)) or not math.isfinite(speed) or not 0.5 <= speed <= 2:
                self.send_error(400, 'invalid speed')
                return
            style = data.get('style', DEFAULT_STYLE)
            try:
                style_info(style)
            except (ValueError, AttributeError):
                self.send_error(400, 'unknown style')
                return
            self.send_body(synth(text, style, speed), 'audio/wav')
        except Exception as exc:
            msg = (str(exc).splitlines() or ['synth error'])[0][:120]
            self.send_error(500, msg.encode('ascii', 'replace').decode('ascii'))

    def log_message(self, *args):
        pass


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=5005)
    parser.add_argument('--style', default=DEFAULT_STYLE, choices=VOICEVOX)
    args = parser.parse_args()
    DEFAULT_STYLE = args.style
    load(args.style)
    ThreadingHTTPServer(('127.0.0.1', args.port), Handler).serve_forever()
