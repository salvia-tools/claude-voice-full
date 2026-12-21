"""音声区間の判定 (Silero VAD 6.2.1 の ONNX)。今まで torch.hub で使っていた TorchScript と同じ版で、
同じ録音 4 本では窓ごとの確率まで一致した (差の最大 1e-05)。状態は録音ごとに初期化する。"""


class OnnxVAD:
    def __init__(self, path):
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(path), sess_options=options, providers=['CPUExecutionProvider'])
        self.reset_states()

    def reset_states(self):
        import numpy as np
        self.state = np.zeros((2, 1, 128), dtype=np.float32)
        self.context = np.zeros((1, 64), dtype=np.float32)

    def __call__(self, audio, sample_rate=16000):
        import numpy as np
        if sample_rate != 16000 or len(audio) != 512:
            raise ValueError('VAD は 16000Hz の512サンプルが必要です')
        audio = np.asarray(audio, dtype=np.float32).reshape(1, 512)
        output, self.state = self.session.run(None, {
            'input': np.concatenate((self.context, audio), axis=1), 'state': self.state,
            'sr': np.array(16000, dtype=np.int64)})
        self.context = audio[:, -64:].copy()
        return float(output.reshape(-1)[0])
