# Windows での claude-voice 検証 — Claude Code への指示書

**途中の一言も含め、利用者に見える文は全部日本語。英語を読ませるのは利用者の負担になる。**

この文書は、利用者の Windows の PC で動く Claude Code が読んで、上から順に実行するためのもの。
報告は同じフォルダの `Windows検証_報告の書式.md` の形で書く。**利用者とのやりとりも報告も日本語で書く。**

## 0. 前提と目的

- `claude-voice` は、Claude Code と声で話すための道具 (読み上げ・音声入力・画面の守り)。Windows 実機での確認状況は Windows手順書.md を参照
- 目的は「直すこと」ではなく「**何が動いて、何が動かないかを、正確に記録すること**」。直すのは報告を読んでから
- 置き場所: 公開リポジトリを `C:\claude-voice` に配置してあり、本体は `C:\claude-voice`。以下、ここを `<tts>` と書く
- 詳しい人向けの手順書は `<tts>\voice_claude\Windows手順書.md`、仕組みは `<tts>\voice_claude\README.md`
- **VRAM が 4GB ほどの GPU (例: GTX 1650) で試す場合。** VRAM が 4GB しかないので、標準の声 calm (Linux での実測で、読み上げ 1.4〜2.0GB + 聞き取り 1.2GB) が載るか、速さが使える範囲かを確かめるのが大事な目的。
  calm は GPU が bf16 を使えないと fp32 になって約 6GB 使う。GTX 1650 は bf16 を本来は持たない。あふれると、Windows のドライバは本体のメモリへ逃がして (止まらずに) 大きく遅くなることがある。
  だめなときの代わりは `--low-vram` (読み上げは ami を CPU で、聞き取りだけ GPU)。**VRAM の数字と秒数は、必ず報告に書く**

## 1. 守ること (必ず)

1. **コードを直さない。** 失敗したら、出力と推測を報告に書いて次へ進む。直し方の案は書いてよい (「案」と明記)
2. **利用者に聞かずに入れない・消さない・設定を変えない。** 足りない道具は、`Windows手順書.md` の 1 章のコマンドを示して利用者に入れてもらう (利用者が「入れて」と言えば winget で入れてよい)。管理者の権限は使わない。Windows の設定 (Defender、実行ポリシー、レジストリ) は変えない
3. **外へ何も送らない。** 報告やログをどこかへ上げない。報告は利用者が持ち帰る
4. **報告に合い言葉を書かない。** `%LOCALAPPDATA%\claude-voice\` の `*.json` には `token` が入っている。中身を報告に貼らない。ログを貼るときは、ユーザー名の入ったパスを `%USERPROFILE%` などに置き換える
5. **見たものだけを書く。** 確かめていないことを「動いた」と書かない。人が耳や目で確かめることは、利用者に聞いて、その答えをそのまま書く
6. 長い処理 (`--setup` は 10〜20 分) は、始める前に利用者に一言知らせる
7. 一つ失敗しても止まらない。**前の結果に頼らない項目は続ける**。頼る項目は「飛ばした (〇〇が不合格のため)」と書く

## 2. やること

各項目の **id** を報告の見出しにそのまま使う。コマンドは PowerShell で、作業フォルダは `<tts>`。
出力は全部 `C:\claude-voice\report\<日時>\` に `A1.txt` のように保存し、報告にはその要点 (大事な行と最後の 20 行ほど) を貼る。

### A. Claude Code が自分でやる (利用者の操作は要らない)

| id | やること | 合格の目安 |
|---|---|---|
| A1 | 機体の情報: Windows の版 (`winver` 相当の `Get-ComputerInfo` の OsName / OsVersion)、CPU、RAM、`nvidia-smi` (GPU 名・ドライバ・VRAM)、各ドライブの空き | 記録できれば合格。ドライバ 572.61 未満なら注意として書く |
| A2 | 道具の版: `git --version`、`uv python list --only-installed --no-python-downloads`、`uv --version`、`ffplay -version` (1 行目)、`claude --version`、`codex --version` | 3.10 と 3.13 の Python (A8b のため 3.12 も)、uv、git、ffplay、claude がある。無いものは利用者に知らせて入れてもらうまで待つ |
| A3 | 置き場所: (py.exe は使わない。Python は `bin\voice-python.cmd` が uv で探す)  `<tts>` のパスが ASCII だけか。`<tts>\bin\claude-voice.cmd` があるか。`$env:Path` に `<tts>\bin` が入っているか | ASCII で、cmd がある (Path に無ければ注意として書き、以後は `bin\claude-voice.cmd` で呼ぶ) |
| A4 | 試験 7 本: `bin\voice-python.cmd voice_claude\test_<名前>.py` を `assets` `ipc` `launch` `runtimes` `vad` `voice_claude` `windows` の順に。それぞれの最後の行 (`OK` / `FAILED (...)`) と、落ちた試験の名前とエラーを記録 | 全部 OK (`skipped` はそのまま書く)。`test_codex` `test_ear` `test_indicator` は Linux 専用なので回さない |
| A5 | 入口の確認: `claude-voice --help` (日本語の説明と話すキーが出る)、`claude-voice --version` (Claude の版だけ出る)、`claude-voice --voices` (声の表)、`claude-voice --status` (この時点では環境とモデルは「無い」「足りない」でよい) | 4 つとも、エラーなく日本語で出る。音声も Claude も起動しない |
| A6 | 導入: 利用者に知らせてから `claude-voice --setup`。始める前と後のドライブの空き、かかった時間、出力の最後 40 行 | 終了コード 0。途中で止まったら、止まった行と、その前の 40 行 |
| A7 | `claude-voice --status` をもう一度 | calm と large-v3-turbo が「そろっている」、irodori と stt が「ある」 |
| A8 | 点検: `bin\voice-python.cmd voice_claude\selfcheck.py --voice calm`。画面の要約と、`selfcheck.json` の場所。不合格の項目は detail をそのまま | 全部合格 (終了コード 0) |
| A8b | 低 VRAM の形: 利用者に知らせてから `claude-voice --setup --low-vram` (ami 用の実行環境 約 6GB とモデル 約 1.7GB が増える。かかった時間を記録)。その後 `bin\voice-python.cmd voice_claude\selfcheck.py --low-vram` | 全部合格。S2 の 1 文の秒数を書く (CPU なので calm より遅いはず) |
| A9 | 耳で確かめる: 利用者に「今から 2 文を鳴らします。聞こえたか、文の通りか、途切れや雑音がないか教えてください」と言ってから `bin\voice-python.cmd voice_claude\selfcheck.py --voice calm --play`。A8b も合格していれば `--low-vram --play` も。利用者の答えをそのまま書く | 利用者が「聞こえた・文の通り」 |

### B. 利用者が操作して、Claude Code が聞いて記録する

`claude-voice` は Claude Code をもう一つ起動する道具なので、**利用者が別の PowerShell の窓で**動かす。
A8 (calm) が合格で 1 文が 5 秒以内なら `claude-voice`、そうでなければ `claude-voice --low-vram` で B を進める。どちらで進めたかを報告に書く。
B1 の間に、この窓で `nvidia-smi` を打って VRAM の使用量を記録する (B1 の結果に書く)。
Claude Code は、各項目の前に「何をして、何を見ればよいか」を利用者に短く伝え、終わったら結果を聞いて記録する。
利用者の言葉はそのまま「利用者:」として書く。

| id | 利用者にしてもらうこと | 利用者に聞くこと |
|---|---|---|
| B1 | 別の窓で `claude-voice` を起動する | Claude の画面が開いたか / 「音声の準備ができました。」と一度だけ聞こえたか / 黒い窓が増えなかったか / 画面に出た「話す・送る／取消のキー」は何か |
| B2 | 話すキー (Win+Z か Ctrl+Alt+Z) を押して「日本語と絵文字について教えて」と話し、もう一度押す | 一行の入力として届いたか / 文字は正しかったか / 録音中の印 (窓のタイトルの「● 録音中」) が出たか / 返事が読まれたか / 読まれたのは最初の段落だけか |
| B3 | もう一度話すキーを押して少し話し、取消キー (Win+X か Ctrl+Alt+X) を押す | 何も送られなかったか |
| B4 | 声の窓の Claude に「このフォルダのファイル一覧を見せて」など、許可の確認が出る頼みをする。確認の画面が出ている間に話すキーで何か話す | 入力されずに「確認待ち」と聞こえたか / 画面で答えた後、また声が届いたか |
| B5 | 30 秒以上話し続けてから送る | 録音中の印が最後まで消えなかったか / 全部文字になったか |
| B6 | 二つ目の窓でも `claude-voice` を起動し、一つ目を閉じる。最後に二つ目も閉じて、この窓で `claude-voice --status` | 一つ目を閉じても声が使えたか / 最後に `--status` が「停止中」になったか |
| B7 | `claude-voice --auto` で起動し、キーを押さずに話す。途中で取消キー、話すキー (止める/再開) も試す | 話し終えて約 1.2 秒で送られたか / 取消・止める・再開が効いたか |

B で何か起きたら、その場で次のログを `report\<日時>\logs\` にコピーする (中の `token` を含む行は消す):
`%LOCALAPPDATA%\claude-voice\clip_tts.log`、`mic_stt.log`、`claude-voice.log` (と `.log.1`)、`%TEMP%\irodori-server.log`。

### C. 最後に

1. `claude-voice --status` の結果を `C1.txt` に
2. 報告を `C:\claude-voice\report\<日時>\報告.md` に、`Windows検証_報告の書式.md` の形で書く
3. フォルダごと zip にして (`Compress-Archive`)、利用者に場所を伝える。**中に `token` が残っていないか、`Select-String -Pattern token` で確かめてから**


## 道具の導入後と試験の時間制限

作業フォルダは `<tts>`、この指示書と手順書は `<tts>\voice_claude` にあります。
道具を入れた後は Claude Code ごと開き直してください。開き直さない場合は、各コマンドの前に次を実行します。

```powershell
$env:Path = [Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')
```

A4 の各試験には次のように時間の上限を付けます。出力はファイルへ保存し、必要な部分だけ読みます。

```powershell
# unittest の結果は stderr にも出ます。終了コードと最後の行（OK / FAILED）の両方で判断します。
$p = Start-Process cmd.exe -ArgumentList '/c bin\voice-python.cmd voice_claude\test_launch.py' -PassThru -RedirectStandardOutput A4_launch.txt -RedirectStandardError A4_launch_error.txt
$null = $p.Handle
if (-not $p.WaitForExit(120000)) {
    taskkill /PID $p.Id /T /F
    throw '試験が120秒を超えました。子も終了させました。'
}
if ($p.ExitCode -ne 0) { throw '試験が失敗しました。記録を確認してください。' }
```
