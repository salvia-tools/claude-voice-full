"""準備中に押されたキーと、決まり文句だけの聞き取りの扱い。"""
import os
from pathlib import Path
import signal
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voice_claude import controls
from voice_claude.handsfree import useful_text


@unittest.skipIf(os.name == 'nt', 'シグナルで届くのは Linux だけ')
class EarlyKeys(unittest.TestCase):
    def setUp(self):
        self.saved = {s: signal.getsignal(s) for s in (signal.SIGUSR1, signal.SIGUSR2)}
        controls.EARLY_KEYS.clear()

    def tearDown(self):
        for s, h in self.saved.items():
            signal.signal(s, h)
        controls.EARLY_KEYS.clear()

    def test_window_and_voice_are_told_then_ready(self):
        sent = []
        with patch.object(controls.ipc, 'request', side_effect=lambda v, p, timeout=1: sent.append((v['op'], Path(p).stem))), \
                patch.object(controls.threading, 'Thread', side_effect=lambda target, args, daemon: type('T', (), {'start': lambda s: target(*args)})()):
            controls.ready_after_early_keys()
            self.assertEqual(sent, [])                      # 押されていなければ何もしない
            controls.ignore_early_keys('準備中')
            signal.getsignal(signal.SIGUSR1)(signal.SIGUSR1, None)
            signal.getsignal(signal.SIGUSR1)(signal.SIGUSR1, None)
            self.assertEqual(sent, [('speak', 'speak'), ('notice', 'ear')])   # 二度目は知らせ直さない
            sent.clear()
            controls.ready_after_early_keys()
            self.assertEqual([op for op, _ in sent], ['speak', 'notice'])

    def test_unreachable_is_quiet(self):
        with patch.object(controls.ipc, 'request', side_effect=FileNotFoundError):
            controls._tell('準備中')


class StockPhrases(unittest.TestCase):
    def test_phrases_alone_are_not_sent(self):
        for text in ('ご視聴ありがとうございました', 'ご視聴ありがとうございました。', 'チャンネル登録よろしくお願いします', 'えーっと'):
            self.assertFalse(useful_text(text), text)
        for text in ('おーい違うぞ', 'ご視聴ありがとうございましたと書いた字幕を消して', '終わったよ'):
            self.assertTrue(useful_text(text), text)

    def test_push_mode_checks_before_sending(self):
        source = (Path(__file__).resolve().parents[1] / 'mic_stt.py').read_text(encoding='utf-8')
        body = source[source.index('    def recognize_inner(chunks):'):source.index('    def request_exit(')]
        self.assertLess(body.index('not useful_text(text)'), body.index('deliver_talk('))


if __name__ == '__main__':
    unittest.main()
