"""固定した実行環境の探索と導入。標準ライブラリのみ。"""
import datetime
import hashlib
import json
import os
import re
from urllib.parse import urlparse
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = Path(__file__).with_name('runtimes.json')

class RuntimeError_(RuntimeError):
    pass


def manifest():
    return json.loads(MANIFEST.read_text(encoding='utf-8'))


def envs_dir(windows=None):
    windows = os.name == 'nt' if windows is None else windows
    if os.environ.get('CLAUDE_VOICE_ENVS'):
        return Path(os.environ['CLAUDE_VOICE_ENVS']).expanduser()
    config = (Path((os.environ.get('APPDATA') or Path.home())) / 'claude-voice' if windows
              else Path.home() / '.config/claude-voice') / 'config.json'
    try:
        value = json.loads(config.read_text(encoding='utf-8')).get('envs_dir')
        if value:
            return Path(value).expanduser()
    except FileNotFoundError:
        pass
    if windows:
        value = str(Path((os.environ.get('LOCALAPPDATA') or Path.home())) / 'claude-voice/envs')
        return Path(value if value.isascii() else 'C:/claude-voice/envs')
    return Path.home() / '.local/share/claude-voice/envs'


def directory(name):
    return envs_dir() / manifest()[name]['directory']


def python_at(path, venv='.venv'):
    return Path(path) / venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')


def candidates(name):
    home = Path.home()
    spec = manifest()[name]
    result = []
    if spec.get('variable') and os.environ.get(spec['variable']):
        result.append(python_at(os.environ[spec['variable']], spec['venv']))
    if name == 'sbv2':
        result += [os.environ.get('SBV2_VENV_PYTHON'),
                   python_at(home / 'ai-tools/Style-Bert-VITS2', 'venv'),
                   ROOT / 'Style-Bert-VITS2/venv/Scripts/python.exe', ROOT / 'Style-Bert-VITS2/venv/bin/python']
    elif name == 'stt':
        result += [os.environ.get('STT_VENV_PYTHON'), python_at(ROOT), os.environ.get('SBV2_VENV_PYTHON'),
                   home / 'ai-tools/Style-Bert-VITS2/venv/bin/python',
                   ROOT / 'Style-Bert-VITS2/venv/Scripts/python.exe', ROOT / 'Style-Bert-VITS2/venv/bin/python']
    else:
        result += [python_at(home / 'ai-tools' / spec['directory'])]
    return [Path(p) for p in result if p] + [python_at(directory(name), spec['venv'])]


def runtime_env(python):
    env = os.environ.copy()
    if os.name != 'nt':
        libs = list(Path(python).parent.parent.glob('lib/python*/site-packages/nvidia/*/lib'))
        if libs:
            env['LD_LIBRARY_PATH'] = os.pathsep.join(map(str, libs)) + os.pathsep + env.get('LD_LIBRARY_PATH', '')
    return env


def find(name):
    for python in candidates(name):
        if not python.is_file():
            continue
        if name == 'stt':
            try:
                check = subprocess.run([str(python), '-c', 'import faster_whisper'], env=runtime_env(python),
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
                if check.returncode:
                    continue
            except (OSError, subprocess.TimeoutExpired):
                continue
        return python
    return None


def selected(voice):
    from .voices import resolve
    backend, _ = resolve(voice)
    return 'irodori-v41' if backend in ('sun', 'luna') else backend


def install(name, progress=None):
    if progress is None:
        progress = lambda message: print(message, flush=True)
    existing = find(name)
    if existing:
        return existing
    spec = manifest()[name]
    target = directory(name)
    if name == 'sbv2' and not str(target).isascii():
        raise RuntimeError_('sbv2 は ASCII だけの保存先を指定してください (MeCab の制約)')
    uv, git = shutil.which('uv'), shutil.which('git')
    if not uv:
        raise RuntimeError_('uv を導入してください: https://docs.astral.sh/uv/getting-started/installation/')
    if not git:
        raise RuntimeError_('git を導入してください: https://git-scm.com/downloads')
    if target.exists():
        raise RuntimeError_(f'既存の不完全な環境を上書きできません: {target}')
    partial = target.with_name(target.name + '.partial')
    if partial.exists():
        remove_partial(partial)
    partial.mkdir(parents=True)
    def run(args):
        progress('実行: ' + ' '.join(map(str, args)))
        subprocess.run(list(map(str, args)), cwd=partial, check=True)
    try:
        if spec.get('repository'):
            run([git, 'init', '.'])
            run([git, 'remote', 'add', 'origin', spec['repository']])
            run([git, 'fetch', '--depth', '1', 'origin', spec['commit']])
            run([git, 'checkout', '--detach', 'FETCH_HEAD'])
            actual = subprocess.check_output([git, 'rev-parse', 'HEAD'], cwd=partial, text=True).strip()
            if actual != spec['commit']:
                raise RuntimeError_('取得したコミットが一致しません')
        if name == 'irodori-v41':
            patch = Path(__file__).with_name('envs') / 'irodori-v41.patch'
            run([git, 'apply', '--check', patch])
            run([git, 'apply', patch])
        if name in ('sbv2', 'kitten', 'stt', 'voicevox'):
            source = Path(__file__).with_name('envs') / name
            if not (source / 'uv.lock').is_file():
                raise RuntimeError_(f'{name}: lock は未作成です。配布側で uv lock を作成してください')
            for filename in ('pyproject.toml', 'uv.lock'):
                shutil.copy2(source / filename, partial / filename)
        lock_text = (partial / 'uv.lock').read_text(encoding='utf-8')
        for url in re.findall(r'https?://[^\"\s]+', lock_text):
            host = urlparse(url).hostname
            if host not in ('pypi.org', 'files.pythonhosted.org', 'download.pytorch.org', 'download-r2.pytorch.org', 'github.com'):
                raise RuntimeError_(f'許可されていない配布元です: {host}')
            if host == 'github.com' and name == 'voicevox':
                allowed = json.loads((Path(__file__).with_name('envs') / 'voicevox' / 'wheels.json').read_text())
                if url.split('#')[0] not in allowed or ('sha256:' + allowed.get(url.split('#')[0], 'INVALID')) not in lock_text:
                    raise RuntimeError_('固定した VOICEVOX wheel 以外は許可していません')
            elif host == 'github.com' and not name.startswith('irodori'):
                raise RuntimeError_('この環境では git 依存を許可していません')
        env = os.environ.copy()
        # 移動後も仮想環境のスクリプトが最終パスを参照するよう uv に可搬形式を指定する。
        env['UV_PROJECT_ENVIRONMENT'] = str(partial / spec['venv'])
        subprocess.run([uv, 'venv', '--relocatable', '--no-python-downloads', '--python', spec['python'], str(partial / spec['venv'])], cwd=partial, check=True)
        command = [uv, 'sync', '--frozen', '--no-python-downloads', '--python', spec['python'], '--no-install-project']
        if name.startswith('irodori'):
            command += ['--extra', 'cu128' if shutil.which('nvidia-smi') else 'cpu']
        progress(f'{name} を準備しています: {target}')
        subprocess.run(command, cwd=partial, env=env, check=True)
        if name.startswith('irodori'):
            shutil.copy2(ROOT / 'irodori_server.py', partial / 'irodori_server.py')
            shutil.copytree(ROOT / 'voices', partial / 'voices', dirs_exist_ok=True)
        python = python_at(partial, spec['venv'])
        check = subprocess.run([str(python), '-W', 'ignore', '-c', spec['check']], cwd=partial, env=runtime_env(python), capture_output=True, text=True, errors='replace')
        if check.returncode:
            from .windows_policy import explain
            raise RuntimeError_(explain(check.stdout + check.stderr) or check.stderr)
        lock_hash = hashlib.sha256((partial / 'uv.lock').read_bytes()).hexdigest()
        partial.rename(target)
        record_path = target.parent / 'installed.json'
        records = json.loads(record_path.read_text(encoding='utf-8')) if record_path.exists() else {}
        records[name] = {'commit': spec.get('commit'), 'lock_sha256': lock_hash,
                         'installed_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}
        temporary = record_path.with_suffix('.json.partial')
        temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(record_path)
        return python_at(target, spec['venv'])
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError_(f'{name} の導入に失敗しました ({partial}): {exc}') from exc


def update(name, python, progress=print):
    """自分で入れた環境の lock が、今の道具の lock と違えば、差分だけそろえる。ほかの場所の環境には触らない。"""
    spec = manifest()[name]
    target = directory(name)
    source = Path(__file__).with_name('envs') / name
    if not (source / 'uv.lock').is_file() or Path(python) != python_at(target, spec['venv']):
        return False
    record_path = target.parent / 'installed.json'
    try:
        records = json.loads(record_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        records = {}
    lock_hash = hashlib.sha256((source / 'uv.lock').read_bytes()).hexdigest()
    if records.get(name, {}).get('lock_sha256') == lock_hash:
        return False
    uv = shutil.which('uv')
    if not uv:
        raise RuntimeError_('uv を導入してください: https://docs.astral.sh/uv/getting-started/installation/')
    progress(f'{name}: 部品の一覧が新しくなったので、差分をそろえます')
    try:
        for filename in ('pyproject.toml', 'uv.lock'):
            shutil.copy2(source / filename, target / filename)
        env = dict(os.environ, UV_PROJECT_ENVIRONMENT=str(target / spec['venv']))
        subprocess.run([uv, 'sync', '--frozen', '--no-python-downloads', '--python', spec['python'], '--no-install-project'],
                       cwd=target, env=env, check=True)
        subprocess.run([str(python), '-W', 'ignore', '-c', spec['check']], cwd=target, env=runtime_env(python), check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError_(f'{name} の差分の導入に失敗しました。読み上げと音声入力を止めてから (claude-voice --stop) もう一度 --setup をしてください: {exc}') from exc
    records[name] = dict(records.get(name, {}), commit=spec.get('commit'), lock_sha256=lock_hash,
                         installed_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
    temporary = record_path.with_suffix('.json.partial')
    temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(record_path)
    return True


def prepare(services, setup=False):
    for service in list(services.names):
        name = selected(services.args.voice) if service == 'speak' else 'stt'
        override = 'CLIP_TTS_PYTHON' if service == 'speak' else 'STT_VENV_PYTHON'
        try:
            python = os.environ.get(override) or find(name)
            if not python:
                spec = manifest()[name]
                print(f'{name}: {directory(name)} へ約 {spec["gb"]} GB、{spec["minutes"]} 分程度で導入します', flush=True)
                if not setup:
                    import sys
                    if not sys.stdin.isatty():
                        raise RuntimeError_('端末から claude-voice --setup を実行してください')
                    if input('入れますか [Y/n] ').strip().lower() not in ('', 'y', 'yes'):
                        raise RuntimeError_('導入を取り消しました')
                python = install(name)
            elif setup and not os.environ.get(override):
                update(name, python)
            env = services.environments.setdefault(service, os.environ.copy())
            # サーバー経由の読み上げ係は軽い既存 Python で起動し、サーバーだけ専用環境を使う。
            if service == 'mic' or name == 'sbv2' or os.environ.get(override):
                env[override] = str(python)
        except (RuntimeError_, OSError, ValueError) as exc:
            services.names.remove(service)
            services.failures.append(service)
            if not hasattr(services, 'setup_errors'):
                services.setup_errors = {}
            services.setup_errors[service] = str(exc).strip().splitlines()[-1]
            print(f'{service} の準備に失敗しました: {exc}', flush=True)


def remove_partial(path):
    """Windows の読み取り専用属性も解除して作りかけを消す。"""
    import stat
    import sys
    def retry(function, filename, error):
        exc = error if isinstance(error, BaseException) else error[1]
        if not isinstance(exc, PermissionError):
            raise exc
        os.chmod(filename, stat.S_IREAD | stat.S_IWRITE | stat.S_IEXEC)
        function(filename)
    shutil.rmtree(path, **({'onexc': retry} if sys.version_info >= (3, 12) else {'onerror': retry}))
