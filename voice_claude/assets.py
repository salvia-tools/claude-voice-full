"""固定した配布ファイルを検証して専用のキャッシュに置く。標準ライブラリのみ。"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent

class AssetError(RuntimeError):
    pass


def models_dir():
    if os.environ.get('CLAUDE_VOICE_MODELS'):
        return Path(os.environ['CLAUDE_VOICE_MODELS']).expanduser()
    config = (Path((os.environ.get('APPDATA') or Path.home())) / 'claude-voice' if os.name == 'nt'
              else Path.home() / '.config' / 'claude-voice') / 'config.json'
    try:
        value = json.loads(config.read_text(encoding='utf-8')).get('models_dir')
        if value:
            return Path(value).expanduser()
    except FileNotFoundError:
        pass
    return (Path((os.environ.get('LOCALAPPDATA') or Path.home())) / 'claude-voice' / 'models'
            if os.name == 'nt' else Path.home() / '.local/share/claude-voice/models')


def digest(path):
    with Path(path).open('rb') as stream:
        value = hashlib.sha256()
        while block := stream.read(1024 * 1024):
            value.update(block)
        return value.hexdigest()


def safe_path(value):
    p = PurePosixPath(value)
    if p.is_absolute() or '..' in p.parts or '\\' in value or ':' in value:
        raise AssetError(f'安全でないパスです: {value}')
    return p


def safe_extract(archive, destination, allowed_link=None):
    """リンクと特殊ファイルを含め、展開前に全項目を検査する。"""
    destination = Path(destination)
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
        for member in members:
            safe_path(member.name)
            # 固定配布物の既知の別名だけを省略。リンクは一切作らない。
            if allowed_link and member.issym() and (member.name, member.linkname) == allowed_link:
                continue
            if not (member.isfile() or member.isdir()):
                raise AssetError(f'安全でないアーカイブ項目です: {member.name}')
            target = destination / member.name
            if not target.resolve().is_relative_to(destination.resolve()):
                raise AssetError(f'展開先の外を指しています: {member.name}')
        for member in members:
            if member.issym() and allowed_link and (member.name, member.linkname) == allowed_link:
                continue
            target = destination / member.name
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(member) as source, target.open('wb') as output:
                    shutil.copyfileobj(source, output)


class Store:
    def __init__(self, root=None, manifest=None, base_url='https://huggingface.co', caches=None):
        self.root = Path(root) if root is not None else models_dir()
        self.manifest = manifest or json.loads(Path(__file__).with_name('assets.json').read_text(encoding='utf-8'))
        self.base_url = base_url.rstrip('/')
        self.caches = caches if caches is not None else [Path.home() / '.cache/huggingface/hub',
            Path(os.environ.get('HF_HOME', Path.home() / '.cache/huggingface')) / 'hub']
        self.record_path = self.root / 'verified.json'
        try:
            self.records = {k: v for k, v in json.loads(self.record_path.read_text(encoding='utf-8')).items() if not k.endswith('.part')}
        except (OSError, ValueError):
            self.records = {}

    def files(self, name):
        if name not in self.manifest['models']:
            raise AssetError(f'取得対象が一覧にありません: {name}。声の名前を確認してください。')
        return [self.manifest['files']['vv-ort-win' if key == 'vv-ort-linux' and os.name == 'nt' else key] for key in self.manifest['models'][name]]

    def target(self, f):
        if 'storage' in f:
            return self.root / safe_path(f['storage'])
        if 'bundled' in f:
            return ROOT / safe_path(f['bundled'])
        if not re.fullmatch('[0-9a-f]{40}', f['revision']):
            raise AssetError(f"配布元の版が未確定です: {f['repo']}/{f['path']}。一覧の確認が必要です。")
        return self.root / 'hub' / ('models--' + f['repo'].replace('/', '--')) / 'snapshots' / f['revision'] / safe_path(f['path'])

    def verified(self, path, f):
        try:
            st = path.stat()
            if st.st_size != f['size']:
                return False
            stamp = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, f['sha256']]
            if self.records.get(str(path)) == stamp:
                return True
            if digest(path) != f['sha256']:
                return False
            self.records[str(path)] = stamp
            return True
        except FileNotFoundError:
            return False

    def missing(self, name):
        return sum(f['size'] for f in self.files(name) if not self.verified(self.target(f), f) or not self.extracted(f))

    def extracted(self, f):
        return all(self.verified(self.root / safe_path(f['extract']) / safe_path(c['path']), c) for c in f.get('members', []))

    def extract(self, f):
        if self.extracted(f):
            return
        destination = self.root / safe_path(f['extract'])
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            try:
                safe_extract(self.target(f), tmp, (f['archive_prefix']+'/lib/libvoicevox_onnxruntime.so', 'libvoicevox_onnxruntime.so.1.17.3') if f.get('atomic_extract') and f['path'] == 'ort.tgz' else None)
            except tarfile.TarError as exc:
                raise AssetError(f'辞書を展開できません: {self.target(f)}。一覧と配布物を確認してください: {exc}') from exc
            source = Path(tmp) / safe_path(f['archive_prefix'])
            for child in f['members']:
                if not self.verified(source / safe_path(child['path']), child):
                    raise AssetError(f"{child['path']}: 配布元のファイルが変わったか、壊れています。使いません。")
            if f.get('atomic_extract'):
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    shutil.rmtree(destination)
                os.replace(source, destination)
                return
            destination.mkdir(parents=True, exist_ok=True)
            for child in f['members']:
                shutil.copyfile(source / child['path'], destination / child['path'])

    def download(self, f, target, progress):
        part = target.with_name(target.name + '.part')
        offset = part.stat().st_size if part.exists() else 0
        url = f.get('url') or self.base_url + '/' + f['repo'] + '/resolve/' + f['revision'] + '/' + f['path']
        request = urllib.request.Request(url, headers={'Range': f'bytes={offset}-'} if offset else {})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                if response.status != 206:
                    offset = 0
                elif not response.headers.get('Content-Range', '').startswith(f'bytes {offset}-'):
                    raise AssetError(f'再開位置が一致しません: {url}')
                bucket = -1
                with part.open('ab' if offset else 'wb') as output:
                    while block := response.read(1024 * 1024):
                        output.write(block)
                        offset += len(block)
                        current = min(10, offset * 10 // max(1, f['size']))
                        if current != bucket:
                            bucket = current
                            progress(f"{f['path']}: {current * 10}%")
                        if offset > f['size']:
                            break
            if not self.verified(part, f):
                part.unlink(missing_ok=True)
                raise AssetError(f"{url}: 配布元のファイルが変わったか、壊れています。使いません。再取得しても続く場合は一覧を確認してください。")
            os.replace(part, target)
            self.records.pop(str(part), None)
        except AssetError:
            part.unlink(missing_ok=True)
            raise
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                raise AssetError(f'配布元にこのファイルがありません: {url} (HTTP {exc.code})。やり直しても直りません。道具の一覧 (assets.json) の直しが必要です。') from exc
            raise AssetError(f'取得できません: {url} (HTTP {exc.code})。しばらく待ってから再実行してください。') from exc
        except (OSError, ValueError) as exc:
            raise AssetError(f'取得できません: {url} → {part}。接続と空き容量を確認して再実行してください: {exc}') from exc

    def ensure(self, name, progress=lambda message: None):
        if name in self.manifest.get('incomplete', {}):
            raise AssetError(f"{name}: {self.manifest['incomplete'][name]}。準備が完了するまで使いません。")
        files = self.files(name)
        missing = [f for f in files if not self.verified(self.target(f), f)]
        if missing:
            progress(f'声を準備しています ({name}、約 {sum(f["size"] for f in missing) / 1e9:.2f}GB)')
            self.root.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.root).free < sum(f['size'] + sum(c['size'] for c in f.get('members', [])) for f in missing):
                raise AssetError(f'{self.root}: 空き容量が足りません。保存先を変更するか空きを確保してください。')
        for f in missing:
            target = self.target(f)
            if 'bundled' in f:
                raise AssetError(f'{target}: 同梱の見本の声が壊れています。配布物を復元してください。使いません。')
            target.parent.mkdir(parents=True, exist_ok=True)
            candidates = [Path(f['local_path'])] if f.get('local_path') else []
            for cache in self.caches if 'repo' in f else []:
                candidates.extend((Path(cache) / ('models--' + f['repo'].replace('/', '--')) / 'snapshots').glob('*/' + f['path']))
            for candidate in candidates:
                if self.verified(candidate, f):
                    temporary = target.with_name(target.name + '.part')
                    temporary.unlink(missing_ok=True)
                    try:
                        # HF のキャッシュの snapshots は blobs へのシンボリックリンク。リンクそのものを
                        # ハードリンクすると、相対の行き先が切れるので、実体をたどってからにする
                        os.link(candidate.resolve(), temporary)
                    except OSError:
                        shutil.copyfile(candidate, temporary)
                    if not self.verified(temporary, f):
                        temporary.unlink(missing_ok=True)
                        raise AssetError(f'{candidate}: 複製中に変化しました。使いません。再実行してください。')
                    os.replace(temporary, target)
                    self.records.pop(str(temporary), None)
                    break
            else:
                self.download(f, target, progress)
        for f in files:
            target = self.target(f)
            if not self.verified(target, f):
                raise AssetError(f'{target}: 配布元のファイルが変わったか、壊れています。使いません。')
            if f.get('members'):
                self.extract(f)
            # 同梱の見本の声 (repo も版も「不明」) には、HF の版の記録を作らない
            if 'repo' in f and 'bundled' not in f and re.fullmatch('[0-9a-f]{40}', f.get('revision', '')):
                ref = target.parents[len(PurePosixPath(f['path']).parts) + 1] / 'refs/main'
                ref.parent.mkdir(parents=True, exist_ok=True)
                ref.write_text(f['revision'], encoding='ascii')
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.record_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.records), encoding='utf-8')
        os.replace(temporary, self.record_path)
        return self.root


def ensure(name, progress=lambda message: None):
    return Store().ensure(name, progress)


def selected_voice(name):
    from voice_claude import voices
    backend, style = voices.resolve(name)
    for short, kind, value, *_ in voices.VOICES:
        if (kind, value) == (backend, style):
            return short
    raise AssetError(f'取得対象が一覧にありません: {name}')


def stt_name(cpu=False):
    return 'small' if cpu else 'large-v3-turbo'


def snapshot(name, store=None):
    store = store or Store()
    f = next(f for f in store.files(name) if f['path'] == 'model.bin')
    return store.target(f).parent


def environment(name, store=None):
    """ensure が成功した係だけが呼ぶ。別指定のキャッシュを継承しない。"""
    store = store or Store()
    env = dict(os.environ, HF_HOME=str(store.root), HF_HUB_CACHE=str(store.root / 'hub'),
               HUGGINGFACE_HUB_CACHE=str(store.root / 'hub'), TRANSFORMERS_CACHE=str(store.root / 'hub'),
               HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', CLAUDE_VOICE_ASSET=name)
    for f in store.files(name):
        if f.get('extract') and not f['path'].startswith('ort'):
            env['OPEN_JTALK_DICT_DIR'] = str(store.root / f['extract'])
        if f.get('repo', '').startswith('summerAIO/'):
            env['IRODORI_CKPT'] = str(store.target(f))
    if name in __import__('voice_claude.voices', fromlist=['VOICEVOX']).VOICEVOX:
        env.update(VOICEVOX_MODELS_DIR=str(store.root / 'voicevox/models'), VOICEVOX_STYLE=name,
                   VOICEVOX_DICT_DIR=str(store.root / 'voicevox/dic'),
                   VOICEVOX_ONNXRUNTIME=str(store.root / ('voicevox/ort-win/lib/voicevox_onnxruntime.dll' if os.name == 'nt' else 'voicevox/ort-linux/lib/libvoicevox_onnxruntime.so.1.17.3')))
    return env
