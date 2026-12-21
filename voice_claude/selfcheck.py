"""マイクもキーボードも使わない、独立した音声往復点検。"""
import argparse
import datetime
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.request
import wave

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from voice_claude import assets, runtimes, voices

TEXTS = ['設定を保存しました。', 'Python 3.13 と uv で、1.5〜1.7秒かかります。']
IDS = ['E1', 'E2', 'E3', 'E4', 'E5', 'S1', 'S2', 'S3', 'T1', 'T2', 'P1']
NAMES = ['機体の情報', '道具', '置き場所', '実行環境', 'モデル', '声の係を起動', '声にする', '声の係を停止', '聞き取り', '文字の比較', '再生']


def redact(value):
    text = str(value)
    for home in (str(Path.home()), os.environ.get('USERPROFILE', '')):
        if home:
            text = text.replace(home, '%USERPROFILE%' if '\\' in home else '~')
    text = re.sub(r'[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s"\']+', '%USERPROFILE%', text, flags=re.I)
    # ユーザーのホームディレクトリを伏せる。
    text = re.sub(r'/(?:home|Users)/[^/\s"\']+', lambda m: m.group(0) if os.path.ismount(m.group(0)) else '~', text)
    for key, secret in os.environ.items():
        if re.search(r'token|secret|password|api_key', key, re.I) and len(secret) >= 4:
            text = text.replace(secret, '[非表示]')
    return re.sub(r'(?i)(token|secret|password|api_key)(["\s:=]+)[^\s,}\"]+', r'\1\2[非表示]', text)


class Children:
    def __init__(self):
        self.processes = []

    def start(self, command, log, **kwargs):
        flags = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
        p = subprocess.Popen(list(map(str, command)), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, **flags, **kwargs)
        self.processes.append(p)
        return p

    def stop(self, p, windows=None):
        windows = os.name == 'nt' if windows is None else windows
        if windows:
            subprocess.run(['taskkill', '/PID', str(p.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        else:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        p.wait(timeout=10)

    def close(self):
        for p in reversed(self.processes):
            self.stop(p)
        self.processes.clear()

    def run(self, command, timeout=10, **kwargs):
        with tempfile.TemporaryFile() as log:
            p = self.start(command, log, **kwargs)
            try:
                p.wait(timeout=timeout)
            finally:
                self.stop(p)
                self.processes.remove(p)
            log.seek(0)
            output = log.read().decode('utf-8', errors='replace')
            if p.returncode:
                raise RuntimeError(output or f'終了コード {p.returncode}')
            return output


def distance(source, target):
    def clean(s):
        s = unicodedata.normalize('NFKC', s).casefold().replace('〜', 'から').replace('~', 'から')
        return ''.join(c for c in s if not c.isspace() and not unicodedata.category(c).startswith('P'))
    a, b = clean(source), clean(target)
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        new = [i]
        for j, y in enumerate(b, 1):
            new.append(min(new[-1] + 1, row[j] + 1, row[j - 1] + (x != y)))
        row = new
    return row[-1] / max(1, len(a))


def gpu(children):
    if not shutil.which('nvidia-smi'):
        return '無し'
    return children.run(['nvidia-smi', '--query-gpu=name,driver_version,memory.total,memory.free,memory.used', '--format=csv,noheader,nounits']).strip()


def default_out(windows=None):
    windows = os.name == 'nt' if windows is None else windows
    base = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'claude-voice' if windows else Path.home() / '.local/state/claude-voice'
    return base / 'selfcheck' / datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')


STT = '''import json,sys,time
import os, sys, site
from pathlib import Path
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
t=time.monotonic()
m=WhisperModel(sys.argv[1], device=sys.argv[2], compute_type='int8' if sys.argv[2]=='cpu' else 'int8_float16', local_files_only=True)
r={'load_seconds':time.monotonic()-t,'items':[]}
for path in sys.argv[4:]:
 t=time.monotonic(); segments,_=m.transcribe(path,language='ja',beam_size=5)
 r['items'].append({'text': ''.join(s.text for s in segments).strip(),'seconds':time.monotonic()-t})
open(sys.argv[3],'w',encoding='utf-8').write(json.dumps(r,ensure_ascii=False))
'''

# SBV2 に常駐用の受け口ファイルを作らせず、点検専用 HTTP の中だけで使う。
SBV = '''import sys,json,io
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from voice_claude import assets
import torch
import numpy as np
import scipy.io.wavfile as wav
from style_bert_vits2.constants import Languages
from style_bert_vits2.nlp import bert_models
from style_bert_vits2.tts_model import TTSModel
from http.server import HTTPServer,BaseHTTPRequestHandler
store=assets.Store(); files=store.files(sys.argv[3]); device=sys.argv[4]
bert=store.target(next(f for f in files if f.get('repo','').startswith('ku-nlp/'))).parent
bert_models.load_model(Languages.JP,pretrained_model_name_or_path=str(bert),device_map=device)
bert_models.load_tokenizer(Languages.JP,pretrained_model_name_or_path=str(bert))
fs=[f for f in files if not f.get('repo','').startswith('ku-nlp/')]
def get(suffix): return store.target(next(f for f in fs if f['path'].endswith(suffix)))
m=TTSModel(model_path=get('.safetensors'),config_path=get('config.json'),style_vec_path=get('style_vectors.npy'),device=device)
class Handler(BaseHTTPRequestHandler):
 def do_GET(self):
  self.send_response(200); self.end_headers(); self.wfile.write(b'{}')
 def do_POST(self):
  data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
  sr,a=m.infer(text=data['text'],language=Languages.JP,speaker_id=0,sdp_ratio=0,noise=0,noise_w=0,length=1,style='Neutral',style_weight=0)
  buf=io.BytesIO(); wav.write(buf,sr,a); self.send_response(200); self.end_headers(); self.wfile.write(buf.getvalue())
HTTPServer(('127.0.0.1',int(sys.argv[2])),Handler).serve_forever()
'''


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--voice', default='calm')
    parser.add_argument('--no-vram', action='store_true', help='声 (ami) も聞き取り (small) も CPU')
    parser.add_argument('--low-vram', action='store_true', help='声は ami を CPU で、聞き取りだけ GPU (claude-voice --low-vram と同じ)')
    parser.add_argument('--play', action='store_true')
    parser.add_argument('--out', type=Path, default=None)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    out = args.out or default_out()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        print('保存先に既存ファイルがあります。別の保存先を指定してください。')
        return 2
    children = Children()
    report = {'voice': ('ami' if (args.no_vram or args.low_vram) and voices.resolve(args.voice)[0] not in voices.CPU_BACKENDS else args.voice), 'checks': []}
    code = 0
    def check(id, operation):
        t = time.monotonic()
        try:
            ok, detail = operation()
            result = '合格' if ok else '不合格'
        except Exception as exc:
            result, detail = '不合格', str(exc)
            if id in ('S1', 'T1'):
                with (out / ('voice.log' if id == 'S1' else 'stt.log')).open('a', encoding='utf-8') as log:
                    log.write(redact(str(exc)) + '\n')
        report['checks'].append(dict(id=id, name=NAMES[IDS.index(id)], result=result, seconds=round(time.monotonic()-t, 3), detail=detail))
        print(f'{id} {NAMES[IDS.index(id)]}: {result}', flush=True)
        return result == '合格'
    def skip(id, reason):
        report['checks'].append(dict(id=id, name=NAMES[IDS.index(id)], result='飛ばした', seconds=0, detail=reason))
    try:
        voice = report['voice']; backend, style = voices.resolve(voice)
        model = assets.stt_name(args.no_vram)
        store = assets.Store()
        def machine():
            disks = {}
            for name, path in [('envs', runtimes.envs_dir()), ('models', assets.models_dir())]:
                while not path.exists() and path != path.parent:
                    path = path.parent
                disks[name] = {'path': str(path), 'free_bytes': shutil.disk_usage(path).free}
            ram = None
            if os.name == 'nt':
                import ctypes
                class Memory(ctypes.Structure):
                    _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [(x, ctypes.c_ulonglong) for x in ['total', 'available', 'page', 'freepage', 'virtual', 'freevirtual', 'extended']]
                m = Memory(); m.length = ctypes.sizeof(m); ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)); ram = m.total
            else:
                ram = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')
            ok = True
            try: graphics = gpu(children)
            except Exception as exc: graphics = str(exc); ok = False
            from voice_claude.windows_policy import state
            return ok, dict(smart_app_control=state(), os=platform.platform(), python=sys.version, cpu=platform.processor() or platform.machine(), ram_bytes=ram, gpu=graphics, disks=disks)
        check('E1', machine)
        def tools():
            values = {}; ok = True
            for tool in ['uv', 'git', 'ffplay', 'ffmpeg', 'claude', 'codex'] + (['py'] if os.name == 'nt' else []):
                try:
                    path = shutil.which(tool)
                    if not path:
                        if tool == 'codex':
                            values[tool] = '無し (任意。codex-voice を使うときだけ要る)'; continue
                        raise RuntimeError('無し。Windows手順書.md の 1 章で入れる')
                    values[tool] = children.run([path, '-0p' if tool == 'py' else '-version' if tool in ('ffplay', 'ffmpeg') else '--version'])
                except Exception as exc:
                    values[tool] = str(exc); ok = False
            return ok, values
        check('E2', tools)
        check('E3', lambda: (all(str(p).isascii() for p in [runtimes.envs_dir(), assets.models_dir()]), {k: {'path': str(p), 'ascii': str(p).isascii()} for k,p in [('envs', runtimes.envs_dir()), ('models', assets.models_dir())]}))
        found = {}
        def environments():
            for name in [runtimes.selected(voice), 'stt']:
                # find の内部 import 検査も子プロセスの時間制限と後始末の対象にする。
                text = children.run([sys.executable, '-c', 'import sys; sys.path.insert(0,sys.argv[1]); from voice_claude import runtimes; print(runtimes.find(sys.argv[2]) or "")', ROOT, name], 180)
                found[name] = text.strip()
            return all(found.values()), dict(found, 案内='不足時は claude-voice --setup を先に')
        check('E4', environments)
        ready = {}
        def models():
            for name in [assets.selected_voice(voice), model]: ready[name] = store.missing(name)
            return not any(ready.values()), dict(ready, 案内='不足時は claude-voice --setup を先に')
        check('E5', models)
        server = None; wavs = []; url = None
        def start():
            nonlocal server, url
            name = runtimes.selected(voice)
            if not found.get(name) or ready.get(assets.selected_voice(voice), 1): raise RuntimeError('claude-voice --setup を先に')
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0)); port = sock.getsockname()[1]
            url = f'http://127.0.0.1:{port}'
            python = Path(found[name]); directory = python.parent.parent
            if backend == 'irodori':
                directory = directory.parent
                command, extra = [python, directory / 'irodori_server.py', '--port', port], {}
            elif backend == 'sbv2':
                # venv はソースの中 (<ソース>/venv) にあるとは限らないので、style_bert_vits2 があるフォルダを探す
                sources = [os.environ.get('SBV2_DIR'), python.parent.parent.parent, runtimes.directory('sbv2'),
                           ROOT / 'Style-Bert-VITS2', Path.home() / 'tts' / 'Style-Bert-VITS2']
                directory = next((Path(s) for s in sources if s and (Path(s) / 'style_bert_vits2').is_dir()), None)
                if directory is None: raise RuntimeError('Style-Bert-VITS2 の本体が見つかりません。claude-voice --setup --low-vram を先に')
                command, extra = [python, '-c', SBV, ROOT, port, voice, 'cpu' if (args.no_vram or args.low_vram) else 'cuda'], {}
            else:
                spec = voices.server_command(backend, port)
                if not spec: raise RuntimeError('claude-voice --setup を先に')
                command, directory, extra = spec
            env = dict(os.environ, **extra); env.update(assets.environment(assets.selected_voice(voice), store))
            env.update(HF_HUB_DISABLE_XET='1', PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1')
            if os.name != 'nt': env.pop('LD_LIBRARY_PATH', None)
            if backend in ('irodori', 'sun', 'luna') and shutil.which('nvidia-smi'):
                try:
                    probe = 'import torch;print(torch.cuda.get_device_name(0), torch.cuda.get_device_capability(0), "bf16:", torch.cuda.is_bf16_supported())'
                    bf16 = children.run([python, '-c', probe], 120, env=env).strip().splitlines()[-1]
                except Exception as exc:
                    bf16 = f'確かめられません: {exc}'
            else:
                bf16 = '対象外'
            try: before = gpu(children)
            except Exception as exc: before = str(exc)
            t = time.monotonic()
            with (out / 'voice.log').open('wb') as log: server = children.start(command, log, cwd=directory, env=env)
            while time.monotonic()-t < 180:
                if server.poll() is not None:
                    from voice_claude.windows_policy import explain
                    lines = (out / 'voice.log').read_text(encoding='utf-8', errors='replace').splitlines()
                    last = next((line for line in reversed(lines) if line.strip()), 'エラーの記録なし')
                    raise RuntimeError('声の係が終了しました: ' + last + ' ' + explain('\n'.join(lines[-80:])))
                try:
                    with urllib.request.urlopen(url+'/health', timeout=1) as r: r.read()
                    try: after = gpu(children)
                    except Exception as exc: after = str(exc)
                    delta = None
                    try:
                        delta = [float(a.rsplit(',',1)[-1])-float(b.rsplit(',',1)[-1]) for a,b in zip(after.splitlines(),before.splitlines())]
                    except ValueError: pass
                    return True, {'ready_seconds': time.monotonic()-t, 'gpu_bf16': bf16, 'gpu_before': before, 'gpu_after': after, 'vram_delta_mib': delta}
                except OSError: time.sleep(.2)
            children.stop(server)
            raise TimeoutError('起動が180秒で時間切れ')
        started = check('S1', start)
        def synth():
            items = []
            for i, text in enumerate(TEXTS):
                t = time.monotonic(); path = out / f'sentence-{i+1}.wav'
                try:
                    # HTTP も別プロセスで実行し、応答が続く場合にも120秒で止める。
                    script = 'import urllib.request,sys; r=urllib.request.Request(sys.argv[1],data=sys.argv[2].encode(),headers={"Content-Type":"application/json"}); open(sys.argv[3],"wb").write(urllib.request.urlopen(r,timeout=120).read())'
                    children.run([sys.executable, '-c', script, url+'/synth', json.dumps({'text':text,'style':style}), path], 120)
                    # float WAV にも対応する標準ライブラリの RIFF 読み取り。
                    import struct
                    data = path.read_bytes(); pos = 12; rate = size = None
                    if data[:4] != b'RIFF' or data[8:12] != b'WAVE': raise ValueError('WAV ではありません')
                    while pos+8 <= len(data):
                        tag=data[pos:pos+4]; n=struct.unpack_from('<I',data,pos+4)[0]
                        if tag == b'fmt ': rate=struct.unpack_from('<I',data,pos+16)[0]
                        if tag == b'data': size=n
                        pos += 8+n+(n%2)
                    if not rate or not size: raise ValueError('音声が空です')
                    wavs.append(path); items.append({'text':text,'seconds':time.monotonic()-t,'audio_seconds':size/rate,'wav':str(path)})
                except Exception as exc: items.append({'text':text,'error':str(exc)})
            return len(wavs)==2, items
        if started: check('S2', synth)
        else: skip('S2', '声の係を起動できませんでした')
        def stop():
            children.stop(server); children.processes.remove(server)
            return server.poll() is not None, '専用プロセスグループを停止しました'
        if server: check('S3', stop)
        else: skip('S3', '起動した係はありません')
        transcripts = {}
        def transcribe():
            nonlocal transcripts
            if not found.get('stt') or ready.get(model, 1): raise RuntimeError('claude-voice --setup を先に')
            target = out / 'transcript.json'
            env = runtimes.runtime_env(found['stt']); env.update(assets.environment(model, store)); env['PYTHONDONTWRITEBYTECODE']='1'
            log = children.run([found['stt'], '-c', STT, assets.snapshot(model, store), 'cpu' if args.no_vram else 'cuda', target, *wavs], 300, env=env)
            (out/'stt.log').write_text(redact(log), encoding='utf-8')
            transcripts = json.loads(target.read_text(encoding='utf-8'))
            return True, transcripts
        if wavs: check('T1', transcribe)
        else: skip('T1', '音声がありません')
        def compare():
            items = [{'source':TEXTS[int(p.stem.split('-')[-1])-1], 'recognized':v['text'], 'ratio':distance(TEXTS[int(p.stem.split('-')[-1])-1],v['text'])} for p,v in zip(wavs,transcripts['items'])]
            return len(items)==2 and all(i['ratio']<=.15 for i in items), items
        if transcripts: check('T2', compare)
        else: skip('T2', '聞き取り結果がありません')
        if args.play and wavs:
            check('P1', lambda: (all(children.run(['ffplay','-nodisp','-autoexit',str(p)],120) is not None for p in wavs), '鳴らした（聞こえたかは利用者が判断）'))
        else: skip('P1', '再生の指定がない、または音声がありません')
    except (KeyboardInterrupt, Exception) as exc:
        code = 2; report['interrupted'] = str(exc) or '中断しました'
    finally:
        try: children.close()
        except Exception as exc: code=2; report['cleanup_error']=str(exc)
        for id in IDS:
            if not any(c['id']==id for c in report['checks']): skip(id,'途中で止まりました')
        code = code or int(any(c['result']=='不合格' for c in report['checks']))
        report['exit_code']=code
        for path in out.glob('*.log'):
            path.write_text(redact(path.read_text(encoding='utf-8',errors='replace')),encoding='utf-8')
        for path in out.glob('*.json'):
            path.write_text(redact(path.read_text(encoding='utf-8')),encoding='utf-8')
        payload=redact(json.dumps(report,ensure_ascii=False,indent=2))
        (out/'selfcheck.json').write_text(payload,encoding='utf-8')
        print(f'点検終了: 終了コード {code}、保存先 {redact(out)}')
        if args.json: print(payload)
    return code


if __name__ == '__main__':
    sys.exit(main())
