"""モデルや追加パッケージを使わない音声入力の回帰試験。"""

import ast
import contextlib
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from stt_dictionary import apply_dictionary, hotwords, load_dictionary_map

ROOT = Path(__file__).parent


class DictionaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.common = Path(self.temp.name) / "dictionary.csv"
        self.specific = Path(self.temp.name) / "dictionary_stt.csv"

    def load(self, common="", specific=""):
        self.common.write_text(common, encoding="utf-8")
        self.specific.write_text(specific, encoding="utf-8")
        return load_dictionary_map(self.common, self.specific)

    def test_real_dictionary(self):
        dictionary = load_dictionary_map()
        text = "ダウンロードのコンテナを消してログのテキストを見る"
        self.assertEqual(apply_dictionary(text, dictionary), text)
        for source, expected in (("ジーピーユー", "GPU"), ("ギットハブ", "GitHub"),
                                 ("クロードコートで", "Claude Codeで"), ("defi", "Dify")):
            with self.subTest(source=source):
                self.assertEqual(apply_dictionary(source, dictionary), expected)
        self.assertNotIn("彩り", dictionary)

    def test_priority_and_first_row(self):
        dictionary = self.load("reading,written\nかな,GPU\nかな,CPU\n",
                               "# 専用辞書\nreading,written\nかな,Dify\nかな,Claude\n")
        self.assertEqual(dictionary, {"かな": "Dify"})

    def test_english_key_priority_ignores_case(self):
        dictionary = self.load("DEFI,GPU\ndefi,CPU\n", "Defi,Dify\nDEFI,Claude\n")
        self.assertEqual(apply_dictionary("DEFI defi", dictionary), "Dify Dify")
        self.assertEqual(hotwords(self.specific), "Dify")

    def test_filtering(self):
        dictionary = self.load(
            "拡張子,.NET\n操作,download\n名前,Python\n数字,abc123\n"
            "略語,GPU\n混在,GitHub\n空白,Claude Code\n地名,東京\n"
            "最初,download\n最初,DOWNLOAD\n"
            "# DB / SQL用語（補正）\n選択,SELECT\n結合,INNER JOIN\n"
            "# DDL\n削除,DROP\n# トランザクション系\n確定,COMMIT\n"
            "# 別の節\n別略語,CPU\n",
            "専用,download\n専用拡張子,.txt\n")
        self.assertEqual(dictionary, {"略語": "GPU", "混在": "GitHub", "空白": "Claude Code",
                                      "地名": "東京", "結合": "INNER JOIN", "別略語": "CPU",
                                      "専用": "download", "専用拡張子": ".txt"})

    def test_missing_files(self):
        self.assertEqual(load_dictionary_map(self.common, self.specific), {})
        self.assertIsNone(hotwords(self.specific))
        self.assertEqual(apply_dictionary("そのまま", {}), "そのまま")
        self.specific.write_text("defi,Dify\n", encoding="utf-8")
        self.assertEqual(load_dictionary_map(self.common, self.specific), {"defi": "Dify"})
        self.specific.unlink()
        self.common.write_text("ジーピーユー,GPU\n", encoding="utf-8")
        self.assertEqual(load_dictionary_map(self.common, self.specific), {"ジーピーユー": "GPU"})

    def test_no_second_replacement(self):
        self.assertEqual(apply_dictionary("foo バー 日本", {"foo": "バー", "バー": "日本", "日本": "foo"}),
                         "バー 日本 foo")
        self.assertEqual(apply_dictionary("foo BAR", {"foo": "bar", "bar": "baz"}), "bar baz")

    def test_english_words(self):
        self.assertEqual(apply_dictionary("DEFI defi undefined (Defi)", {"defi": "Dify"}),
                         "Dify Dify undefined (Dify)")

    def test_numeric_keys(self):
        self.assertEqual(apply_dictionary("v2 av2 v2b 1v2 v21 (v2) V2", {"v2": "第二版"}),
                         "第二版 av2 v2b 1v2 v21 (第二版) V2")

    def test_numeric_key_with_punctuation(self):
        self.assertEqual(apply_dictionary("gpt-4 xgpt-4 gpt-4o (gpt-4)", {"gpt-4": "GPT-4"}),
                         "GPT-4 xgpt-4 gpt-4o (GPT-4)")

    def test_kana_boundaries(self):
        dictionary = {"パス": "経路", "かな": "仮名", "とうきょうさん": "東京さん"}
        self.assertEqual(apply_dictionary("パス パスワード かな かなた", dictionary),
                         "経路 パスワード 仮名 かなた")
        self.assertEqual(apply_dictionary("とうきょうさんに、とうきょうさんが、あとうきょうさんに", dictionary),
                         "東京さんに、東京さんが、あとうきょうさんに")

    def test_longest_first(self):
        self.assertEqual(apply_dictionary("クロードコードでクロード", {"クロード": "Claude", "クロードコード": "Claude Code"}),
                         "Claude CodeでClaude")

    def test_hotwords_order(self):
        self.load("共通,GPU\n", "# 順序\n一,Claude Code\n二,Claude\n三,Claude Code\n四,Dify\n四,無視\n")
        self.assertEqual(hotwords(self.specific), "Claude Code Claude Dify")

    def test_hotwords_limit(self):
        self.load(specific="一," + "あ" * 195 + "\n二,Dify\n三,Claude\n")
        result = hotwords(self.specific)
        self.assertEqual(result, "あ" * 195 + " Dify")
        self.assertEqual(len(result), 200)
        self.load(specific="一," + "あ" * 201 + "\n")
        self.assertIsNone(hotwords(self.specific))


class VadTests(unittest.TestCase):
    def test_inference_mode(self):
        tree = ast.parse((ROOT / "mic_stt.py").read_text(encoding="utf-8"))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "is_speech")
        scope = {}
        exec(compile(ast.Module(body=[function], type_ignores=[]), "mic_stt.py", "exec"), scope)
        state = {"active": False, "calls": 0}
        owner = self

        @contextlib.contextmanager
        def inference_mode():
            state["active"] = True
            try:
                yield
            finally:
                state["active"] = False

        class Tensor:
            def float(self):
                return self

            def to(self, device):
                return self

            def item(self):
                return 0.9

        class Model:
            def parameters(self):
                return iter([types.SimpleNamespace(device="cpu")])

            def __call__(self, tensor, rate):
                owner.assertTrue(state["active"])
                state["calls"] += 1
                return Tensor()

        fake_torch = types.SimpleNamespace(inference_mode=inference_mode, from_numpy=lambda window: Tensor())
        with patch.dict(sys.modules, {"torch": fake_torch}):
            self.assertTrue(scope["is_speech"](Model(), [0] * 1024))
            self.assertFalse(scope["is_speech"](Model(), [0] * 100))
        self.assertEqual(state["calls"], 2)
        self.assertFalse(state["active"])


class RuntimeTests(unittest.TestCase):
    def test_selection_and_library_paths(self):
        # 起動処理の関数だけを取り出し、パッケージの import や再実行は行わない。
        for filename in ("mic_stt.py",):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                specific = root / ".venv" / "bin" / "python"
                explicit = root / "explicit" / "bin" / "python"
                sbv2 = root / "Style-Bert-VITS2" / "venv" / "bin" / "python"
                for python in (specific, explicit, sbv2):
                    python.parent.mkdir(parents=True)
                    python.touch()
                lib = root / ".venv/lib/python3.13/site-packages/nvidia/cudnn/lib"
                lib.mkdir(parents=True)
                tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
                functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)
                             and node.name in ("_runtime_env", "_select_runtime")]
                fake_run = types.SimpleNamespace(run=lambda *args, **kwargs: types.SimpleNamespace(returncode=0),
                                                 DEVNULL=-3, TimeoutExpired=TimeoutError)
                scope = {"os": os, "sys": sys, "Path": Path, "_ROOT": root, "subprocess": fake_run}
                exec(compile(ast.Module(body=functions, type_ignores=[]), filename, "exec"), scope)
                with patch.dict(os.environ, {"STT_VENV_PYTHON": str(explicit), "SBV2_VENV_PYTHON": str(sbv2)}, clear=True):
                    self.assertEqual(scope["_select_runtime"](), str(explicit))
                    os.environ["STT_VENV_PYTHON"] = str(root / "missing")
                    self.assertEqual(scope["_select_runtime"](), str(specific))
                    if sys.platform.startswith("linux"):
                        os.environ["LD_LIBRARY_PATH"] = "/system/cuda"
                        self.assertEqual(scope["_runtime_env"](specific)["LD_LIBRARY_PATH"], str(lib) + ":/system/cuda")
                    fake_run.run = lambda args, **kwargs: types.SimpleNamespace(returncode=1 if args[0] == str(specific) else 0)
                    self.assertEqual(scope["_select_runtime"](), str(sbv2))


class RealDictionary(unittest.TestCase):
    """実物の辞書で見つかった崩れの再発防止"""

    def test_acronyms_and_common_words(self):
        import stt_dictionary as sd
        d = sd.load_dictionary_map()
        self.assertEqual(sd.apply_dictionary("ジェイソンとエイチティーエムエル", d), "JSONとHTML")
        text = "クリップとキャプチャとポップとダウンロード"
        self.assertEqual(sd.apply_dictionary(text, d), text)
        self.assertNotIn("クリップ ", sd.hotwords() + " ")


from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == "__main__":
    unittest.main()
