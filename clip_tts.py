"""
クリップボード→TTS再生ツール（常駐型）

Usage:
  python clip_tts.py                    # デフォルトモデル(amitaro, SBV2 in-process)で起動
  python clip_tts.py -m 1               # SBV2 のモデル変更
  python clip_tts.py -v calm            # Irodori VoiceDesign(:5001) の落ち着いた女性声
  python clip_tts.py -v bright          # 同・明るいアニメ声
  python clip_tts.py -v calm --pitch 1.2 --speed 1.1   # 高さ/話速の加工 (0.5〜2.0)

キー操作:
  p / スペース: クリップボードの内容を読み上げ
  s          : 再生中の音声を停止
  q          : 終了

動作:
  1. 起動時にTTSモデルを一度だけロード（以後は即生成）
  2. pキーでクリップボードのテキストを合成→再生
  3. sキーで再生中の音声を停止

バックエンド:
  -v sbv2 (既定): Style-Bert-VITS2 をプロセス内ロード (Windows/venv 前提の従来動作)
  -v それ以外   : Irodori VoiceDesign サーバ (:5001) に HTTP で投げる。torch 不要・
                  システム python3 で動く。サーバ起動方法は voice_claude/README.md 参照。

プラットフォーム:
  Windows  : グローバルホットキー (RegisterHotKey, キー専有) + ターミナルキー
  Linux/Mac: ターミナルキー + クリップボード監視 + OS ショートカット (シグナル経由)
             OS(GNOME 等) のキー設定に pkill -USR1/-USR2 … を割り当てる。
             X11 の passive リスナー(pynput)はキーを消費できずアプリに漏れる
             (印刷ダイアログ誤爆等) ため採用しない。設定は bin/clip_tts_gnome_hotkey.sh。
"""

import os
import subprocess
import sys
from pathlib import Path

# PyTorchとctranslate2のOpenMPランタイム重複を回避
os.environ.setdefault("KMP_DUPLICATE_LIB_OK", "TRUE")

from voice_claude import runtimes as _runtimes

# --- venv自動検出 ---
_VENV_CANDIDATES = [
    *([Path(os.environ["SBV2_DIR"]) / "venv" / "Scripts" / "python.exe",
       Path(os.environ["SBV2_DIR"]) / "venv" / "bin" / "python"]
      if os.environ.get("SBV2_DIR", "").strip() else []),   # 環境変数 SBV2_DIR の venv
    Path.home() / "ai-tools" / "Style-Bert-VITS2" / "venv" / "bin" / "python",
    Path(__file__).parent / "Style-Bert-VITS2" / "venv" / "Scripts" / "python.exe",
    Path(__file__).parent / "Style-Bert-VITS2" / "venv" / "bin" / "python",
]
_VENV_CANDIDATES.append(_runtimes.python_at(_runtimes.directory("sbv2"), "venv"))
_REEXEC_FLAG = "_CLIP_TTS_VENV_REEXEC"

def _in_venv():
    if os.environ.get("VIRTUAL_ENV"):
        return True
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)

def _wants_irodori(argv):
    """-v/--voice で sbv2 以外が指定されたか (argparse 前の事前判定)。
    サーバーに任せる声は torch 不要なので SBV2 venv への再実行をスキップする。"""
    for i, a in enumerate(argv):
        value = argv[i + 1] if a in ("-v", "--voice") and i + 1 < len(argv) else a.split("=", 1)[1] if a.startswith("--voice=") else None
        if value is not None:
            from voice_claude.voices import resolve
            try:
                return resolve(value)[0] != "sbv2"
            except ValueError:
                return True   # 打ち間違い。後の引数の確認で知らせる
    return False

if __name__ == '__main__' and not any(a in sys.argv for a in ('--help', '-h')) and not os.environ.get(_REEXEC_FLAG) and not _in_venv() and not _wants_irodori(sys.argv[1:]):
    for _venv_py in _VENV_CANDIDATES:
        if _venv_py.exists():
            print(f"venvを自動検出: {_venv_py}")
            env = os.environ.copy()
            env[_REEXEC_FLAG] = "1"
            try:
                r = subprocess.run([str(_venv_py)] + sys.argv, env=env)
                sys.exit(r.returncode)
            except KeyboardInterrupt:
                sys.exit(0)

# --- venv内処理 ---

import argparse
import atexit
import json
import re
import shutil
import struct
import tempfile
import threading
import time
import urllib.request
from html.parser import HTMLParser

IS_WINDOWS = sys.platform == "win32"


def _pid_alive(pid: int) -> bool:
    from voice_claude.ipc import pid_alive
    return pid_alive(pid)


def _single_instance_or_exit():
    """二重起動を防ぐ。既に別の clip_tts が常駐していたら終了する。
    (グローバルショートカット=シグナルが複数プロセスに届き、重複再生・停止不能になるため)"""
    from voice_claude.ipc import Instance, atomic_json
    if not IS_WINDOWS:
        import signal
        for _name in ('SIGUSR1', 'SIGUSR2'):   # 準備中に再生・停止のキーが押されても落ちない。準備後に本来の処理へ替わる
            signal.signal(getattr(signal, _name), lambda *_: print('読み上げは、まだ準備中です。', flush=True))
    instance = Instance('clip_tts')
    try:
        instance.__enter__()
    except OSError:
        print('既に clip_tts が起動しています。', file=sys.stderr)
        sys.exit(0)
    atexit.register(instance.__exit__)
    if not IS_WINDOWS:
        legacy = Path(tempfile.gettempdir()) / 'clip_tts.lock'
        try:
            if legacy.exists():
                previous = int(legacy.read_text().strip() or '0')
                if previous != os.getpid() and _pid_alive(previous):
                    sys.exit(0)
            atomic_json(legacy, os.getpid())
            def remove_legacy():
                try:
                    if legacy.read_text().strip() == str(os.getpid()):
                        legacy.unlink()
                except OSError:
                    pass
            atexit.register(remove_legacy)
        except (OSError, ValueError):
            pass


# --- RegisterHotKey ベースのグローバルホットキー (Windows のみ) ---

_hotkey_thread_id = None  # PostThreadMessage で WM_QUIT を送るために保持

if IS_WINDOWS:
    import ctypes
    import ctypes.wintypes as _wintypes

    _WM_HOTKEY   = 0x0312
    _WM_QUIT     = 0x0012
    _MOD_ALT     = 0x0001
    _MOD_CTRL    = 0x0002
    _MOD_SHIFT   = 0x0004
    _MOD_WIN     = 0x0008
    _MOD_NOREPEAT = 0x4000

    _VK_MAP = {
        'space': 0x20, 'backspace': 0x08, 'tab': 0x09, 'enter': 0x0D,
        'esc': 0x1B, 'escape': 0x1B, 'delete': 0x2E, 'insert': 0x2D,
        'home': 0x24, 'end': 0x23, 'pageup': 0x21, 'pagedown': 0x22,
        'left': 0x25, 'up': 0x26, 'right': 0x27, 'down': 0x28,
        **{f'f{i}': 0x6F + i for i in range(1, 13)},
    }

    class _MSG(ctypes.Structure):
        _fields_ = [
            ('hwnd',    _wintypes.HWND),
            ('message', _wintypes.UINT),
            ('wParam',  _wintypes.WPARAM),
            ('lParam',  _wintypes.LPARAM),
            ('time',    _wintypes.DWORD),
            ('ptX',     _wintypes.LONG),
            ('ptY',     _wintypes.LONG),
        ]

    def _parse_hotkey_win(hotkey_str):
        """'ctrl+shift+p' → (mods, vk)。失敗時は ValueError"""
        mods, vk = _MOD_NOREPEAT, 0
        for p in (p.strip().lower() for p in hotkey_str.split('+')):
            if   p in ('ctrl', 'control'): mods |= _MOD_CTRL
            elif p in ('alt', 'menu'):     mods |= _MOD_ALT
            elif p == 'shift':             mods |= _MOD_SHIFT
            elif p in ('win', 'windows'):  mods |= _MOD_WIN
            elif p in _VK_MAP:             vk = _VK_MAP[p]
            elif len(p) == 1:
                r = ctypes.windll.user32.VkKeyScanA(ord(p))
                if r == -1:
                    raise ValueError(f"不明なキー: {p!r}")
                vk = r & 0xFF
            else:
                raise ValueError(f"不明なトークン: {p!r}")
        if not vk:
            raise ValueError(f"キーが未指定: {hotkey_str!r}")
        return mods, vk

    def _run_hotkey_loop(hotkey_map):
        """RegisterHotKey + GetMessage ループ（専用スレッドで実行）
        hotkey_map: {id: (hotkey_str, callback)}
        """
        global _hotkey_thread_id
        _hotkey_thread_id = ctypes.windll.kernel32.GetCurrentThreadId()

        registered = []
        for hid, (hk_str, _) in hotkey_map.items():
            try:
                mods, vk = _parse_hotkey_win(hk_str)
            except ValueError as e:
                print(f"ホットキー解析失敗: {e}", file=sys.stderr)
                continue
            if ctypes.windll.user32.RegisterHotKey(0, hid, mods, vk):
                registered.append(hid)
            else:
                err = ctypes.windll.kernel32.GetLastError()
                print(f"ホットキー登録失敗 ({hk_str}): error={err}", file=sys.stderr)

        msg = _MSG()
        while ctypes.windll.user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == _WM_HOTKEY:
                entry = hotkey_map.get(msg.wParam)
                if entry:
                    hk_str, cb = entry
                    # 押下がプロセスに届いた瞬間にターミナルへ即エコー。合成/再生の前に
                    # 必ず1行出るので「押しても無反応」に見えて連打する事故を防ぐ。
                    print(f"\n⌨  {hk_str} 受信", flush=True)
                    threading.Thread(target=cb, daemon=True).start()

        for hid in registered:
            ctypes.windll.user32.UnregisterHotKey(0, hid)


# --- Linux/Mac のグローバルショートカットはシグナルで受ける ---
# X11 では passive リスナー (pynput 等) はキーを「消費」できないため、ホットキーが
# アクティブアプリにも漏れて誤爆する (例: Ctrl+Shift+P で印刷ダイアログが開く)。
# 正攻法は OS(GNOME 等) のキーボードショートカットにコマンドを割り当てる方式:
#   OS がキーを専有 → アプリに漏れない。コマンドが下のシグナルを clip_tts に送る。
#     再生       : pkill -USR1 -F /tmp/clip_tts.lock -f 'clip_tts[.]py'
#     停止       : pkill -USR2 -F /tmp/clip_tts.lock -f 'clip_tts[.]py'
#     一時停止/再開: pkill -RTMIN   -F /tmp/clip_tts.lock -f 'clip_tts[.]py'
#     巻き戻し    : pkill -RTMIN+1 -F /tmp/clip_tts.lock -f 'clip_tts[.]py'
#     早送り      : pkill -RTMIN+2 -F /tmp/clip_tts.lock -f 'clip_tts[.]py'
# 割り当ては bin/clip_tts_gnome_hotkey.sh で自動設定できる (GNOME)。

# Style-Bert-VITS2 リポジトリの場所。上から順に探し、中身 (style_bert_vits2) がある所を使う。
#   1. 環境変数 SBV2_DIR (どちらの OS でも、置き場所を自分で決めたとき)
#   2. このスクリプトの隣 (Windows での置き方)
#   3. ~/ai-tools/Style-Bert-VITS2 (Linux での置き方)
_SBV2_CANDIDATES = ([Path(os.environ["SBV2_DIR"])] if os.environ.get("SBV2_DIR", "").strip() else []) + [
    Path(__file__).parent / "Style-Bert-VITS2",
    Path.home() / "ai-tools" / "Style-Bert-VITS2",
]
_SBV2_CANDIDATES.append(_runtimes.directory("sbv2"))
SBV2_DIR = next((d for d in _SBV2_CANDIDATES if (d / "style_bert_vits2").is_dir()), _SBV2_CANDIDATES[0])
if os.environ.get("SBV2_DIR", "").strip() and SBV2_DIR != _SBV2_CANDIDATES[0]:
    print(f"警告: SBV2_DIR={os.environ['SBV2_DIR']} に Style-Bert-VITS2 が見つからないので、{SBV2_DIR} を使います",
          file=sys.stderr)
sys.path.insert(0, str(SBV2_DIR))
try:
    from eng2kana import normalize_numbers, remove_unreadable, replace_english_words, replace_japanese_readings, add_pauses, PARAGRAPH_BREAK, read_leftover
    HAS_ENG2KANA = True
except ImportError:
    # Irodori モードは辞書なしで英単語を読めるため eng2kana 無しでも動く
    # (alkana が無い system python3 での実行を許す)
    HAS_ENG2KANA = False
    PARAGRAPH_BREAK = "\x07"

    def normalize_numbers(t):
        return t

    def remove_unreadable(t):
        return t

    def replace_english_words(t, dict_only=False):
        return t

    def replace_japanese_readings(t):
        return t

    def add_pauses(t):
        return re.sub(r"\n{2,}", PARAGRAPH_BREAK, t)

try:
    import pyperclip
except ImportError:
    # pyperclip 無し環境用フォールバック (Windows: Win32 API / Linux: xclip 等)
    class pyperclip:  # noqa: N801 - 最小互換シム
        @staticmethod
        def paste():
            if IS_WINDOWS:
                import ctypes
                CF_UNICODETEXT = 13
                u32 = ctypes.windll.user32
                k32 = ctypes.windll.kernel32
                # 64bit Python では restype 既定が c_int (32bit) でポインタが壊れるため明示
                u32.GetClipboardData.restype = ctypes.c_void_p
                k32.GlobalLock.restype = ctypes.c_void_p
                k32.GlobalLock.argtypes = [ctypes.c_void_p]
                k32.GlobalUnlock.argtypes = [ctypes.c_void_p]
                # 他アプリがクリップボードを掴んでいると OpenClipboard が失敗するため軽くリトライ
                for _ in range(3):
                    if u32.OpenClipboard(None):
                        try:
                            h = u32.GetClipboardData(CF_UNICODETEXT)
                            if not h:
                                return ""
                            p = k32.GlobalLock(h)
                            if not p:
                                return ""
                            try:
                                return ctypes.wstring_at(p)
                            finally:
                                k32.GlobalUnlock(h)
                        finally:
                            u32.CloseClipboard()
                    time.sleep(0.01)
                return ""
            for cmd in (["xclip", "-selection", "clipboard", "-o"],
                        ["wl-paste"], ["xsel", "-b"]):
                if shutil.which(cmd[0]):
                    try:
                        return subprocess.run(cmd, capture_output=True, text=True,
                                              timeout=5).stdout
                    except Exception:
                        pass
            return ""


# --- テキスト前処理（tts.pyと同じ） ---

class HTMLTextExtractor(HTMLParser):
    SKIP_TAGS = {"script", "style", "code", "pre", "svg", "head"}

    def __init__(self):
        super().__init__()
        self.result = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
        if tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.result.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP_TAGS:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._skip_depth == 0:
            self.result.append(data)

    def get_text(self) -> str:
        return "".join(self.result)


def strip_markdown(text):
    text = re.sub(r"```[\s\S]*?```", "", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    text = re.sub(r"!\[.*?\]\(.*?\)", "", text)
    text = re.sub(r"\[(.+?)\]\(.*?\)", r"\1", text)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    text = re.sub(r"^\|[-:| ]+\|$", "", text, flags=re.MULTILINE)
    text = re.sub(r"\|", " ", text)
    text = re.sub(r"^[\s]*[-*+]\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[\s]*\d+\.\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^>\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[-*_]{3,}$", "", text, flags=re.MULTILINE)
    return text


def preprocess(text):
    """テキストを音声化できる形に整形"""
    # HTMLタグっぽいものがあれば除去
    if re.search(r"<[a-z][^>]*>", text, re.IGNORECASE):
        parser = HTMLTextExtractor()
        parser.feed(text)
        text = parser.get_text()
    # Markdown記法っぽいものがあれば除去
    if re.search(r"[#`*\[]", text):
        text = strip_markdown(text)
    text = re.sub(r"[━─=\-]{3,}", "", text)
    text = re.sub(r"https?://\S+", "。", text)
    text = re.sub(r"(?<=\d)[〜～](?=\d)", "から", text)   # 1.5〜1.7秒 → 1.5から1.7秒 (Irodori の経路と同じ読み)
    text = normalize_numbers(text)
    text = replace_japanese_readings(text)  # 東京→とうきょう, %→パーセント等を先に処理
    text = remove_unreadable(text)
    text = replace_english_words(text)
    # 読みの分からない英字の語は、つづりから読みを作る (消すと文の意味が変わる)。ハッシュなどは消す
    text = re.sub(r"(?<![a-zA-Z0-9])(?=[a-zA-Z0-9_.\-/\\]*[a-zA-Z])[a-zA-Z0-9_.\-/\\]{2,}(?![a-zA-Z0-9])", lambda m: read_leftover(m[0]), text)
    text = re.sub(r"[「」『』\"'`“”‘’]", "", text)
    text = re.sub(r"(?<=[ぁ-ゖァ-ヺー々一-鿿0-9、。！？])[ \t　]+(?=[ぁ-ゖ一-鿿0-9、。！？])"
                  r"|(?<=[ぁ-ゖ一-鿿、。！？])[ \t　]+(?=[ぁ-ゖァ-ヺー々一-鿿0-9、。！？])", "", text)
    text = add_pauses(text)
    return text.strip()


def _kanji_number(digits):
    """整数を漢数字にする。3090 → 三千九十、13500 → 一万三千五百。"""
    n, names, out = int(digits), "〇一二三四五六七八九", ""
    for unit, name in ((10 ** 8, "億"), (10 ** 4, "万")):
        if n >= unit:
            out += _kanji_number(n // unit) + name
            n %= unit
    for unit, name in ((1000, "千"), (100, "百"), (10, "十")):
        q, n = divmod(n, unit)
        if q:
            out += ("" if q == 1 else names[q]) + name
    return out + (names[n] if n else "")


def _large_numbers(text):
    """4桁以上の整数を漢数字にする。Irodori は「3090」「5001」「2578」を別の数に読み崩すが、
    漢数字なら読める。小数・時刻・英数字の記号・0始まりは触らない。"""
    return re.sub(r"(?<![0-9A-Za-z.,:_])(?:[1-9][0-9]{0,2}(?:,[0-9]{3})+|[1-9][0-9]{3,11})(?![0-9A-Za-z_]|[.,:][0-9])",
                  lambda m: _kanji_number(m[0].replace(",", "")), text)


# 英単語をそのまま渡すと 1 文字ずつ読んでしまう声 (VOICEVOX)。main で決める。
SPELL_ENGLISH = False


def _english_to_kana(text):
    """辞書に無い英単語も読みに直す。alkana が無い環境でも、つづりから読みを作る。"""
    text = replace_english_words(text)
    return re.sub(r"(?<![a-zA-Z0-9])(?=[a-zA-Z0-9_.\-/\\]*[a-zA-Z])[a-zA-Z0-9_.\-/\\]{1,}(?![a-zA-Z0-9])",
                  lambda m: read_leftover(m[0]) if len(m[0]) > 1 else m[0], text)


def _irodori_prepare(text):
    """Irodori に渡す前処理 (HTML/MD除去 + 辞書 + 記号→ポーズ)。空なら None を返す。
    eng2kana の alkana 変換は掛けず辞書語だけ置換 (Irodori は英単語・数字を読める)。"""
    # HTML/Markdown の除去だけ preprocess と同じものを掛ける
    if re.search(r"<[a-z][^>]*>", text, re.IGNORECASE):
        p = HTMLTextExtractor()
        p.feed(text)
        text = p.get_text()
    if re.search(r"[#`*\[]", text):
        text = strip_markdown(text)
    text = re.sub(r"[━─=\-]{3,}", "", text).strip()
    if not text:
        return None
    # http(s) の URL は読み上げない。ASCII の URL 文字が続く限りを1つの塊とみなし、
    # 空白・括弧・引用符・日本語(2バイト文字)が出た所で終端 → 一拍(、)に置換する。
    text = re.sub(r"https?://[A-Za-z0-9\-._~:/?#@!$&*+,;=%]*", "、", text)
    text = normalize_numbers(text)
    # dictionary.csv のカスタム読み (固有名詞・製品名・略語)。辞書語だけ(dict_only)。
    text = replace_japanese_readings(text)
    text = replace_english_words(text, dict_only=True)
    if SPELL_ENGLISH:
        # VOICEVOX は「Tailscale」を「ティイエエアイエル…」と 1 文字ずつ読む
        text = _english_to_kana(text)
    # 記号は「とにかく全部」名前で読まず一拍(、)にする。残すのは:
    #   かな・漢字・英数字(全角含む)・長音ー・々・句読点(。、！？!?)・空白・％、
    #   および数字に付く 小数点/桁区切り/時刻コロン(3.14 / 1,000 / 10:30 / 16:9)。
    # それ以外(/ ・ : ; @ # & = < > 【】「」() ○●★※〆♪ ℃ ¥ → 等すべて)は 、 に。
    # かぎ括弧・引用符・語をつなぐ記号は間を空けずに取る。全部を「、」にすると
    # 「クリップ、は、」のように途切れて、たどたどしく聞こえる。
    text = re.sub(r"[「」『』\"'`“”‘’]", "", text)
    text = re.sub(r"(?<=[^\s\d])[_+＋](?=\S)", " ", text)
    text = re.sub(r"[)）\]］](?=[ぁ-ん。、！？!?])", "", text)   # 閉じ括弧の直後が助詞や句読点なら間は不要
    text = re.sub(r"[〜～]", "から", text)     # 波ダッシュだけは「から」と読む
    text = re.sub(r"[\r\n]+", "。", text)      # 改行(CR/LF)→句点(一拍)
    text = re.sub(r"(?<=\d)[.．](?=\d)", "\x01", text)   # 小数点を一時退避 (3.14)
    text = re.sub(r"(?<=\d)[,，](?=\d)", "\x02", text)   # 桁区切りを一時退避 (1,000)
    text = re.sub(r"(?<=\d)[:：](?=\d)", "\x03", text)   # 時刻/比を一時退避 (10:30, 16:9)
    text = re.sub(r"[^0-9A-Za-z０-９Ａ-Ｚａ-ｚ"
                  r"ぁ-ゖァ-ヺー々一-鿿"
                  r"。、！？!?\s%％\x01\x02\x03]", "、", text)
    text = text.replace("\x01", ".").replace("\x02", ",").replace("\x03", ":")
    # 記号・空白が連続しても「間」は一拍だけにする(何拍も空けない)。、。とその周囲の
    # 空白の連続を1つに畳む(run 内に。があれば。、無ければ、)。
    text = re.sub(r"[ \t　]*[、。][、。\s　]*",
                  lambda m: "。" if "。" in m.group() else "、", text)
    # 記号を含まない複数の空白も一拍(、)に(単一の空白は語間としてそのまま残す)。
    text = re.sub(r"[ \t　]{2,}", "、", text)
    # 日本語の間に残った空白を詰める (「カーム の」→「カームの」)。カタカナ同士は語の区切りとして残す。
    ja = r"ぁ-ゖァ-ヺー々一-鿿0-9、。！？"
    text = re.sub(rf"(?<=[{ja}])[ \t　]+(?=[ぁ-ゖ一-鿿0-9、。！？])|(?<=[ぁ-ゖ一-鿿、。！？])[ \t　]+(?=[{ja}])", "", text)
    text = re.sub(r"^[、。]+|[、。]+$", "", text).strip()   # 先頭・末尾の余分な間を除去
    return text or None


def split_sentences(text, max_len=100):
    """文を分割する。先頭にPARAGRAPH_BREAK(\\x07)が残る文は段落区切り直後を示す"""
    raw_parts = re.split(r"(?<=[。！？])", text)
    sentences = []
    pending_break = False
    for part in raw_parts:
        part = part.strip()
        # 先頭の段落マーカーを検出して保留
        while part.startswith(PARAGRAPH_BREAK):
            pending_break = True
            part = part[1:].lstrip()
        if not part:
            continue
        if not re.search(r"[぀-ヿ一-鿿]", part):
            continue
        # 段落マーカーを文の先頭に付け直す（合成側で検出するため）
        prefix = PARAGRAPH_BREAK if pending_break else ""
        pending_break = False
        if len(part) > max_len:
            sub_parts = re.split(r"(?<=[、,])", part)
            buf = ""
            first = True
            for sp in sub_parts:
                if len(buf) + len(sp) > max_len:
                    if buf:
                        sentences.append((prefix if first else "") + buf)
                        first = False
                    buf = sp[:max_len]
                else:
                    buf += sp
            if buf:
                sentences.append((prefix if first else "") + buf)
        else:
            sentences.append(prefix + part)
    return sentences


# --- WAV処理 ---

def make_wav(sample_rate, channels, bits_per_sample, pcm_data):
    byte_rate = sample_rate * channels * bits_per_sample // 8
    block_align = channels * bits_per_sample // 8
    data_size = len(pcm_data)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + data_size, b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate, byte_rate, block_align, bits_per_sample,
        b"data", data_size,
    )
    return header + pcm_data


def make_wav_stream_header(sample_rate, channels=1, bits_per_sample=16):
    """ストリーミング用の WAV ヘッダ。data サイズを最大値にしておき、以降 PCM を継ぎ足しで
    流し込んで EOF(パイプ close) まで再生させる。ffplay は生 PCM の -ac/-ar 指定を
    受け付けないため、自己記述の WAV として先頭にこのヘッダを送る。"""
    byte_rate = sample_rate * channels * bits_per_sample // 8
    block_align = channels * bits_per_sample // 8
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 0xFFFFFFFF, b"WAVE",
        b"fmt ", 16, 1, channels, sample_rate, byte_rate, block_align, bits_per_sample,
        b"data", 0xFFFFFFFF,
    )


def level_pcm(pcm, target=0.1, peak=0.75):
    """16bit PCM の音量を、平均が target・最大が peak を超えないようにそろえる。

    SBV2 は一文ごとに最大値を 100% まで引き上げて返すので、再生時に 44.1kHz から変換されると
    限界を超えて音割れし、文ごとに音量も変わる。"""
    import array
    samples = array.array("h")
    samples.frombytes(pcm[:len(pcm) // 2 * 2])
    voiced = [v for v in samples if abs(v) > 300]
    if not voiced:
        return pcm
    top = max(max(voiced), -min(voiced))
    rms = (sum(v * v for v in voiced) / len(voiced)) ** 0.5
    gain = min(target * 32768 / rms, peak * 32767 / top)
    return array.array("h", (int(v * gain) for v in samples)).tobytes()


def shorten_silence(pcm, sample_rate, keep_sec, threshold=0.0056, min_sec=0.12):
    """16bit モノラル PCM の無音だけを keep_sec 秒までに詰める。話している部分には一切触らない。

    以前は ffmpeg の silenceremove を使っていたが、古い版 (4.4 系) では話している最中の音まで
    0.03〜0.09 秒ずつ削ったり挟んだりして、ブツブツと詰まって聞こえた。
    無音の真ん中を抜くので、声の消え際と出だしはそのまま残る。"""
    import array
    frame = sample_rate // 100   # 10ミリ秒
    samples = array.array("h")
    samples.frombytes(pcm[:len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    limit = (threshold * 32768) ** 2 * frame
    quiet = [sum(v * v for v in samples[i:i + frame]) < limit for i in range(0, len(samples), frame)]
    out, done, i = bytearray(), 0, 0
    while i < len(quiet):
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < len(quiet) and quiet[j]:
            j += 1
        keep = max(int(round(keep_sec * 100)), 2)
        if (j - i) * 0.01 >= min_sec and j - i > keep:
            head = keep // 2
            cut_from, cut_to = (i + head) * frame, (j - (keep - head)) * frame
            out += pcm[done * 2:cut_from * 2]
            done = cut_to
        i = j
    return bytes(out + pcm[done * 2:])


def make_silence_pcm(sample_rate, channels, bits_per_sample, duration_sec):
    num_samples = int(sample_rate * duration_sec)
    return b"\x00" * (num_samples * channels * bits_per_sample // 8)


# --- Irodori VoiceDesign サーバ (:5001) クライアント ---

IRODORI_URL_DEFAULT = "http://127.0.0.1:5001"
# Kitten TTS (CPU だけで動く)。Irodori と同じ POST /synth の口を持つ。
# 使い方: clip_tts -v kitten:Yuki   (声は Yuki / Sakura / Haruka / Aoi / Haruto)
KITTEN_URL_DEFAULT = "http://127.0.0.1:5002"
# Irodori LUNA (v4.1 Small LUNA)。**本番 (:5001) の約 20 倍速**、読み誤りは同じ。
# 本番とはコードも venv も別 (v3 のコードでは v4.1 のモデルを読めない)。
# 起動: cd ~/ai-tools/Irodori-TTS-v41 && env -u LD_LIBRARY_PATH \
#         HF_HOME=~/.cache/huggingface .venv/bin/python luna_server.py --port 5003
# 使い方: clip_tts -v luna:calm  (声は bright / calm。本番と同じ参照音声)
LUNA_URL_DEFAULT = "http://127.0.0.1:5003"
IRODORI_SR = 48000  # irodori_server.py の出力サンプルレート
# 1リクエストに渡す最大文字数。Irodori の合成コストは文字数に対して超線形
# (実測: 32字0.096s/字, 64字0.196s/字, 128字0.277s/字 ≒ O(n^2))。
# 150字だと1チャンク20〜35秒かかり長文が激遅になるため、効率と句読点分割の
# 両立点である ~48字にする。小さすぎ(<32)ると固定オーバーヘッドが目立つ。
# ただしこれは GPU によって変わる値。文の途中で切ると抑揚が切れて、たどたどしくなる。
# Windows 以外は分割長を長めにし、文をなるべく切らない。
IRODORI_CHUNK = int(os.environ.get("IRODORI_CHUNK") or (48 if IS_WINDOWS else 90))

def irodori_synth(text, style, base_url=IRODORI_URL_DEFAULT, speed=1.0):
    """Irodori サーバに1チャンク投げて WAV bytes を得る"""
    payload = {"text": _large_numbers(text), "style": style}
    if speed != 1.0:
        payload["speed"] = speed
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/synth", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def server_supports_speed(info):
    """Irodori 形式の styles と明示的な対応フラグがある場合だけ有効。"""
    return (isinstance(info, dict) and isinstance(info.get("styles"), dict)
            and info.get("speed") is True)


def synthesis_speed(speed, speed_supported):
    """合成時の倍率。非対応サーバーでは従来どおり等速で合成する。"""
    return speed if speed_supported else 1.0


def postprocess_speed(speed, speed_supported):
    """合成時に話速を反映した場合、ffmpeg では二重に加工しない。"""
    return 1.0 if speed_supported else speed


def scaled_pause(seconds, speed, speed_supported):
    """合成時に話速を変えた分、後から挿入・制限する間も縮める。"""
    return seconds / synthesis_speed(speed, speed_supported)


def stream_eligible(is_windows, use_irodori, pitch, speed, speed_supported,
                    stream=False, no_stream=False):
    """Windows は既定で、Linux/Mac は明示指定でストリーミングを使う。"""
    return ((is_windows or stream) and use_irodori and not no_stream
            and pitch == 1.0 and (speed == 1.0 or speed_supported))


def irodori_health(base_url=IRODORI_URL_DEFAULT):
    """サーバ生死確認。OKなら styles の dict、死んでいれば None"""
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/styles", timeout=3) as r:
            return json.loads(r.read())
    except Exception:
        return None


def _irodori_port(base_url):
    m = re.search(r":(\d+)", base_url)
    return m.group(1) if m else "5001"


def _irodori_port_open(base_url):
    """ポートに接続できるか。ロード中のサーバは health に応答しないが
    bind 済みなので TCP 接続だけは通る → 「起動中の別サーバがいる」の判定に使う。"""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", int(_irodori_port(base_url))), timeout=1):
            return True
    except OSError:
        return False


def _install_irodori():
    from voice_claude import runtimes
    try:
        runtimes.install('irodori')
        return True
    except runtimes.RuntimeError_ as exc:
        print(str(exc), file=sys.stderr)
        return False


def start_irodori_server(base_url=IRODORI_URL_DEFAULT, _retry=False):
    """Irodori サーバをローカルで起動する。
    起動できたら Popen オブジェクト (truthy) を返す。失敗なら False。
    プロセスは切り離すので clip_tts と独立に生きる (poll() でのみ死活監視)。
    Irodori が未インストールの場合は自動インストール後に再試行する。
    """
    port = _irodori_port(base_url)
    candidates = [
        os.environ.get("IRODORI_DIR"),
        str(Path.home() / "ai-tools" / "Irodori-TTS"),
    ]
    candidates.append(str(_runtimes.directory("irodori")))
    for d in candidates:
        if not d or not Path(d).is_dir():
            continue
        env = os.environ.copy()
        env["HF_HUB_DISABLE_XET"] = "1"
        if not IS_WINDOWS:
            env.pop("LD_LIBRARY_PATH", None)   # cudnn 衝突回避 (Linux のみ)
        # venv python パスは OS で異なる。Windows はコンソールを持たない pythonw.exe を優先
        # (python.exe だと Win11 でサーバ用の黒いウィンドウが出てしまう)
        venv_bin = Path(d) / ".venv" / ("Scripts" if IS_WINDOWS else "bin")
        if IS_WINDOWS:
            venv_py = venv_bin / "pythonw.exe"
            if not venv_py.exists():
                venv_py = venv_bin / "python.exe"
        else:
            venv_py = venv_bin / "python"
        if venv_py.exists():
            cmd = [str(venv_py), "irodori_server.py", "--port", port]
        elif shutil.which("uv"):
            cmd = ["uv", "run", "--no-sync", "python", "irodori_server.py", "--port", port]
        else:
            continue
        try:
            log_path = Path(tempfile.gettempdir()) / "irodori-server.log"
            log = open(log_path, "ab")
            kwargs = dict(cwd=d, env=env, stdout=log,
                          stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            if IS_WINDOWS:
                # DETACHED_PROCESS は Win11 (既定ターミナル=Windows Terminal) だと
                # 黒いコンソールウィンドウが表示される。CREATE_NO_WINDOW で完全に隠す。
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            else:
                kwargs["start_new_session"] = True
            return subprocess.Popen(cmd, **kwargs)
        except Exception as e:
            print(f"Irodori サーバ起動に失敗: {e}", file=sys.stderr)
            return False
    # 候補ディレクトリが見つからなかった → 自動インストールして再試行
    if not _retry and _install_irodori():
        return start_irodori_server(base_url, _retry=True)
    return False


def start_voice_server(backend, base_url):
    """声に合ったサーバーを裏で起動する。戻り値は start_irodori_server と同じ。"""
    if backend == "irodori":
        return start_irodori_server(base_url)
    from voice_claude.voices import server_command
    spec = server_command(backend, _irodori_port(base_url))
    if spec is None:
        print(f"声 {backend} の実行環境がありません。~/ai-tools の対応フォルダに .venv と依存パッケージを用意し、KITTEN_DIR または IRODORI_V41_DIR を指定してください。", file=sys.stderr)
        return False
    command, directory, extra = spec
    env = dict(os.environ, HF_HUB_DISABLE_XET="1", PYTHONUTF8="1", **extra)
    if os.environ.get("CLAUDE_VOICE_ASSET"):
        from voice_claude.assets import environment
        env.update(environment(os.environ["CLAUDE_VOICE_ASSET"]))
    if not IS_WINDOWS:
        env.pop("LD_LIBRARY_PATH", None)   # cudnn 衝突回避
    kwargs = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
              if IS_WINDOWS else {"start_new_session": True})
    try:
        with open(Path(tempfile.gettempdir()) / f"{backend}-server.log", "wb") as log:
            return subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, **kwargs)
    except OSError as e:
        print(f"声 {backend} の起動に失敗: {e}", file=sys.stderr)
        return False


def split_chunks(text, limit=IRODORI_CHUNK):
    """句点・読点優先で limit 文字以内に分割。
    Irodori は英語も読めるので split_sentences のような日本語フィルタは掛けない。
    limit 内に区切りが無い時は語の途中で切れて不自然な間が出る (例: アカウント→
    アカ/ウント) ため、少しだけ先 (最大 limit+16) まで区切り(句読点・空白)を探してから切る。"""
    chunks = []
    while len(text) > limit:
        # 文の終わりを優先し、1文が limit を超えるときだけ読点で切る
        cut = max(text.rfind(c, 0, limit) for c in "。！？!?")
        if cut < 0:
            cut = text.rfind("、", 0, limit)
        if cut < 0:
            # limit 内に区切り無し → 語の途中切りを避けるため少し先まで探す
            ext = text[:limit + 16]
            cut = max(ext.rfind("。"), ext.rfind("、"), ext.rfind("！"),
                      ext.rfind("？"), ext.rfind("　"), ext.rfind(" "))
        cut = cut + 1 if cut >= 0 else limit
        chunks.append(text[:cut])
        text = text[cut:]
    if text.strip():
        chunks.append(text)
    return chunks


def wav_to_pcm16(wav_bytes, sample_rate, ffmpeg_bin):
    """任意フォーマットの WAV bytes → mono s16 raw PCM (irodori の float WAV 結合用)"""
    p = subprocess.run(
        [ffmpeg_bin, "-v", "error", "-i", "pipe:0",
         "-f", "s16le", "-ac", "1", "-ar", str(sample_rate), "pipe:1"],
        input=wav_bytes, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg PCM変換失敗: {p.stderr.decode(errors='replace')[:200]}")
    return p.stdout


def apply_fx_file(wav_path, pitch, speed, ffmpeg_bin):
    """WAVファイルにピッチ/話速加工 (各0.5〜2.0)。加工後の新しい一時ファイルパスを返す。
    pitch は asetrate+atempo 補正で長さ保持、speed は atempo でピッチ保持"""
    if abs(pitch - 1.0) < 1e-3 and abs(speed - 1.0) < 1e-3:
        return wav_path
    ffprobe = shutil.which("ffprobe") or str(
        Path(ffmpeg_bin).parent / ("ffprobe.exe" if IS_WINDOWS else "ffprobe"))
    try:
        sr = int(subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=sample_rate", "-of", "csv=p=0", wav_path],
            capture_output=True, text=True, timeout=10).stdout.strip())
    except Exception:
        # ffprobe が無いときの既定 (SBV2=44100 / Irodori=48000 なので WAV ヘッダから読む)
        try:
            with open(wav_path, "rb") as fh:
                sr = struct.unpack("<I", fh.read(28)[24:28])[0]
        except Exception:
            sr = IRODORI_SR
    filters = []
    if abs(pitch - 1.0) >= 1e-3:
        filters += [f"asetrate={int(sr * pitch)}", f"aresample={sr}",
                    f"atempo={1.0 / pitch:.6f}"]
    if abs(speed - 1.0) >= 1e-3:
        filters.append(f"atempo={speed:.6f}")
    dst = wav_path + ".fx.wav"
    p = subprocess.run(
        [ffmpeg_bin, "-y", "-loglevel", "error", "-i", wav_path,
         "-af", ",".join(filters), dst], capture_output=True)
    if p.returncode != 0:
        print(f"(ピッチ/速度加工失敗、無加工で再生: {p.stderr.decode(errors='replace')[:120]})",
              file=sys.stderr)
        return wav_path
    try:
        os.remove(wav_path)
    except OSError:
        pass
    return dst


# --- ffplay/ffmpeg検出 ---

def find_ffplay():
    bin = shutil.which("ffplay")
    if bin:
        return bin
    return None


def find_ffmpeg(ffplay_bin):
    """ffmpeg 本体を探す (ffplay と同じディレクトリを優先)"""
    bin = shutil.which("ffmpeg")
    if bin:
        return bin
    if ffplay_bin:
        cand = Path(ffplay_bin).parent / ("ffmpeg.exe" if IS_WINDOWS else "ffmpeg")
        if cand.exists():
            return str(cand)
    return None


# --- メイン ---

MODELS = {
    0: ("amitaro", "amitaro.safetensors", "config.json", "style_vectors.npy"),
    1: ("jvnv-F1-jp", "jvnv-F1-jp_e160_s14000.safetensors", "config.json", "style_vectors.npy"),
    2: ("jvnv-F2-jp", "jvnv-F2_e166_s20000.safetensors", "config.json", "style_vectors.npy"),
    3: ("jvnv-M1-jp", "jvnv-M1-jp_e158_s14000.safetensors", "config.json", "style_vectors.npy"),
    4: ("jvnv-M2-jp", "jvnv-M2-jp_e159_s17000.safetensors", "config.json", "style_vectors.npy"),
    5: ("koharune-ami", "koharune-ami.safetensors", "config.json", "style_vectors.npy"),
}


def main():
    from voice_claude.japanese_args import Parser
    parser = Parser(description="クリップボード→TTS再生（常駐型）")
    parser.add_argument("--model-id", "-m", type=int, default=0,
                        help="モデルID (0=amitaro) ※-v sbv2 のときのみ有効")
    parser.add_argument("--voice", "-v", default="sbv2",
                        help="声の名前: calm / bright / sun / luna / sbv2 / yuki / sakura / haruka / aoi / haruto "
                             "(一覧は claude-voice --voices。voices/ に置いた見本の名前も使える)")
    parser.add_argument("--irodori-url", default=IRODORI_URL_DEFAULT,
                        help=f"Irodori サーバURL (default: {IRODORI_URL_DEFAULT})")
    # Kitten TTS (CPU)。Irodori と同じ口 (POST /synth) なので URL を差し替えるだけ。
    #   起動は kitten_server.py (読み込み 1 秒未満、実時間の約 2.4 倍速)
    parser.add_argument("--voicevox-url", default="http://127.0.0.1:5005", help="VOICEVOX サーバURL")
    parser.add_argument("--kitten-url", default=KITTEN_URL_DEFAULT,
                        help=f"Kitten TTS サーバURL (default: {KITTEN_URL_DEFAULT})")
    parser.add_argument("--luna-url", default=LUNA_URL_DEFAULT,
                        help=f"Irodori LUNA サーバURL (default: {LUNA_URL_DEFAULT})")
    parser.add_argument("--cpu", action="store_true",
                        help="GPU を使わない。sbv2 / f1 / f2 / m1 / m2 / ami 用 (約50字で3秒前後。Kitten は元から CPU)")
    parser.add_argument("--pitch", type=float, default=1.0,
                        help="声の高さ倍率 0.5〜2.0 (長さ保持, default: 1.0)")
    parser.add_argument("--speed", type=float, default=1.0,
                        help="話速倍率 0.5〜2.0 (ピッチ保持, default: 1.0)")
    parser.add_argument("--pause", type=float, default=0.5,
                        help="文間の無音（秒）")
    parser.add_argument("--hotkey-play", default="ctrl+shift+p",
                        help="再生のグローバルホットキー (default: ctrl+shift+p / Mac: Option+Shift+P)")
    parser.add_argument("--hotkey-pause", default="ctrl+shift+space",
                        help="一時停止/再開のホットキー (default: ctrl+shift+space / Mac: Option+Shift+Space)")
    parser.add_argument("--hotkey-rewind", default="ctrl+shift+a",
                        help="巻き戻しのホットキー (default: ctrl+shift+a / Mac: Option+Shift+A)")
    parser.add_argument("--hotkey-forward", default="ctrl+shift+d",
                        help="早送りのホットキー (default: ctrl+shift+d / Mac: Option+Shift+D)")
    parser.add_argument("--hotkey-stop", default="ctrl+shift+s",
                        help="停止のグローバルホットキー (default: ctrl+shift+s / Mac: Option+Shift+S)")
    parser.add_argument("--hotkey-quit", default="ctrl+shift+q",
                        help="終了のグローバルホットキー (default: ctrl+shift+q / Mac: Option+Shift+Q)")
    parser.add_argument("--no-hotkey", action="store_true",
                        help="グローバルホットキーを使わない（ターミナル内キーのみ）")
    parser.add_argument("--prefetch", action="store_true",
                        help="[Linux/Mac] クリップボードが変わったら先に合成しておく（既定は再生を押してから合成）")
    parser.add_argument("--no-prefetch", action="store_true",
                        help="クリップボード変更時の事前合成を無効化")
    parser.add_argument("--stream", action="store_true",
                        help="[Irodori] Linux/Mac でもストリーミング再生を有効化")
    parser.add_argument("--no-stream", action="store_true",
                        help="[Irodori] 長文のストリーミング再生を無効化（全文合成してから再生）")
    parser.add_argument("--autoplay", action="store_true",
                        help="クリップボード変更時に自動再生（デフォルト: pキーで手動再生）")
    parser.add_argument("--allow-multiple", action="store_true",
                        help="二重起動を許可（既定は禁止。複数常駐するとショートカットが全部に届き重複再生する）")
    parser.add_argument("--stop-server-on-exit", action="store_true",
                        help="終了時に Irodori サーバ(:5001)も停止して VRAM を解放（自分で起動した場合は自動で有効）")
    parser.add_argument("--no-start-server", action="store_true",
                        help="Irodori サーバが落ちていても自動起動しない（既定は自動起動して所有）")
    args = parser.parse_args()

    if args.model_id not in MODELS:
        print(f"モデルID {args.model_id} が見つかりません（0-5）", file=sys.stderr)
        sys.exit(1)

    for _n, _v in (("pitch", args.pitch), ("speed", args.speed)):
        if not (0.5 <= _v <= 2.0):
            parser.error(f"--{_n} は 0.5〜2.0 の範囲で指定してください (指定値: {_v})")

    # 二重起動防止（重複再生・停止不能の原因になるため）
    if not args.allow_multiple:
        _single_instance_or_exit()

    ffplay_bin = find_ffplay()
    if not ffplay_bin:
        print("ffplay が見つかりません。ffmpegをインストールしてください。", file=sys.stderr)
        sys.exit(1)
    ffmpeg_bin = find_ffmpeg(ffplay_bin)
    # `-v kitten:Yuki` のときは Kitten サーバ (:5002) に向ける。
    #   Kitten は Irodori と**同じ口 (POST /synth)** なので、URL と声名を差し替えるだけでよい。
    #   分岐を増やさない方が壊れにくいので、以降は Irodori の経路をそのまま流用する。
    # 声の名前 (calm / sun / yuki 等) から、仕組みとサーバーを決める。どのサーバーも同じ口 (POST /synth) を持つ。
    from voice_claude.voices import PORTS, resolve, CPU_BACKENDS
    from voice_claude import assets
    try:
        asset_name = assets.selected_voice(args.voice)
        store = assets.Store()
        store.ensure(asset_name, lambda message: print('\r' + message, end='', flush=True))
        os.environ.update(assets.environment(asset_name, store))
    except (assets.AssetError, OSError, ValueError) as exc:
        print(f'声の準備に失敗しました: {exc}', file=sys.stderr)
        return 1
    try:
        backend, args.voice = resolve(args.voice)
    except ValueError as e:
        parser.error(str(e))
    if backend == "voicevox":
        global SPELL_ENGLISH
        SPELL_ENGLISH = True
        from voice_claude.voices import VOICEVOX
        print("使用する声: " + VOICEVOX[args.voice][2], flush=True)
    if backend == "sbv2":
        if not args.voice.isdigit() or int(args.voice) not in MODELS:
            parser.error("sbv2 の番号は 0〜5 で指定してください")
        args.model_id = int(args.voice) or args.model_id
    elif backend != "irodori":
        args.irodori_url = {"kitten": args.kitten_url, "luna": args.luna_url, "voicevox": args.voicevox_url}.get(backend) or f"http://127.0.0.1:{PORTS[backend]}"
    use_irodori = backend != "sbv2"
    if args.cpu:
        if backend not in CPU_BACKENDS:
            parser.error("--cpu は sbv2 / f1 / f2 / m1 / m2 / ami と Kitten / VOICEVOX の声だけで使えます")
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"   # torch を読み込む前に GPU を見えなくする
    if use_irodori and not ffmpeg_bin:
        print("ffmpeg が見つかりません (Irodori の WAV 結合に必要)。", file=sys.stderr)
        sys.exit(1)

    # 自分で起動して所有する Irodori サーバの Popen。終了時にこれを確実に止める
    # (pkill は Windows に無いので名前ではなく PID/ハンドルで止める)。
    _owned = {"proc": None}

    if use_irodori:
        # Irodori クローンサーバ (:5001) を使う。モデルロード不要 (torch 不要)。
        info = irodori_health(args.irodori_url)
        if info is None and not args.no_start_server:
            # サーバが落ちていれば clip_tts が自分で起動して所有する (Windows の in-process 相当)。
            # 自分で起動した場合は終了時にそのサーバも落として VRAM を解放する。
            print(f"{backend} サーバが起動していないので起動します ({args.irodori_url})...")
            _proc = start_voice_server(backend, args.irodori_url)
            if _proc:
                # 初回はモデルDL(約4GB)があるため最大10分待つ。
                # モデルはインストール先ではなく HF キャッシュに落ちるのでそちらを見る
                _hub = os.environ.get("HF_HUB_CACHE") or str(
                    Path(os.environ.get("HF_HOME") or Path.home() / ".cache" / "huggingface") / "hub")
                _first_run = backend == "irodori" and not (Path(_hub) / "models--Aratako--Irodori-TTS-500M-v3").exists()
                _max_wait = 600 if _first_run else 180
                if _first_run:
                    print("初回起動のためモデルをダウンロードします (約4GB、数分〜十数分)...")
                else:
                    print("ロード中 (〜1〜2分)...")
                for _i in range(_max_wait // 3):
                    for _ in range(6):   # 0.5秒ごとに見て、できしだい進む
                        time.sleep(0.5)
                        if irodori_health(args.irodori_url) is not None:
                            break
                    info = irodori_health(args.irodori_url)
                    if info is not None:
                        break
                    # サーバプロセスが即死していたら原因を切り分ける
                    if _proc is not None and hasattr(_proc, "poll") and _proc.poll() is not None:
                        if _irodori_port_open(args.irodori_url):
                            # bind 負け = 別のサーバがロード中 → そちらの完了を待つ
                            print(f"  別の {backend} サーバが起動中のためそちらを待ちます...")
                            _proc = None
                            continue
                        _log = Path(tempfile.gettempdir()) / f"{backend}-server.log"
                        print(f"{backend} サーバが起動直後に終了しました (exit={_proc.returncode})。",
                              file=sys.stderr)
                        print(f"ログ確認: {_log}", file=sys.stderr)
                        break
                    if _i > 0 and _i % 10 == 0:
                        print(f"  起動待ち... ({(_i + 1) * 3}秒経過)")
                if info is not None:
                    if _proc is not None:  # 自分の proc が生きている = 本当に所有
                        _owned["proc"] = _proc
                        args.stop_server_on_exit = True  # 終了時に落とす
                    print(f"{backend} サーバ起動完了。")
        if info is None:
            print(f"{backend} サーバ ({args.irodori_url}) に接続できません。", file=sys.stderr)
            if backend != "irodori":
                print(f"声 {backend} を起動できませんでした。ログ: {Path(tempfile.gettempdir()) / (backend + '-server.log')}", file=sys.stderr)
                sys.exit(1)
            _iport = _irodori_port(args.irodori_url)
            _idir = os.environ.get("IRODORI_DIR", "")
            if IS_WINDOWS:
                _idir = _idir or str(Path.home() / "ai-tools" / "Irodori-TTS")
                print(f"手動起動: cd \"{_idir}\" && "
                      f".venv\\Scripts\\python.exe irodori_server.py --port {_iport}", file=sys.stderr)
                print("または環境変数 IRODORI_DIR にインストール先を設定してください。", file=sys.stderr)
            else:
                _idir = _idir or str(Path.home() / "ai-tools" / "Irodori-TTS")
                print(f"手動起動: cd {_idir} && "
                      f"env -u LD_LIBRARY_PATH HF_HUB_DISABLE_XET=1 "
                      f"nohup .venv/bin/python irodori_server.py --port {_iport} &", file=sys.stderr)
            sys.exit(1)
        # Kitten は /styles が {"Yuki": "...", ...} をそのまま返す (Irodori は {"styles": {...}})
        speed_supported = server_supports_speed(info)
        styles = list(info.get("styles", info) if isinstance(info, dict) else {})
        if args.voice not in styles:
            print(f"style '{args.voice}' はサーバに未定義 (使える声: {styles})。"
                  f"voices/{args.voice}.wav を置いてサーバ再起動してください。", file=sys.stderr)
            sys.exit(1)
        name = f"{backend}:{args.voice}"
        device = args.irodori_url
        model = None
    else:
        speed_supported = False
        # モデルロード (SBV2 in-process)
        print("TTSモデルを読み込み中...")
        import torch
        from style_bert_vits2.constants import Languages
        from style_bert_vits2.nlp import bert_models
        from style_bert_vits2.tts_model import TTSModel

        device = "cuda" if torch.cuda.is_available() else "cpu"
        asset_name = os.environ.get('CLAUDE_VOICE_ASSET')
        if asset_name:
            from voice_claude.assets import Store
            store = Store()
            files = store.files(asset_name)
            bert = next(f for f in files if f.get('repo', '').startswith('ku-nlp/'))
            bert_path = store.target(bert).parent
            bert_models.load_model(Languages.JP, pretrained_model_name_or_path=str(bert_path), device_map=device)
            bert_models.load_tokenizer(Languages.JP, pretrained_model_name_or_path=str(bert_path))
        else:
            bert_models.load_model(Languages.JP, device_map=device)
        if not asset_name:
            bert_models.load_tokenizer(Languages.JP)

        model_root = SBV2_DIR / "model_assets"
        name, weights, cfg, style_vec = MODELS[args.model_id]
        def asset_path(filename):
            if asset_name:
                return store.target(next(f for f in files if not f.get('repo', '').startswith('ku-nlp/')
                                         and (f['path'].endswith('/' + filename) or f['path'] == filename)))
            return model_root / name / filename
        model = TTSModel(
            model_path=asset_path(weights),
            config_path=asset_path(cfg),
            style_vec_path=asset_path(style_vec),
            device=device,
        )

    SEEK_STEP = 10  # 早送り/巻き戻しの秒数

    # グローバルショートカットの方式を決定
    #   Windows → RegisterHotKey (キー専有) / Linux・Mac → シグナル (OS ショートカット経由)
    hotkey_mode = None
    if not args.no_hotkey:
        hotkey_mode = "win" if IS_WINDOWS else "signal"

    print()
    print("=== クリップボード→TTS再生 ===")
    print(f"モデル: {name} / デバイス: {device}")
    if hotkey_mode == "win":
        print(f"グローバルホットキー: (Mac keyboard: Option=Ctrl として押す)")
        print(f"  {args.hotkey_play:<24} → 再生")
        print(f"  {args.hotkey_pause:<24} → 一時停止/再開")
        print(f"  {args.hotkey_rewind:<24} → 巻き戻し ({SEEK_STEP}秒)")
        print(f"  {args.hotkey_forward:<24} → 早送り ({SEEK_STEP}秒)")
        print(f"  {args.hotkey_stop:<24} → 停止")
        print(f"  {args.hotkey_quit:<24} → 終了")
        print(f"（ターミナル内でも p/space/a/d/s/q で同じ操作が可能）")
    elif hotkey_mode == "signal":
        print(f"ターミナルキー: p=再生 / space=一時停止 / a=巻戻 / d=早送 / s=停止 / q=終了")
        print(f"OS グローバルショートカット (PID={os.getpid()}): "
              f"下記を GNOME のキー設定に割当 (自動: bin/clip_tts_gnome_hotkey.sh)")
        print(f"  再生 : pkill -USR1 -F /tmp/clip_tts.lock -f 'clip_tts[.]py'   （既定: Ctrl+Shift+P に割当）")
        print(f"  停止 : pkill -USR2 -F /tmp/clip_tts.lock -f 'clip_tts[.]py'   （既定: Ctrl+Shift+S）")
    else:
        print("ターミナルキー: p=再生 / space=一時停止 / a=巻戻 / d=早送 / s=停止 / q=終了")
    print("==============================")
    print()

    # 再生状態
    state = {
        "ffplay": None,
        "wav_path": None,      # 現在再生中のWAVファイルパス
        "start_pos": 0.0,      # 最後にffplayに渡した -ss 値
        "start_time": None,    # ffplay起動時のtime.time()
        "paused_at": None,     # 一時停止中の再生位置（秒）。Noneなら停止or再生中
        "streaming": False,    # ストリーミング再生中か (シーク/一時停止を無効化)
    }

    def current_position():
        """現在の再生位置（秒）を推定"""
        if state["paused_at"] is not None:
            return state["paused_at"]
        if state["start_time"] is None:
            return 0.0
        return state["start_pos"] + (time.time() - state["start_time"])

    def _kill_ffplay():
        p = state["ffplay"]
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=2)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        state["ffplay"] = None

    def _start_ffplay(start_pos=0.0):
        """現在のwav_pathをstart_posから再生開始"""
        if not state["wav_path"]:
            return
        cmd = [ffplay_bin, "-nodisp", "-autoexit", "-loglevel", "error", "-hide_banner"]
        if start_pos > 0:
            cmd.extend(["-ss", f"{start_pos:.2f}"])
        cmd.append(str(state["wav_path"]))
        state["ffplay"] = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        state["start_pos"] = start_pos
        state["start_time"] = time.time()
        state["paused_at"] = None

    def stop_playback():
        with playback_lock:
            _kill_ffplay()
            state["start_time"] = None
            state["paused_at"] = None
            state["streaming"] = False

    def pause_toggle():
        """一時停止/再開"""
        with playback_lock:
            if state.get("streaming"):
                print("(ストリーミング再生中は一時停止できません。停止=s)", flush=True)
                return
            if state["paused_at"] is not None:
                # 再開
                pos = state["paused_at"]
                print(f"[再開] {pos:.1f}秒から")
                _start_ffplay(pos)
                return
            p = state["ffplay"]
            if p and p.poll() is None:
                pos = current_position()
                _kill_ffplay()
                state["paused_at"] = pos
                print(f"[一時停止] {pos:.1f}秒")
            else:
                print("(再生中ではありません)")

    def seek(delta):
        """現在位置から delta 秒シーク"""
        with playback_lock:
            if state.get("streaming"):
                print("(ストリーミング再生中はシークできません。停止=s)", flush=True)
                return
            if not state["wav_path"]:
                print("(再生対象がありません)")
                return
            new_pos = max(0.0, current_position() + delta)
            # 再生中でも一時停止中でも、新しい位置から再開
            _kill_ffplay()
            print(f"[{'早送り' if delta > 0 else '巻き戻し'}] → {new_pos:.1f}秒")
            _start_ffplay(new_pos)

    # 事前合成のキャッシュ
    cache = {
        "text": None,       # 合成元のクリップボードテキスト（生）
        "wav_path": None,   # 合成済みWAVのパス
        "lock": threading.Lock(),
    }
    # 合成は一度に1つだけ。先読み(監視)スレッドと手動再生スレッドが同じ長文を
    # 別々にサーバへ投げると、単一スレッドのサーバが二重負荷で詰まるため直列化する。
    synth_lock = threading.Lock()

    # 再生の「停止→開始」をアトミックにするロック。p(再生)を素早く二度押しても
    # ffplay が二重起動して音が重なるのを防ぐ（stop/seek/pause も同じロックで直列化）。
    # stop_playback を内側から再入するため RLock。
    playback_lock = threading.RLock()

    timing = threading.local()
    wav_timings = {}

    def _timing_log(accepted, first, count):
        print(f'読み上げ計時 受付={accepted:.2f} 最初の音={first:.2f} 再生開始={time.time():.2f} 文字数={count} 声={asset_name}', flush=True)

    def _play_wav(wav):
        """再生中を止めて wav を先頭から再生する（二重再生防止）。"""
        with playback_lock:
            stop_playback()
            state["wav_path"] = wav
            _start_ffplay(0.0)
            if wav in wav_timings:
                accepted, first, count = wav_timings[wav]
                _timing_log(getattr(timing, 'accepted', accepted), first, count)

    def _is_speech_like(text):
        """TTSで読み上げる価値があるテキストか判定（ノイズ除外）"""
        if not text or len(text.strip()) < 3:
            return False
        # 単純すぎる文字列（URLだけ、パスだけ等）はスキップ
        s = text.strip()
        if re.fullmatch(r"https?://\S+", s):
            return False
        if re.fullmatch(r"[A-Za-z0-9_./\\:\-=?&%+#]+", s):
            return False
        # 日本語 or 十分な英数混在
        if not re.search(r"[぀-ヿ一-鿿]", s) and len(s) < 20:
            return False
        if len(s) > 5000:  # 長すぎるのも事前合成は避ける
            return False
        return True

    _restart_lock = threading.Lock()

    def _restart_irodori():
        """セッション中にサーバが死んでいたら再起動して復帰を待つ (モデルDL済み前提で最大180秒)。
        事前合成スレッドと再生スレッドが同時に呼んでも二重 spawn しないよう直列化する。"""
        nonlocal speed_supported
        with _restart_lock:
            info = irodori_health(args.irodori_url)
            if info is not None:
                speed_supported = server_supports_speed(info)
                return True  # 生きている (一時的な通信エラー or 他スレッドが復旧済み)
            print(f"  {backend} サーバが落ちています。再起動します (〜1〜2分)...")
            proc = start_voice_server(backend, args.irodori_url)
            if not proc:
                return False
            for _ in range(60):
                time.sleep(3)
                info = irodori_health(args.irodori_url)
                if info is not None:
                    speed_supported = server_supports_speed(info)
                    print(f"  {backend} サーバ復帰。")
                    if proc is not None:  # 自分で起動し直した → 終了時に落とす
                        _owned["proc"] = proc
                        args.stop_server_on_exit = True
                    return True
                if proc is not None and hasattr(proc, "poll") and proc.poll() is not None:
                    if _irodori_port_open(args.irodori_url):
                        proc = None  # bind 負け = 別サーバがロード中 → そちらを待つ
                        continue
                    return False
            return False

    # 語の途中で強制分割された時に「間」を入れると不自然 (例: アカウント→アカ ▷ ウント)
    # になるため、チャンクがこの文字で終わっている時だけポーズを挟む。
    _IRODORI_PAUSE_AFTER = "。、！？!?，,；;…"

    def _cap_silence_pcm(pcm):
        """合成後 PCM 内の無音(=間)を最大 IRODORI_PAUSE_SEC 秒(既定0.25=半拍)に切り詰め、
        すべての間を短く均一にする。Irodori が 、。 等で作る間の長さは合成側で決まりテキストでは
        変えられないため、音声から無音区間を検出して上限を掛ける。IRODORI_PAUSE_SEC=0 で無効。"""
        try:
            sec = float(os.environ.get("IRODORI_PAUSE_SEC", "0.25"))
        except ValueError:
            sec = 0.25
        sec = scaled_pause(sec, args.speed, speed_supported)
        if sec <= 0 or not pcm:
            return pcm
        return shorten_silence(pcm, IRODORI_SR, sec)

    def _irodori_synth_chunk(chunk, i=0):
        """1チャンクを合成して PCM(bytes) を返す。無音(間)は半拍に切り詰める。
        サーバ死亡時は1回だけ再起動リトライ。失敗 None。"""
        for _attempt in range(2):
            try:
                wav = irodori_synth(chunk, args.voice, args.irodori_url,
                                    speed=synthesis_speed(args.speed, speed_supported))
                return _cap_silence_pcm(wav_to_pcm16(wav, IRODORI_SR, ffmpeg_bin))
            except Exception as e:
                if _attempt == 0 and _restart_irodori():
                    continue
                print(f"  エラー[{i+1}]: {e}", flush=True)
        return None

    def _irodori_gap_after(prev_chunk, pause=None):
        """直前チャンクの末尾が句読点ならチャンク境界に挿入する無音を返す。半拍=args.pause の
        半分(既定 0.5→0.25 秒)。読点で切った所 (文の途中) には足さない。
        語の途中(強制分割)なら 0。速さ対応サーバーでは話速に合わせて縮める。"""
        if prev_chunk and prev_chunk.rstrip()[-1:] in "、，,":
            return 0.0   # 文の途中。合成した音の末尾にある間だけで足りる
        if prev_chunk and prev_chunk.rstrip()[-1:] in _IRODORI_PAUSE_AFTER:
            return scaled_pause(args.pause * 0.5 if pause is None else pause,
                                args.speed, speed_supported)
        return 0.0

    def _synthesize_irodori(text):
        """Irodori サーバでチャンクごとに合成し、PCM 連結して WAV ファイルを返す (全文一括)。"""
        prepared = _irodori_prepare(text)
        if not prepared:
            return None
        all_pcm = b""
        prev = None
        for i, chunk in enumerate(split_chunks(prepared)):
            pcm = _irodori_synth_chunk(chunk, i)
            if pcm and getattr(timing, "first", None) is None:
                timing.first = time.time()
            if pcm is None:
                continue
            if all_pcm and _irodori_gap_after(prev) > 0:
                all_pcm += make_silence_pcm(IRODORI_SR, 1, 16, _irodori_gap_after(prev))
            all_pcm += pcm
            prev = chunk
        if not all_pcm:
            return None
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp.write(make_wav(IRODORI_SR, 1, 16, all_pcm))
        tmp.close()
        return tmp.name

    def _stream_eligible():
        """ピッチ加工が不要で、話速を合成時に反映できる場合に使用する。"""
        return stream_eligible(IS_WINDOWS, use_irodori, args.pitch, args.speed,
                               speed_supported, args.stream, args.no_stream)

    def _play_streaming_irodori(text):
        """先頭チャンクが出来た瞬間に鳴らし、残りは裏で合成しながら
        ffplay へ PCM を流し込む。長文でも最初の音が ~2秒で出る。合成し終えた全文は
        キャッシュにも保存し、次回押下からは通常のファイル再生(シーク/一時停止可)になる。
        ※パイプ再生のため、ストリーミング中は シーク/早送り/巻戻し/一時停止 は無効
          (停止 s・終了 q は有効)。Linux/Mac は --stream 指定時に使う。"""
        prepared = _irodori_prepare(text)
        if not prepared:
            print("(合成対象なし)", flush=True)
            return

        accepted = getattr(timing, 'accepted', time.time())
        def _run():
            timing.accepted = accepted
            proc = None
            with synth_lock:            # 先読み(監視)スレッドと直列化 (サーバ二重負荷回避)
                # ロック待ちの間に先読みが完了していたら、それを通常再生(フル機能)する
                with cache["lock"]:
                    done = cache["wav_path"] if cache["text"] == text else None
                if done:
                    print(f"[即再生] {len(text)}文字 (先読み済み)", flush=True)
                    _play_wav(done)
                    return
                chunks = split_chunks(prepared)
                # ffplay は 生PCM の -ac/-ar 指定を受け付けないので「自己記述の WAV」を流す。
                # 先頭に data サイズ最大の WAV ヘッダを送り、以降 PCM を継ぎ足す(EOFまで再生)。
                cmd = [ffplay_bin, "-nodisp", "-autoexit", "-loglevel", "quiet",
                       "-hide_banner", "-i", "pipe:0"]
                with playback_lock:
                    stop_playback()
                    try:
                        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                                stdout=subprocess.DEVNULL,
                                                stderr=subprocess.DEVNULL)
                    except Exception as e:
                        print(f"(ffplay 起動失敗: {e})", flush=True)
                        return
                    state["ffplay"] = proc
                    state["wav_path"] = None
                    state["streaming"] = True
                    state["start_time"] = None
                    state["paused_at"] = None

                acc = b""
                prev = None
                interrupted = False
                try:  # 先頭に WAV ヘッダを送る (以降は PCM を継ぎ足す)
                    proc.stdin.write(make_wav_stream_header(IRODORI_SR))
                    proc.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    interrupted = True
                for i, chunk in enumerate(chunks):
                    if interrupted:
                        break
                    with playback_lock:      # 停止(s)されたら中断
                        alive = state.get("ffplay") is proc and proc.poll() is None
                    if not alive:
                        interrupted = True
                        break
                    pcm = _irodori_synth_chunk(chunk, i)
                    if pcm is None:
                        continue
                    gap = _irodori_gap_after(prev)
                    out = (make_silence_pcm(IRODORI_SR, 1, 16, gap) if (acc and gap > 0) else b"") + pcm
                    first = time.time()
                    if not acc:  # 最初の音が出る瞬間
                        print("▶ 再生中 (ストリーミング中はシーク/一時停止不可・巻戻すなら stop→再度p / 停止=s)", flush=True)
                    try:
                        proc.stdin.write(out)
                        proc.stdin.flush()
                    except (BrokenPipeError, OSError, ValueError):
                        interrupted = True
                        break
                    if not acc:
                        _timing_log(accepted, first, len(text))
                    acc += out
                    prev = chunk
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                if acc and not interrupted:
                    # 全文を WAV 化してキャッシュ → stop→再度 p で完成ファイル再生
                    # (キャッシュヒットで即・シーク/早送り/巻戻し/一時停止すべて可)。
                    try:
                        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
                        tmp.write(make_wav(IRODORI_SR, 1, 16, acc))
                        tmp.close()
                        with cache["lock"]:
                            cache["text"] = text
                            cache["wav_path"] = tmp.name
                    except Exception:
                        pass
                elif not acc and not interrupted:
                    print("(合成失敗)", flush=True)
            # synth_lock 解放後: この proc がまだ現役ならストリーミング状態を解除
            with playback_lock:
                if proc is not None and state.get("ffplay") is proc:
                    state["streaming"] = False

        threading.Thread(target=_run, daemon=True).start()

    def _synthesize(text):
        """テキストからWAVファイルを生成してパスを返す（失敗時None）"""
        accepted = getattr(timing, 'accepted', time.time())
        timing.first = None
        if use_irodori:
            wav_path = _synthesize_irodori(text)
        else:
            wav_path = _synthesize_sbv2(text)
        if wav_path and ffmpeg_bin:
            wav_path = apply_fx_file(wav_path, args.pitch,
                                     postprocess_speed(args.speed, use_irodori and speed_supported),
                                     ffmpeg_bin)
        if wav_path:
            wav_timings[wav_path] = (accepted, timing.first or time.time(), len(text))
            if len(wav_timings) > 128:
                wav_timings.pop(next(iter(wav_timings)))
        return wav_path

    def _synthesize_sbv2(text):
        """SBV2 (in-process) で合成して WAV ファイルパスを返す（従来経路）"""
        processed = preprocess(text)
        sentences = split_sentences(processed)
        if not sentences:
            return None

        all_pcm = b""
        sample_rate = None
        for i, sentence in enumerate(sentences):
            # 段落マーカー検出（改行直後の文は無音を長くとる）
            paragraph_break = sentence.startswith(PARAGRAPH_BREAK)
            if paragraph_break:
                sentence = sentence.lstrip(PARAGRAPH_BREAK).lstrip()
            try:
                sr, audio = model.infer(
                    text=sentence,
                    language=Languages.JP,
                    speaker_id=0,
                    sdp_ratio=0.0,
                    noise=0.0,
                    noise_w=0.0,
                    # 1.0 がその声のもともとの速さ。0.85 だと約 1.18 倍速く、少し早口に聞こえる
                    length=1.0,
                    style="Neutral",
                    style_weight=0.0,
                )
                if sample_rate is None:
                    sample_rate = sr
                if timing.first is None:
                    timing.first = time.time()
                pcm = level_pcm(audio.tobytes())
                if all_pcm:
                    pause_sec = args.pause * (3.0 if paragraph_break else 1.0)
                    all_pcm += make_silence_pcm(sample_rate, 1, 16, pause_sec)
                all_pcm += pcm
            except Exception as e:
                print(f"  エラー[{i+1}]: {e}")
                continue
        if sample_rate is None:
            return None

        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp.write(make_wav(sample_rate, 1, 16, all_pcm))
        tmp.close()
        return tmp.name

    def clipboard_watcher():
        """クリップボード変化を監視し、バックグラウンドで事前合成する"""
        last_text = pyperclip.paste()
        while not quit_flag.is_set():
            try:
                text = pyperclip.paste()
            except Exception:
                time.sleep(1)
                continue
            if text != last_text and _is_speech_like(text):
                timing.accepted = time.time()
                last_text = text
                if _stream_eligible():
                    # [Windows/Irodori] ストリーミング可のときは重い事前合成をしない。
                    # 先読みが synth_lock を長時間握ると、手動再生時のストリーミングが
                    # 待たされ長文で無音待ちになる (807字で約30秒無音になっていた)。
                    # 押下時に都度ストリーミング(先頭~3秒)し、その結果をキャッシュするので
                    # 次回押下はフル機能のファイル再生 (シーク/一時停止可) になる。
                    if args.autoplay:
                        with playback_lock:
                            p = state["ffplay"]
                            idle = p is None or p.poll() is not None
                        if idle:
                            print(f"[自動再生] {len(text)}文字 (ストリーミング)", flush=True)
                            _play_streaming_irodori(text)
                else:
                    # 事前合成（従来経路: Ubuntu/Mac・SBV2・加工あり）
                    with cache["lock"]:
                        cache["text"] = text
                        cache["wav_path"] = None
                    # 合成は重い。synth_lock で再生スレッドと直列化 (二重合成を防ぐ)
                    with synth_lock:
                        # ロック待ちの間にクリップボードが更に変わっていたら先読みは捨てる
                        try:
                            cur = pyperclip.paste()
                        except Exception:
                            cur = text
                        if cur != text:
                            wav = None  # 既に次のテキストへ → 破棄 (再生側が拾う)
                        else:
                            try:
                                wav = _synthesize(text)
                            except Exception as e:
                                print(f"(事前合成エラー: {e})")
                                wav = None
                    # 合成中に別のテキストが来てないか確認
                    with cache["lock"]:
                        if cache["text"] == text:
                            cache["wav_path"] = wav
                            if wav:
                                print(f"[事前合成完了] {len(text)}文字")
                                # 自動再生: 何も再生中でなければ即再生
                                if args.autoplay:
                                    with playback_lock:
                                        p = state["ffplay"]
                                        if p is None or p.poll() is not None:
                                            _play_wav(wav)
                                            print("[自動再生]")
            else:
                last_text = text
            time.sleep(0.5)

    def play_clipboard():
        timing.accepted = time.time()
        text = pyperclip.paste()
        if not text or not text.strip():
            print("(クリップボードが空)")
            return

        # キャッシュヒット判定 (先読み済みなら即再生)
        with cache["lock"]:
            wav = cache["wav_path"] if (cache["text"] == text and cache["wav_path"]) else None
        if wav:
            print(f"[即再生] {len(text)}文字 (先読み済み)", flush=True)
            _play_wav(wav)
            return

        # [Windows + Irodori] ストリーミング: 先頭チャンクが出来次第すぐ鳴らす
        # (先読み済みなら上のキャッシュヒットで既に返っている)。Ubuntu 等は下の従来経路。
        if _stream_eligible():
            print(f"[合成→即再生] {len(text)}文字 (ストリーミング)", flush=True)
            _play_streaming_irodori(text)
            return

        # ミス: これから合成する。押下が届いたことを「合成の前に」即表示する。
        # (合成は synth_lock 取得後に走るため、先読み中はロック解放まで無反応に
        #  見えて連打の原因になる。ここで先に一言出しておく。)
        print(f"[合成中] {len(text)}文字 …", flush=True)
        # 合成は synth_lock で直列化。ロック取得までに先読みが完了していれば再利用
        # (長文の二重合成=詰まりを防ぐ)。
        with synth_lock:
            with cache["lock"]:
                wav = cache["wav_path"] if cache["text"] == text else None
            if wav is None:
                wav = _synthesize(text)
            if not wav:
                print("(合成失敗)", flush=True)
                return
            with cache["lock"]:
                cache["text"] = text
                cache["wav_path"] = wav
        print(f"▶ 再生開始 ({len(text)}文字)", flush=True)
        _play_wav(wav)

    # 終了フラグ（ホットキーから触る）
    quit_flag = threading.Event()

    # 事前合成ウォッチャー起動
    # Linux/Mac では既定で先読みしない。mic_stt で話した言葉もクリップボードに入るので、
    # 利用者の長い話まで丸ごと合成し、その間 claude-voice の声が待たされていた。
    if not args.no_prefetch and (IS_WINDOWS or args.prefetch or args.autoplay):
        threading.Thread(target=clipboard_watcher, daemon=True).start()
        print("（クリップボード変化を監視して自動的に事前合成します）")

    def trigger_play():
        threading.Thread(target=play_clipboard, daemon=True).start()

    def trigger_stop():
        stop_playback()
        print("[停止]")

    def trigger_quit():
        stop_playback()
        print("終了")
        quit_flag.set()

    def trigger_pause():
        pause_toggle()

    def trigger_rewind():
        seek(-SEEK_STEP)

    def trigger_forward():
        seek(SEEK_STEP)

    # グローバルショートカット登録
    if hotkey_mode == "win":
        # Windows: RegisterHotKey API (専用スレッド)
        _hk_map = {
            1: (args.hotkey_play,    trigger_play),
            2: (args.hotkey_pause,   trigger_pause),
            3: (args.hotkey_rewind,  trigger_rewind),
            4: (args.hotkey_forward, trigger_forward),
            5: (args.hotkey_stop,    trigger_stop),
            6: (args.hotkey_quit,    trigger_quit),
        }
        _hk_thread = threading.Thread(target=_run_hotkey_loop, args=(_hk_map,), daemon=True)
        _hk_thread.start()
    elif hotkey_mode == "signal":
        # Linux/Mac: OS ショートカットから送られるシグナルで操作 (キー漏れなし)
        import signal
        _sig_actions = [
            (getattr(signal, "SIGUSR1", None), trigger_play),
            (getattr(signal, "SIGUSR2", None), trigger_stop),
            (getattr(signal, "SIGRTMIN", None), trigger_pause),
            (getattr(signal, "SIGRTMIN", 0) + 1 if hasattr(signal, "SIGRTMIN") else None,
             trigger_rewind),
            (getattr(signal, "SIGRTMIN", 0) + 2 if hasattr(signal, "SIGRTMIN") else None,
             trigger_forward),
        ]
        for _sig, _cb in _sig_actions:
            if _sig is None:
                continue
            # ハンドラは軽く: 別スレッドで実処理を回す (シグナル文脈を塞がない)
            def _make(cb):
                return lambda signum, frame: threading.Thread(target=cb, daemon=True).start()
            try:
                signal.signal(_sig, _make(_cb))
            except (OSError, ValueError):
                pass
        # SIGTERM/SIGINT (pkill やログアウト) でも綺麗に終了して VRAM を解放する。
        # 既定の SIGTERM は finally/atexit を通さず即死するため明示的に quit へ回す。
        def _sig_quit(signum, frame):
            quit_flag.set()
        for _qs in ("SIGTERM", "SIGINT"):
            _s = getattr(signal, _qs, None)
            if _s is not None:
                try:
                    signal.signal(_s, _sig_quit)
                except (OSError, ValueError):
                    pass

    # ターミナル内キー入力（Windows console + MinTTY/Git Bash + Linux に対応）
    def get_key():
        # cmd / PowerShell: msvcrt でノンブロッキング取得
        if IS_WINDOWS:
            try:
                import msvcrt
                if msvcrt.kbhit():
                    return msvcrt.getch().decode("utf-8", errors="ignore").lower()
            except Exception:
                pass
        # MinTTY（Git Bash）/ Linux: select フォールバック
        # ※Linux は下の cbreak 設定で1キー即時取得、MinTTY は p の後 Enter が必要
        try:
            import select
            if select.select([sys.stdin], [], [], 0)[0]:
                ch = sys.stdin.read(1)
                return ch.lower() if ch else None
        except Exception:
            pass
        return None

    # Linux/Mac: 端末を cbreak モードにして Enter 不要の1キー入力にする
    _termios_saved = None
    if not IS_WINDOWS and sys.stdin.isatty():
        try:
            import termios
            import tty
            _termios_saved = termios.tcgetattr(sys.stdin.fileno())
            tty.setcbreak(sys.stdin.fileno())
        except Exception:
            _termios_saved = None

    # 外から文章を受け取って読み上げる口 (claude-voice 用)。クリップボードは使わない。
    speak_socket = None
    # 最初の1回は合成に数秒かかるので、受け付ける前に1度だけ捨て合成をしておく
    try:
        _warm = _synthesize("準備ができました。よろしくお願いします。")
        if _warm:
            os.unlink(_warm)
    except Exception as e:
        print(f"(合成の準備に失敗: {e})", file=sys.stderr)
    try:
        from voice_claude.speak_socket import SpeakSocket
        speak_socket = SpeakSocket(
            synth_lock, _synthesize, _play_wav, stop_playback,
            busy=lambda: state["streaming"] or ((p := state["ffplay"]) is not None and p.poll() is None),
            # VOICEVOX は実時間の4〜5倍速。抑揚を保つため slow の細分割をしない。
            quit=quit_flag.set, group_limit=20 if backend in ("sbv2", "kitten", "voicevox") else None,
            slow=(args.cpu or backend == "kitten") and backend != "voicevox", accepted=lambda at: setattr(timing, "accepted", at)).start()
        print(f"（claude-voice の読み上げを受け付けます: {speak_socket.path}）")
    except Exception as e:
        print(f"(claude-voice の受け口を開けませんでした。読み上げ自体は使えます: {e})",
              file=sys.stderr)

    def _shutdown():
        """終了時の確実な後片付け: 再生停止 + ホットキー解除 + 端末復元 + モデル解放"""
        if speak_socket is not None:
            try:
                speak_socket.close()
            except Exception:
                pass
        stop_playback()
        # RegisterHotKey スレッドに WM_QUIT を送って終了させる (Windows のみ)
        if IS_WINDOWS and hotkey_mode == "win" and _hotkey_thread_id:
            try:
                ctypes.windll.user32.PostThreadMessageW(_hotkey_thread_id, _WM_QUIT, 0, 0)
            except Exception:
                pass
        # 端末モード復元 (Linux/Mac の cbreak)
        if _termios_saved is not None:
            try:
                import termios
                termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, _termios_saved)
            except Exception:
                pass
        # VRAM 解放。
        # SBV2(in-process): 自プロセスの torch キャッシュを解放。
        if model is not None:
            try:
                import gc
                import torch
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    try:
                        torch.cuda.ipc_collect()
                    except Exception:
                        pass
            except Exception:
                pass
        # Irodori(サーバ): VRAM を持つのはサーバ側なので、デーモンが起動したサーバを止める。
        # --stop-server-on-exit のときだけ (共有利用中の場合は付与されない)。
        # pkill は Windows に存在せず FileNotFoundError で握り潰され、サーバが
        # 残って VRAM を握りっぱなしになる。所有プロセスの PID/ハンドルで確実に止める。
        if use_irodori and getattr(args, "stop_server_on_exit", False):
            _sp = _owned.get("proc")
            try:
                if _sp is not None and hasattr(_sp, "poll") and _sp.poll() is None:
                    _sp.terminate()
                    if IS_WINDOWS:
                        # terminate が効かない場合の保険にツリーごと強制終了
                        subprocess.run(["taskkill", "/PID", str(_sp.pid), "/T", "/F"],
                                       timeout=5, check=False,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    print(f"[終了] {backend} サーバを停止しました", file=sys.stderr)
                elif not IS_WINDOWS and backend == "irodori":
                    # ハンドルを失った場合のフォールバック (Unix のみ)
                    subprocess.run(["pkill", "-f", "[i]rodori_server.py"],
                                   timeout=5, check=False)
            except Exception:
                pass
        sys.exit(0)

    try:
        while not quit_flag.is_set():
            key = get_key()
            if key == "p":
                trigger_play()
            elif key == " ":
                trigger_pause()
            elif key == "a":
                trigger_rewind()
            elif key == "d":
                trigger_forward()
            elif key == "s":
                trigger_stop()
            elif key == "q":
                trigger_quit()
            time.sleep(0.05)
    except KeyboardInterrupt:
        print("\n終了")
    finally:
        _shutdown()


if __name__ == "__main__":
    main()
