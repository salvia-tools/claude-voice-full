"""許可範囲、資産、HTTP の回帰試験（core は不要）。"""
import io
import json
import tarfile
import tempfile
import threading
import unittest
import urllib.request
import urllib.error
from pathlib import Path
from unittest.mock import patch
from http.server import ThreadingHTTPServer
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # 直接起動でも読めるように
from voice_claude import assets, voices
import voicevox_server as server


class VoicevoxTests(unittest.TestCase):
    def test_names_and_default(self):
        self.assertEqual(voices.resolve('calm'), ('irodori', 'calm'))
        self.assertEqual(len(voices.VOICEVOX), 14)
        for name in voices.VOICEVOX:
            self.assertEqual(voices.resolve('voicevox:'+name), ('voicevox',name))
            self.assertTrue(voices.known(name))
        for name in ('hau','10005','nemo7',''):
            with self.assertRaises(ValueError):
                voices.resolve('voicevox:'+name)
            with self.assertRaises(ValueError):
                server.style_info(name)

    def test_assets(self):
        store=assets.Store()
        for name,(_,model,_) in voices.VOICEVOX.items():
            files=store.files(name)
            self.assertEqual([f['path'] for f in files if f['path'].endswith('.vvm')], [model+'.vvm'])
            self.assertTrue(all(len(f['sha256'])==64 for f in files))

    def test_unsafe_archives(self):
        for name,kind,link in [('../escape',tarfile.REGTYPE,''),('/escape',tarfile.REGTYPE,''),('link',tarfile.SYMTYPE,'../escape'),('link',tarfile.LNKTYPE,'../escape')]:
            with tempfile.TemporaryDirectory() as d:
                archive=Path(d)/'a.tar'
                with tarfile.open(archive,'w') as t:
                    m=tarfile.TarInfo(name);m.type=kind;m.linkname=link;t.addfile(m)
                with self.assertRaises(assets.AssetError):
                    assets.safe_extract(archive,Path(d)/'out')


    def test_louder(self):
        import array, wave
        def make(values):
            out = io.BytesIO()
            with wave.open(out, 'wb') as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
                w.writeframes(array.array('h', values).tobytes())
            return out.getvalue()
        with wave.open(io.BytesIO(server.louder(make([0, 1000, -1000, 32767, -32768]), server.TARGET - 6)), 'rb') as w:
            got = array.array('h', w.readframes(5))
            self.assertEqual((w.getframerate(), w.getnchannels(), len(got)), (24000, 1, 5))
        self.assertEqual(got[0], 0)
        self.assertAlmostEqual(got[1], 1995, delta=3)   # 6 dB = 約 2 倍
        self.assertEqual(got[1], -got[2])
        self.assertLess(max(map(abs, got)), 32000)      # 大きい山は丸めて音割れさせない
        self.assertEqual(set(server.LEVELS), set(voices.VOICEVOX))

    def test_http(self):
        # ソケットを禁止した環境でも実際の HTTP パーサーとハンドラーを通す。
        def request(path, fields=None):
            body = json.dumps(fields).encode() if fields is not None else b''
            raw = (('POST' if fields is not None else 'GET')+' '+path+' HTTP/1.0\r\nContent-Length: '+str(len(body))+'\r\n\r\n').encode()+body
            class Connection:
                def makefile(self, mode, *args):
                    return io.BytesIO(raw)
                def sendall(self, data):
                    output.write(data)
            output = io.BytesIO()
            server.Handler(Connection(), ('127.0.0.1', 1), object())
            return output.getvalue()
        response=request('/styles')
        styles=json.loads(response.split(b'\r\n\r\n',1)[1])
        self.assertTrue(styles['speed'])
        self.assertEqual(set(styles['styles']),set(voices.VOICEVOX))
        with patch.object(server,'synth',return_value=b'RIFFfake') as synth:
            r=request('/synth',dict(text='試験',style='nemo1',speed=1.5))
            self.assertIn(b'200 OK',r)
            self.assertTrue(r.endswith(b'RIFFfake'))
            synth.assert_called_once_with('試験','nemo1',1.5)
        for fields in [dict(style='hau'),dict(speed=True),dict(speed=2.1),dict(speed=float('nan'))]:
            self.assertIn(b'400 ',request('/synth',dict(text='試験',**fields)))
        with patch.object(server,'synth',side_effect=RuntimeError('日本語\n続き')):
            r=request('/synth',dict(text='x',style='nemo1'))
            self.assertIn(b'500 ',r)
            self.assertTrue(r.split(b'\r\n')[0].isascii())
