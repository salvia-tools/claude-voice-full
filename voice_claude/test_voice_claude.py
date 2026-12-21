"""モデルも GPU も使わない試験。実行: python3 voice_claude/test_voice_claude.py"""
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from hook import event_request, extract_speech
from speak_socket import SpeakSocket, send_request
import ipc


def wait(cond, sec=3):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


class Extract(unittest.TestCase):
    def test_marker(self):
        self.assertEqual(extract_speech("長い本文\n\n【声】直りました。次に進みます。"), "直りました。次に進みます。")

    def test_last_marker_wins(self):
        self.assertEqual(extract_speech("【声】古い。\n本文\n【声】新しい。"), "新しい。")

    def test_marker_in_code_block_ignored(self):
        self.assertEqual(extract_speech("本文です。\n```\n【声】だめ\n```\n"), "本文です。")

    def test_marker_midline_ignored(self):
        self.assertEqual(extract_speech("印は【声】です。"), "印は【声】です。")

    def test_opening_only(self):
        body = "**直りました。** 次に進めます。\n\n## 詳細\n\n- 一つ\n\n長い説明です。"
        self.assertEqual(extract_speech(body), "直りました。 次に進めます。")

    def test_heading_and_table_skipped(self):
        self.assertEqual(extract_speech("# 見出し\n\n| 表 | 表 |\n|---|---|\n\nここが本文です。これも読みます。\n\n続き。"),
                         "ここが本文です。これも読みます。")

    def test_short_opening_continues(self):
        self.assertEqual(extract_speech("はい。\n\n直っています。\n\n詳細です。"), "はい。 直っています。")

    def test_final_question_is_read(self):
        self.assertEqual(extract_speech("二つの方法があります。どちらも今日中にできます。\n\n説明です。\n\n補足です。始めてよいですか？"),
                         "二つの方法があります。どちらも今日中にできます。 始めてよいですか？")
        same = "この方法で始めてもよいですか？すぐに取りかかれます。それでよいですか？"
        self.assertEqual(extract_speech(same), same)

    def test_opening_limit(self):
        got = extract_speech("# 見出し\n\n" + "これは文です。" * 40)
        self.assertLessEqual(len(got), 200)
        self.assertTrue(got.endswith("。"))

    def test_clean(self):
        self.assertEqual(extract_speech("【声】**直した**のは`clip_tts.py`です。https://example.com/a"),
                         "直したのはclip_tts.pyです。")

    def test_empty(self):
        for v in ("", None, "```\nx\n```", "【声】"):
            self.assertEqual(extract_speech(v), "")


class Foreign(unittest.TestCase):
    def test_only_chinese_sentences_are_dropped(self):
        from foreign import NOTICE, is_chinese, without_chinese
        for text in ("记录已经找到了。", "几个ファイルを直しました。", "我可以幫你。"):
            self.assertTrue(is_chinese(text), text)
        for text in ("環境変数設定完了。", "了解。", "可、可、不可。", "有無、可否、在庫有。", "在庫の有無を確認しました。", "不具合の原因は設定です。", "東京、京都、大阪です。", "OK です。"):
            self.assertFalse(is_chinese(text), text)
        self.assertEqual(without_chinese("直りました。次へ進みます。"), "直りました。次へ進みます。")
        self.assertEqual(without_chinese("直りました。问题已经解决。次へ進みます。"), "直りました。次へ進みます。 " + NOTICE)
        self.assertEqual(without_chinese("问题已经解决。"), NOTICE)


class Detail(unittest.TestCase):
    BODY = ("直りました。次に進めます。\n\n## 使い方\n\n- **話す:** キーを押します\n- `run.sh`\n\n| 表 | 中身 |\n|---|---|\n| あ | い |\n\n"
            "```bash\nclaude-voice\n```\n\n説明の段落です。\n続きの行です。\n\n始めてよいですか？")

    def test_reads_everything_but_tables_and_code(self):
        from hook import details
        self.assertEqual(details(self.BODY, "直りました。次に進めます。").split("\n"),
                         ["使い方。", "話す、 キーを押します。", "説明の段落です。 続きの行です。", "始めてよいですか？"])
        self.assertTrue(details(self.BODY).startswith("直りました。"))

    def test_rest_of_a_long_opening(self):
        from hook import details
        long = "これは長い書き出しの文です。" * 20
        self.assertEqual("".join((long[:196] + details(long, long[:196])).split()), long)

    def test_stop_sends_rest_only_in_detail_mode(self):
        import hook
        event = {"hook_event_name": "Stop", "session_id": "d1", "last_assistant_message": self.BODY}
        with tempfile.TemporaryDirectory() as d, unittest.mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": d, 'CLAUDE_VOICE_RUNTIME': d, 'LOCALAPPDATA': str(Path(d) / 'local'), 'APPDATA': str(Path(d) / 'roaming')}):
            with unittest.mock.patch.dict(os.environ, {"CLAUDE_VOICE_DETAIL": "1"}):
                hook.save_state(event, {"message_id": "m", "text": "", "spoken": "直りました。次に進めます。"})
                text = hook.event_request(event)["text"]
            self.assertIn("説明の段落", text)
            self.assertNotIn("直りました", text)
            hook.save_state(event, {"message_id": "m", "text": "", "spoken": "直りました。次に進めます。"})
            self.assertEqual(hook.event_request(event)["text"], "始めてよいですか？")


class Events(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="voice-events-")
        self.addCleanup(directory.cleanup)
        env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": directory.name, 'CLAUDE_VOICE_RUNTIME': directory.name, 'LOCALAPPDATA': str(Path(directory.name) / 'local'), 'APPDATA': str(Path(directory.name) / 'roaming'),
                                      "CLAUDE_VOICE_HOLD": str(Path(directory.name) / "印"),
                                      "CLAUDE_VOICE_NO_WATCH": "1", "CLAUDE_VOICE_BRIDGE_PID": ""})
        env.start()
        self.addCleanup(env.stop)

    def test_events(self):
        self.assertEqual(event_request({"hook_event_name": "Stop", "last_assistant_message": "【声】はい。"}),
                         {"op": "speak", "text": "はい。", "wait": True})
        self.assertEqual(event_request({"hook_event_name": "UserPromptSubmit"}), {"op": "stop"})
        self.assertIn("確認待ち", event_request({"hook_event_name": "Notification",
                                              "notification_type": "permission_prompt"})["text"])
        self.assertIsNone(event_request({"hook_event_name": "Notification", "notification_type": "idle_prompt"}))
        self.assertIn("エラー", event_request({"hook_event_name": "StopFailure"})["text"])


class Progress(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.isolation = patch.dict(os.environ, {"CLAUDE_VOICE_BRIDGE_PID": "", "CLAUDE_VOICE_RUNTIME": self.tmp.name, "LOCALAPPDATA": self.tmp.name + "/local", "APPDATA": self.tmp.name + "/roaming"})
        self.isolation.start()
        self.addCleanup(self.isolation.stop)
        self.old = os.environ.get("XDG_RUNTIME_DIR")
        os.environ["XDG_RUNTIME_DIR"] = self.tmp.name

    def tearDown(self):
        os.environ.pop("XDG_RUNTIME_DIR")
        if self.old:
            os.environ["XDG_RUNTIME_DIR"] = self.old
        self.tmp.cleanup()

    def ev(self, name, **k):
        return event_request({"hook_event_name": name, "session_id": "s1", **k})

    def show(self, delta, mid="m1", final=True, **k):
        self.assertIsNone(self.ev("MessageDisplay", message_id=mid, delta=delta, final=final, **k))

    def display(self, delta, final, mid="m1"):
        return self.ev("MessageDisplay", message_id=mid, delta=delta, final=final)

    def test_speaks_as_soon_as_first_paragraph_is_done(self):
        self.assertIsNone(self.display("直りました。次に進みます。\n", False))
        got = self.display("\n", False)
        self.assertEqual(got, {"op": "speak", "text": "直りました。次に進みます。", "wait": True})
        self.assertIsNone(self.display("## 詳細\n長い説明です。\n", False))
        self.assertIsNone(self.display("終わりです。", True))
        body = "直りました。次に進みます。\n\n## 詳細\n長い説明です。\n終わりです。"
        self.assertIsNone(self.ev("Stop", last_assistant_message=body))
        self.assertEqual(os.listdir(self.tmp.name), [])

    def test_only_final_question_is_added(self):
        self.display("方法は二つあります。\n\n", False)
        self.display("説明です。\n\n始めてよいですか？", True)
        got = self.ev("Stop", last_assistant_message="方法は二つあります。\n\n説明です。\n\n始めてよいですか？")
        self.assertEqual(got["text"], "始めてよいですか？")

    def test_one_line_progress_and_english(self):
        self.assertEqual(self.display("記録を調べます。", True)["text"], "記録を調べます。")
        self.assertIsNone(self.display("Let me search for GPT-6.3 Astra.", True, "m2"))
        self.assertIn("英語", event_request({"hook_event_name": "Stop", "session_id": "s9",
                                            "last_assistant_message": "All tests passed."})["text"])

    def test_subagent_is_silent(self):
        self.assertIsNone(self.ev("MessageDisplay", message_id="a", delta="下請けです。", final=True, agent_id="x"))

    def test_narration_in_transcript(self):
        import base64
        from watch import narrations
        sig = lambda kind: base64.b64encode(b"\x08\x04\x12\xd6\x01\x0a\x11\x42\x09" + kind + b"x" * 60).decode()
        line = lambda kind, text, **k: json.dumps({"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": text, "signature": sig(kind)}]}, **k})
        self.assertEqual(narrations(line(b"narration", "原因を調べます。")), ["原因を調べます。"])
        self.assertEqual(narrations(line(b"thinking", "考えごと")), [])
        self.assertEqual(narrations(line(b"narration", "下請け", isSidechain=True)), [])
        self.assertEqual(narrations("壊れた"), [])


class Hook(unittest.TestCase):
    def run_hook(self, data, d):
        env = dict(os.environ, CLIP_TTS_SOCK=f"{d}/none.sock", XDG_STATE_HOME=d,
                   XDG_RUNTIME_DIR=d, CLAUDE_VOICE_RUNTIME=d, LOCALAPPDATA=str(Path(d) / 'local'), APPDATA=str(Path(d) / 'roaming'), CLAUDE_VOICE_HOLD=f"{d}/印", CLAUDE_VOICE_NO_WATCH="1")
        return subprocess.run([sys.executable, str(HERE / "hook.py")], input=data, env=env,
                              capture_output=True, text=True)

    def test_silent_without_server(self):
        with tempfile.TemporaryDirectory() as d:
            for data in (json.dumps({"hook_event_name": "Stop", "last_assistant_message": "【声】秘密。"}),
                         "壊れた", "[]", ""):
                r = self.run_hook(data, d)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
            self.assertNotIn("秘密", Path(d, "claude-voice.log").read_text())


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = self.tmp.name + "/s.sock"
        self.played, self.stops = [], []
        self.gate = threading.Event()
        self.gate.set()
        self.started = []

        def synth(text):
            self.started.append(text)
            self.gate.wait(5)
            if text == "失敗":
                raise RuntimeError
            return text + ".wav"

        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            probe.bind(('127.0.0.1', 0))
            probe.close()
        except PermissionError:
            self.skipTest('この実行環境はローカルＴＣＰ通信を許可していません')
        self.srv = SpeakSocket(threading.Lock(), synth, self.played.append,
                               lambda: self.stops.append(1), self.path).start()

    def tearDown(self):
        self.gate.set()
        self.srv.close()
        self.tmp.cleanup()

    def speak(self, t):
        send_request({"op": "speak", "text": t}, self.path)

    def test_speak_and_mode(self):
        self.speak("あ")
        self.assertTrue(wait(lambda: self.played == ["あ.wav"]))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_new_discards_old(self):
        self.gate.clear()
        self.speak("1")
        self.assertTrue(wait(lambda: self.started == ["1"]))
        self.speak("2")
        self.speak("3")
        self.gate.set()
        self.assertTrue(wait(lambda: self.played == ["3.wav"]))
        time.sleep(0.1)
        self.assertEqual(self.played, ["3.wav"])

    def test_wait_does_not_cut_current_voice(self):
        playing = [True]
        self.srv.busy = lambda: playing[0]
        before = len(self.stops)
        send_request({"op": "speak", "text": "途中", "wait": True}, self.path)
        self.assertTrue(wait(lambda: self.started == ["途中"]))
        send_request({"op": "speak", "text": "最新", "wait": True}, self.path)
        time.sleep(0.3)
        self.assertEqual((self.played, len(self.stops)), ([], before))
        playing[0] = False
        self.assertTrue(wait(lambda: self.played == ["途中.wav", "最新.wav"]))

    def test_sentences_are_joined(self):
        """普段の clip_tts と同じく、まとめて合成する (一文ずつだと早口や詰まりが出る)"""
        text = "一つ目の文はここで終わります。はい。二つ目の文もここで終わります。"
        self.speak(text)
        self.assertTrue(wait(lambda: self.played == [text + ".wav"]))

    def test_small_group_limit_starts_earlier(self):
        from speak_socket import split_for_speech
        text = "一つ目の文はここで終わります。はい。二つ目の文もここで終わります。"
        parts = split_for_speech(text, 20)
        self.assertEqual("".join(parts), text)
        self.assertEqual(parts[0], "一つ目の文はここで終わります。はい。")

    def test_pace_splits_a_long_sentence_after_a_short_one(self):
        from speak_socket import pace
        parts = ["二つの方法があります。", "どちらも今日中にできますが、軽さを取るなら一つ目、声のよさを取るなら二つ目がいいと思います。"]
        got = pace(parts)
        self.assertEqual("".join(got), "".join(parts))
        self.assertEqual(got[1], "どちらも今日中にできますが、")
        self.assertTrue(all(len(b) <= len(a) * 2.2 + 1 for a, b in zip(got, got[1:])))
        self.assertEqual(pace(["読点の無い文はそのまま残します。", "次。"]), ["読点の無い文はそのまま残します。", "次。"])

    def test_long_text_is_split_at_sentence_end(self):
        from speak_socket import GROUP_LIMIT, split_for_speech
        text = "これは長さをそろえるための文です。" * 12 + "はい。"
        parts = split_for_speech(text)
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(len(p) <= GROUP_LIMIT + 12 and p.endswith("。") for p in parts))
        self.assertGreater(len(parts), 1)

    def test_stop_discards(self):
        self.gate.clear()
        self.speak("1")
        self.assertTrue(wait(lambda: self.started == ["1"]))
        send_request({"op": "stop"}, self.path)
        self.gate.set()
        time.sleep(0.2)
        self.assertEqual(self.played, [])
        self.assertTrue(self.stops)

    def test_survives_bad_input_and_synth_error(self):
        for data in (b"{", b"[]", b"\xff", b'{"op":"x"}', b'{"op":"speak"}', b""):
            info = ipc.read_json(self.path)
            with socket.create_connection(('127.0.0.1', info['port'])) as c:
                c.sendall(data)
                c.shutdown(socket.SHUT_WR)
                self.assertEqual(c.recv(10), b"")
        self.speak("失敗")
        self.assertTrue(wait(lambda: self.started == ["失敗"]))
        self.speak("い")
        self.assertTrue(wait(lambda: self.played == ["い.wav"]))

    def test_second_server_refused_and_close_removes(self):
        with self.assertRaises(OSError):
            SpeakSocket(threading.Lock(), str, print, lambda: None, self.path).start()
        self.speak("う")
        self.srv.close()
        self.assertFalse(os.path.exists(self.path))

    def test_stale_removed(self):
        p = self.tmp.name + "/old.sock"
        ipc.atomic_json(p, {'pid': 99999999, 'port': 1, 'token': '古い'})
        srv = SpeakSocket(threading.Lock(), str, print, lambda: None, p).start()
        send_request({"op": "stop"}, p)
        srv.close()


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == "__main__":
    unittest.main()
