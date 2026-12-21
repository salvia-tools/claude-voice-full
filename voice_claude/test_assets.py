"""実際の配布元へ接続しない取得処理の試験。"""
import hashlib
import os
import http.server
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import assets
from voice_claude.test_vad import VadComparison


class AssetsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = 'モデルの代役'.encode() * 100
        self.file = dict(repo='test/model', revision='a' * 40, path='model.bin', size=len(self.data),
                         sha256=hashlib.sha256(self.data).hexdigest(), pickle=False)
        self.manifest = {'files': {'one': self.file}, 'models': {'calm': ['one']}}
        data = self.data
        class Handler(http.server.BaseHTTPRequestHandler):
            calls = []
            def do_GET(s):
                Handler.calls.append(s.headers.get('Range'))
                start = int(s.headers.get('Range', 'bytes=0-')[6:-1])
                s.send_response(206 if start else 200)
                if start:
                    s.send_header('Content-Range', f'bytes {start}-{len(data)-1}/{len(data)}')
                s.end_headers()
                s.wfile.write(data[start:])
            def log_message(s, *args):
                pass
        self.handler = Handler
        try:
            self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        except PermissionError:
            self.skipTest('この環境では待受ソケットを使えません')
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.store = assets.Store(self.root / 'models', self.manifest,
                                  f'http://127.0.0.1:{self.server.server_port}', caches=[])

    def test_missing_and_layout(self):
        self.store.ensure('calm')
        target = self.store.target(self.file)
        self.assertEqual(target.read_bytes(), self.data)
        self.assertEqual((self.store.root / 'hub/models--test--model/refs/main').read_text(), 'a' * 40)
        self.store.ensure('calm')
        self.assertEqual(len(self.handler.calls), 1)

    def test_resume(self):
        target = self.store.target(self.file)
        target.parent.mkdir(parents=True)
        target.with_name(target.name + '.part').write_bytes(self.data[:100])
        self.store.ensure('calm')
        self.assertEqual(self.handler.calls, ['bytes=100-'])

    def test_reject_hash_and_size(self):
        for key, value in [('sha256', '0' * 64), ('size', len(self.data) + 1)]:
            original = self.file[key]
            self.file[key] = value
            with self.assertRaises(assets.AssetError):
                self.store.ensure('calm')
            target = self.store.target(self.file)
            self.assertFalse(target.exists())
            self.assertFalse(target.with_name(target.name + '.part').exists())
            self.file[key] = original

    def test_local(self):
        local = self.root / 'local.bin'
        local.write_bytes(self.data)
        self.file['local_path'] = str(local)
        self.store.ensure('calm')
        self.assertEqual(self.handler.calls, [])
        self.assertEqual(local.stat().st_ino, self.store.target(self.file).stat().st_ino)

    def test_bad_local(self):
        local = self.root / 'local.bin'
        local.write_bytes(b'x' * len(self.data))
        self.file['local_path'] = str(local)
        self.store.ensure('calm')
        self.assertEqual(len(self.handler.calls), 1)

    def test_record(self):
        self.store.ensure('calm')
        store = assets.Store(self.store.root, self.manifest, caches=[])
        with patch.object(assets, 'digest', side_effect=AssertionError('再計算')):
            self.assertEqual(store.missing('calm'), 0)
        target = store.target(self.file)
        target.write_bytes(b'x' * len(self.data))
        with patch.object(assets, 'digest', wraps=assets.digest) as digest:
            self.assertGreater(store.missing('calm'), 0)
            digest.assert_called_once()

    def test_tar(self):
        for name, kind in [('../bad', tarfile.REGTYPE), ('/bad', tarfile.REGTYPE),
                           ('link', tarfile.SYMTYPE), ('hard', tarfile.LNKTYPE)]:
            archive = self.root / 'test.tar'
            with tarfile.open(archive, 'w') as tar:
                member = tarfile.TarInfo(name)
                member.type = kind
                member.linkname = '/tmp/target'
                tar.addfile(member, io.BytesIO())
            with self.assertRaises(assets.AssetError):
                assets.safe_extract(archive, self.root / 'out')


class OfflineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data = b'local model'
        self.local = self.root / 'local'
        self.local.write_bytes(self.data)
        self.file = dict(repo='test/model', revision='a'*40, path='model.bin', size=len(self.data),
                         sha256=hashlib.sha256(self.data).hexdigest(), local_path=str(self.local))
        self.manifest = {'files': {'one': self.file}, 'models': {'calm': ['one']}}
        self.store = assets.Store(self.root / 'models', self.manifest, caches=[])
        self.network = patch('urllib.request.urlopen', side_effect=AssertionError('通信禁止'))
        self.network.start()
        self.addCleanup(self.network.stop)

    test_tar = AssetsTest.test_tar

    def test_cache_layout_record(self):
        self.store.ensure('calm')
        target = self.store.target(self.file)
        self.assertEqual(target.read_bytes(), self.data)
        self.assertEqual((self.store.root / 'hub/models--test--model/refs/main').read_text(), 'a'*40)
        store = assets.Store(self.store.root, self.manifest, caches=[])
        with patch.object(assets, 'digest', side_effect=AssertionError('再計算')):
            self.assertEqual(store.missing('calm'), 0)
        target.write_bytes(b'x'*len(self.data))
        with patch.object(assets, 'digest', wraps=assets.digest) as digest:
            self.assertGreater(store.missing('calm'), 0)
            digest.assert_called_once()

    def test_existing_hf_cache(self):
        cache = self.root / 'cache'
        target = cache / 'models--test--model/snapshots' / ('b'*40) / 'model.bin'
        target.parent.mkdir(parents=True)
        target.write_bytes(self.data)
        self.file.pop('local_path')
        self.store.caches = [cache]
        self.store.ensure('calm')
        self.assertEqual(self.store.target(self.file).read_bytes(), self.data)

    def test_hf_cache_symlink_and_bundled(self):
        """本物の HF のキャッシュは snapshots から blobs への相対リンク。同梱の見本の声は版を記録しない。"""
        cache = self.root / 'cache'
        blob = cache / 'models--test--model/blobs' / self.file['sha256']
        blob.parent.mkdir(parents=True)
        blob.write_bytes(self.data)
        link = cache / 'models--test--model/snapshots' / ('b'*40) / 'model.bin'
        link.parent.mkdir(parents=True)
        try:
            os.symlink('../../blobs/' + self.file['sha256'], link)
        except OSError as exc:
            if getattr(exc, 'winerror', None) == 1314:
                self.skipTest('シンボリックリンクの権限がありません')
            raise
        self.file.pop('local_path')
        sample = self.root / 'sample.wav'
        sample.write_bytes(b'wav')
        self.manifest['files']['sample'] = dict(repo='不明', revision='不明', path='calm.wav', size=3,
                                                sha256=hashlib.sha256(b'wav').hexdigest(), bundled='sample.wav')
        self.manifest['models']['calm'].append('sample')
        self.store.caches = [cache]
        with patch.object(assets, 'ROOT', self.root):
            self.store.ensure('calm')
        target = self.store.target(self.file)
        self.assertFalse(target.is_symlink())
        self.assertEqual(target.read_bytes(), self.data)
        self.assertFalse((self.store.root / 'hub/models--不明').exists())

    def test_bad_cache_not_linked(self):
        self.local.write_bytes(b'x'*len(self.data))
        with patch.object(self.store, 'download', side_effect=assets.AssetError('代役')) as download:
            with self.assertRaises(assets.AssetError):
                self.store.ensure('calm')
            download.assert_called_once()
        self.assertFalse(self.store.target(self.file).exists())

    def test_models_dir_config(self):
        import os, json
        config = self.root / ('claude-voice/config.json' if os.name == 'nt' else '.config/claude-voice/config.json')
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({'models_dir': str(self.root / 'hdd-models')}))
        with patch.object(Path, 'home', return_value=self.root), patch.dict(os.environ, {'USERPROFILE': str(self.root), 'APPDATA': str(self.root)}, clear=True):
            self.assertEqual(assets.models_dir(), self.root / 'hdd-models')
            with patch.dict(os.environ, {'CLAUDE_VOICE_MODELS': str(self.root / 'override')}):
                self.assertEqual(assets.models_dir(), self.root / 'override')

    def test_selection(self):
        from voice_claude import launch
        from types import SimpleNamespace
        for voice, low, no, expected in [(None, False, False, 'calm'), (None, True, False, 'ami'),
                                         (None, False, True, 'ami'), ('bright', False, False, 'bright')]:
            args = SimpleNamespace(voice=voice, low_vram=low, no_vram=no, cpu=False)
            launch.choose_voice(args, 'calm', self.fail)
            self.assertEqual(assets.selected_voice(args.voice), expected)
        self.assertEqual(assets.stt_name(True), 'small')
        self.assertEqual(assets.stt_name(False), 'large-v3-turbo')

    def test_service_preparation(self):
        from voice_claude import launch
        from types import SimpleNamespace
        args = SimpleNamespace(voice='ami', cpu=True, no_vram=False)
        service = SimpleNamespace(args=args, names=['speak', 'mic'], environments={}, failures=[])
        with patch.object(assets, 'Store', return_value=self.store), patch.object(self.store, 'ensure') as ensure, \
             patch.object(assets, 'environment', return_value={'HF_HUB_OFFLINE': '1'}):
            launch.prepare_assets(service)
            self.assertEqual([c.args[0] for c in ensure.call_args_list], ['ami', 'large-v3-turbo'])
            self.assertEqual(set(service.environments), {'speak', 'mic'})
        service.names = ['speak']
        service.environments = {}
        with patch.object(assets, 'Store', return_value=self.store), \
             patch.object(self.store, 'ensure', side_effect=assets.AssetError('照合失敗')):
            launch.prepare_assets(service)
        self.assertEqual(service.names, [])
        self.assertEqual(service.environments, {})

    def test_explicit_url_and_interruption(self):
        self.file['url'] = 'https://example.invalid/fixed'
        self.file.pop('local_path')
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.side_effect = [self.data[:4], OSError('途中切断')]
        with patch('urllib.request.urlopen', return_value=response) as open_url:
            with self.assertRaises(assets.AssetError):
                self.store.ensure('calm')
            self.assertEqual(open_url.call_args.args[0].full_url, self.file['url'])
        target = self.store.target(self.file)
        self.assertEqual(target.with_name(target.name + '.part').read_bytes(), self.data[:4])
        response.status = 206
        response.headers = {'Content-Range': f'bytes 4-{len(self.data)-1}/{len(self.data)}'}
        response.read.side_effect = [self.data[4:], b'']
        with patch('urllib.request.urlopen', return_value=response) as open_url:
            self.store.ensure('calm')
            self.assertEqual(open_url.call_args.args[0].get_header('Range'), 'bytes=4-')
        self.assertEqual(target.read_bytes(), self.data)

    def test_archive_members(self):
        archive = self.root / 'dic.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            item = tarfile.TarInfo('dic/sys.dic')
            item.size = len(self.data)
            tar.addfile(item, io.BytesIO(self.data))
        f = dict(path='dic.tar.gz', storage='dict/archive.tar.gz', url='https://example.invalid/dic',
                 size=archive.stat().st_size, sha256=assets.digest(archive), local_path=str(archive),
                 extract='dict/extracted', archive_prefix='dic', members=[dict(path='sys.dic', size=len(self.data),
                 sha256=hashlib.sha256(self.data).hexdigest())])
        self.manifest['files']['one'] = f
        self.store.ensure('calm')
        output = self.store.root / 'dict/extracted/sys.dic'
        self.assertEqual(output.read_bytes(), self.data)
        output.write_bytes(b'broken')
        self.assertGreater(self.store.missing('calm'), 0)
        self.store.ensure('calm')
        self.assertEqual(output.read_bytes(), self.data)
        f['members'][0]['sha256'] = '0'*64
        with self.assertRaises(assets.AssetError):
            self.store.ensure('calm')


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__':
    unittest.main()
