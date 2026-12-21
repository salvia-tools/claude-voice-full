"""選べる声の一覧と、声ごとのサーバーの起動のしかた。clip_tts と claude-voice の両方が使う。"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORTS = {'irodori': 5001, 'kitten': 5002, 'luna': 5003, 'sun': 5004, 'voicevox': 5005}

# 名前, 仕組み, サーバーに渡す声の名前 (sbv2 はモデル番号), 性別, 説明
VOICES = [
    ('calm', 'irodori', 'calm', '女性', '落ち着いた声。抑揚が自然（既定）'),
    ('bright', 'irodori', 'bright', '女性', '高く明るいアニメ声'),
    ('sun', 'sun', 'calm', '女性', 'calm に近い声。新しい版'),
    ('luna', 'luna', 'calm', '女性', 'calm に近い声。合成が一番速い'),
    ('sbv2', 'sbv2', '0', '女性', 'あみたろ。高めで淡々、聞き取りやすい'),
    ('f1', 'sbv2', '1', '女性', '感情が豊か、芝居調'),
    ('f2', 'sbv2', '2', '女性', '感情が豊か、劇場調。長い会話には強め'),
    ('m1', 'sbv2', '3', '男性', '芝居調。味はあるが少し聞き取りにくい'),
    ('m2', 'sbv2', '4', '男性', '芝居調。男性ではこちらが聞きやすい'),
    ('ami', 'sbv2', '5', '女性', '小春音アミ。自然で、長く聞いても楽'),
    ('sakura', 'kitten', 'Sakura', '女性', '普通の高さ'),
    ('haruka', 'kitten', 'Haruka', '女性', '少し低め、抑揚は小さい'),
    ('yuki', 'kitten', 'Yuki', '女性', 'かなり低め。アオイと同じくらい'),
    ('aoi', 'kitten', 'Aoi', '女性', 'かなり低く、男性のように聞こえる'),
    ('haruto', 'kitten', 'Haruto', '男性', '低く、抑揚は小さい'),
]

# 選択を許す声だけを列挙する。モデル内のほかのスタイルは公開しない。
VOICEVOX = {}
for name, sid, model, label, gender in (
    *[(f'nemo{i+1}', sid, 'n0', 'VOICEVOX Nemo 女声'+str(i+1), '女性') for i, sid in enumerate([10005,10007,10004,10003,10008,10006])],
    *[(f'nemo-m{i+1}', sid, 'n0', 'VOICEVOX Nemo 男声'+str(i+1), '男性') for i, sid in enumerate([10001,10000,10002])],
    ('zundamon',3,'0','VOICEVOX:ずんだもん','女性'),
    ('metan',2,'0','VOICEVOX:四国めたん','女性'),
    ('tsumugi',8,'0','VOICEVOX:春日部つむぎ','女性'),
    ('sora',16,'2','VOICEVOX:九州そら','女性'),
    ('himari',14,'1','VOICEVOX:冥鳴ひまり','女性'),
):
    VOICEVOX[name] = (sid, model, label)
    VOICES.append((name, 'voicevox', name, gender, label+'（利用時に表記が必要）'))

# 仕組みごとの VRAM と、話し始めるまでの時間 (GPU / CPU)。VRAM 24GB の GPU と 6 コアの CPU で測った目安
COST = {'irodori': ('2.0GB', '約1秒', '×'), 'sun': ('2.4GB', '約1秒', '×'), 'luna': ('2.4GB', '0.5秒', '×'),
        'sbv2': ('2.0GB', '0.3秒', '1〜2.6秒'), 'kitten': ('0', '1〜2秒', '1〜2秒')}
COST['voicevox'] = ('0', '約0.5〜1.5秒', '約0.5〜1.5秒')
CPU_BACKENDS = ('sbv2', 'kitten', 'voicevox')   # VRAM を使わずに話せる仕組み


def pad(text, width):
    """全角を2桁として右を空ける (画面で列をそろえる)"""
    return text + ' ' * max(0, width - sum(2 if ord(c) > 0x2e80 else 1 for c in text))


def resolve(name):
    """声の名前から (仕組み, 声) を返す。kitten:Yuki や sun:bright の書き方もできる。
    一覧に無い名前は、voices/ に置いた見本の声として Irodori に渡す。"""
    key = name.strip()
    for short, backend, style, *_ in VOICES:
        if key.lower() == short:
            return backend, style
    if ':' in key:
        backend, style = key.split(':', 1)
        backend = backend.lower()
        if backend == 'voicevox':
            if style.lower() not in VOICEVOX:
                raise ValueError(f'許可されていない声です: {name}')
            return backend, style.lower()
        if backend == 'kitten':
            return backend, style.capitalize() or 'Yuki'
        if backend in ('sun', 'luna', 'irodori'):
            return backend, style or 'calm'
        if backend == 'sbv2':
            return backend, style or '0'
        raise ValueError(f'知らない声です: {name}')
    return 'irodori', key


def known(name):
    """打ち間違いを、裏で起動する前に見つける。"""
    try:
        backend, style = resolve(name)
    except ValueError:
        return False
    if backend == 'voicevox':
        return style in VOICEVOX
    if backend == 'kitten':
        return any(v[1] == 'kitten' and v[2] == style for v in VOICES)
    if backend == 'sbv2':
        return style in tuple('012345')
    return (ROOT / 'voices' / f'{style}.wav').is_file()


def table():
    """全部の声。1行に、性別・重さ・話し始めるまでの時間・VRAM を使わない話し方・特徴。"""
    lines = ['  ' + pad('名前', 10) + pad('性別', 6) + pad('VRAM', 7) + pad('話し始め', 16) + pad('VRAM 0 なら', 16) + '特徴']
    for name, backend, _, gender, text in VOICES:
        vram, gpu, cpu = COST[backend]
        lines.append('  ' + pad(name, 10) + pad(gender, 6) + pad(vram, 7) + pad(gpu, 16) + pad(cpu, 16) + text)
    lines.append('  話し始めは VRAM 24GB の GPU と 6 コアの CPU で測った目安です。GPU や CPU が遅いと、この数倍かかります。')
    return '\n'.join(lines)


def _first(paths):
    for path in paths:
        if path and Path(path).exists():
            return Path(path)
    return None


def _runtime_directory(paths, windows):
    return next((Path(p) for p in paths if p and _python(p, windows)), None)


def _python(directory, windows):
    names = ('Scripts/pythonw.exe', 'Scripts/python.exe') if windows else ('bin/python',)
    return _first(Path(directory) / '.venv' / name for name in names)


def server_command(backend, port, windows=None):
    """サーバーの (コマンド, 作業フォルダ, 足す環境変数)。入っていなければ None。"""
    windows = os.name == 'nt' if windows is None else windows
    from . import runtimes
    home = Path.home() / 'ai-tools'
    if backend == 'voicevox':
        python = runtimes.find('voicevox')
        return ([str(python), str(ROOT / 'voicevox_server.py'), '--port', str(port)], str(ROOT), {}) if python else None
    if backend == 'kitten':
        directory = _runtime_directory([os.environ.get('KITTEN_DIR'), home / 'kitten-tts', runtimes.directory('kitten')], windows)
        python = directory and _python(directory, windows)
        return ([str(python), str(ROOT / 'kitten_server.py'), '--port', str(port)], str(directory), {}) if python else None
    if backend in ('sun', 'luna'):
        directory = _runtime_directory([os.environ.get('IRODORI_V41_DIR'), home / 'Irodori-TTS-v41', runtimes.directory('irodori-v41')], windows)
        python = directory and _python(directory, windows)
        if not python:
            return None
        model = 'Irodori-TTS-v4.1-Small-' + backend.upper()
        env = {'PYTHONPATH': str(directory), 'IRODORI_REPO': 'summerAIO/' + model,
               'IRODORI_STEPS': '4' if backend == 'luna' else '24',
               'IRODORI_CKPT': os.environ.get('IRODORI_CKPT', '')}
        return [str(python), str(ROOT / 'irodori_v41_server.py'), '--port', str(port)], str(directory), env
    raise ValueError(backend)
