"""声にする前に、中国語の混じった文を取り除く。ローカル LLM が、日本語の返事に中国語を混ぜることがあるため。"""
import re

NOTICE = '返事に中国語が混じったので、その部分は読みません。画面を見てください。'
# 日本語の文字コードにも入っているが、かなの無い文で重なって出れば中国語とみなす字
_CHINESE = set('的了是我你他她們這那嗎呢吧都很沒没')
# 日本の文字コードにあるが、普通の日本語では使わない字。1つでもあれば中国語とみなす
_NEVER_JAPANESE = set('几个从么们这吗')


def is_chinese(sentence):
    """日本語では使わない漢字 (简体字など) があるか、かなが無く中国語らしい字が2つ以上ある文"""
    for c in sentence:
        if c in _NEVER_JAPANESE:
            return True
        if '㐀' <= c <= '鿿':
            try:
                c.encode('cp932')
            except UnicodeEncodeError:
                return True
    if re.search(r'[ぁ-ゖァ-ヺ]', sentence):
        return False
    return sum(c in _CHINESE for c in sentence) >= 2


def without_chinese(text):
    """中国語の混じった文だけを除く。除いたことは一度だけ声で知らせる。"""
    pieces = re.findall(r'[^。！？!?\n]*[。！？!?\n]+|[^。！？!?\n]+$', text)
    kept = [p for p in pieces if not is_chinese(p)]
    if len(kept) == len(pieces):
        return text
    return (''.join(kept).strip() + ' ' + NOTICE).strip()
