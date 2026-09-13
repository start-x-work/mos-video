#!/usr/bin/env bash
# hp watch をmacOSの常駐サービス（LaunchAgent）として登録する。
# 一度実行すれば、以後はターミナル不要・Mac起動時に自動開始・クラッシュ時も自動再起動。
#
#   登録:   bash scripts/install_watch_agent.sh
#   解除:   bash scripts/install_watch_agent.sh --uninstall
#   ログ:   tail -f logs/watch-agent.log
set -euo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd)"
LABEL="com.startx.videoos.watch"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [ "${1:-}" = "--uninstall" ]; then
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
  rm -f "$PLIST"
  echo "✓ 常駐を解除しました"
  exit 0
fi

# hp コマンドではなく python -m hp で起動する。
# venvを作った後にフォルダを移動/リネームすると .venv/bin/hp のshebangが壊れて
# 常駐が無言で落ち続ける（＝ボードがQUEUEDのまま進まない）ため、その事故を避ける。
PY_BIN="$REPO/.venv/bin/python"
[ -x "$PY_BIN" ] || { echo "✗ $PY_BIN がありません。先に venv 作成と pip install -e . を実行してください"; exit 1; }
"$PY_BIN" -c "import hp" 2>/dev/null || { echo "✗ hp が未インストールです。$PY_BIN -m pip install -e '.[dev]' を実行してください"; exit 1; }
[ -n "${HP_CONSOLE_TOKEN:-}" ] || { echo "✗ 環境変数 HP_CONSOLE_TOKEN が未設定です（source ~/.zshrc を実行）"; exit 1; }

mkdir -p logs "$HOME/Library/LaunchAgents"

cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY_BIN</string>
    <string>-m</string>
    <string>hp</string>
    <string>watch</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    <key>HP_CONSOLE_TOKEN</key><string>$HP_CONSOLE_TOKEN</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$REPO/logs/watch-agent.log</string>
  <key>StandardErrorPath</key><string>$REPO/logs/watch-agent.log</string>
</dict>
</plist>
EOF

# 再登録（既存があれば入れ替え）
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null || launchctl load -w "$PLIST"

echo "✓ 常駐登録しました（${LABEL}）"
echo "  ・Macにログインすると自動で hp watch が起動します（ターミナル不要）"
echo "  ・状態確認: launchctl list | grep videoos"
echo "  ・ログ:     tail -f $REPO/logs/watch-agent.log"
echo "  ・解除:     bash scripts/install_watch_agent.sh --uninstall"
