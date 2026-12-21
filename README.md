# claude-voice-full

**声を全部入れた版です。** VOICEVOX Nemo だけの版は [claude-voice](https://github.com/salvia-tools/claude-voice) にあります。声ごとに使用条件が違い、学習に使った音声が公開されていないものも含みます。**会社などで使う場合は、先に [声ごとの使用条件](THIRD_PARTY_NOTICES.md) を確かめてください。**

Claude Code と日本語の声でやり取りするための道具です。マイクで話した内容を入力し、返答を読み上げます。Codex 用の入口もあります。

- キーを押して話す入力と、発話区間を自動で検出する入力
- 日本語の聞き取り、読み間違い・聞き間違いの辞書
- 複数の声 (既定は calm。Irodori、Style-Bert-VITS2、Kitten、VOICEVOX)、読み上げ速度の調整、小さい GPU 向けの `--low-vram`
- 複数端末での音声共有と終了時の片付け

## 動く環境

Linux または Windows 11、Python 3.10 以上、uv、Git、ffmpeg（ffplay）、Claude Code が必要です。声と聞き取りの実行環境では別途指定版の Python を使います。NVIDIA GPU を想定しており、必要な VRAM は声によって異なります。初回導入ではモデル等をダウンロードするため、通信と十分な空き容量が必要です。目安は空き 30GB 以上です。

## 入れ方

このリポジトリを取得し、直下で実行します。

```bash
bin/claude-voice --setup
bin/claude-voice
```

Windows の PowerShell では次を使います。先に必要な部品を [Windows手順書](voice_claude/Windows手順書.md) に沿って導入してください。

```powershell
bin\claude-voice.cmd --setup
bin\claude-voice.cmd
```

初回のセットアップは導入先・容量の確認を表示します。モデルと実行環境はこのリポジトリには同梱していません。

## 使い方

`--help` で日本語の使い方を表示します。`--auto` は自動会話、`--voice ami` は声の変更、`--no-mic` は読み上げのみ、`--status` は状態の確認です。送信・取消キーは起動時の案内に従ってください。許可を求める画面は利用者が画面で操作します。Codex には `bin/codex-voice`（Windows は `.cmd`）を使います。

`--local` は別途導入したローカル LLM の起動役との連携です。起動役は同梱していません。

## Windows の注意

- Windows 11 と VRAM 4GB の GPU (GTX 1650) で、`--setup` による導入、聞き取り、読み上げ (calm・luna・ami) を確かめています。二つの窓・同じ窓のタブの切り替えと録音中の表示は、同じ仕組みの VOICEVOX Nemo だけの版で確かめました。この GPU では `--voice ami` が速く、VRAM も少なく済みます
- Windows の「スマート アプリ コントロール」がオンだと、PyTorch の署名の無い部品が止められ、声が起動しません。オフの環境で使ってください (詳しくは手順書)
- Windows の Codex 対応は、まだ実機で確かめていません
- VOICEVOX Nemo だけの版とは、設定・実行環境・音声の係の置き場所が同じです。片方を使うときは、もう片方を `--stop` で止めてください。聞き取りの部品の構成が違うので、切り替えたときは `--setup` をやり直してください

詳しい設定・仕組みは [詳しい説明](voice_claude/README.md)、導入と制限は [Windows手順書](voice_claude/Windows手順書.md) を参照してください。

ライセンス: [MPL-2.0](LICENSE)。同梱している第三者の成果物は [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) を参照
