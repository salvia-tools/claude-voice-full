"""音声入力専用の辞書読み込み・表記補正・認識ヒント（標準ライブラリのみ）。"""

import csv
import re
from pathlib import Path

_ROOT = Path(__file__).parent


def _read_rows(path, filtered=False):
    result = {}
    sql_section = False
    path = Path(path)
    if not path.exists():
        return result
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.reader(stream):
            if not row or not row[0].strip():
                continue
            key = row[0].strip()
            if key.startswith("#"):
                sql_section = any(key.startswith(prefix) for prefix in
                                  ("# DB / SQL用語", "# DDL", "# トランザクション系"))
                continue
            if key.lower() == "reading" or len(row) < 2 or not row[1].strip():
                continue
            value = row[1].strip()
            # 英字だけのキーは置換も大小文字を区別しないので、優先順位も揃える。
            if re.fullmatch(r"[A-Za-z]+", key):
                key = key.lower()
            # 同じファイルでは最初の表記を採用し、その行の表記で利用可否を決める。
            if key in result:
                continue
            result[key] = value
            if filtered and (value.startswith(".") or
                             re.fullmatch(r"[a-z][a-z0-9]*|[A-Z][a-z]+", value) or
                             (sql_section and re.fullmatch(r"[A-Z]+", value))):
                result[key] = None
    return {key: value for key, value in result.items() if value is not None}


def load_dictionary_map(dictionary_path=None, stt_path=None):
    """共通辞書を絞り込み、音声入力専用辞書を優先して重ねる。"""
    result = _read_rows(dictionary_path if dictionary_path is not None else _ROOT / "dictionary.csv", True)
    result.update(_read_rows(stt_path if stt_path is not None else _ROOT / "dictionary_stt.csv"))
    return result


def apply_dictionary(text, dictionary):
    """元の入力を一度だけ走査し、置換結果の再置換を防ぐ。"""
    if not dictionary:
        return text
    patterns = []
    values = []
    for key in sorted(dictionary, key=len, reverse=True):
        if not key:
            continue
        escaped = re.escape(key)
        if re.fullmatch(r"[A-Za-z]+", key):
            pattern = r"(?<![A-Za-z])(?i:" + escaped + r")(?![A-Za-z])"
        elif key.isascii() and re.search(r"[0-9]", key):
            pattern = r"(?<![A-Za-z0-9])" + escaped + r"(?![A-Za-z0-9])"
        elif re.fullmatch(r"[\u30a0-\u30ff]+", key):
            pattern = r"(?<![\u30a0-\u30ff])" + escaped + r"(?![\u30a0-\u30ff])"
        elif re.fullmatch(r"[\u3040-\u309f]+", key):
            pattern = r"(?<![\u3040-\u309f])" + escaped
            if not key.endswith("さん"):
                pattern += r"(?![\u3040-\u309f])"
        else:
            pattern = escaped
        patterns.append("(" + pattern + ")")
        values.append(dictionary[key])
    if not patterns:
        return text
    return re.sub("|".join(patterns), lambda match: values[match.lastindex - 1], text)


def hotwords(stt_path=None):
    """専用辞書の表記を順序・単語を保って最大200文字のヒントにする。"""
    rows = _read_rows(stt_path if stt_path is not None else _ROOT / "dictionary_stt.csv")
    words = []
    # 「クリップ,クリップ」のように同じ形の行は、置き換えを止めるための行なのでヒントにしない
    for value in dict.fromkeys(v for k, v in rows.items() if k != v):
        if len(" ".join(words + [value])) > 200:
            break
        words.append(value)
    return " ".join(words) or None
