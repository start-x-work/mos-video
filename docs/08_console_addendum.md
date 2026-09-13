# 08｜Webコンソール追補 — ページからの生産運用

v1.2で追加。Cloudflare Pages上のコンソール（`/app/`）から動画制作を運用する。
**設計原則は不変**: レンダリングはローカルffmpeg・サブスクUI自動操作なし・
有料API既定OFF。コンソールは「タッチ1〜3の入出力」をブラウザに移すだけで、
限界費用¥0の構造を変えない。

## 1. 構成

```
[ブラウザ /app/]                [Cloudflare]                 [ローカル Mac]
 ① P1/P2プロンプト生成          Pages Functions (/api/*)      hp watch 常駐
 ② plan貼付→検証→投入   ──▶   D1: plansキュー・ledger  ◀──  pull: plan+素材
 ③ 素材アップロード      ──▶   R2: inbox画像・サムネ    ──▶  render (ffmpeg)
 ④ 生産ボード・予算メーター ◀──  状態・コスト・サムネ     ◀──  push: 結果反映
                                                              └─ rclone → Google Drive納品（従来どおり）
```

- キューの状態遷移: `QUEUED →(claim)→ PROCESSING →(status報告)→ DONE / FAILED`
- 認証: 単一Bearerトークン（`API_TOKEN`シークレット）。ページは設定タブで
  localStorage保存、ローカルは環境変数 `HP_CONSOLE_TOKEN`
- `<img>`用にGET系画像エンドポイントのみ `?t=` クエリトークンを許可
- ledgerはローカルが正本。サーバー側はエントリのSHA-1で重複排除（再送安全）

## 2. サーバー実装（functions/api/[[path]].js）

| エンドポイント | 用途 |
|---|---|
| GET /api/health | セットアップ状態（認証不要・真偽値のみ） |
| POST /api/plans | plan投入（サーバー側でも models.py 同等の検証） |
| GET /api/plans?state=&date= | 一覧（ボード・pull用） |
| POST /api/plans/:id/claim | ローカルの取得宣言（冪等） |
| POST /api/plans/:id/status | 進捗報告（DELIVERED→DONE / FAILED→FAILED） |
| PUT/GET /api/plans/:id/assets/:name | 素材アップ/ダウン（命名規約を強制） |
| PUT/GET /api/plans/:id/thumb | サムネイル |
| POST/GET /api/ledger | 台帳ミラー（ハッシュ重複排除） |
| GET /api/summary, /api/next-video-id | ボード統計・連番採番（JST基準） |

**バインディング**: D1=`DB` / R2=`MEDIA`。
（注意: R2バインディングに `ASSETS` は使えない — Pagesの静的アセット配信の
予約名と衝突しサイト全体が落ちる。実測で確認済み）

バインディング未設定時は 503 SETUP_REQUIRED を返し、/app/ が手順を案内する
（静的サイトは影響を受けない）。

## 3. ローカル連携（src/hp/remote.py）

- `hp watch`（console.enabled時）: 毎ループで pull（claim→plan/素材をinboxへ）
  → 素材充足ゲート付きレンダ → push（状態・ledger・サムネ）
- `hp sync [--pull-only|--push-only]`: 手動同期
- PROCESSINGのままローカルにplanが無い場合は再取得（クラッシュ復旧）
- 依存追加なし（標準ライブラリurllibのみ）

## 4. セットアップ（1回）

```bash
npx wrangler login
bash scripts/setup_console.sh   # D1/R2作成・wrangler.toml反映・API_TOKEN発行
git push                        # Pages自動デプロイ
```

ローカル: config.yaml `console.enabled: true`＋`export HP_CONSOLE_TOKEN=...`→`hp watch`。

## 5. 検証記録（2026-07-06）

- wrangler pages dev（ローカルD1/R2シミュレーション）でAPI統合テスト16項目パス
  （認証・検証・重複・claim冪等・ledger重複排除・summary・サムネ）
- ページ投入→pull→2フォーマットレンダ→push→ボード反映のe2e成功
- pytest 71件（remote.pyはHTTPスタブでCI検証）
