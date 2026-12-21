"""点検の順序、失敗の継続、秘匿、子プロセスの後始末。"""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
import wave
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import selfcheck as s


class Tests(unittest.TestCase):
    def test_distance(self):
        self.assertEqual(s.distance('設定、 保存。', '設定保存'), 0)
        self.assertGreater(s.distance('設定保存', '違う'), .15)

    def test_redact(self):
        with patch.dict(os.environ, {'API_TOKEN': 'abcdef123456'}):
            text = s.redact('token=abcdef123456 C:' + chr(92) + 'Users' + chr(92) + '秘密' + chr(92) + 'models ' + '/' + 'home' + '/alice/models '+str(Path.home()))
        for value in ['abcdef123456', '秘密', 'alice', str(Path.home())]:
            self.assertNotIn(value, text)
        self.assertIn('%USERPROFILE%', text)

    def test_windows_stop(self):
        p = Mock(pid=123)
        with patch.object(s.subprocess, 'run') as run:
            s.Children().stop(p, windows=True)
        self.assertEqual(run.call_args.args[0], ['taskkill','/PID','123','/T','/F'])
        p.wait.assert_called_once()

    @unittest.skipIf(os.name == 'nt', 'Linux のプロセスグループ')
    def test_timeout_tree(self):
        c = s.Children()
        with tempfile.TemporaryDirectory() as tmp:
            pidfile = Path(tmp)/'pid'
            script = 'import subprocess,sys,time; p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); open(sys.argv[1],"w").write(str(p.pid)); time.sleep(60)'
            with self.assertRaises(subprocess.TimeoutExpired):
                c.run([sys.executable,'-c',script,pidfile], .4)
            from voice_claude.ipc import pid_alive
            import time
            time.sleep(.1)
            self.assertFalse(pid_alive(int(pidfile.read_text())))
            self.assertEqual(c.processes, [])

    def test_failure_continues(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(s.runtimes,'find',return_value=None):
            # 探索は別 Python なので、子の出力を入口で置換する。
            with patch.object(s.Children,'run',return_value=''), patch.object(s.assets.Store,'missing',return_value=1), patch.object(s,'gpu',return_value='無し'):
                code=s.main(['--out',tmp])
            report=json.loads((Path(tmp)/'selfcheck.json').read_text())
            self.assertEqual(code,1)
            self.assertEqual([x['id'] for x in report['checks']],s.IDS)
            self.assertEqual(next(x for x in report['checks'] if x['id']=='E5')['result'],'不合格')
            self.assertEqual(next(x for x in report['checks'] if x['id']=='S1')['result'],'不合格')

    def test_http_worker(self):
        # 実際の HTTP と子プロセスの組合せ。通信禁止の環境では理由を残す。
        import socket
        try:
            sock=socket.socket(); sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1]; sock.close()
        except OSError as exc:
            self.skipTest('ローカルポートを確保できません: '+str(exc))
        script = """import io,wave,sys
from http.server import HTTPServer,BaseHTTPRequestHandler
class H(BaseHTTPRequestHandler):
 def do_GET(self):
  self.send_response(200); self.end_headers(); self.wfile.write(b'{}')
 def do_POST(self):
  self.rfile.read(int(self.headers['Content-Length']))
  b=io.BytesIO()
  with wave.open(b,'wb') as w:
   w.setparams((1,2,16000,0,'NONE','')); w.writeframes(b'\\0\\0'*1600)
  self.send_response(200); self.end_headers(); self.wfile.write(b.getvalue())
HTTPServer(('127.0.0.1',int(sys.argv[1])),H).serve_forever()
"""
        import time
        c=s.Children()
        with tempfile.TemporaryFile() as log:
            p=c.start([sys.executable,'-c',script,str(port)],log)
            try:
                for _ in range(50):
                    try:
                        with s.urllib.request.urlopen(f'http://127.0.0.1:{port}/styles',timeout=.1): pass
                        break
                    except OSError: time.sleep(.02)
                req=s.urllib.request.Request(f'http://127.0.0.1:{port}/synth',data=b'{}')
                with s.urllib.request.urlopen(req,timeout=2) as response:
                    with wave.open(io.BytesIO(response.read())) as w: self.assertEqual(w.getnframes(),1600)
            finally: c.close()
            self.assertIsNotNone(p.poll())

    def test_roundtrip_fake(self):
        real_run=s.Children.run
        def run(c, command, timeout=10, **kwargs):
            args=list(map(str,command))
            if len(args)>2 and args[1]=='-c' and 'runtimes.find' in args[2]: return sys.executable
            if len(args)>2 and args[1]=='-c' and 'urllib.request' in args[2]:
                with wave.open(args[-1],'wb') as w:
                    w.setparams((1,2,16000,0,'NONE','')); w.writeframes(b'\0\0'*1600)
                return ''
            if len(args)>2 and args[2]==s.STT:
                Path(args[5]).write_text(json.dumps({'load_seconds':.1,'items':[{'text':t,'seconds':.01} for t in s.TEXTS]}))
                return ''
            return ''
        sock=Mock(); sock.__enter__=Mock(return_value=sock); sock.__exit__=Mock(); sock.getsockname.return_value=('127.0.0.1',55555)
        proc=Mock(); proc.poll.return_value=None
        def stop(c,p,**kw): p.poll.return_value=0
        with tempfile.TemporaryDirectory() as tmp, patch.object(s.Children,'run',run), patch.object(s.Children,'start',return_value=proc), patch.object(s.Children,'stop',stop), patch.object(s.Children,'close'), patch.object(s.assets.Store,'missing',return_value=0), patch.object(s,'gpu',return_value='無し'), patch.object(s.socket,'socket',return_value=sock), patch.object(s.urllib.request,'urlopen',return_value=io.BytesIO(b'{}')):
            # 偽 start も所有リストへ登録する。
            def start(c,*a,**kw): c.processes.append(proc); return proc
            with patch.object(s.Children,'start',start):
                code=s.main(['--out',tmp])
            report=json.loads((Path(tmp)/'selfcheck.json').read_text())
            self.assertEqual(code,0,report)
            self.assertEqual([c['id'] for c in report['checks']],s.IDS)
            self.assertEqual(len(list(Path(tmp).glob('*.wav'))),2)

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__': unittest.main()
