# 05｜コスト台帳・予算ガード設計書 — 手渡し0円パイプライン v1.0

## 1. 設計思想

Kling.ai がUI上でクレジット残を見せるのと同じ体験を、自前の台帳で再現する。目的は2つ。

1. **可視化：** 1動画あたりの実コストを常に表示し、「0円で回っている」ことを確認可能にする
2. **物理的な歯止め：** 月間予算を超える課金がコード上あり得ない構造にする（意思ではなく構造で守る）

## 2. コストモデル

| 素材の入手経路 | 計上 |
|---|---|
| 手渡し（サブスクUIで人間が生成） | `handoff.*` として **¥0** をqty付きで計上（枚数・本数は記録する） |
| ライブラリ再利用 | 計上なし（used_countのみ更新） |
| 有料アダプタ（enabled時のみ） | unit_prices.yaml の単価 × qty をUSDで記録し、`usd_jpy` で円換算 |

**按分表示（任意機能）：** `budget.show_subscription_amortization: true` のとき、
`amortized_jpy = subscription_monthly_jpy ÷ 当月レンダ本数` を cost.json とレポートに参考値として併記する。限界費用とは必ず分離して表示し、合算しない。

## 3. 予算ガード（有料アダプタの唯一の入口）

有料アダプタは必ず `BudgetGuard.charge()` を経由する。直接呼び出しはコードレビューで却下。

```python
class BudgetGuard:
    def charge(self, unit: str, qty: float, video_id: str, provider: str) -> Approval:
        # 1) paid_adapters.enabled を確認（falseなら即Reject: "adapter_disabled"）
        # 2) unit_prices から単価取得（未定義unitはReject: "unknown_unit"）
        # 3) 当月 ledger.jsonl の有料合計(jpy) + 今回見積 を算出
        # 4) monthly_budget_jpy 超過なら Reject("budget_exceeded", 残額, 見積)
        #    → ledger に event:"paid_blocked" を記録し、reportに表示
        # 5) 承認時のみ Approval(token) を返す。アダプタは token 必須
        # 6) API成功後に確定計上（失敗時は計上しない／プロバイダ課金仕様に注記）
```

**フォールバック順（match / motion 共通）：**
`LIB（ライブラリ）→ Ken Burns代替（画像なしカットは前カット画像を流用しモーション違いで回避）→ スキップ＋report記載`。
有料アダプタは、enabled かつ 予算内 かつ plan側で明示された場合のみ第2順位に割り込む。

## 4. リアルタイム表示

### 4-1. CLI
```
$ hp cost --today
本日: 6本レンダ / 限界費用 ¥0 / 有料イベント 0件
$ hp cost --month 2026-07
月間予算 ¥5,000 ｜ 消費 ¥0 ｜ 残 ¥5,000（100%）
動画別: 20260707_01 ¥0 / 20260707_02 ¥0 / ...
blocked: 0件
```

### 4-2. 日次HTMLレポート（`hp report`）
- 本日の生産一覧（サムネ・タイトル・尺・**1本ごとの限界費用バッジ**）
- 予算メーター（残額バー）
- 失敗・スキップ一覧（原因、必要な画像プロンプト再掲）
- LIB未ヒットで翌日生成が必要な画像リスト（タッチ1にそのまま使える形式）

### 4-3. 台帳の二重化
- 機械用：`ledger.jsonl`（追記のみ・削除禁止）
- 人間用：`ledger.csv`（Drive同期。スプレッドシートで月次集計）

## 5. 二重保険（コード外・初期セットアップ手順に記載）

パイプラインの予算ガードに加え、プロバイダ側でもハードリミットを設定する（README のセットアップ章に手順を書くこと）。

1. **Google Cloud Billing：** 予算アラート（50%/90%/100%）＋上限額の設定
2. **fal.ai：** ダッシュボードの spending limit を `monthly_budget_jpy` 相当に設定
3. APIキーは `.env` 管理・リポジトリにコミット禁止（`.gitignore` 必須）

## 6. 月次レポート仕様（`hp report --month`）

- 生産本数（量産/ヒーロー内訳）、限界費用合計、按分参考値
- 新規生成画像数 vs ライブラリ再利用数（**再利用率**を主要KPIとして表示）
- 手渡し工数の自己申告欄（タッチ合計分/日の平均を人間が記入）
- **切替条件チェック：** 「日30分超が2週継続」または「月産200本超」→ レポート上部に
  『画像のみAPI化の検討時期です（paid_adapters.gemini_image を有効化）』と表示する
