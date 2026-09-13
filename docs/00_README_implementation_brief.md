# 手渡し0円パイプライン v1.0 — 実装指示書（Claude Code用マスター）

**リポジトリ名：** `handoff-pipeline`
**版：** v1.0（2026-07-06）
**発注者：** 山口偉大（Start-X LLC）
**実装担当：** Claude Code（Fable）
**注記：** 本ツールは自社SNSアカウント（Instagram / TikTok）向けの内製生産設備。運用開始の最終判断は Start-X OS の承認ゲートを経る。

---

## 1. これは何か（1段落）

自社SNSアカウント向けショート動画（9:16・15〜30秒・日産5〜10本）を、**限界費用0円**で量産するローカルパイプライン。生成AIの呼び出しをシステム内に持たず、企画・台本・画像は人間が既存サブスク（Claude / ChatGPT / Gemini）のUIに「手渡し」して受け取る。パイプラインの仕事は**受け取った素材の検証・編集・合成・コスト計上・Google Drive納品**の自動化である。人間が触るのは1日3タッチ（プロンプト貼付／素材投下／合否チェック）のみ。

## 2. 実装原則（違反禁止・全モジュール共通）

1. **サブスクUIの自動操作は実装しない。** ChatGPT / Gemini / Claude のWebUI・アプリをスクリプトで操作するコード（Playwright等でのUI自動化、非公式API）は書かない。規約違反リスクのため。人間の手渡しが前提。
2. **有料APIモジュールはデフォルトOFF。** Gemini画像API・fal.ai等の従量課金クライアントはアダプタとして実装してよいが、`config.yaml` で `enabled: false` を初期値とし、予算ガード（05参照）を通らない呼び出しは物理的に不可能にする。
3. **限界費用¥0がデフォルト動作。** 素材が足りない場合のフォールバックは「ライブラリ再利用 → Ken Burns静止画 → スキップ報告」。勝手に課金しない。
4. **AIGCラベル前提。** 全出力の `caption.txt` 冒頭に投稿時チェックリスト（AI生成ラベルON）を必ず含める。生成画像にはSynthID等の透かしが入り、プラットフォーム側で自動検知されるため、ラベルOFF投稿は事故になる。
5. **冪等性。** 同じ入力での再実行は既存成果物をスキップ（`--force` で上書き）。
6. **依存最小。** Python 3.11+ / ffmpeg / rclone / edge-tts を軸にし、重いフレームワークを持ち込まない。

## 3. ドキュメントマップ（この順で読む）

| # | ファイル | 内容 |
|---|---|---|
| 00 | 本書 | 目的・原則・実装順序・受け入れ基準 |
| 01 | `01_requirements.md` | 要件定義（機能要件FR / 非機能要件NFR / 制約） |
| 02 | `02_architecture.md` | システム設計（ディレクトリ・モジュール・データフロー・CLI・状態遷移） |
| 03 | `03_prompt_pack_v1.md` | プロンプトパック（3モデル対応。人間がUIに貼る側の資材） |
| 04 | `04_schemas_and_config.md` | plan.json スキーマ / config.yaml / unit_prices.yaml / 台帳定義 |
| 05 | `05_cost_and_budget.md` | コスト台帳・月間予算ガード・リアルタイム表示・フォールバック |
| 06 | `06_daily_runbook.md` | 日次3タッチの運用手順書（山口向け） |
| 図 | `system_design_diagram.png` | 全体構成の図解 |

## 4. 技術スタック（確定事項）

| 領域 | 採用 | 補足 |
|---|---|---|
| 言語 | Python 3.11+（venv or uv） | |
| 動画合成 | ffmpeg 直叩き（subprocess） | zoompan（Ken Burns）、concat、subtitles（libass）、amix |
| TTS | edge-tts（無料） | ja-JP-KeitaNeural 等。WordBoundary→SRT生成。VOICEVOXはアダプタ（任意実装） |
| 字幕 | SRT → ffmpeg subtitles force_style | 白文字・黒帯・簡素（Noto Sans CJK JP） |
| バリデーション | pydantic v2 | plan.json の厳格検証 |
| 設定 | PyYAML | |
| 監視 | watchdog（`hp watch` デーモン。ただし一発実行 `hp run` が主） | |
| Drive | rclone（`rclone copy`） | サービスアカウント実装より運用が軽い |
| CLI | argparse or typer + rich | |
| テスト | pytest + サンプル素材自動生成スクリプト | |

**設計判断の記録：** 当初 MoneyPrinterTurbo のフォークを検討したが、手渡し設計により「ストック素材取得」「パイプライン内LLM呼び出し」の2大機能が不要になった。残る工程（検証→TTS→字幕→モーション→合成→納品）は小規模な新規実装のほうがフォークより小さく保守しやすい。**MPTはアーキテクチャ参照のみとし、新規実装する。**

## 5. 実装フェーズ（この順で。各フェーズ末にe2e確認）

- **M1｜コア合成：** plan.json取込・検証 → 画像マッチング → 静止画+無音で9:16動画を出力できる
- **M2｜音声・字幕：** カット別TTS → 実尺でカット長決定 → SRT生成 → 字幕焼き込み
- **M3｜モーション：** Ken Burns（zoom/pan 4種）＋ フックI2V差し替え（`{video_id}_hook.mp4` があれば cut01 を置換）＋ BGMミックス
- **M4｜コスト・予算：** unit_prices.yaml / ledger.jsonl / cost.json / 月間予算ガード / フォールバック / `hp cost`
- **M5｜納品・運用：** caption.txt生成 → rclone Drive転送 → 管理台帳CSV追記 → `hp report`（日次HTMLレポート：1本ごとのコスト表示付き）
- **M6｜仕上げ：** watchモード、エラーリカバリ、README（セットアップ手順）、受け入れテスト一式

## 6. 受け入れ基準（全てYesで完了）

1. サンプル生成スクリプトで作った plan.json ＋ ダミー画像6枚から、**1コマンドで**字幕・ナレーション・BGM・Ken Burns付き 1080×1920 mp4 が出力される（Apple Silicon Macで1本5分以内）
2. `{video_id}_hook.mp4` を置くと cut01 が自動で実写クリップに差し替わる
3. 画像が1枚欠けている場合：ライブラリ→Ken Burns代替→それも不可なら**該当カットを報告してスキップ**し、課金は発生しない
4. `hp cost --month 2026-07` で月間合計・動画別コスト（¥0含む）が表示される。`monthly_budget_jpy` 超過時、有料アダプタ呼び出しが**拒否されログに理由が残る**
5. 出力一式（mp4 / caption.txt / cost.json）が Drive の `SNS量産/{YYYY-MM}/{video_id}/` に転送され、`ledger.csv` に1行追記される
6. 同一入力の再実行で二重生成・二重計上が起きない
7. `pytest` が全て通る／READMEの手順だけで新規Macにセットアップできる

## 7. Claude Code への最初の指示文（そのまま貼る用）

```
このリポジトリの docs/ にある 00〜06 のドキュメントに従って
「handoff-pipeline」を実装してください。
まず 00_README_implementation_brief.md と 02_architecture.md を読み、
M1から順に実装し、各フェーズ末に受け入れ基準の該当項目を自己検証して
結果を報告してください。実装原則（Section 2）は絶対条件です。
不明点は推測で進めず、仕様の欠落として一覧報告してください。
```
