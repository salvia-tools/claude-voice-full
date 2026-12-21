# Windows で claude-voice を使う手順書

上から順にやれば動く形にまとめた。

> Windows の実機検証で、スマート アプリ コントロールによる声の起動失敗が判明しました。以下の節を先に確認してください。

想定する機体: Windows 11、NVIDIA の GPU (聞き取りだけなら VRAM 4GB でも載る (GTX 1650 で実測)。声の VRAM は声による)、空きディスク 30GB 以上。

---

## 1. 先に入れるもの

Python が初めての PC では管理者の確認画面が出ます。「はい」でよいです (py.exe が C:\Windows に入ります。これが普通です)。

PowerShell (管理者でなくてよい) で上から順に。`winget` が無いと言われたら、Microsoft Store の「アプリ インストーラー」を更新する。

| 何 | 入れ方 | 何に使う |
|---|---|---|
| NVIDIA のドライバ | NVIDIA の公式サイトか GeForce Experience / NVIDIA App で最新に。**572.61 以上** | 声と聞き取りを GPU で動かす (CUDA 12.8 の条件) |
| Git | `winget install --id Git.Git -e` | 声の部品 (Irodori、Style-Bert-VITS2) を決まった版で取る |
| Python 3.10 | `winget install --id Python.Python.3.10 -e` | 声 calm / bright / sun / luna の実行環境 |
| Python 3.13 | `winget install --id Python.Python.3.13 -e` | 聞き取りの実行環境。`claude-voice` の入口は 3.10 以上のどれかで動く (標準の部品だけ使う) |
| Python 3.12 (ami などを使うなら。GTX 1650 のような 4GB の GPU では ami がおすすめ) | `winget install --id Python.Python.3.12 -e` | 声 ami / sbv2 / f1 / f2 / m1 / m2 (`--low-vram` も) の実行環境 |
| uv | `winget install --id astral-sh.uv -e` | 声と聞き取りの実行環境を、版とハッシュを固定して作る |
| ffmpeg | `winget install --id Gyan.FFmpeg -e` | 声を鳴らす (`ffplay`) |
| Claude Code | `irm https://claude.ai/install.ps1 \| iex` | 本体 |
| Codex (使うなら) | `powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 \| iex"` | `codex-voice` |

Python は python.org の公式版を、声ごとに決まった版で入れる (winget は python.org の配布物を落として入れるだけ)。**すでに同じ版 (3.10.x など) が入っていれば、入れなくてよい。**
claude-voice は py.exe を使わない (`bin\voice-python.cmd` が uv で Python を探す)。`python` と打つと Microsoft Store が開くのは代役で、Python 本体ではない。実行環境を作る道具 (uv) は、ネットから Python を自分で取ってこない設定にしてあるので (配布元を PyPI・PyTorch・GitHub の決まったリポジトリに絞るため)、要る版が無いとそこで止まる。
声 sakura / haruka / yuki / aoi / haruto (Kitten) は、さらに Python 3.11 と、部品を組み立てる Visual Studio Build Tools (C++) と CMake が要る (pyopenjtalk に Windows 用の完成品が無いため)。手間が大きいので、Windows では calm か ami を使うのがよい。

入れ終わったら **PowerShell を一度閉じて開き直し**、次が全部答えることを確かめる。

```powershell
nvidia-smi
git --version
uv python list --only-installed --no-python-downloads   # 3.10 と 3.13 (ami を使うなら 3.12 も) が並べば OK
uv --version
ffplay -version
claude --version
codex --version   # Codex を使うときだけ
```

`claude` を初めて起動するとログインを聞かれるので、ここで一度 `claude` を起動してログインしておく (終わったら `/exit`)。

---

## 2. リポジトリを取得する

公開リポジトリを取得し、直下に `bin` と `voice_claude` がある形で `C:\claude-voice` に配置する。
GitHub の ZIP を使う場合も、展開されたフォルダの中身をこの場所に置く。
Python の部品とモデルは同梱していない。3 章で自動導入する。

**置き場所は ASCII だけのパスにする。** 日本語パスでは Style-Bert-VITS2 の MeCab が失敗することがある。

### パスを通す

`claude-voice` と打つだけで起動できるようにする。

```powershell
[Environment]::SetEnvironmentVariable('Path', [Environment]::GetEnvironmentVariable('Path','User') + ';C:\claude-voice\bin', 'User')
```

PowerShell を開き直す。

---

## Claude Code に検証を任せるとき

1 章 (先に入れるもの) と 2 章 (リポジトリを取得) まで済ませたら、PowerShell で次のように頼むと、3 章以降を Claude Code が順に進めて報告を書く。
マイクを使う項目 (B1〜B7) は、Claude Code が「何をしてほしいか」を伝えてくるので、別の PowerShell の窓で操作して、結果を答える。

```powershell
cd C:\claude-voice
claude
```

Claude Code に言うこと:

> `C:\claude-voice\voice_claude\Windows検証_ClaudeCode向け.md` を読んで、その通りに検証して。報告は `Windows検証_報告の書式.md` の形で書いて。

報告は `C:\claude-voice\report\<日時>\` にできる。うまくいかない項目があれば、その報告を Claude に読ませて相談する。

## 3. 声と聞き取りをそろえる (初回だけ。数十分)

```powershell
cd C:\claude-voice
claude-voice --setup
```

これで、標準の声 (calm) と聞き取り (large-v3-turbo) に要るものを全部そろえる。

| 何を | どこから | どこへ |
|---|---|---|
| 実行環境 (Python と torch など) | PyPI と PyTorch の配布元、GitHub の決まったコミット。版とハッシュは `voice_claude\envs\` と `runtimes.json` に固定 | `%LOCALAPPDATA%\claude-voice\envs` (ユーザー名に日本語があれば `C:\claude-voice\envs`) |
| モデル (声と聞き取り) | Hugging Face の決まった版。大きさと SHA-256 を照合 | `%LOCALAPPDATA%\claude-voice\models` |

- 置く量 (Linux での実測): calm と聞き取りで、実行環境が約 11GB、モデルが約 4.1GB (calm 2.5GB、聞き取り 1.6GB)、**合わせて約 15GB**。時間は実行環境が 8 分半ほど (calm 6 分、聞き取り 2 分半)。ami を足すと、さらに見積もりで実行環境が約 6GB、モデルが約 1.7GB
- 実行環境の中身は uv の置き場所 (`%LOCALAPPDATA%\uv\cache`) と共有する形 (ハードリンク) で置かれるので、二重には場所を取らない。**同じドライブにあるときだけ**そうなるので、`CLAUDE_VOICE_ENVS` で別のドライブを指定すると倍近くになる
- 途中で止まったら、もう一度同じコマンドを打つ。作りかけ (`〜.partial`) は消して最初から作り直す
- 版の固定: Irodori と Style-Bert-VITS2 は決まったコミットを取り、取れたものが本当にそのコミットかを確かめる。Python の部品はハッシュ付きの lock どおりにだけ入れ (`uv sync --frozen`)、lock に決まった配布元以外が書いてあれば止まる
- ほかの声を使うときは `claude-voice --setup --voice ami` のように指定する。`--low-vram` (ami を CPU で)、`--no-vram` (全部 CPU) も同じ
- 置き場所を変えたいときは、環境変数 `CLAUDE_VOICE_ENVS` (実行環境) と `CLAUDE_VOICE_MODELS` (モデル) で指定する

そろったかは次で見る。

```powershell
claude-voice --status
```

---

## 4. 最初に確かめる手順 (6 段階)

`voice_claude\README.md` の「Windows で最初に確かめる手順」と同じもの。

1. `claude-voice --help`。日本語の説明と話すキーが出て、音声も Claude も起動しなければ成功
2. `claude-voice --version`。Claude の版だけが出れば成功
3. `claude-voice`。必要なものを準備してから Claude の画面が開き、準備ができると一度だけ「音声の準備ができました。」と鳴り、黒い窓が増えなければ成功。別の PowerShell で `claude-voice --status` を打つと、準備の状態・実際のキー・ログの場所が出る
4. 表示された話すキー (Win+Z。ほかで使われていれば Ctrl+Alt+Z) を押し、「日本語と絵文字について教えて」と話して、もう一度押す。一行の入力として届き、返事が読まれれば成功。取消キー (Win+X か Ctrl+Alt+X) も試す
5. Claude に許可の確認や質問を出させ、その画面のときに話す。入力されずに「確認待ち」と聞こえれば成功。画面で答えた後は、また声が届くことを確かめる
6. 二つ目の `claude-voice` を起動し、一つ目を閉じても声が使えること、最後を閉じると `--status` が停止中になることを確かめる。その後 `claude-voice --auto` (押さずに話す) で、録音・取消・止める/再開も試す

Codex は `codex-voice` で同じように試せる。

---

## 5. 普段の使い方

| やりたいこと | コマンド |
|---|---|
| 起動 | `claude-voice` |
| 押さずに話す | `claude-voice --auto` |
| 声を変える | `claude-voice --voice ami` (一覧は `claude-voice --voices`) |
| 返事を詳しく読む | `claude-voice --detail` |
| 状態を見る | `claude-voice --status` |
| 音声を止める | `claude-voice --stop` |

### どれで起動するか (GPU に合わせて選ぶ)

| 使い方 | 起動のしかた | 声 | 会話中の VRAM の合計 |
|---|---|---|---|
| GPU に余裕がある | `claude-voice` | calm (GPU) | 約 3.2GB |
| GPU が小さい (4GB など) | `claude-voice --voice ami` | ami (GPU)。軽くて速い | 約 2.9GB |
| GPU をほかの事に空けたい | `claude-voice --low-vram` | ami (CPU)。声ができるのは遅くなる | 約 1.2GB |
| GPU を使わない・無い | `claude-voice --no-vram` | 声も聞き取りも CPU。どちらも遅くなり、聞き間違いも増える | 0 |

`--low-vram` は速くするためのものではない。ゲームやローカル LLM と GPU を分け合うときに使う。
6 秒ほどの声を作る時間の例 (VRAM 4GB の GPU): ami 0.8 秒、luna 2.5 秒、calm 6.7 秒、`--low-vram` 11.4 秒。

---

## 6. うまくいかないとき

Claude に相談するときは、次の 3 つのログと `claude-voice --status` の結果を見せる。`token` の入った `.json` は見せなくてよい。

| ログ | 場所 |
|---|---|
| 読み上げ | `%LOCALAPPDATA%\claude-voice\clip_tts.log` |
| 聞き取り | `%LOCALAPPDATA%\claude-voice\mic_stt.log` |
| フックの失敗 | `%LOCALAPPDATA%\claude-voice\claude-voice.log` |
| 声の係 | `%TEMP%\irodori-server.log` (calm, bright)、`%TEMP%\sun-server.log` などの `<仕組み>-server.log` |

前回の分は `.log.1` として一つ残る。

よくありそうなこと:

| 症状 | 見るところ |
|---|---|
| `uv` か `git` が見つからない | 1 章を入れた後、PowerShell を開き直したか |
| 「No interpreter found for Python 3.10」のように Python の版で止まる | その版を 1 章の winget で入れる (`uv python list --only-installed --no-python-downloads` で確かめる) |
| Kitten の声で pyopenjtalk の組み立てに失敗する | Visual Studio Build Tools (C++) と CMake が要る。calm か ami に替えるのが早い |
| 「既存の不完全な環境を上書きできません」 | 置き場所 (`envs` の下) に、途中で止まった同じ名前のフォルダが残っている。中を確かめてから消し、`--setup` をやり直す |
| ami などの声で落ちる (MeCab) | 置き場所のパスに日本語が入っていないか (`claude-voice --status` に出る) |
| `cublas64_12.dll is not found` | 聞き取りの実行環境が途中までしか入っていない。`claude-voice --setup` をもう一度 |
| 声が鳴らない | `ffplay -version` が答えるか |
| 話すキーが効かない | `claude-voice --status` の「話すキー」。Win+Z がほかで使われていると Ctrl+Alt+Z になる |
| `mic_stt.log` が 0 バイト | 準備が終わる前にキーを押した型。少し待ってから押す |


## スマート アプリ コントロール

Windows が署名の無い DLL を止める仕組みです。PyTorch の部品が止まると、導入時の確認や声の起動で WinError 4551 などが出ます。
状態は管理者権限なしの PowerShell で確認できます。

```powershell
Get-MpComputerStatus | Select SmartAppControlState
```

オンの実機では、今のところ声が動きません。対策は検討中です。聞き取りは一度止められた後に通ったため、毎回通るとは保証できません。
聞き取りの large-v3-turbo (int8_float16) は Linux で実測 1.17GB、GTX 1650 では最大 1.09GB でした。`--low-vram` の目安は約 1.2GB です。

## VOICEVOX の声

VOICEVOX の声も選べます（既定は calm のまま）。

```sh
claude-voice --setup --voice nemo1
claude-voice --voice nemo1 --no-vram
claude-voice --voice voicevox:zundamon --cpu
```

Nemo 女声は nemo1〜nemo6、男声は nemo-m1〜nemo-m3。
ほかは zundamon、metan、tsumugi、sora、himari のみ選べます。
利用時は「VOICEVOX Nemo」「VOICEVOX:ずんだもん」など、声の一覧に示す表記が必要です。
VOICEVOX core 0.17.1 は MIT。声やモデルの利用条件は別に確認してください。
CPU 専用（VRAM 0、RAM 約1.5GB）、最大6スレッド。話し始めは CPU 実測で約0.5〜1.5秒です。
初回は選択した声の vvm と辞書、OS に合う ONNX Runtime 1.17.3 だけを検証して取得します。
展開先はモデル保存先の voicevox/dic と voicevox/ort-linux（Windows は ort-win）。
辞書の COPYING と Runtime の TERMS.txt / third-party-notices.html も保存します。
サーバーは 127.0.0.1:5005、速度は 0.5〜2.0。起動時に使用する声の表記を出します。
手元の資産を使う場合は VOICEVOX_MODELS_DIR（vvm のフォルダ）、
VOICEVOX_DICT_DIR、VOICEVOX_ONNXRUNTIME（ライブラリの実体）を指定できます。
専用環境の場所は VOICEVOX_DIR（.venv を含むフォルダ）で指定できます。
