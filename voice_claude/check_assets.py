"""声の一覧 assets.json の全ファイルを配布元と突き合わせる (ネットに出る。手で回す道具で、試験ではない)。
使い方: python3 voice_claude/check_assets.py voice_claude/assets.json
小さい物は落としてハッシュを、大きい物は HEAD で大きさと SHA-256 を見る。一覧を変えたら必ず回す。
手元のキャッシュに隠れて、配布元に無いファイルを見逃したことがある。"""
import hashlib, json, sys, urllib.request, urllib.error
m=json.load(open(sys.argv[1],encoding='utf-8'))
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*a): return None
plain=urllib.request.build_opener(NoRedirect)
ok=bad=0
for k,f in m['files'].items():
    if 'bundled' in f: print('同梱',k); continue
    url=f.get('url') or (f"https://huggingface.co/{f['repo']}/resolve/{f['revision']}/{f['path']}" if f.get('repo') else None)
    if not url: print('取り先なし',k, {x:f[x] for x in f if x not in('sha256',)}); bad+=1; continue
    try:
        if f['size']<30_000_000:
            b=urllib.request.urlopen(urllib.request.Request(url,headers={'User-Agent':'python-urllib'}),timeout=120).read()
            good=len(b)==f['size'] and hashlib.sha256(b).hexdigest()==f['sha256']; note='落として照合'
        else:
            try: r=plain.open(urllib.request.Request(url,method='HEAD'),timeout=60); h=r.headers
            except urllib.error.HTTPError as e:
                if e.code not in (301,302,303,307,308): raise
                h=e.headers
            size=int(h.get('X-Linked-Size') or h.get('Content-Length') or 0); tag=(h.get('X-Linked-ETag') or '').strip('"')
            good=size==f['size'] and tag==f['sha256']; note=f'HEAD 大きさ{size==f["size"]} ハッシュ{tag==f["sha256"]}'
    except Exception as e: good=False; note=repr(e)[:150]
    ok+=good; bad+=not good
    if not good: print('×',k,note)
print('合格',ok,'不合格',bad)
