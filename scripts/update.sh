#!/usr/bin/env bash
# Video-OS の更新（必要な時だけ実行）:
# 最新コード取得 → 依存更新 → 常駐watchを再起動 → 状態表示
set -euo pipefail
cd "$(dirname "$0")/.."

echo "── 最新コードを取得 ──"
git pull --ff-only

if [ -x ".venv/bin/pip" ]; then
  echo "── 依存を更新 ──"
  ./.venv/bin/pip install -q -e ".[dev]"
fi

LABEL="com.startx.videoos.watch"
if launchctl list 2>/dev/null | grep -q "$LABEL"; then
  echo "── 常駐watchを再起動（新コード反映）──"
  launchctl kickstart -k "gui/$(id -u)/$LABEL"
  echo "✓ 再起動しました"
else
  echo "（常駐未登録です。bash scripts/install_watch_agent.sh で登録できます）"
fi

echo ""
echo "── 直近のログ ──"
tail -n 10 logs/watch-agent.log 2>/dev/null || echo "（ログはまだありません）"
echo ""
echo "✓ 更新完了。このウィンドウは閉じてOKです。"
