# 🌿 ブランチ運用ルール（Git Flow）

本プロジェクトは **Git Flow** をベースにブランチを運用します。
「本番を常に安定させる」「開発を止めない」「緊急対応を即座に反映する」ことを目的とします。

---

## 1. ブランチ構成と役割

| ブランチ | 役割 | 分岐元（from） | マージ先（to） | 寿命 |
|---|---|---|---|---|
| `main` | **本番環境**。常にリリース可能な状態のみ。 | — | — | 永続 |
| `develop` | **開発ベース**。次期リリースの最新統合先。 | `main` | `main`（release経由） | 永続 |
| `feature/*` | **新機能・タスク開発**。 | `develop` | `develop` | 一時 |
| `release/*` | **リリース準備・検証**（バグ修正・バージョン確定）。 | `develop` | `main` と `develop` | 一時 |
| `hotfix/*` | **本番の緊急バグ修正**。 | `main` | `main` と `develop` | 一時 |

### 🔑 マージ方向の原則（重要）

- **`feature/*` → `develop`**：機能はまず develop に集約する。main へ直接入れない。
- **`develop` → `release/*` → `main`**：リリースは必ず release ブランチで検証してから main へ。
- **`release/*` / `hotfix/*` は `main` と `develop` の両方へマージ**する。
  → 本番に入れた修正を develop に戻し忘れると、**次のリリースで先祖返り（デグレ）**します。ここが最大の事故ポイントです。
- **`main` と `develop` へは直接 push しない**。必ず Pull Request（PR）経由。

### ブランチ命名規則

- `feature/<チケット番号>-<短い説明>` 例：`feature/123-add-login`
- `release/<バージョン>` 例：`release/1.4.0`
- `hotfix/<バージョン>-<説明>` 例：`hotfix/1.4.1-fix-crash`

---

## 2. 日常の機能開発フロー（コマンド例）

### ① 最新の develop から feature ブランチを作成

```bash
git checkout develop
git pull origin develop            # まず develop を最新化（超重要）
git checkout -b feature/123-add-login
```

### ② 開発・コミット

```bash
# 変更をこまめに、意味のある単位でコミットする
git add -p                          # 変更を確認しながらステージング
git commit -m "feat: ログインフォームを追加"

# 作業が長引く場合、途中で develop の最新を取り込んで差分を小さく保つ
git fetch origin
git rebase origin/develop           # or: git merge origin/develop
```

> コミットメッセージは [Conventional Commits](https://www.conventionalcommits.org/) 推奨
> （`feat:` `fix:` `docs:` `refactor:` `test:` `chore:` …）

### ③ リモートへ push して Pull Request を作成

```bash
git push -u origin feature/123-add-login
```

- GitHub 上で **base: `develop` ← compare: `feature/123-add-login`** の PR を作成
- PR には「目的・変更点・確認方法」を記載し、**レビュアーを指定**
- CI（テスト/Lint）がグリーンであることを確認

### ④ レビュー承認後にマージ

- **Squash and merge** を推奨（feature の細かいコミットを1つに集約 → 履歴が読みやすい）
- マージ後はブランチを削除

```bash
git checkout develop
git pull origin develop            # マージ結果を取り込む
git branch -d feature/123-add-login   # ローカルの不要ブランチを掃除
```

---

### 🚀 リリースの流れ（参考）

```bash
# develop から release ブランチを切る
git checkout develop && git pull origin develop
git checkout -b release/1.4.0

# バージョン更新・最終バグ修正だけを行う（新機能は入れない）
git commit -m "chore: bump version to 1.4.0"
git push -u origin release/1.4.0

# 検証OK後、main と develop の両方へ PR マージ
#   release/1.4.0 → main   （タグ v1.4.0 を付与）
#   release/1.4.0 → develop（リリース中の修正を戻す）
git tag v1.4.0 && git push origin v1.4.0
```

### 🔥 hotfix の流れ（参考）

```bash
# 本番(main)から緊急修正ブランチを切る
git checkout main && git pull origin main
git checkout -b hotfix/1.4.1-fix-crash

git commit -m "fix: 起動時クラッシュを修正"
git push -u origin hotfix/1.4.1-fix-crash

# main と develop の両方へマージ（戻し忘れ厳禁）
#   hotfix/1.4.1-fix-crash → main   （タグ v1.4.1）
#   hotfix/1.4.1-fix-crash → develop
```

---

## 3. コンフリクトを最小限に抑えるベストプラクティス 3選

### ① PR は「小さく・短命に」保つ

- 1 PR = 1 目的。数百行を超える巨大 PR は分割する。
- feature ブランチは**数日以内**にマージする。長生きするほど develop と乖離し、衝突が爆発します。
- 大きな機能は「土台 → 実装 → 仕上げ」のように段階的な複数 PR に分ける。

### ② こまめに develop を取り込み、差分を育てない

- 作業中は毎日 `git fetch` して `git rebase origin/develop`（or merge）で最新に追従。
- 「マージ時に初めて大量衝突」ではなく、「毎日小さく解消」する状態を保つ。
- 取り込み時に出た小さな衝突をその場で潰すのが、最終的に一番速い。

### ③ 同じファイルを複数人で同時に触らない設計・段取り

- 着手前に「誰がどこを触るか」を共有し、**担当領域を分割**する（画面・モジュール単位など）。
- 巨大な共通ファイル（設定・定数・ルーティング等）は編集が競合しやすいので、
  変更を局所化するか、事前にチームへ周知してから短時間で入れる。
- フォーマッタ／Linter をチームで統一し、**整形差分による無意味な衝突**を排除する。

---

## 補足：やってはいけないこと（アンチパターン）

- ❌ `main` / `develop` へ直接 `git push`（必ず PR 経由）
- ❌ `release` / `hotfix` を **`main` にだけ**マージして `develop` への戻しを忘れる（デグレの元）
- ❌ 長期間マージしない feature ブランチの放置
- ❌ `main` へマージ済みの共有ブランチに対する `git push --force`

---

## 補足：本プロジェクトへの導入手順

現在は `main` 一本で運用しています。Git Flow を導入する場合は、最初に一度だけ `develop` を作成します。

```bash
git checkout main && git pull origin main
git checkout -b develop
git push -u origin develop
```

そのうえで、GitHub 側で以下を設定すると、上のルールが「仕組み」として強制されます。

- **既定ブランチ**を `develop`（日常開発の起点）に設定
- **ブランチ保護ルール**（Settings → Branches）で `main` / `develop` を保護
  - 直接 push を禁止（PR 必須）
  - マージ前に CI（`.github/workflows/ci.yml`）のパスを必須化
  - レビュー承認を必須化
