# 04｜データスキーマ・設定ファイル定義 — 手渡し0円パイプライン v1.0

## 1. plan.json（JSON Schema 準拠仕様）

pydanticモデルとして実装する。検証NG時はフィールドパス付きでエラー報告（FR-01）。

| フィールド | 型 | 制約 |
|---|---|---|
| schema_version | str | "1.0" 固定。将来の互換判定に使用 |
| video_id | str | `^\d{8}_\d{2}_[a-z0-9-]{1,24}$` |
| title | str | 1〜20文字 |
| hero | bool | true=ヒーロー枠（フックI2V対象） |
| hook_text | str | 1〜15文字 |
| cuts | list[Cut] | 3〜12要素。cut_no は1始まり連番 |
| bgm | str | `auto` またはassets/bgm内のファイル名 |
| caption.ig | str | 1〜300文字 |
| caption.tiktok | str | 1〜150文字 |

**Cut：**

| フィールド | 型 | 制約 |
|---|---|---|
| cut_no | int | 1〜12 |
| line | str | 1〜45文字（TTS対象） |
| subtitle | str | 1〜26文字（未指定なら line を自動短縮） |
| image_source | enum | `GEMINI` / `GPT` / `LIB` / `HOOK_I2V`（HOOK_I2Vは hero=true かつ cut_no=1 のみ許可） |
| image_prompt | str | GEMINI/GPT/HOOK_I2V時は必須 |
| lib_query | str | LIB時は必須（スペース区切りタグ） |
| motion | enum | `zoom_in` / `zoom_out` / `pan_lr` / `pan_rl` / `auto`（autoは4種ローテーション） |

## 2. config.yaml（完全サンプル・初期値）

```yaml
project:
  timezone: "Asia/Tokyo"
  usd_jpy: 150            # コスト換算レート（月初に手動更新）

paths:
  inbox_plans: "inbox/plans"
  inbox_images: "inbox/images"
  assets_bgm: "assets/bgm"
  assets_fonts: "assets/fonts"
  library: "assets/library"
  work: "work"
  outbox: "outbox"
  data: "data"
  logs: "logs"

video:
  width: 1080
  height: 1920
  fps: 30
  crf: 20
  pad_before_sec: 0.25    # カット頭の無音余白
  pad_after_sec: 0.35     # カット末の無音余白
  kenburns_zoom_max: 1.18
  source_image_min_px: 1080   # 短辺がこれ未満なら警告

tts:
  engine: "edge"               # edge | voicevox
  edge_voice: "ja-JP-KeitaNeural"
  rate: "+4%"                  # わずかに速め
  voicevox_url: "http://127.0.0.1:50021"
  voicevox_speaker: 13

subtitle:
  font_name: "Noto Sans CJK JP"
  font_size: 15                # ASS単位。実機確認で調整
  primary_colour: "&H00FFFFFF" # 白
  back_colour: "&H66000000"    # 半透明黒帯
  border_style: 4              # 背景ボックス
  margin_v: 64
  max_chars_per_line: 13
  max_lines: 2

audio:
  bgm_gain_db: -18
  bgm_fadeout_sec: 1.2
  narration_gain_db: 0

budget:
  monthly_budget_jpy: 5000     # 有料アダプタ用の上限。0円運用なら消費されない
  block_when_exceeded: true
  show_subscription_amortization: false   # trueで按分列を表示
  subscription_monthly_jpy: 0             # 按分計算に使う既存サブスク合計（任意）

paid_adapters:
  gemini_image:
    enabled: false             # ← 原則falseのまま。切替条件成立時のみtrue
    model: "gemini-3.1-flash-lite-image"
  fal_i2v:
    enabled: false
    model: "hailuo-2.3-fast"

deliver:
  rclone_remote: "gdrive:SNS量産"
  ledger_csv: "data/ledger.csv"
  copy_caption: true

report:
  open_after_run: false
```

## 3. unit_prices.yaml（単価表・2026-07時点／**四半期ごとに要更新**）

```yaml
# 通貨: USD（cost計算時に config.project.usd_jpy で円換算）
# 手渡し素材は unit "handoff" として0円計上する
handoff:
  image: 0.0
  i2v_clip: 0.0
  script: 0.0

gemini_image:
  nano_banana_2_lite: 0.034        # 1K/枚
  nano_banana_2_lite_batch: 0.017  # Batch API 50%
  nano_banana_2_1k: 0.067
  nano_banana_pro_1k2k: 0.134

openai_image:
  gpt_image_medium_1024: 0.04      # 目安。APIを有効化する時点で要確認

i2v:
  veo31_fast_per_sec: 0.15
  hailuo_23_fast_per_clip: 0.28
  kling_25_turbo_per_sec: 0.07
```

## 4. ledger.jsonl（生成イベント台帳・1行1イベント）

```json
{"ts":"2026-07-07T06:12:44+09:00","video_id":"20260707_01_shikumi-ka",
 "event":"asset","unit":"handoff.image","qty":4,"usd":0.0,"jpy":0,
 "provider":"manual","note":"cut02-05"}
```

`event` 種別：`asset`（素材計上）/ `render`（レンダ完了・qty=1）/ `paid_blocked`（予算ガード拒否）/ `deliver`。

## 5. cost.json（動画別・outboxに同梱）

```json
{
  "video_id": "20260707_01_shikumi-ka",
  "marginal_cost_jpy": 0,
  "breakdown": [
    {"unit": "handoff.image", "qty": 4, "jpy": 0},
    {"unit": "handoff.i2v_clip", "qty": 0, "jpy": 0}
  ],
  "amortized_jpy": null,
  "budget_remaining_jpy": 5000
}
```

## 6. ledger.csv（管理台帳・人間用／Drive同期対象）

列定義（ヘッダ固定）：

```
date, video_id, title, hero, cuts, new_images, lib_images, hook_used,
marginal_cost_jpy, status, drive_path, aigc_label_checked, posted_ig, posted_tt, note
```

- `aigc_label_checked / posted_ig / posted_tt` はパイプラインが空欄で出力し、人間がタッチ3で記入
- 文字コード UTF-8（BOM付き）。Excel/スプレッドシート双方で開けること

## 7. library_index.csv（素材ライブラリ索引）

```
lib_id, filename, tags, added_date, used_count, last_used
LIB0001, opening_dark_01.png, "dark オープニング 抽象", 2026-07-07, 3, 2026-07-09
```

- `hp libadd` で追記。`match` は tags の全語部分一致→used_count昇順→最新追加優先で1件選択し、used_count/last_used を更新
- 検索0件時：該当カットは「新規生成が必要」として report に画像プロンプト付きで列挙（翌日のタッチ1で回収）
