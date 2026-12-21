"""録音4本の旧 TorchScript と新 ONNX の発話区間を比べる。通信しない。"""
from pathlib import Path
import os
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class VadComparison(unittest.TestCase):
    def test_four_recordings(self):
        try:
            import torch
            import numpy as np
            import onnxruntime
            from faster_whisper.audio import decode_audio
        except (ImportError, OSError) as exc:
            self.skipTest(f'比較用の実行環境がありません: {exc}')
        from voice_claude.assets import Store
        from voice_claude.vad import OnnxVAD
        old = Path.home() / '.cache/torch/hub/snakers4_silero-vad_master/src/silero_vad/data/silero_vad.jit'
        recordings = Path(os.environ.get('VOICE_TEST_RECORDINGS', 'missing-recordings'))
        store = Store()
        f = store.manifest['files']['vad']
        path = Path(os.environ.get('VOICE_TEST_VAD', 'missing-vad.onnx'))
        if not old.is_file() or len(list(recordings.glob('*.wav'))) != 4 or not path.is_file():
            self.skipTest('旧VAD・固定ONNX・録音4本が必要です')
        self.assertTrue(store.verified(path, f))
        torch.set_num_threads(1)
        legacy = torch.jit.load(str(old), map_location='cpu')
        new = OnnxVAD(path)
        for wav in sorted(recordings.glob('*.wav')):
            with self.subTest(録音=wav.name):
                audio = decode_audio(str(wav), sampling_rate=16000)
                legacy.reset_states()
                new.reset_states()
                before, after = [], []
                with torch.inference_mode():
                    for start in range(0, len(audio)-511, 512):
                        chunk = audio[start:start+512]
                        before.append(legacy(torch.from_numpy(chunk), 16000).item() > .5)
                        after.append(new(chunk) > .5)
                before, after = np.array(before), np.array(after)
                # 同じ版 (6.2.1) の TorchScript と ONNX なので、窓ごとの判定が全部一致することを求める。
                union = np.count_nonzero(before | after)
                overlap = np.count_nonzero(before & after) / max(1, union)
                disagreement = np.mean(before != after)
                print(f'{wav.name}: 区間一致率 {overlap:.3f}、不一致率 {disagreement:.3f}')
                self.assertEqual(overlap, 1.0)
                self.assertEqual(disagreement, 0.0)


import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voice_claude import test_support  # 各試験の時間上限と子の回収

if __name__ == '__main__':
    unittest.main()
