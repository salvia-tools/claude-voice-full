# 同梱している第三者の成果物

このリポジトリ自体は MPL-2.0 です。次のものは、それぞれの条件に従います。

| 同梱物 | 元 | ライセンス |
|---|---|---|
| `voice_claude/envs/irodori-v41.patch` | [summerAIO/Irodori-TTS-v4.1-Small-LUNA](https://huggingface.co/summerAIO/Irodori-TTS-v4.1-Small-LUNA) の `code_patches/`。[Aratako/Irodori-TTS](https://github.com/Aratako/Irodori-TTS) のコードへの変更 | MIT |
| `voices/calm.wav`、`voices/bright.wav` | [Aratako/Irodori-TTS-600M-v3-VoiceDesign](https://huggingface.co/Aratako/Irodori-TTS-600M-v3-VoiceDesign) で、文章の指定だけから作った声。実在の人の声は使っていません | モデルは MIT |

## 声ごとの使用条件

2026-12-17 に配布元の説明で確かめた内容です。法律の判断ではありません。使う前に原文を確かめてください。

| 声 | 仕組み | 使用条件 | 学習に使った音声 |
|---|---|---|---|
| calm、bright、sun、luna | Irodori-TTS | MIT。本人の同意なしに実在の人の声をまねることなどは禁止 | 「高品質な日本語の音声」とだけ書かれている |
| ami、sbv2 | Style-Bert-VITS2 (本体は AGPL-3.0) | [あみたろの声素材工房の規約](https://amitaro.net/voice/voice_rule/)。音声を公開するときは表記が必要 | 声はあみたろの声素材工房。土台のモデルの学習元は記載が見つからない |
| f1、f2、m1、m2 | Style-Bert-VITS2 (本体は AGPL-3.0) | CC BY-SA 4.0 | 声は JVNV コーパス。土台のモデルは上と同じ |
| sakura、haruka、yuki、aoi、haruto | Kitten TTS | Apache-2.0 | 記載が見つからない |
| nemo1〜nemo6、nemo-m1〜nemo-m3 | VOICEVOX Nemo | [Nemo 利用規約](https://voicevox.hiroshiba.jp/nemo/term/)。「VOICEVOX Nemo」の表記が必要 | 声の提供者は公式サイトに記載。土台の学習の詳細は記載が見つからない |
| zundamon、metan、tsumugi、sora、himari | VOICEVOX | [音声モデルの規約](https://github.com/VOICEVOX/voicevox_vvm/blob/main/TERMS.txt)とキャラクターごとの規約。「VOICEVOX:ずんだもん」などの表記が必要 | 同上 |

声と聞き取りのモデル、Python の部品は同梱していません。`--setup` で各配布元から取得します。利用条件は配布元で確かめてください。

## Irodori-TTS の MIT License

```
MIT License

Copyright (c) 2026 Aratako

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Irodori-TTS-v4.1-Small-LUNA の MIT License

```
MIT License

Copyright (c) the original Irodori-TTS authors (Aratako and contributors),
takuma104 (Yomi fine-tune), and summerAIO (weight-space modifications in this repository).

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
