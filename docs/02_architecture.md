# 02｜システム設計書 — 手渡し0円パイプライン v1.0

## 1. 全体像

```
[人間・タッチ1]                      [人間・タッチ2]                [人間・タッチ3]
プロンプトパックを                    画像/フックmp4を               合否チェック→投稿
任意モデルUIに貼付                    inboxに投下                    （AIGCラベルON）
   │                                    │                             ▲
   ▼                                    ▼                             │
┌─────────────┐   ┌──────────────────────────────────────────┐  ┌─────────┐
│ サブスクUI生成 │   │ handoff-pipeline（ローカル・自動処理）           │  │ Google  │
│ ・台本JSON    │──▶│ ingest→match→tts→subs→motion→assemble     │─▶│ Drive   │
│ ・画像        │   │ →cost→deliver                              │  │ +台帳    │
│ ・フックI2V   │   └──────────────────────────────────────────┘  └─────────┘
└─────────────┘
```

## 2. ディレクトリ構造

```
handoff-pipeline/
├── docs/                       # 本ドキュメント一式
├── src/hp/
│   ├── __main__.py             # CLIエントリ（hp）
│   ├── config.py               # config.yaml ローダ（pydantic Settings）
│   ├── models.py               # Plan/Cut/Cost 等のpydanticモデル（04準拠）
│   ├── ingest.py               # plan検証・video_id採番・status初期化
│   ├── match.py                # 画像↔カット対応付け・ライブラリ引き当て
│   ├── tts/
│   │   ├── base.py             # TTSAdapter抽象（synthesize(text)->(wav,timings)）
│   │   ├── edge.py             # edge-tts実装（WordBoundary取得）
│   │   └── voicevox.py         # 任意実装
│   ├── subs.py                 # timings→SRT生成・スタイル定義
│   ├── motion.py               # Ken Burns（zoompan式生成）・hook差し替え
│   ├── assemble.py             # ffmpegコマンド組み立て・実行（concat/amix/subtitles）
│   ├── costs.py                # 台帳・予算ガード（05準拠）
│   ├── deliver.py              # caption.txt・rclone転送・ledger.csv追記
│   ├── report.py               # 日次HTMLレポート
│   ├── library.py              # 素材ライブラリ登録・検索
│   ├── paid/                   # 有料アダプタ（デフォルト無効）
│   │   ├── gemini_image.py     # スタブ：予算ガード必須通過
│   │   └── fal_i2v.py          # スタブ：同上
│   └── util.py                 # ログ・subprocess・ファイル操作
├── inbox/
│   ├── plans/                  # {video_id}.json を人間が保存
│   └── images/{video_id}/      # cut01.png..cutNN.png / {video_id}_hook.mp4
├── assets/
│   ├── bgm/                    # BGM（mp3/wav）
│   ├── fonts/                  # Noto Sans CJK JP 等
│   └── library/                # 再利用画像 + library_index.csv
├── work/{video_id}/            # 中間生成物（tts/*.mp3, srt, cut clips）
├── outbox/{YYYYMMDD}/{video_id}/  # final.mp4 / caption.txt / cost.json
├── data/
│   ├── ledger.jsonl            # 生成イベント台帳（機械用）
│   ├── ledger.csv              # 管理台帳（人間用・Drive同期対象）
│   └── status/{video_id}.json  # 状態管理
├── logs/
├── config.yaml
├── unit_prices.yaml
└── tests/                      # pytest + サンプル素材生成（make_samples.py）
```

## 3. 命名規約

- **video_id：** `YYYYMMDD_{seq2桁}_{slug}`（例 `20260707_03_shikumi-ka`）。slugは半角英数ハイフンのみ
- **カット画像：** `cut01.png`〜`cut99.png`（jpg/webp可）。規約外ファイル名の場合は更新日時昇順で連番割当し、警告を出す
- **フック実写：** `{video_id}_hook.mp4`（存在すれば cut01 映像を置換）
- **BGM指定：** plan の `bgm` にファイル名。`auto` なら assets/bgm からランダム

## 4. 状態遷移（status/{video_id}.json）

```
PLANNED → ASSETS_READY → RENDERED → DELIVERED
                 │             │
                 └── FAILED ◀──┘   （failed_reason / failed_step を記録）
```

- `hp run` は DELIVERED をスキップ（`--force` で再実行）
- FAILED は原因解消後の再実行で該当工程から再開（中間物は work/ に保持）

## 5. 処理フロー（1本あたり）

1. **ingest：** plan.json をpydantic検証 → status=PLANNED
2. **match：** images/ を走査しカット対応付け。`LIB` はライブラリ検索（tags部分一致→最新優先）。欠落は方針決定（skip/代替）→ ASSETS_READY
3. **tts：** カットごとに `line` を合成 → `work/{id}/tts/cutNN.mp3` ＋ word timings。カット長 = 音声実尺 + pad_before/after（config、既定0.25s/0.35s）
4. **subs：** timings から SRT（カット内2行以内・全角13字/行目安で分割）
5. **motion：** 画像→ Ken Burns クリップ（zoompan、カット長ぶん、1080×1920）。hook.mp4 があれば cut01 はクロップ・トリムで生成
6. **assemble：** concat → ナレーション連結音声 + BGM（音量 `bgm_gain_db` 既定 -18dB・末尾1.2sフェード）を amix → subtitles焼き込み → final.mp4
7. **cost：** 使用素材のイベントを ledger.jsonl へ（手渡し=unit `handoff` ¥0）。cost.json 出力
8. **deliver：** caption.txt 生成 → rclone copy → ledger.csv 追記 → DELIVERED

## 6. ffmpeg 実装指針

- **Ken Burns：** `zoompan` を静止画入力に適用。例（zoom_in・d=カット長×fps）：
  `zoompan=z='min(zoom+0.0012,1.18)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1080x1920:fps=30`
  pan系は x/y を時間関数で移動。入力画像は事前に 1350×2400 程度へ `scale`+`crop`（余白確保）
- **字幕：** `subtitles=work/{id}/subs.srt:force_style='FontName=Noto Sans CJK JP,FontSize=15,PrimaryColour=&H00FFFFFF,BorderStyle=4,BackColour=&H66000000,Outline=0,Shadow=0,MarginV=64,Alignment=2'`（白文字・半透明黒帯・下部中央。数値はconfigから注入）
- **音声：** ナレーションは `concat` demuxer、BGMは `aloop`+`atrim` で尺合わせ → `amix=inputs=2:duration=first`、`afade=t=out`
- **エンコード：** `-c:v libx264 -preset medium -crf 20 -pix_fmt yuv420p -c:a aac -b:a 192k -movflags +faststart`

## 7. CLI 仕様

| コマンド | 動作 |
|---|---|
| `hp validate [--date]` | inboxのplan検証と素材充足チェックのみ（変更なし） |
| `hp run [--date YYYYMMDD] [--video ID] [--force]` | 当日（既定）分を一括処理 |
| `hp watch` | inbox監視デーモン（plan+素材が揃った動画から順次処理） |
| `hp cost [--month YYYY-MM] [--today]` | 予算残・合計・動画別コスト表示 |
| `hp report [--date]` | 日次HTMLレポート生成（outbox直下） |
| `hp libadd <path> --tags "背景,オープニング,dark"` | ライブラリ登録 |

## 8. エラー処理・ログ

- 動画単位で try/except 隔離。バッチは継続し、レポートに失敗一覧
- ffmpeg失敗時は実行コマンド全文と stderr 末尾50行をログへ
- rclone失敗はリトライ3回（指数バックオフ）→ FAILED(deliver)。ローカル成果物は保持

## 9. 将来拡張のための接合点（実装は不要、構造だけ確保）

- `paid/` アダプタ：`ImageProvider` / `I2VProvider` インターフェース経由で match/motion から呼べる形にしておく（切替条件成立時に enabled:true にするだけで移行完了）
- `deliver` に投稿スケジューラ（Postiz等）用のフック関数を1つ用意（no-op）
