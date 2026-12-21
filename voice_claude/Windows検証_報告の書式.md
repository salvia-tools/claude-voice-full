# 報告の書式 (Windows での claude-voice 検証)

`Windows検証_ClaudeCode向け.md` の結果をこの形で書く。見出しと表の列は変えない (ほかの報告と読み比べるため)。
書けないところは「不明」、やらなかったところは「未実施 (理由)」と書く。空欄にしない。

---

```markdown
# claude-voice Windows 検証の報告

- 日時: YYYY-MM-DD HH:MM〜HH:MM
- 実施: Claude Code <版> (<モデル名>) と利用者
- zip: 使った zip の名前 (展開先 C:\claude-voice)

## 1. まとめ

| id | 項目 | 結果 | かかった時間 | 一言 |
|---|---|---|---|---|
| A1 | 機体の情報 | 合格 / 不合格 / 飛ばした / 未実施 | 秒 | |
| A2 | 道具の版 | | | |
| A3 | 置き場所 | | | |
| A4 | 試験 7 本 | | | 例: 7 本中 6 本 OK、windows で 2 件失敗 |
| A5 | 入口の確認 | | | |
| A6 | --setup | | | 例: 12 分、空きが 15.2GB 減った |
| A7 | --status | | | |
| A8 | 点検 | | | |
| A8b | 点検 (--low-vram) | | | |
| A9 | 耳で確かめる | | | |
| B1 | 起動 | | | |
| B2 | 話して送る | | | |
| B3 | 取消 | | | |
| B4 | 確認待ちの守り | | | |
| B5 | 30 秒以上の録音 | | | |
| B6 | 二つの窓 | | | |
| B7 | --auto | | | |

**いちばん大事な問題 (3 つまで):**
1. 
2. 
3. 

## 2. 機体

| 項目 | 値 |
|---|---|
| Windows | 例: Windows 11 Pro 24H2 (10.0.26100) |
| CPU / RAM | |
| GPU / VRAM / ドライバ | |
| 空き (C: ほか) | 検証前 / 検証後 |
| Python | uv python list --only-installed の結果 |
| uv / git / ffplay / claude / codex | 版 |
| 置き場所 | tts: / envs: / models: (ユーザー名は %USERPROFILE% に) |
| VRAM の使い方 | calm の係を起動した後 / 聞き取りも載った後 (nvidia-smi の値)。bf16 の判定 (selfcheck の gpu_bf16) |
| B を進めた形 | claude-voice / claude-voice --low-vram |

## 3. 項目ごとの結果

### A1 機体の情報
- コマンド:
- 結果:
- 出力の要点:
  ```
  (大事な行と最後の 20 行ほど)
  ```
- 気づいたこと:

(A2〜A9、B1〜B7 も同じ形。B は「利用者:」で利用者の言葉をそのまま書く)

### A4 試験 7 本
| 試験 | 結果 | 落ちた試験とエラーの 1 行目 |
|---|---|---|
| test_assets | OK / FAILED (failures=?, errors=?) / skipped=? | |
| test_ipc | | |
| test_launch | | |
| test_runtimes | | |
| test_vad | | |
| test_voice_claude | | |
| test_windows | | |

### A8 点検 (selfcheck)
| id | 結果 | 秒 | detail |
|---|---|---|---|
| E1〜E5, S1〜S3, T1, T2 | | | selfcheck.json からそのまま |

## 4. 問題の一覧

問題ごとに 1 つずつ。推測は「推測:」と書いて事実と分ける。

### 問題 1: (短い題)
- 起きた項目: (id)
- 症状: (見えたこと・聞こえたこと)
- 再現の手順: 1. … 2. …
- 出たエラー / ログの該当行:
  ```
  ```
- 推測:
- 直し方の案 (あれば):

## 5. 利用者の感想

(声の自然さ、速さ、使い勝手。利用者の言葉そのままで)

## 6. 添付

`report\<日時>\` に入れたファイルの一覧 (A1.txt …、logs\…、selfcheck.json、*.wav)。
token を含む行が無いことを確かめた: はい / いいえ
```
