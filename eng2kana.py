"""
英単語→カタカナ変換モジュール
alkana（約7万語辞書）をベースに、dictionary.csv の手動辞書で補正する
"""

import csv
import re
from pathlib import Path

# alkana は英単語→カナのフォールバック辞書。未インストールでも dictionary.csv だけは
# 使えるよう、モジュール読み込み時ではなく実際に使う直前に遅延 import する
# (Irodori モードを system python3 で動かす環境などで dictionary が死なないように)。

_DICT_CSV = Path(__file__).parent / "dictionary.csv"


def load_dictionary_csv(path: Path = _DICT_CSV) -> dict:
    """dictionary.csv を読み込んで TTS用の「英語/漢字 → 読み」マップを返す

    CSVは `reading,written` 形式。TTSは右列→左列（written→reading）で使う。
    e.g. 「Slack」を「スラック」と読ませる、「東京」を「とうきょう」と読ませる。
    """
    result = {}
    if not path.exists():
        return result
    with open(path, "r", encoding="utf-8") as f:
        reader = csv.reader(f)
        for row in reader:
            if not row or not row[0] or row[0].startswith("#"):
                continue
            if row[0].strip().lower() == "reading":  # ヘッダー行
                continue
            if len(row) >= 2 and row[1].strip():
                # written (col2) → reading (col1)
                # 同じwrittenが複数行ある場合は最初の登録（=正規読み）を採用。
                # 後続行はSTT用の誤認識補正のために存在することがあるので無視する。
                written = row[1].strip()
                if written not in result:
                    result[written] = row[0].strip()
    return result


_LEGACY_OVERRIDE = {
    # IT用語
    "setup": "セットアップ",
    "keyboard": "キーボード",
    "screenshot": "スクリーンショット",
    "download": "ダウンロード",
    "upload": "アップロード",
    "update": "アップデート",
    "package": "パッケージ",
    "debug": "デバッグ",
    "electron": "エレクトロン",
    "electronmon": "エレクトロンモン",
    "webpack": "ウェブパック",
    "runtime": "ランタイム",
    "middleware": "ミドルウェア",
    "framework": "フレームワーク",
    "database": "データベース",
    "template": "テンプレート",
    "component": "コンポーネント",
    "container": "コンテナ",
    "instance": "インスタンス",
    "interface": "インターフェース",
    "pipeline": "パイプライン",
    "workflow": "ワークフロー",
    "endpoint": "エンドポイント",
    "payload": "ペイロード",
    "callback": "コールバック",
    "localhost": "ローカルホスト",
    "timeout": "タイムアウト",
    "rollback": "ロールバック",
    "deploy": "デプロイ",
    "release": "リリース",
    "plugin": "プラグイン",
    "widget": "ウィジェット",
    "layout": "レイアウト",
    "token": "トークン",
    "cache": "キャッシュ",
    "queue": "キュー",
    "batch": "バッチ",
    "cron": "クロン",
    "daemon": "デーモン",
    "proxy": "プロキシ",
    "router": "ルーター",
    "socket": "ソケット",
    "thread": "スレッド",
    "process": "プロセス",
    "async": "アシンク",
    "sync": "シンク",
    "mutex": "ミューテックス",
    "chunk": "チャンク",
    "stream": "ストリーム",
    "buffer": "バッファ",
    "parser": "パーサー",
    "linter": "リンター",
    "formatter": "フォーマッター",
    "compiler": "コンパイラ",
    "transpiler": "トランスパイラ",
    "bundler": "バンドラー",
    "loader": "ローダー",
    "handler": "ハンドラー",
    "listener": "リスナー",
    "resolver": "リゾルバー",
    "provider": "プロバイダー",
    "wrapper": "ラッパー",
    "helper": "ヘルパー",
    "utility": "ユーティリティ",
    "logger": "ロガー",
    "tracker": "トラッカー",
    "watcher": "ウォッチャー",
    "scheduler": "スケジューラー",
    "runner": "ランナー",
    "worker": "ワーカー",
    "manager": "マネージャー",
    "controller": "コントローラー",
    "service": "サービス",
    "gateway": "ゲートウェイ",
    "webhook": "ウェブフック",
    "sandbox": "サンドボックス",
    "worktree": "ワークツリー",
    "checkout": "チェックアウト",
    "rebase": "リベース",
    "stash": "スタッシュ",
    "fetch": "フェッチ",
    "upstream": "アップストリーム",
    "downstream": "ダウンストリーム",
    "clone": "クローン",
    "compose": "コンポーズ",
    "listen": "リッスン",
    "performance": "パフォーマンス",
    "refactor": "リファクタ",
    "feature": "フィーチャー",
    "hotfix": "ホットフィックス",
    "bugfix": "バグフィックス",
    "vendor": "ベンダー",
    "module": "モジュール",
    # 製品名
    "cowork": "コワーク",
    # ツール名
    "npm": "エヌピーエム",
    "git": "ギット",
    "docker": "ドッカー",
    "node": "ノード",
    "vscode": "ブイエスコード",
    "github": "ギットハブ",
    "gitlab": "ギットラブ",
    "slack": "スラック",
    "chrome": "クローム",
    "firefox": "ファイアフォックス",
    "ubuntu": "ウブントゥ",
    "linux": "リナックス",
    "windows": "ウィンドウズ",
    "pytorch": "パイトーチ",
    "numpy": "ナンパイ",
    "pandas": "パンダス",
    "gradio": "グラディオ",
    "fastapi": "ファストエーピーアイ",
    "uvicorn": "ユニコーン",
    # 略語
    "IDE": "アイディーイー",
    "API": "エーピーアイ",
    "URL": "ユーアールエル",
    "URI": "ユーアールアイ",
    "CLI": "シーエルアイ",
    "GUI": "ジーユーアイ",
    "LLM": "エルエルエム",
    "GPU": "ジーピーユー",
    "CPU": "シーピーユー",
    "RAM": "ラム",
    "VRAM": "ブイラム",
    "CUDA": "クーダ",
    "SSD": "エスエスディー",
    "HDD": "エイチディーディー",
    "SSH": "エスエスエイチ",
    "SSL": "エスエスエル",
    "TLS": "ティーエルエス",
    "HTTP": "エイチティーティーピー",
    "HTTPS": "エイチティーティーピーエス",
    "REST": "レスト",
    "JSON": "ジェイソン",
    "YAML": "ヤメル",
    "XML": "エックスエムエル",
    "CSV": "シーエスブイ",
    "SQL": "エスキューエル",
    "HTML": "エイチティーエムエル",
    "CSS": "シーエスエス",
    "PDF": "ピーディーエフ",
    "WAV": "ウェーブ",
    "PNG": "ピング",
    "JPG": "ジェイペグ",
    "JPEG": "ジェイペグ",
    "GIF": "ジフ",
    "SVG": "エスブイジー",
    "TTS": "ティーティーエス",
    "STT": "エスティーティー",
    "NLP": "エヌエルピー",
    "AI": "エーアイ",
    "ML": "エムエル",
    "CI": "シーアイ",
    "CD": "シーディー",
    "PR": "ピーアール",
    "OS": "オーエス",
    "IP": "アイピー",
    "DNS": "ディーエヌエス",
    "TCP": "ティーシーピー",
    "UDP": "ユーディーピー",
    "CVE": "シーブイイー",
    "OOM": "オーオーエム",
    "EOF": "イーオーエフ",
    "NULL": "ヌル",
    "README": "リードミー",
    "CHANGELOG": "チェンジログ",
    "TODO": "トゥードゥー",
    "FIXME": "フィックスミー",
    "HACK": "ハック",
    # 一般的な英単語（alkanaが変換できない/不自然なもの）
    "file": "ファイル",
    "folder": "フォルダ",
    "directory": "ディレクトリ",
    "path": "パス",
    "root": "ルート",
    "home": "ホーム",
    "user": "ユーザー",
    "admin": "アドミン",
    "owner": "オーナー",
    "role": "ロール",
    "scope": "スコープ",
    "status": "ステータス",
    "error": "エラー",
    "warning": "ウォーニング",
    "success": "サクセス",
    "failed": "フェイルド",
    "pending": "ペンディング",
    "active": "アクティブ",
    "disabled": "ディセーブルド",
    "enabled": "イネーブルド",
    "true": "トゥルー",
    "false": "フォールス",
    "null": "ヌル",
}

# CSVから読み込み。失敗したらレガシー辞書にフォールバック
OVERRIDE = load_dictionary_csv() or _LEGACY_OVERRIDE

# 小文字正規化した辞書を事前作成
_OVERRIDE_LOWER = {k.lower(): v for k, v in OVERRIDE.items()}


def english_to_kana(word: str, dict_only: bool = False) -> str | None:
    """
    英単語をカタカナに変換する。
    1. 手動辞書（OVERRIDE=dictionary.csv）を最優先
    2. dict_only=False のときのみ alkana（約7万語辞書）にフォールバック
    3. どちらにもなければNoneを返す

    dict_only=True: dictionary.csv に載っている語だけ変換し、それ以外は None
    （Irodori 等ネイティブに英語を読めるエンジンで、カスタム読みだけ効かせたい用途）。
    """
    lower = word.lower()

    # 手動辞書
    if lower in _OVERRIDE_LOWER:
        return _OVERRIDE_LOWER[lower]

    # dict_only のときは alkana に頼らない（辞書外の英単語はそのまま）
    if dict_only:
        return None

    # alkana（未インストールなら諦めて None。辞書だけは上で効いている）
    try:
        import alkana
    except ImportError:
        return None
    kana = alkana.get_kana(lower)
    if kana:
        return kana

    return None


def _split_camelcase(word: str) -> list[str]:
    """CamelCase/PascalCaseを単語境界で分割する。
    例: ResponseExample → ['Response', 'Example']
        XMLParser → ['XML', 'Parser']
        getUserName → ['get', 'User', 'Name']
    """
    return re.split(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", word)


# 辞書にない略号の文字読み。通常の単語や1文字断片には適用しない。
_LETTER_READINGS = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", (
    "エー ビー シー ディー イー エフ ジー エイチ アイ ジェイ ケイ エル エム "
    "エヌ オー ピー キュー アール エス ティー ユー ブイ ダブリュー エックス ワイ ゼット"
).split()))


# 全部大文字で書かれることのある、2〜3文字の普通の単語 (1文字ずつ読まない)
_UPPERCASE_WORDS = frozenset(
    "ON OFF IN OUT TO NO YES IS IT OR IF BY AT OF UP SO DO GO WE MY BE AS AN AND FOR THE NOT "
    "NEW OLD ADD GET SET PUT RUN USE ALL ANY ONE TWO DAY BUG FIX KEY LOG MAP BOX WEB MAX MIN SUM "
    "TOP END TRY NOW SEE ARE WAS HAS CAN MAY YOU ITS BUT".split())


def _word_reading(word: str, dict_only: bool) -> str | None:
    kana = english_to_kana(word, dict_only=dict_only)
    if kana:
        return kana
    # dict_only でも alkana に既存の読みがある語は略号扱いしない。
    if re.fullmatch(r"[A-Z]{2,5}s?", word):
        if dict_only and english_to_kana(word, dict_only=False):
            return None
        # alkana が無い環境では CODE や HELP も略号に見えるので、単語らしいものは外す。
        base = word.rstrip("s")
        if base in _UPPERCASE_WORDS or (len(base) >= 4 and re.search(r"[AEIOU]", base)):
            return None
        return "".join(_LETTER_READINGS[c] for c in base)
    return None


def _convert_compound(word: str, dict_only: bool = False) -> str | None:
    """読める部分だけ変換。未変換部分があれば空白で区切って残す。"""
    parts = _split_camelcase(word)
    # iPhone / PoC 等を1文字の断片に分解しない。
    if len(parts) < 2 or any(len(p) == 1 for p in parts):
        return None
    # GitHubActions の GitHub のように、つないだ形が辞書にあればそちらを優先する。
    pieces = []
    while parts:
        for n in range(len(parts), 0, -1):
            chunk = "".join(parts[:n])
            kana = _word_reading(chunk, dict_only)
            if kana or n == 1:
                pieces.append((chunk, kana))
                parts = parts[n:]
                break
    if all(kana for _, kana in pieces):
        return "".join(kana for _, kana in pieces)
    return " ".join(kana or chunk for chunk, kana in pieces)


def replace_english_words(text: str, dict_only: bool = False) -> str:
    """辞書の複合語を優先し、英単語・略号・読める複合語の部分をカナにする。"""
    # 空白入りの辞書語を長い順で処理。語内の空白数・大文字小文字の揺れを許す。
    phrases = sorted((k for k in OVERRIDE if k.isascii() and (" " in k or "_" in k)),
                     key=len, reverse=True)
    for key in phrases:
        pattern = r"(?<![A-Za-z0-9_])" + r"\s+".join(
            re.escape(p) for p in key.split()) + r"(?![A-Za-z0-9_])"
        text = re.sub(pattern, lambda m, k=key: OVERRIDE[k], text, flags=re.IGNORECASE)

    def _replace(match):
        word = match.group(0)
        kana = _word_reading(word, dict_only)
        if kana:
            return kana
        m = re.fullmatch(r"([A-Za-z]+)(\d+)", word)
        base, suffix = (m.group(1), m.group(2)) if m else (word, "")
        kana = _word_reading(base, dict_only) or _convert_compound(base, dict_only)
        return kana + suffix if kana else word

    text = re.sub(r"(?<![A-Za-z\d])[A-Za-z][A-Za-z\d]+(?![A-Za-z\d])", _replace, text)
    # 1文字だけの英字と、英字1文字＋数字 (P / v8 / H3 / x768)。don't などの切れ端は触らない。
    return re.sub(r"(?<![A-Za-z\d'’])([A-Za-z])(?=\d*(?![A-Za-z\d'’]))",
                  lambda m: _LETTER_READINGS[m[1].upper()], text)


# つづりから大まかな読みを作るための表 (辞書にも alkana にも無い語だけに使う)
_ROWS = {
    "": "アイウエオ", "k": "カキクケコ", "s": "サシスセソ", "t": "タチツテト", "n": "ナニヌネノ", "h": "ハヒフヘホ",
    "m": "マミムメモ", "r": "ラリルレロ", "g": "ガギグゲゴ", "z": "ザジズゼゾ", "d": "ダディドゥデド", "b": "バビブベボ",
    "p": "パピプペポ",
}
_KANA_ROWS = {c: dict(zip("aiueo", row)) for c, row in _ROWS.items() if c != "d"}
_KANA_ROWS["l"] = _KANA_ROWS["r"]
_KANA_ROWS["d"] = dict(a="ダ", i="ディ", u="ドゥ", e="デ", o="ド")
_KANA_ROWS.update({
    "f": dict(a="ファ", i="フィ", u="フ", e="フェ", o="フォ"), "v": dict(a="ヴァ", i="ヴィ", u="ヴ", e="ヴェ", o="ヴォ"),
    "w": dict(a="ワ", i="ウィ", u="ウ", e="ウェ", o="ウォ"), "y": dict(a="ヤ", i="イ", u="ユ", e="イェ", o="ヨ"),
    "j": dict(a="ジャ", i="ジ", u="ジュ", e="ジェ", o="ジョ"), "S": dict(a="シャ", i="シ", u="シュ", e="シェ", o="ショ"),
    "C": dict(a="チャ", i="チ", u="チュ", e="チェ", o="チョ"), "T": dict(a="ツァ", i="ツィ", u="ツ", e="ツェ", o="ツォ"),
})
_LONE = dict(k="ク", s="ス", t="ト", n="ン", h="", m="ム", r="ル", l="ル", g="グ", z="ズ", d="ド", b="ブ", p="プ",
             f="フ", v="ヴ", w="ウ", y="イ", j="ジ", S="シュ", C="チ", T="ツ")


def rough_reading(word: str) -> str:
    """つづりから大まかなカナを作る。正しい英語の発音ではないが、語が黙って消えるよりよい。"""
    w = word.lower()
    if not re.search(r"[aeiouy]", w) and len(w) <= 5:
        return "".join(_LETTER_READINGS[c.upper()] for c in w)      # 母音の無い略号は文字読み
    for a, b in (("tch", "C"), ("sch", "sk"), ("sh", "S"), ("ch", "C"), ("ts", "T"), ("ph", "f"), ("th", "s"),
                 ("ck", "k"), ("qu", "ku"), ("q", "k"), ("x", "ks")):
        w = w.replace(a, b)
    w = re.sub(r"c(?=[eiy])", "s", w).replace("c", "k")
    w = re.sub(r"ay(?![aeiou])", "ei", w)
    w = re.sub(r"^([a-z])\1", r"\1", w)
    out, i = [], 0
    while i < len(w):
        c, n = w[i], w[i + 1] if i + 1 < len(w) else ""
        if c in "aiueo":
            out.append(_KANA_ROWS[""][c]); i += 1
        elif n and n in "aiueo":
            out.append(_KANA_ROWS[c][n]); i += 2
        elif n == "y" and i + 2 < len(w) and w[i + 2] in "auo" and c in "knhmrlgbp":
            out.append(_KANA_ROWS[c]["i"] + dict(a="ャ", u="ュ", o="ョ")[w[i + 2]]); i += 3
        elif n == "y" and c != "y":
            out.append(_KANA_ROWS[c]["i"]); i += 2
        elif n == c and c != "n":
            out.append("ッ" if i + 2 < len(w) else ""); i += 1
        else:
            out.append(_LONE[c]); i += 1
    return "".join(out)


def _known_parts(word: str) -> str | None:
    """selfcheck → self + check のように、読みの分かる語 (3 文字以上) だけに分けられれば、その読みをつなぐ。"""
    best = {0: []}
    for end in range(3, len(word) + 1):
        for start in range(0, end - 2):
            if start in best and (end not in best or len(best[start]) + 1 < len(best[end])):
                kana = english_to_kana(word[start:end])
                if kana:
                    best[end] = best[start] + [kana]
    return "".join(best[len(word)]) if len(word) in best else None


def read_leftover(token: str) -> str:
    """辞書にも alkana にも無く残った英字の語を読む。前はここで黙って消していた (「ami」が抜けた)。"""
    if len(token) > 30 or (len(token) >= 7 and re.fullmatch(r"[0-9a-fA-F]+", token) and re.search(r"\d", token)):
        return ""                                                   # ハッシュや長い識別子は読まない
    out = []
    for part in re.findall(r"\d+|[A-Za-z]+", token):
        if part.isdigit():
            out.append(part)
            continue
        for piece in ([part] if part.isupper() else _split_camelcase(part)):
            out.append(_word_reading(piece, False) or (_LETTER_READINGS[piece.upper()] if len(piece) == 1 else None)
                       or _known_parts(piece.lower()) or rough_reading(piece))
    return "".join(out)


_UNIT_READINGS = {
    "ms": "ミリ秒", "KB": "キロバイト", "MB": "メガバイト",
    "GB": "ギガバイト", "TB": "テラバイト",
    "KiB": "キビバイト", "MiB": "メビバイト", "GiB": "ギビバイト",
    "kHz": "キロヘルツ", "MHz": "メガヘルツ", "GHz": "ギガヘルツ", "Hz": "ヘルツ",
    "fps": "エフピーエス", "kg": "キログラム", "mm": "ミリメートル",
    "cm": "センチメートル", "km": "キロメートル",
}
_NORMALIZED_UNITS = "|".join(map(re.escape, [*_UNIT_READINGS.values(), "ビー"]))
_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"


def normalize_numbers(text: str) -> str:
    """日付・数値に付く単位・モデル規模を読み上げ用にそろえる。"""
    def _date(m):
        year, month, day = int(m[1]), int(m[3]), int(m[4])
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year}年{month}月{day}日"
        return m[0]

    text = re.sub(r"(?<![A-Za-z0-9_./-])([0-9]{4})([-/])([0-9]{2})\2([0-9]{2})(?![A-Za-z0-9_./-])",
                  _date, text)
    units = "|".join(re.escape(u) for u in _UNIT_READINGS if u not in ("KB", "MB", "GB", "TB"))
    pattern = rf"(?<![A-Za-z0-9_.,])({_NUMBER}) ?({units}|(?i:KB|MB|GB|TB))(?![A-Za-z0-9_])"
    text = re.sub(pattern, lambda m: m[1] + _UNIT_READINGS.get(m[2], _UNIT_READINGS.get(m[2].upper(), "")), text)
    # MoE 表記の 8x7B は x の直後も対象にする。
    text = re.sub(rf"(?:(?<![A-Za-z0-9_.,])|(?<=[0-9]x))({_NUMBER})[Bb](?![A-Za-z0-9_])",
                  lambda m: m[1] + "ビー", text)
    return text


# 辞書の「漢字/非ASCIIキー」だけを抽出（長いキーから順にソート）
_JP_OVERRIDE_KEYS = sorted(
    [k for k in OVERRIDE.keys()
     if not (k.isascii() and (k.replace("_", "").isalnum() or " " in k))],
    key=len, reverse=True,
)


def replace_japanese_readings(text: str) -> str:
    """辞書で漢字→読み（ひらがな/カナ）の置換を行う。
    TTSが読み違えやすい固有名詞（例: 東京→とうきょう）を事前変換する。
    """
    for key in _JP_OVERRIDE_KEYS:
        text = text.replace(key, OVERRIDE[key])
    return text


def remove_unreadable(text: str) -> str:
    """読み上げに不適切なトークンを句読点に置換し、間を取る"""
    P = "。"  # 長めの間（コードブロック、URL等の大きな塊）
    p = "、"  # 短い間（変数名、バージョン番号等の小さなトークン）
    # Unicode罫線文字（box-drawing block U+2500-U+257F）
    # 3文字以上連続する罫線（表の枠線）→ 改行（段落区切りとして扱う）
    text = re.sub(r"[─-╿]{3,}", "\n", text)
    # 個別の罫線文字（│等の縦線・角）→ スペース
    text = re.sub(r"[─-╿]", " ", text)
    # 記号マーカー（★☆◆◇■□●○◎▲▼等）→ 除去
    text = re.sub(r"[★☆◆◇■□●○◎▲△▼▽►◄▶◀⬛⬜]", "", text)
    # URL
    text = re.sub(r"https?://\S+", P, text)
    # メールアドレス
    text = re.sub(r"[\w.\-]+@[\w.\-]+\.\w+", p, text)
    # ファイルパス（Windows: C:\... / Unix: /path/to/...）
    text = re.sub(r"[A-Za-z]:\\[\w\\.\-/]+", p, text)
    text = re.sub(r"(?<!\w)[/~][\w/.\-]{3,}", p, text)
    # コマンドライン（npm run dev, git push 等）— 日本語文字の手前で止める
    text = re.sub(r"(?:npm|docker|git|pip|python|python3|node|cd|ls|mkdir|curl|source|apt|sudo|bash|sh|cat|echo|grep|chmod|chown|kill|rm|cp|mv|tar|wget|ssh|scp)(?:\s+[a-zA-Z0-9_\-./\\:=<>]+)+", P, text)
    # コードブロック（Markdown）
    text = re.sub(r"```[\s\S]*?```", P, text)
    # インラインコード（バッククォート内）
    text = re.sub(r"`[^`]+`", p, text)
    # 正規化済み単位の小数点はバージョン番号の除去から守る。
    text = re.sub(rf"({_NUMBER})(?=(?:{_NORMALIZED_UNITS}))",
                  lambda m: m[0].replace(".", "\x04"), text)
    # バージョン番号（v2.3.1, 1.0.0, ==4.44.2 等）
    # 後ろは英数字と記号だけ。\S* にすると、空白の無い日本語の文で文末まで消えていた
    # (「1.5〜1.7秒かかるので、calm より」が丸ごと消えた。)
    # 版番号とみなすのは v や == が付くか、点が 2 つ以上あるものだけ。「1.5秒」のような小数は読む
    text = re.sub(r"(?:[v=<>!]+\d+\.\d+|\d+\.\d+\.\d+)[\.\d]*[A-Za-z0-9.+_\-]*", p, text)
    # ハッシュ値（7ef17c49, aa56d4f2 等の16進数っぽい文字列）
    text = re.sub(r"\b[0-9a-f]{7,}\b", p, text)
    # ファイル拡張子つきトークン（foo.js, bar.py 等）
    text = re.sub(r"\b\w+\.(js|ts|py|rb|go|rs|java|c|cpp|h|hpp|css|html|htm|md|txt|json|yaml|yml|toml|xml|csv|sql|sh|bat|cmd|log|cfg|ini|env|lock|wav|mp3|png|jpg|gif|svg|pdf|zip|tar|gz)\b", p, text)
    # snake_case / SCREAMING_SNAKE_CASE の変数名（2つ以上の_区切り）
    text = re.sub(r"\b[a-zA-Z]+(?:_[a-zA-Z0-9]+){2,}\b", p, text)
    # camelCase / PascalCase の長い識別子（大文字小文字混在で15文字以上）
    text = re.sub(r"\b[a-z]+(?:[A-Z][a-z]+){3,}\w*\b", p, text)
    # 記号の羅列（--option, -flag, >=, <=, ==, != 等）
    # ASCII英数字＋ハイフン/アンダースコアに限定（日本語は\wに含まれるので除外）
    # 語の途中のハイフン (low-vram / large-v2 / Style-Bert-VITS2) は選択肢ではないので残す
    text = re.sub(r"(?<![A-Za-z0-9])--?[A-Za-z0-9_\-]+", p, text)
    text = re.sub(r"[<>=!]{2,}", p, text)
    # 括弧内が英数字・記号だけのもの（(exit code 1), [WinError 10061] 等）
    text = re.sub(r"\([a-zA-Z0-9_\s\-:./\\]+\)", p, text)
    text = re.sub(r"\[[a-zA-Z0-9_\s\-:./\\]+\]", p, text)
    # 数字は読み上げ対象として残す（"5章"の5を読みたい等）
    return text.replace("\x04", ".")


def add_pauses(text: str) -> str:
    """スペース・タブ・改行などの区切りを読点に変換し、TTSが一拍置くようにする"""
    # 正規化済み単位の桁区切りは読点にしない。
    text = re.sub(rf"({_NUMBER})(?=(?:{_NORMALIZED_UNITS}))",
                  lambda m: m[0].replace(",", "\x05"), text)
    # 〜～ → 「から」（範囲記号として読み上げる）
    text = re.sub(r"[〜～]", "から", text)
    # 矢印記号 → 読点（「A→B」を「A、B」として読む）
    text = re.sub(r"[→←⇒⇐⇔↑↓↗↘↙↖⬆⬇⬅➡]", "、", text)
    # 中黒（・）→ 読点（軽く一拍）
    text = text.replace("・", "、")
    # 各種括弧 → 読点（軽く一拍）
    text = re.sub(r"[()（）「」『』【】〔〕\[\]{}｛｝]", "、", text)
    # ASCII !? を全角 ！？ に揃える（文末判定で使う）
    text = text.replace("!", "！").replace("?", "？")
    # タブ → 読点（改行は最後にマーカー化する）
    text = re.sub(r"\t+", "、", text)
    # 連続スペース（2つ以上）→ 読点
    text = re.sub(r" {2,}", "、", text)
    # 単一スペース（前後が日本語 or カタカナ）→ 読点
    # 例: 「ファイル パス」→「ファイル、パス」
    text = re.sub(r"(?<=[\u3040-\u30FF\u4E00-\u9FFF]) (?=[\u3040-\u30FF\u4E00-\u9FFF])", "、", text)
    # 英単語変換後のカタカナ間のスペース → 読点
    text = re.sub(r"(?<=[\u30A0-\u30FF]) (?=[\u30A0-\u30FF])", "、", text)
    # 残った単一スペース（カタカナ⇔ひらがな/漢字、英数⇔日本語等の境界）も軽く一拍
    text = re.sub(r"(?<=\S) (?=\S)", "、", text)
    # 句読点の連続を整理（改行マーカー処理前に実施）
    text = re.sub(r"[、,]+", "、", text)
    # 改行 → 句点 + 段落区切りマーカー（合成側で長い無音に変換）
    text = re.sub(r"\n+", f"。{PARAGRAPH_BREAK}", text)
    # 句点の連続整理（マーカーは含まないので影響なし）
    text = re.sub(r"。+", "。", text)
    text = re.sub(r"、。", "。", text)
    text = re.sub(r"。、", "。", text)
    # 文頭・文末の句読点・空白除去（マーカー\x07は除外）
    text = re.sub(r"^[、。 \t]+", "", text)
    text = re.sub(r"[、。 \t]+$", "", text)
    return text.replace("\x05", ",")


# 段落区切りマーカー（改行を句点よりさらに長い間として扱う内部マーカー）
PARAGRAPH_BREAK = "\x07"
