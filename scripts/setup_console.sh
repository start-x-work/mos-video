#!/usr/bin/env bash
# Video-OS Console 初期セットアップ（1回だけ実行）
#
# やること:
#   1. Cloudflare D1 データベース作成（キュー・台帳）
#   2. Cloudflare R2 バケット作成（素材・サムネ）
#   3. wrangler.toml にバインディングを追記
#   4. APIトークンを生成し Pages のシークレットに設定
#   5. 変更をコミット（pushはユーザー確認後）
#
# 前提: npx wrangler login 済み（ブラウザ認証）
set -euo pipefail
cd "$(dirname "$0")/.."

PROJECT="${MOS_VIDEO_PAGES_PROJECT:-mos-video}"
DB_NAME="${MOS_VIDEO_D1_NAME:-mos-video-db}"
BUCKET="${MOS_VIDEO_R2_BUCKET:-mos-video-media}"

echo "── 1/5 D1データベース作成 ──"
CREATE_OUT=$(npx wrangler d1 create "$DB_NAME" 2>&1 || true)
echo "$CREATE_OUT"
DB_ID=$(echo "$CREATE_OUT" | grep -oE '"?database_id"?[": =]+[a-f0-9-]{36}' | grep -oE '[a-f0-9-]{36}' | head -1 || true)
if [ -z "$DB_ID" ]; then
  echo "（既存の可能性）一覧から取得します..."
  DB_ID=$(npx wrangler d1 list --json | python3 -c "import sys,json; dbs=json.load(sys.stdin); print(next((d['uuid'] for d in dbs if d['name']=='$DB_NAME'), ''))")
fi
[ -n "$DB_ID" ] || { echo "✗ database_id を取得できませんでした"; exit 1; }
echo "database_id: $DB_ID"

echo "── 2/5 R2バケット作成 ──"
npx wrangler r2 bucket create "$BUCKET" 2>&1 || echo "（既存ならOK）"

echo "── 3/5 wrangler.toml にバインディング追記 ──"
if grep -q "d1_databases" wrangler.toml; then
  echo "（追記済み。database_id のみ更新）"
  python3 - "$DB_ID" <<'EOF'
import re, sys
db_id = sys.argv[1]
p = "wrangler.toml"
s = open(p).read()
s = re.sub(r'database_id = "[^"]*"', f'database_id = "{db_id}"', s)
open(p, "w").write(s)
EOF
else
  cat >> wrangler.toml <<EOF

[[d1_databases]]
binding = "DB"
database_name = "$DB_NAME"
database_id = "$DB_ID"

[[r2_buckets]]
binding = "MEDIA"
bucket_name = "$BUCKET"
EOF
fi
echo "OK"

echo "── 4/5 APIトークン生成・登録 ──"
TOKEN=$(python3 -c "import secrets; print(secrets.token_urlsafe(32))")
echo "$TOKEN" | npx wrangler pages secret put API_TOKEN --project-name "$PROJECT"
echo ""
echo "★ APIトークン（ページの設定画面と、ローカルの環境変数に設定）:"
echo "  $TOKEN"
echo "  export HP_CONSOLE_TOKEN=$TOKEN   # ~/.zshrc に追記推奨"

echo "── 5/5 コミット ──"
git add wrangler.toml
git commit -m "console: D1/R2バインディング設定" || true
echo ""
echo "✓ 完了。'git push' すると、自分の Pages プロジェクト ${PROJECT} へデプロイされます。"
echo "  ローカル側は config.yaml の console.enabled を true にして 'hp watch' を起動してください。"
