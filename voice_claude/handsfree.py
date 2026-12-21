"""自動会話の文字判定と、音声装置に依存しない認識係。"""

import queue
import re
import threading
import unicodedata


def useful_text(text):
    compact = ''.join(c for c in text if not unicodedata.category(c).startswith(('P', 'S', 'Z', 'C')))
    if not compact:
        return False
    if re.fullmatch(r'(?:(?:え[ーえ]+|あ[ーあ]+|う[ーう]+ん|え[ーえ]*っと|ええと))+', compact):
        return False
    return not re.fullmatch(
        r'(?:(?:ご視聴(?:ありがとうございま(?:した|す))?|ご清聴ありがとうございました|'
        r'チャンネル登録(?:を)?(?:よろしく)?お願いします|字幕作成者.*|'
        r'ご覧いただきありがとうございました))+', compact)


def unfinished(text):
    text = text.rstrip()
    if text.endswith(('?', '？', '!', '！')):
        return False
    text = text.rstrip('。．. ')
    if text.endswith(('です', 'ます', 'でした', 'ました')):
        return False
    return text.endswith(('けど', 'けれども', 'ので', 'から', 'とか', 'で', 'て', 'が',
                          'は', 'を', 'に', 'と', 'の', 'も', '、', 'えっと', 'なんか', 'あと'))


class Transcriber:
    """認識は一列で実行し、結果は録音側が受け取る。遅くても録音は待たせない。"""

    def __init__(self, recognize):
        self.recognize = recognize
        self.jobs = queue.SimpleQueue()
        self.results = queue.SimpleQueue()
        self.thread = threading.Thread(target=self._work, daemon=True)
        self.thread.start()

    def submit(self, token, chunks):
        self.jobs.put((token, chunks))

    def _work(self):
        while True:
            item = self.jobs.get()
            if item is None:
                return
            token, chunks = item
            try:
                self.results.put((token, self.recognize(chunks), None))
            except Exception as exc:
                self.results.put((token, '', exc))

    def drain(self, state):
        while True:
            try:
                token, text, error = self.results.get_nowait()
            except queue.Empty:
                return
            if error is not None:
                print(f'文字起こしに失敗しました: {error}', flush=True)
            state.result(token, text)

    def close(self):
        self.jobs.put(None)
