"""読みと話速の回帰試験。標準ライブラリだけで実行し、モデルは読み込まない。"""
import ast
import contextlib
import copy
import importlib.util
import io
import itertools
import json
import os
from pathlib import Path
import sys
import threading
import types
import unittest
from unittest.mock import Mock, patch

# clip_tts の venv 自動再実行を抑止する。
with patch.dict(os.environ, {"_CLIP_TTS_VENV_REEXEC": "1"}):
    import clip_tts as clip
import eng2kana as kana

HERE = Path(__file__).resolve().parent


def nested_functions(**overrides):
    """常駐処理を起動せず、main 内の実際の合成関数とクロージャを取り出す。"""
    tree = ast.parse((HERE / "clip_tts.py").read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
    functions = [copy.deepcopy(n) for n in main.body if isinstance(n, ast.FunctionDef)]
    factory = ast.parse("def factory(speed_supported):\n    pass\n").body[0]
    factory.body = functions + [ast.Return(value=ast.Call(func=ast.Name(id="locals", ctx=ast.Load()),
                                                        args=[], keywords=[]))]
    module = ast.fix_missing_locations(ast.Module(body=[factory], type_ignores=[]))
    env = dict(vars(clip))
    env.update(args=types.SimpleNamespace(speed=2.0, pitch=1.0, pause=0.5, voice="calm",
                                         irodori_url="http://localhost:5001", stream=False,
                                         no_stream=False),
               ffmpeg_bin="ffmpeg", use_irodori=True, backend="irodori", _restart_lock=threading.Lock(),
               _owned={"proc": None}, _IRODORI_PAUSE_AFTER="。、！？!?，,；;…")
    env.update(timing=threading.local(), wav_timings={}, asset_name="calm")
    env.update(overrides)
    exec(compile(module, str(HERE / "clip_tts.py"), "exec"), env)
    return env["factory"](overrides.get("speed_supported", True)), env


class DictionaryFixture(unittest.TestCase):
    """公開辞書を変更せず、個人辞書に依存していた回帰例の入力を固定する。"""
    def setUp(self):
        words = {"calm": "カーム", "pitch": "ピッチ", "Dify": "ディファイ", "JSON": "ジェイソン", ".json": "ジェイソン", "BugReportTray": "バグレポートトレイ",
                 "GitHubActions": "ギットハブアクションズ", "clip TTS": "クリップティーティーエス"}
        for target, values in ((kana.OVERRIDE, words),
                               (kana._OVERRIDE_LOWER, {k.lower(): v for k, v in words.items()})):
            fixture = patch.dict(target, values)
            fixture.start()
            self.addCleanup(fixture.stop)


class Readings(DictionaryFixture):
    def test_dates(self):
        for text, expected in (("2016-11-24", "2016年11月24日"),
                               ("2016/11/24", "2016年11月24日"),
                               ("2016-01-05", "2016年1月5日")):
            with self.subTest(text=text):
                self.assertEqual(kana.normalize_numbers(text), expected)
                self.assertEqual(clip.preprocess(text), expected)
                self.assertEqual(clip._irodori_prepare(text), expected)

    def test_unchanged_numbers(self):
        for text in ("090-1234-5678", "v2.3.1", "2016-13-40", "2016-00-01",
                     "2016/12/32", "12016-11-24", "x2016-11-24", "2016-11-24x",
                     "id_2016-11-24", "2016-11-240", "2016/11-24", "10msec",
                     "10MS", "10KHz", "10FPS", "10KG", "10kib", "10GBps",
                     "10GB2", "10msx", "10  ms", "abc10ms", "72B2", "x72B",
                     "普通の日本語文"):
            with self.subTest(text=text):
                self.assertEqual(kana.normalize_numbers(text), text)
        self.assertEqual(clip.preprocess("普通の日本語文"), "普通の日本語文")
        self.assertEqual(clip._irodori_prepare("普通の日本語文"), "普通の日本語文")
        self.assertEqual(clip.preprocess("v2.3.1"), "")

    def test_sbv2_keeps_japanese_after_numbers_and_hyphens(self):
        """sbv2 (ami) の経路で、小数の後ろの日本語や、語の途中のハイフンの後ろが消えていた。"""
        spoken = clip.preprocess("一文を作るのに1.5〜1.7秒かかるので、calm より話し始めが少し遅れます。")
        self.assertIn("1.5から1.7秒かかるので", spoken)
        self.assertIn("話し始めが少し遅れます", spoken)
        self.assertIn("3.14倍", clip.preprocess("VRAM は3.14倍になった。"))
        for text in ("low-vram", "large-v2", "Style-Bert-VITS2"):
            with self.subTest(text=text):
                self.assertNotIn("、", kana.remove_unreadable(text))
        # 選択肢と版番号は今までどおり読まない
        self.assertEqual(kana.remove_unreadable("claude-voice --low-vram で"), "claude-voice 、 で")
        for text in ("v2.3.1", "==4.44.2", "1.0.0"):
            with self.subTest(text=text):
                self.assertEqual(kana.remove_unreadable(text), "、")

    def test_units(self):
        units = {"ms": "ミリ秒", "KB": "キロバイト", "MB": "メガバイト",
                 "GB": "ギガバイト", "TB": "テラバイト", "KiB": "キビバイト",
                 "MiB": "メビバイト", "GiB": "ギビバイト", "kHz": "キロヘルツ",
                 "MHz": "メガヘルツ", "GHz": "ギガヘルツ", "Hz": "ヘルツ",
                 "fps": "エフピーエス", "kg": "キログラム", "mm": "ミリメートル",
                 "cm": "センチメートル", "km": "キロメートル", "B": "ビー", "b": "ビー"}
        for unit, reading in units.items():
            for number in ("72", "1.5", "1,024", "1,024.5"):
                text, expected = number + unit, number + reading
                with self.subTest(text=text):
                    self.assertEqual(kana.normalize_numbers(text), expected)
                    self.assertEqual(clip.preprocess(text), expected)
                    self.assertEqual(clip._irodori_prepare(text), expected)
            if unit not in ("B", "b"):
                self.assertEqual(kana.normalize_numbers("10 " + unit), "10" + reading)
        for unit in ("kb", "kB", "Kb", "mb", "gB", "tb"):
            self.assertEqual(kana.normalize_numbers("10" + unit), "10" + units[unit.upper()])
        self.assertEqual(kana.normalize_numbers("7b"), "7ビー")
        self.assertEqual(kana.normalize_numbers("8x7B"), "8x7ビー")

    def test_url_removed_first(self):
        for prepare in (clip.preprocess, clip._irodori_prepare):
            self.assertEqual(prepare("https://example.com/2016/11/24/72B 次です"), "次です")

    def test_initialisms(self):
        # alkana の有無で結果が変わらないよう、辞書に無い略号を明示する。
        with patch.dict(sys.modules, {"alkana": types.SimpleNamespace(get_kana=lambda word: None)}):
            for dict_only in (False, True):
                for text, expected in (("MKG", "エムケイジー"), ("MKGs", "エムケイジー"),
                                       ("MKG2", "エムケイジー2"), ("MKGs2", "エムケイジー2"),
                                       ("ZX", "ゼットエックス"), ("MKGQX", "エムケイジーキューエックス"),
                                       ("MKGQXZ", "MKGQXZ")):
                    self.assertEqual(kana.replace_english_words(text, dict_only), expected)
            self.assertEqual(kana.replace_english_words("API", True), "エーピーアイ")
        with patch.dict(sys.modules, {"alkana": types.SimpleNamespace(get_kana=lambda word: "マーク")}), \
                patch.dict(kana._OVERRIDE_LOWER, {}, clear=True):
            self.assertEqual(kana.replace_english_words("MKG", False), "マーク")
            self.assertEqual(kana.replace_english_words("MKG", True), "MKG")

    def test_unknown_english_is_not_dropped(self):
        """辞書にも alkana にも無い語を黙って消さない (「ami」が抜けたことがある)。alkana が無い環境でも同じ。"""
        import sys
        from unittest.mock import patch
        for modules in ({}, {"alkana": None}):
            with patch.dict(sys.modules, modules):
                self.assertIn("アミ", clip.preprocess("見張りをかけ直して、ami の動き方を見ます。"))
                for text in ("repository を見ます", "branch を切ります", "numba を足します", "ffplay で鳴らします"):
                    self.assertFalse(clip.preprocess(text).startswith(("を", "で")), text)
        self.assertNotIn("81", clip.preprocess("版は 81A986D7CD4E です"))     # ハッシュは読まない

    def test_compounds(self):
        with patch.dict(kana._OVERRIDE_LOWER, {"bug": "バグ", "report": "レポート"}, clear=True), \
                patch.dict(sys.modules, {"alkana": types.SimpleNamespace(get_kana=lambda word: None)}):
            for dict_only in (False, True):
                for text, expected in (("BugReportTray", "バグ レポート Tray"),
                                       ("BugReport", "バグレポート"),
                                       ("UnknownTray", "Unknown Tray"), ("iPhone", "iPhone"),
                                       ("PoC", "PoC"), ("BugUnknown2", "バグ Unknown2")):
                    self.assertEqual(kana.replace_english_words(text, dict_only), expected)
            self.assertEqual(clip.preprocess("BugReportTray"), "バグ、レポート、トレイ")   # 辞書に無い語も消さずに読む

    @patch.dict(kana.OVERRIDE, {"Claude Code": "クロードコード", "Claude Code Voice": "クロードコードボイス"})
    def test_dictionary_phrases(self):
        for dict_only in (False, True):
            for text, expected in (("Claude Code", "クロードコード"),
                                   ("CLAUDE   code", "クロードコード"),
                                   ("Claude Code Voice", "クロードコードボイス"),
                                   ("ClipTTS", "クリップティーティーエス"),
                                   ("clip  TTS", "クリップティーティーエス"),
                                   ("Dify dify", "ディファイ ディファイ"),
                                   ("JSON json .json", "ジェイソン ジェイソン .ジェイソン")):
                self.assertEqual(kana.replace_english_words(text, dict_only), expected)
        with patch.dict(kana.OVERRIDE, {"Foo Bar": "複合語"}, clear=True):
            self.assertEqual(kana.replace_english_words("Foo   Bar", True), "複合語")
            for text in ("xFoo Bar", "Foo Bar2", "_Foo Bar", "Foo Bar_"):
                self.assertNotIn("複合語", kana.replace_english_words(text, True))
        for prepare in (clip.preprocess, clip._irodori_prepare):
            self.assertEqual(prepare("Claude  Code"), "クロードコード")
            self.assertEqual(prepare(".json"), "ジェイソン")


class ClientSpeed(unittest.TestCase):
    def test_capabilities(self):
        for value in (None, [], {}, {"Yuki": "声", "speed": True}, {"styles": "声", "speed": True},
                      {"styles": {}}, {"styles": {}, "speed": 1}, {"styles": {}, "speed": "true"}):
            self.assertFalse(clip.server_supports_speed(value))
        self.assertTrue(clip.server_supports_speed({"styles": {"calm": "声"}, "speed": True}))

    def test_request(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b"wav"
        with patch.object(clip.urllib.request, "urlopen", return_value=response) as send:
            for speed in (1.0, 0.5, 1.5, 2.0):
                self.assertEqual(clip.irodori_synth("本文", "calm", "http://localhost:5001/", speed), b"wav")
                req = send.call_args.args[0]
                self.assertEqual(req.full_url, "http://localhost:5001/synth")
                body = json.loads(req.data)
                self.assertEqual(body, dict(text="本文", style="calm", **({"speed": speed} if speed != 1 else {})))

    def test_stream_conditions(self):
        for windows, backend, pitch, speed, supported, stream, disabled in itertools.product(
                (False, True), (False, True), (1.0, 1.2), (1.0, 2.0),
                (False, True), (False, True), (False, True)):
            expected = ((windows or stream) and backend and pitch == 1.0
                        and (speed == 1 or supported) and not disabled)
            self.assertEqual(clip.stream_eligible(windows, backend, pitch, speed, supported,
                                                  stream, disabled), expected)

    def test_synthesis_and_fx(self):
        for backend, supported in itertools.product((False, True), repeat=2):
            synth = Mock(return_value="音声.wav")
            fx = Mock(return_value="加工.wav")
            funcs, env = nested_functions(use_irodori=backend, speed_supported=supported,
                                          apply_fx_file=fx)
            # _synthesize は SpeakSocket に渡される関数そのもの。
            # factory のローカル関数はセルに保持されるため、セルだけを置き換える。
            fn = funcs["_synthesize"]
            for name, cell in zip(fn.__code__.co_freevars, fn.__closure__):
                if name in ("_synthesize_irodori", "_synthesize_sbv2"):
                    cell.cell_contents = synth
            self.assertEqual(fn("本文"), "加工.wav")
            fx.assert_called_once_with("音声.wav", 1.0, 1.0 if backend and supported else 2.0, "ffmpeg")
            accepted, first, count = env["wav_timings"]["加工.wav"]
            self.assertLessEqual(accepted, first)
            self.assertEqual(count, 2)

    def test_chunk_and_silence(self):
        for supported in (False, True):
            request = Mock(return_value=b"wav")
            shorten = Mock(return_value=b"pcm")
            funcs, env = nested_functions(speed_supported=supported, shorten_silence=shorten, irodori_synth=request,
                                          wav_to_pcm16=Mock(return_value=b"pcm"))
            with patch.dict(os.environ, {"IRODORI_PAUSE_SEC": "0.25"}):
                self.assertEqual(funcs["_irodori_synth_chunk"]("本文"), b"pcm")
            request.assert_called_once_with("本文", "calm", "http://localhost:5001",
                                             speed=2.0 if supported else 1.0)
            shorten.assert_called_once_with(b"pcm", 48000, 0.125 if supported else 0.25)
            self.assertEqual(funcs["_irodori_gap_after"]("本文。"), 0.125 if supported else 0.25)
            self.assertEqual(funcs["_irodori_gap_after"]("本文。", 0.5), 0.25 if supported else 0.5)
            self.assertEqual(funcs["_irodori_gap_after"]("途中"), 0)
            self.assertEqual(funcs["_irodori_gap_after"](None), 0)
            with patch.dict(os.environ, {"IRODORI_PAUSE_SEC": "0"}):
                self.assertEqual(funcs["_cap_silence_pcm"](b"original"), b"original")

    def test_full_synthesis_gap(self):
        for supported in (False, True):
            silence = Mock(return_value=b"silence")
            wav = Mock(return_value=b"wav")
            funcs, env = nested_functions(speed_supported=supported,
                                          split_chunks=Mock(return_value=["一。", "二。"]),
                                          make_silence_pcm=silence, make_wav=wav)
            fn = funcs["_synthesize_irodori"]
            for name, cell in zip(fn.__code__.co_freevars, fn.__closure__):
                if name == "_irodori_synth_chunk":
                    cell.cell_contents = Mock(return_value=b"pcm")
            tmp = Mock(name="一時ファイル")
            tmp.name = "一時.wav"
            with patch.object(clip.tempfile, "NamedTemporaryFile", return_value=tmp):
                self.assertEqual(fn("本文"), "一時.wav")
            silence.assert_called_once_with(48000, 1, 16, 0.125 if supported else 0.25)
            wav.assert_called_once_with(48000, 1, 16, b"pcmsilencepcm")

    def test_linux_stream_controls(self):
        state = {"streaming": True}
        kill = Mock()
        funcs, env = nested_functions(IS_WINDOWS=False, state=state,
                                      playback_lock=threading.RLock())
        for fn in (funcs["pause_toggle"], funcs["seek"]):
            for name, cell in zip(fn.__code__.co_freevars, fn.__closure__):
                if name == "_kill_ffplay":
                    cell.cell_contents = kill
        with contextlib.redirect_stdout(io.StringIO()):
            funcs["pause_toggle"]()
            funcs["seek"](10)
        kill.assert_not_called()
        self.assertEqual(state, {"streaming": True})

    def test_restart_refreshes_capabilities(self):
        for initial, restored, restart in itertools.product((False, True), repeat=3):
            health = {"styles": {}, "speed": restored}
            proc = Mock()
            start = Mock(return_value=proc)
            funcs, env = nested_functions(speed_supported=initial,
                                          irodori_health=Mock(side_effect=[None, health] if restart else [health]),
                                          start_voice_server=start)
            with patch.object(clip.time, "sleep"), contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(funcs["_restart_irodori"]())
            self.assertEqual(funcs["_irodori_gap_after"]("本文。"), 0.125 if restored else 0.25)
            self.assertEqual(start.call_count, int(restart))

    def test_ffmpeg_filters(self):
        run = Mock(side_effect=[types.SimpleNamespace(stdout="48000"),
                                types.SimpleNamespace(returncode=0)])
        with patch.object(clip.subprocess, "run", run), patch.object(clip.os, "remove"):
            clip.apply_fx_file("元.wav", 1.2, clip.postprocess_speed(2, True), "ffmpeg")
        command = run.call_args.args[0]
        af = command[command.index("-af") + 1]
        self.assertIn("asetrate=57600", af)
        self.assertIn("atempo=0.833333", af)
        self.assertNotIn("atempo=2.000000", af)
        run = Mock(side_effect=[types.SimpleNamespace(stdout="48000"),
                                types.SimpleNamespace(returncode=0)])
        with patch.object(clip.subprocess, "run", run), patch.object(clip.os, "remove"):
            clip.apply_fx_file("元.wav", 1.0, clip.postprocess_speed(2, False), "ffmpeg")
        self.assertIn("atempo=2.000000", run.call_args.args[0])


class ServerSpeed(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        torch = types.ModuleType("torch")
        torch.Tensor = object
        torch.cuda = types.SimpleNamespace(is_available=lambda: False)
        hub = types.ModuleType("huggingface_hub")
        hub.hf_hub_download = Mock(return_value="取得済み.safetensors")
        runtime = types.ModuleType("irodori_tts.inference_runtime")
        runtime.InferenceRuntime = types.SimpleNamespace(from_key=Mock())
        runtime.RuntimeKey = lambda **kw: types.SimpleNamespace(**kw)
        runtime.SamplingRequest = lambda **kw: types.SimpleNamespace(**kw)
        cls.spec = importlib.util.spec_from_file_location("tested_irodori_server", HERE / "irodori_server.py")
        cls.server = importlib.util.module_from_spec(cls.spec)
        modules = {"torch": torch, "huggingface_hub": hub,
                   "irodori_tts": types.ModuleType("irodori_tts"),
                   "irodori_tts.inference_runtime": runtime}
        with patch.dict(sys.modules, modules), contextlib.redirect_stdout(io.StringIO()):
            cls.spec.loader.exec_module(cls.server)
        cls.server.VOICES = {"calm": "参照.wav"}
        cls.server.DEFAULT_STYLE = "calm"

    def handler(self, payload=None, path="/synth"):
        handler = self.server.Handler.__new__(self.server.Handler)
        body = json.dumps(payload).encode() if payload is not None else b""
        handler.path = path
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_error = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        return handler

    def test_duration_and_steps(self):
        server = self.server
        rt = Mock()
        rt.synthesize.return_value = types.SimpleNamespace(audio=object(), sample_rate=48000)
        for env, steps in (({}, 24), ({"IRODORI_STEPS": "18"}, 18),
                           ({"IRODORI_STEPS": "18", "IRODORI_NUM_STEPS": "30"}, 30)):
            with patch.dict(os.environ, env, clear=True), patch.object(server, "RT", rt), \
                    patch.object(server, "_to_wav_bytes", return_value=b"wav"):
                for speed in (0.5, 1.0, 1.5, 2.0):
                    self.assertEqual(server.synth("本文", "calm", speed), b"wav")
                    req = rt.synthesize.call_args.args[0]
                    self.assertEqual(req.duration_scale, 1 / speed)
                    self.assertEqual(req.num_steps, steps)

    def test_post_speed(self):
        with patch.object(self.server, "synth", return_value=b"wav") as synth:
            for speed in (None, 0.5, 1.0, 2.0):
                payload = {"text": "本文", "style": "calm"}
                if speed is not None:
                    payload["speed"] = speed
                handler = self.handler(payload)
                handler.do_POST()
                handler.send_response.assert_called_once_with(200)
                synth.assert_called_with("本文", "calm", 1.0 if speed is None else speed)
                self.assertEqual(handler.wfile.getvalue(), b"wav")
            synth.reset_mock()
            for speed in ("1.5", "速い", None, True, False, [], {}, float("nan"),
                          float("inf"), -float("inf"), 0.49, 2.01, 0, -1, 10**400):
                handler = self.handler({"text": "本文", "speed": speed})
                handler.do_POST()
                self.assertEqual(handler.send_error.call_args.args[0], 400)
            synth.assert_not_called()

    def test_styles(self):
        handler = self.handler(path="/styles")
        handler.do_GET()
        result = json.loads(handler.wfile.getvalue())
        self.assertTrue(result["speed"])
        self.assertIn("calm", result["styles"])
        self.assertTrue(clip.server_supports_speed(result))

    def test_local_checkpoint(self):
        with patch.dict(os.environ, {"IRODORI_CKPT": "ローカル.safetensors"}), \
                patch.object(self.server, "hf_hub_download") as download, \
                patch.object(self.server.InferenceRuntime, "from_key") as load, \
                patch.object(self.server, "RT"), contextlib.redirect_stdout(io.StringIO()):
            self.server._load_model()
            download.assert_not_called()
            self.assertEqual(load.call_args.args[0].checkpoint, "ローカル.safetensors")

    def test_repo_environment(self):
        server = self.server
        # ソースの設定式だけを評価し、モデルや外部モジュールを読み直さない。
        tree = ast.parse((HERE / "irodori_server.py").read_text())
        setting = next(n for n in tree.body if isinstance(n, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == "CLONE_REPO" for t in n.targets))
        for env, expected in (({}, "Aratako/Irodori-TTS-500M-v3"), ({"IRODORI_REPO": "別モデル"}, "別モデル")):
            with patch.dict(os.environ, env, clear=True):
                scope = {"os": os}
                exec(compile(ast.Module(body=[setting], type_ignores=[]), "設定", "exec"), scope)
                self.assertEqual(scope["CLONE_REPO"], expected)
        with patch.dict(os.environ, {}, clear=True), patch.object(server, "CLONE_REPO", "別モデル"), \
                patch.object(server, "hf_hub_download", return_value="取得済み") as download, \
                patch.object(server, "RT"), contextlib.redirect_stdout(io.StringIO()):
            server._load_model()
            download.assert_called_once_with(repo_id="別モデル", filename="model.safetensors")


class RealWords(DictionaryFixture):
    """実物の辞書で見つかった崩れの再発防止"""

    def test_words_are_not_spelled_out(self):
        from eng2kana import replace_english_words
        for word in ("NOTE", "THE", "iPhone"):
            self.assertEqual(replace_english_words(word, dict_only=True), word)
        self.assertEqual(replace_english_words("MKG", dict_only=True), "エムケイジー")

    def test_camelcase_is_split_and_known_names_are_kept(self):
        from eng2kana import replace_english_words
        self.assertEqual(replace_english_words("BugReportTray", dict_only=True), "バグレポートトレイ")
        self.assertEqual(replace_english_words("QuxlyFroznab", dict_only=True), "Quxly Froznab")
        self.assertEqual(replace_english_words("GitHubActions", dict_only=True), "ギットハブアクションズ")


class ConversationWords(DictionaryFixture):
    def test_words_and_single_letters(self):
        from eng2kana import replace_english_words
        for src, want in (("calmとpitch", "カームとピッチ"), ("Pを押す", "ピーを押す"), ("v8とH3", "ブイ8とエイチ3"),
                          ("don't", "don't"), ("3D", "3D")):
            self.assertEqual(replace_english_words(src, dict_only=True), want)


class Smoothness(DictionaryFixture):
    """記号と区切りのせいで、たどたどしくならないこと"""

    def test_brackets_and_spaces_do_not_add_pauses(self):
        self.assertEqual(clip._irodori_prepare("「クリップ」は `calm` の声です。"), "クリップはカームの声です")
        self.assertEqual(clip._irodori_prepare("作りました（7.1GB）。次です。"), "作りました、7.1ギガバイト。次です")

    def test_split_at_sentence_end(self):
        text = "一つ目の文は、読点が、たくさん、あります。二つ目の文も、読点が、あります。"
        self.assertEqual(clip.split_chunks(text, 30), ["一つ目の文は、読点が、たくさん、あります。", "二つ目の文も、読点が、あります。"])


class Level(unittest.TestCase):
    def test_peak_has_headroom_and_silence_is_kept(self):
        import array
        loud = array.array("h", [32767 if i % 50 == 0 else ((i * 37) % 4001) - 2000 for i in range(5000)]).tobytes()
        got = array.array("h", clip.level_pcm(loud))
        self.assertLessEqual(max(abs(v) for v in got), int(0.75 * 32767) + 1)
        self.assertEqual(len(got) * 2, len(loud))
        self.assertEqual(clip.level_pcm(b"\0\0" * 100), b"\0\0" * 100)


class ShortenSilence(unittest.TestCase):
    """無音だけを詰め、話している音には触らない (古い ffmpeg の加工で声が壊れた件の再発防止)"""

    def test_only_silence_is_removed(self):
        import array
        rate = 48000
        voice = array.array("h", [((i * 7919) % 8001) - 4000 for i in range(rate // 2)]).tobytes()
        pause = lambda sec: b"\0\0" * int(rate * sec)
        got = clip.shorten_silence(voice + pause(1.0) + voice + pause(0.1) + voice, rate, 0.25)
        self.assertEqual(got, voice + pause(0.25) + voice + pause(0.1) + voice)
        self.assertEqual(clip.shorten_silence(voice, rate, 0.25), voice)
        self.assertEqual(clip.shorten_silence(b"", rate, 0.25), b"")


class Voices(unittest.TestCase):
    def test_every_listed_voice_resolves(self):
        from voice_claude import voices
        for name, backend, style, gender, _ in voices.VOICES:
            self.assertEqual(voices.resolve(name), (backend, style))
            self.assertTrue(voices.known(name))
            self.assertIn(gender, ("女性", "男性"))
            self.assertIn(name, voices.table())
            self.assertEqual(clip._wants_irodori(["-v", name]), backend != "sbv2")
        self.assertEqual(voices.resolve("kitten:Yuki"), ("kitten", "Yuki"))
        self.assertEqual(voices.resolve("luna:bright"), ("luna", "bright"))
        self.assertEqual(voices.resolve("sbv2"), ("sbv2", "0"))
        self.assertFalse(voices.known("calmm"))


class SpelledEnglish(unittest.TestCase):
    """VOICEVOX は英単語を 1 文字ずつ読むので、英字を残さない"""
    def test_voicevox_gets_no_latin_letters(self):
        with patch.object(clip, "SPELL_ENGLISH", True):
            for text in ("Tailscale の中だけ", "gsplat と Gaussian Splatting", "Unknownword を使う"):
                with self.subTest(text):
                    self.assertNotRegex(clip._irodori_prepare(text), "[A-Za-z]")
        self.assertIn("Unknownword", clip._irodori_prepare("Unknownword を使う"))   # Irodori には英語のまま渡す


class LargeNumbers(unittest.TestCase):
    """Irodori は4桁以上の数字を読み崩すので、漢数字で渡す"""
    def test_kanji(self):
        for text, expected in {"3090で測った": "三千九十で測った", "13,500円": "一万三千五百円",
                               "100000000件": "一億件", "10000と2005": "一万と二千五", "1000番": "千番",
                               "120件": "120件", "3.1415": "3.1415", "10:30": "10:30", "0120": "0120",
                               "1024.5個": "1024.5個", "12345abc": "12345abc"}.items():
            with self.subTest(text):
                self.assertEqual(clip._large_numbers(text), expected)

    def test_sent_to_server(self):
        with patch.object(clip.urllib.request, "urlopen") as urlopen:
            clip.irodori_synth("3090で測った", "calm")
        self.assertEqual(json.loads(urlopen.call_args.args[0].data)["text"], "三千九十で測った")


class Voices(unittest.TestCase):
    def test_every_listed_voice_resolves(self):
        from voice_claude import voices
        for name, backend, style, gender, _ in voices.VOICES:
            self.assertEqual(voices.resolve(name), (backend, style))
            self.assertTrue(voices.known(name))
            self.assertIn(gender, ("女性", "男性"))
            self.assertIn(name, voices.table())
            self.assertEqual(clip._wants_irodori(["-v", name]), backend != "sbv2")
        self.assertEqual(voices.resolve("kitten:Yuki"), ("kitten", "Yuki"))
        self.assertEqual(voices.resolve("luna:bright"), ("luna", "bright"))
        self.assertEqual(voices.resolve("sbv2"), ("sbv2", "0"))
        self.assertFalse(voices.known("calmm"))


from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == "__main__":
    unittest.main()
