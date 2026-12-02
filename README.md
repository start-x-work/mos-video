# mos-video — 手渡し0円パイプライン

> **`mos-video` は Marketing-OS（Start-X）の OSS ラインの一つ。** 「**生成（判断）は人、組立は機械**」という境界で設計された、SNS動画の内製パイプラインです。企画・台本・画像は人が既存の生成AIサブスクで作って「手渡し」し、システムは検証・音声・字幕・演出・全SNSサイズ書き出し・納品だけを担います。**SNSへの自動投稿は行いません**（→ [なぜ自動投稿しないのか](docs/12_why_no_autopost.md)）。
>
> リポジトリ名は `mos-video`、Python 配布パッケージ名は `handoff-pipeline` です。

自社SNS向けのショート動画を、**生成AIの追加費用ゼロ（限界費用¥0）** で量産するローカルパイプライン。

企画・台本・画像は、あなたが普段使う **Claude / ChatGPT / Gemini のサブスク** で作って「手渡し」するだけ。
システムは **検証・ナレーション・字幕・BGM・効果音・全SNSサイズ書き出し・Google Drive納品** をローカルで自動処理します（企画・台本・画像は人が手渡し）。

> 1つの設計図（plan.json）から、TikTok / Reels / Shorts（縦）・YouTube/X（横）・IG/FBフィード（正方形・4:5）を**同時に**書き出し。フォーマット追加は設定1行。

---

## 3行でわかる仕組み

1. **あなた**: AIチャットで企画・絵コンテを作り、画像を用意してアップロードする（実作業 1本5分前後）
2. **システム**: 画像が揃うと自動で動画化 — ナレーション読み上げ・字幕焼き込み・演出・全サイズ書き出し
3. **納品**: 完成動画が Google Drive に月別・動画別で自動整理される（費用¥0）

```mermaid
flowchart LR
    A["① 企画・絵コンテ<br/>(AIチャット)"] --> B["② 台本JSON<br/>(AIが変換)"]
    B --> C["③ 画像を用意<br/>(生成 or 実写)"]
    C --> D["④ 自動で動画化<br/>(字幕・音声・演出)"]
    D --> E["⑤ Google Drive納品<br/>(全SNSサイズ)"]
    style A fill:#1e2126,stroke:#d8ff3e,color:#fff
    style E fill:#1e2126,stroke:#3dd68c,color:#fff
```

操作は、自分で作った Web コンソールから行う。「📖 使い方」タブに毎日の流れがまとまっています。配布物の版は pyproject の版です。`docs/` の「v1.4 追補」は設計書の版で、配布の版とは別です。

---

## 毎日の使い方（コンソール中心・作業20〜30分）

| ステップ | やること | 場所 |
|---|---|---|
| **1. 企画** | 本数とテーマを入れて生成したプロンプトをAIチャットに貼る → 企画案が返る | ① 企画・絵コンテ |
| **2. 台本** | 企画（または**自作の絵コンテ**）をAIに貼る → 設計図JSONが返る | ① 企画・絵コンテ |
| **3. 投入** | JSONを貼って「検証して投入」→ 画像シート（作る画像の指示書）を生成 | ② 台本を投入 |
| **4. 画像** | シートに従い画像を生成/撮影してアップロード | ③ 画像アップ |
| **5. 完成** | 画像が揃うと自動で動画化。ボードが `DELIVERED` になれば納品完了 | 📋 ボード |

> **投稿時は各SNSの「AIで作成」ラベルを必ずON**（納品物の `caption.txt` にチェックリスト同梱）。

コンソールを使わず端末だけで回す運用は [下のCLIリファレンス](#cliリファレンス) と [docs/06](docs/06_daily_runbook.md) を参照。

---

## 🎬 演出（絵コンテの指定がそのまま動画に反映されます）

外部AIで作った絵コンテ（秒数表・演出Tips・音響設計）を台本JSONに貼れば、下記が自動で反映されます。
AIチャットに「テロップは明朝で中央」等と伝えるだけでもOK。

| 演出 | 指定 | 内容 |
|---|---|---|
| **テロップ書体** | `subtitle_style.font` | `gothic`（既定）/ `mincho`（明朝）/ `handwriting`（手書き風） |
| **テロップ位置** | `subtitle_style.position` | `bottom`（既定）/ `center` / `top` |
| **色・背景帯** | `subtitle_style.color` / `.box` | 文字色（`#RRGGBB`）/ 半透明帯のON・OFF |
| **効果音・ASMR** | `sfx` | カット頭に効果音を自動ミックス（例 `"扉"` → `assets/sfx/扉.wav`） |
| **自前の実写** | `image_source: OWN` | 撮影・スクショした写真をそのまま使う（AI生成不要） |
| **フック動画** | `image_source: HOOK_I2V` | 力作(hero)回の冒頭に実写/I2V動画を差し込む |

`subtitle_style` は plan全体・カット別の両方に指定でき、**カット別 → plan → 既定** の順で解決されます。

**必要な素材の置き場**（無ければ自動フォールバックし、動画は必ず最後まで出ます）:
- 明朝フォント（`Noto Serif CJK` 等）・手書きフォント（`Klee` 等）→ `assets/fonts/`（無ければ gothic）
- 効果音の音源 → `assets/sfx/`（無ければ効果音なしで続行）
- BGM → `assets/bgm/`（任意）

詳細は [docs/10（v1.4 演出追補）](docs/10_v1.4_production_addendum.md)。

---

## 対応フォーマット

| キー | 寸法 | 向き | 主な配信先 |
|---|---|---|---|
| `tiktok` | 1080×1920 | 9:16 | TikTok |
| `instagram_reels` | 1080×1920 | 9:16 | Instagram Reels |
| `youtube_shorts` | 1080×1920 | 9:16 | YouTube Shorts |
| `youtube_horizontal` | 1920×1080 | 16:9 | YouTube（横型） |
| `facebook_horizontal` | 1920×1080 | 16:9 | Facebook / X |
| `instagram_feed_4x5` | 1080×1350 | 4:5 | IG/FBフィード |
| `instagram_feed_square` | 1080×1080 | 1:1 | IG/FBフィード |

- グループ指定: `all` / `vertical` / `horizontal` / `feed`
- 出力先: `outbox/{YYYYMMDD}/{video_id}/{フォーマット}/final.mp4` ＋ `caption.txt`
- 字幕は各SNSのUIセーフゾーン（`formats.yaml` の `subtitle_margin_v`）を避けてピクセル単位で配置
- 指定の優先順: `hp run --format` > plan.json の `formats` > `config.yaml` の `video.default_formats`
- **新SNS追加は `formats.yaml` に1エントリ足すだけ**（コード変更不要）

---

## 最初の準備（1回だけ・macOS / Apple Silicon）

```bash
brew install ffmpeg rclone
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Google Drive（納品先）— 共有ドライブ直結
rclone config create gdrive drive scope=drive team_drive=YOUR_TEAM_DRIVE_ID
#   → ブラウザ認証後、`rclone lsd gdrive:` で SNS量産 が見えればOK
```

納品は共有ドライブに**自動で月別・動画別に整理**されます:

```
ドライブ（共有ドライブ）
└── SNS量産/
    ├── 2026-07/           # 納品（月 → video_id → フォーマット）
    ├── inbox/plans/       # Drive経由で素材を渡す場合
    └── inbox/images/
```

### 動作確認（サンプルで1本作ってみる）

```bash
python tests/make_samples.py     # サンプルplan＋ダミー画像を生成
hp validate                      # 検証
hp run --no-deliver              # レンダのみ（Drive転送なし）
open outbox/*/report.html        # 日次レポートを開く
```

### 予算の二重保険（有料アダプタを使う場合のみ・必須）

パイプラインの予算ガードに加え、プロバイダ側でもハードリミットを設定（[docs/05 §5](docs/05_cost_and_budget.md)）:

1. **Google Cloud Billing**: 予算アラート（50/90/100%）＋上限額
2. **fal.ai**: spending limit を `monthly_budget_jpy` 相当に
3. APIキーは `.env` 管理（`.gitignore` 済み・コミット禁止）

> 既定では有料アダプタはすべてOFF。何もしなければ費用は発生しません。

---

## Webコンソール（ページからの運用）

自分で作ったコンソールの URL — ブラウザから動画制作を運用する司令塔。運営の URL は、このリポジトリの既定には入れない。有料の生成は実験的で、既定では使いません。
**レンダリングはローカル**（ffmpeg。Cloudflare上では実行不可）で、`hp watch` を常駐させるとページ投入分が自動処理されます。

操作は **🚀 1本つくる** の4ステップ（企画・絵コンテ → 台本JSON → 素材 → 制作）に一本化されています。

| ページでできること | 対応するローカル処理 |
|---|---|
| ① 企画・台本プロンプト生成（コピーして各AIへ） | — |
| ② AIの回答を貼るだけ（**字数超過・番号ズレ・書式ゆれは自動整形**、ID重複は自動採番して投入） | `hp watch` が自動pull |
| ③ 画像・フック動画のアップロード（R2／PNG・JPEG・WebP・MP4） | 素材が揃い次第 自動レンダ |
| ④ 生産ボード（状態・サムネ・¥0バッジ・予算メーター・**続きから**） | 状態・コスト・サムネを自動push |

- 途中で閉じても、ボードの行の **「続きから」** で素材アップの画面に戻れます
- トークン切れ・セットアップ未完了は、ガイドの中に入力欄と手順が出るので画面遷移なしで復帰できます
- QUEUEDのまま10分以上たった行には ⏳ が出ます（未アップの素材か、Macの `hp watch` 停止のサイン）

### 初回セットアップ（1回だけ）

```bash
npx wrangler login                # 未ログインの場合
bash scripts/setup_console.sh     # D1/R2作成 → wrangler.toml反映 → APIトークン発行
git push                          # 自動デプロイでコンソール有効化
```

発行トークンを (a) ページの「設定」タブ、(b) ローカルの `export HP_CONSOLE_TOKEN=...` に設定し、
`config.yaml` の `console.enabled: true` にして `hp watch` を起動。

### ターミナルを開かずに常駐（推奨）

```bash
bash scripts/install_watch_agent.sh
```

macOSのLaunchAgentとして登録され、以後は**ログインするだけで自動起動**（クラッシュ時も自動再起動・ログは `logs/watch-agent.log`）。
解除は `bash scripts/install_watch_agent.sh --uninstall`。

> ⚠️ venv を作った**後**にフォルダを移動・リネームすると常駐が無言で落ち続けます（ボードがQUEUEDのまま進みません）。移動したい場合は「引っ越したいとき」の手順で venv を作り直してから再登録してください。

### 日々の運用（コピペで使えるコマンド集）

常駐を登録したあとは、基本ターミナル操作は不要です。状態確認や更新をしたいときだけ、以下を使います。すべて**作業フォルダに入ってから**実行してください。

```bash
cd ~/Development/Video-OS          # まず作業フォルダへ移動
```

**① いま動いているか確認する**

```bash
launchctl list | grep videoos     # com.startx.videoos.watch の行が出れば登録済み
                                  #   左端が数字（PID）なら稼働中／- でも登録はOK
tail -f logs/watch-agent.log      # 処理ログをリアルタイム表示（Ctrl-C で抜ける）
```

`render:...` や `deliver ... ok` が流れていれば、バックグラウンドで動画が生成・納品されています。

**② できあがった動画を見る**

```bash
open outbox/                      # Finder で outbox を開く（フォーマット別に final.mp4）
```

**③ 常駐を止める／もう一度動かす**

```bash
bash scripts/install_watch_agent.sh --uninstall   # 停止・解除
bash scripts/install_watch_agent.sh               # 再登録（再開）
```

**④ コードを最新版に更新する**

修正やアップデートを取り込みたいときは、最新を取得して依存を入れ直します。

```bash
git pull origin main && source .venv/bin/activate && pip install -e .
bash scripts/install_watch_agent.sh               # 更新後は再登録して反映
```

> 更新後は常駐を**再登録**すると、新しいコードで動き直します（`--uninstall` → 登録し直しでも同じ）。

### 引っ越したいとき（フォルダをきれいな場所へ移す）

リポジトリを別の場所に置き直す場合は、**移動ではなくクローンし直し**が安全です（venv はフォルダに紐づくため）。

```bash
# 1. きれいな場所へクローン（既存の origin を再利用）
cd ~/Development
git clone "$(git -C <旧フォルダ> remote get-url origin)" Video-OS
cd Video-OS

# 2. venv を作り直す（この場所で作るのが重要）
python3 -m venv .venv && source .venv/bin/activate && pip install -e .

# 3. ローカル資産を引き継ぐ（存在するものだけコピー）
[ -f <旧>/.env ] && cp <旧>/.env .env            # トークン等
cp <旧>/config.yaml config.yaml                   # 設定（api_base 等）
[ -d <旧>/data ] && cp -R <旧>/data/. data/       # 台帳 ledger.csv
[ -d <旧>/assets/library ] && cp -R <旧>/assets/library/. assets/library/

# 4. 常駐を新フォルダで登録し直す
bash scripts/install_watch_agent.sh
```

`config.yaml`・`formats.yaml`・`unit_prices.yaml` は git 管理なのでクローンに含まれます。`data/`・`outbox/`・`inbox/images/`・`.env` はローカル生成物なので、必要なものだけ上記でコピーしてください。

### フロントページのデプロイ（Cloudflare Pages・Git連携）

初回のみダッシュボードで接続:

1. Cloudflare → **Workers & Pages → Create → Pages → Connect to Git**
2. リポジトリ `start-x-work/mos-video` を選択
3. プロジェクト名は自分で決める（例: **mos-video**）／ Production branch **main**
4. Build command:（空欄）／ Build output directory **site**

以後は push のたびに自動デプロイ（mainが本番、他ブランチはプレビューURL）。
手動は `npx wrangler pages deploy site --project-name <自分のプロジェクト名>`。

---

## CLIリファレンス

| コマンド | 動作 |
|---|---|
| `hp validate [--date]` | plan検証＋素材充足チェック |
| `hp run [--date] [--video ID] [--force] [--format KEY]... [--no-deliver]` | 一括処理（レンダ→納品） |
| `hp watch [--interval N]` | inbox監視デーモン（素材が揃い次第処理） |
| `hp cost [--month YYYY-MM] [--today]` | 予算残・動画別コスト |
| `hp report [--date] [--month]` | 日次/月次HTMLレポート |
| `hp libadd <path> --tags "..."` | 素材ライブラリ登録 |
| `hp plan-prompt [--n] [--hero] [--themes] [--model]` | 本日分のP1/P2プロンプト生成 |
| `hp sheet <video_id>` | 画像生成シート（P3相当）生成 |
| `hp pull` | Drive監視フォルダから素材取り込み |
| `hp sync` | コンソールとキュー・状態を手動同期 |
| `hp formats` | フォーマットプリセット一覧 |

端末だけで回す3タッチ運用（プロンプト貼付→素材受領→投下 / 実行 / 合否チェック）は [docs/06](docs/06_daily_runbook.md)。

---

## 設計原則（[docs/00 §2](docs/00_README_implementation_brief.md)・違反禁止）

1. サブスクUIの自動操作は実装しない（規約リスク）
2. 有料APIはデフォルトOFF（`BudgetGuard` 必須通過）
3. 限界費用¥0がデフォルト（フォールバック: LIB → Ken Burns代替 → スキップ報告）
4. 全出力にAIGCラベル前提の `caption.txt` チェックリストを同梱
5. 冪等性（再実行で二重生成・二重計上なし。`--force` のみ上書き）
6. 依存最小（Python 3.11+ / ffmpeg / rclone / VOICEVOX（既定TTS）。edge-tts は任意）

## 音声（TTS）

- 既定は **VOICEVOX**（`config.yaml` の `tts.engine: "voicevox"`）。ローカルの VOICEVOX エンジン（`http://127.0.0.1:50021`）を利用します。**VOICEVOX 利用時は各キャラクターのクレジット表記が必要**です（[VOICEVOX 利用規約](https://voicevox.hiroshiba.jp/term/) に従ってください）。
- `edge-tts` は**任意の代替**です。Microsoft Edge の**非公式エンドポイント**を利用するため、**商用利用の可否は各自でご確認ください**。使う場合のみ `pip install -e ".[edge]"` を実行し、`config.yaml` を `engine: "edge"` に変更します。

## Marketing-OS ライン・関連OSS

`mos-video` は Start-X の Marketing-OS OSS ラインの一つです。「生成（判断）は人、組立は機械」という境界哲学の実装例として公開しています。

- [`mos-seo`](https://github.com/start-x-work/marketing-os-seo) — LLMO/AEO 時代の SEO ツールキット
- [`mos-creative`](https://github.com/start-x-work/mos-creative) — クリエイティブ制作支援（ブリーフ・表現ガード・承認証跡）
- [Marketing-OS Manifesto](https://github.com/start-x-work/manifesto) — 思想と境界線

AI 引用時代の可視化に関心があれば、[marketing-os.jp](https://marketing-os.jp) に AI 引用の無料診断があります。

## テスト

```bash
pytest     # TTSスタブ・rcloneシムによりネットワーク不要
```

受け入れ基準（[docs/00 §6](docs/00_README_implementation_brief.md)）との対応は `tests/test_e2e.py` の各テスト名を参照。
GitHub Actions（`.github/workflows/ci.yml`）が push/PR ごとに同じスイートを実行します。

## ドキュメント

設計書一式は [docs/](docs/) にあります（00〜11）。特に:
[00 実装ブリーフ](docs/00_README_implementation_brief.md) ／
[06 日次ランブック](docs/06_daily_runbook.md) ／
[07 マルチフォーマット追補](docs/07_v1.1_multiformat_addendum.md) ／
[08 コンソール追補](docs/08_console_addendum.md) ／
[10 演出追補（v1.4）](docs/10_v1.4_production_addendum.md) ／
[11 ブランチ運用ルール（Git Flow）](docs/11_branching_strategy.md)
