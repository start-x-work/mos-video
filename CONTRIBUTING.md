# Contributing to mos-video

`mos-video` は Start-X の Marketing-OS OSS ラインの一つです。貢献を歓迎します（日本語・英語どちらでも可）。

## 開発の始め方

```bash
brew install ffmpeg rclone          # macOS の例
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -q                            # ネットワーク不要（TTSスタブ・rcloneシム）
```

## ブランチ運用（Git Flow・プロセス徹底型）

本リポジトリは Start-X org の Git 運用ルールに従います。要点:

- `main` / `develop` に**直接 push しない**。変更はすべて **PR 経由**。
- `feature/*` は `develop` から分岐し、`develop` へ PR。
- マージ前に **CI（`pytest` / GitHub Actions）を必ず green** にする。PR 本文の「テスト済み」を鵜呑みにせず、自分の手元でも検証する。
- force push は `--force-with-lease` のみ。
- マージ後は元ブランチを削除する。

詳細は `CLAUDE.md`（AIエージェント含む全員の行動規範）を参照。

## この OSS の境界（重要）

- **生成（判断）は人、組立は機械。** SNS への自動投稿・スケジューラ等の実行系は**追加しない**（→ `docs/12_why_no_autopost.md`）。
- 有料 API はデフォルト OFF・`BudgetGuard` 必須通過。限界費用¥0 を既定に保つ。
- ドキュメントに保証・断定・誇大表現を入れない。

## PR チェックリスト

- [ ] `develop` の最新から分岐したか
- [ ] `pytest -q` が green か（機能変更時はテストを追加）
- [ ] 変更の背景（why）を PR 説明に書いたか
- [ ] 秘密情報（APIキー・DB ID・ドライブID 等）を含めていないか
