/**
 * Video-OS Console API（Cloudflare Pages Functions）
 *
 * ページ（/app/）とローカルパイプライン（hp sync / hp watch）の間の司令塔。
 * - D1 (binding: DB)     … planキュー・状態・コスト台帳
 * - R2 (binding: MEDIA) … 手渡し画像 / hook動画 / サムネイル
 * - env.API_TOKEN        … Bearer認証（ページ・ローカル共通）
 * - env.BUDGET_JPY       … 月間予算表示（省略時 5000）
 *
 * バインディング未設定でもサイト全体は落とさず、/api/* は
 * 503 SETUP_REQUIRED を返す（/app/ がセットアップ手順を表示する）。
 */

// ── フォーマット定義（formats.yaml と同期。変更時は両方更新すること）──
const FORMAT_KEYS = [
  "tiktok", "instagram_reels", "youtube_shorts",
  "youtube_horizontal", "facebook_horizontal",
  "instagram_feed_4x5", "instagram_feed_square",
];
const FORMAT_ALIASES = {
  all: FORMAT_KEYS,
  vertical: ["tiktok", "instagram_reels", "youtube_shorts"],
  horizontal: ["youtube_horizontal", "facebook_horizontal"],
  square: ["instagram_feed_square"],
  feed: ["instagram_feed_4x5", "instagram_feed_square"],
};

const VIDEO_ID_RE = /^\d{8}_\d{2}_[a-z0-9-]{1,24}$/;
const ASSET_NAME_RE = /^(cut\d{2}\.(png|jpg|jpeg|webp)|\d{8}_\d{2}_[a-z0-9-]{1,24}_hook\.mp4)$/;

// テロップ演出（v1.4）の許容値。src/hp/models.py と同期。
const SUBTITLE_FONTS = ["gothic", "mincho", "handwriting"];
const SUBTITLE_POSITIONS = ["bottom", "center", "top"];
const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

// subtitle_style（plan/cut共通）を検証してエラー文字列を push する。
function validateSubtitleStyle(style, prefix, push) {
  if (style == null) return;
  if (typeof style !== "object" || Array.isArray(style)) {
    push(prefix, "オブジェクトが必要です");
    return;
  }
  if (style.font != null && !SUBTITLE_FONTS.includes(style.font))
    push(`${prefix}.font`, `${SUBTITLE_FONTS.join(" / ")} のいずれかが必要です`);
  if (style.position != null && !SUBTITLE_POSITIONS.includes(style.position))
    push(`${prefix}.position`, `${SUBTITLE_POSITIONS.join(" / ")} のいずれかが必要です`);
  if (style.color != null && !(typeof style.color === "string" && HEX_COLOR_RE.test(style.color)))
    push(`${prefix}.color`, "#RRGGBB 形式が必要です（例 #ffffff）");
  if (style.size_scale != null &&
      !(typeof style.size_scale === "number" && style.size_scale >= 0.5 && style.size_scale <= 2.0))
    push(`${prefix}.size_scale`, "0.5〜2.0 の数値が必要です");
  if (style.box != null && typeof style.box !== "boolean")
    push(`${prefix}.box`, "true / false が必要です");
}

// ── plan.json 検証（src/hp/models.py のJSポート）─────────────────
export function validatePlan(plan) {
  const errs = [];
  const push = (p, m) => errs.push(`${p}: ${m}`);
  if (!plan || typeof plan !== "object") return ["(root): JSONオブジェクトではありません"];
  if (plan.schema_version !== "1.0") push("schema_version", "'1.0' 固定です");
  if (typeof plan.video_id !== "string" || !VIDEO_ID_RE.test(plan.video_id))
    push("video_id", "YYYYMMDD_NN_slug 形式（slugは半角英数ハイフン）が必要です");
  if (typeof plan.title !== "string" || plan.title.length < 1 || plan.title.length > 20)
    push("title", "1〜20文字が必要です");
  if (typeof plan.hook_text !== "string" || plan.hook_text.length < 1 || plan.hook_text.length > 15)
    push("hook_text", "1〜15文字が必要です");
  const cuts = plan.cuts;
  if (!Array.isArray(cuts) || cuts.length < 3 || cuts.length > 12) {
    push("cuts", "3〜12要素の配列が必要です");
  } else {
    cuts.forEach((c, i) => {
      const p = `cuts.${i}`;
      if (c.cut_no !== i + 1) push(`${p}.cut_no`, `1始まりの連番が必要です（期待値 ${i + 1}）`);
      if (typeof c.line !== "string" || c.line.length < 1 || c.line.length > 45)
        push(`${p}.line`, "1〜45文字が必要です");
      if (c.subtitle != null && (typeof c.subtitle !== "string" || c.subtitle.length > 26))
        push(`${p}.subtitle`, "26文字以内が必要です");
      const src = c.image_source;
      if (!["GEMINI", "GPT", "LIB", "HOOK_I2V", "OWN"].includes(src)) {
        push(`${p}.image_source`, "GEMINI / GPT / LIB / HOOK_I2V / OWN のいずれかが必要です");
      } else {
        // OWN は自前実写のため image_prompt 不要（あれば説明として保持）
        if (["GEMINI", "GPT", "HOOK_I2V"].includes(src) && !c.image_prompt)
          push(`${p}.image_prompt`, `image_source=${src} には必須です`);
        if (src === "LIB" && !c.lib_query) push(`${p}.lib_query`, "image_source=LIB には必須です");
        if (src === "HOOK_I2V" && !(plan.hero === true && c.cut_no === 1))
          push(`${p}.image_source`, "HOOK_I2V は hero=true かつ cut_no=1 のみ許可されます");
      }
      if (c.motion != null && !["zoom_in", "zoom_out", "pan_lr", "pan_rl", "auto"].includes(c.motion))
        push(`${p}.motion`, "zoom_in / zoom_out / pan_lr / pan_rl / auto のいずれかが必要です");
      // 演出（v1.4）: テロップスタイル・効果音
      validateSubtitleStyle(c.subtitle_style, `${p}.subtitle_style`, push);
      if (c.sfx != null && typeof c.sfx !== "string")
        push(`${p}.sfx`, "効果音は文字列（タグ or ファイル名）が必要です");
    });
  }
  const cap = plan.caption;
  if (!cap || typeof cap !== "object") {
    push("caption", "caption オブジェクトが必要です");
  } else {
    if (typeof cap.ig !== "string" || cap.ig.length < 1 || cap.ig.length > 300)
      push("caption.ig", "1〜300文字が必要です");
    if (typeof cap.tiktok !== "string" || cap.tiktok.length < 1 || cap.tiktok.length > 150)
      push("caption.tiktok", "1〜150文字が必要です");
    if (cap.youtube != null && (typeof cap.youtube !== "string" || cap.youtube.length > 1000))
      push("caption.youtube", "1000文字以内が必要です");
  }
  if (plan.formats != null) {
    if (!Array.isArray(plan.formats) || plan.formats.length === 0) {
      push("formats", "1つ以上のフォーマット指定が必要です");
    } else {
      for (const f of plan.formats) {
        if (!FORMAT_KEYS.includes(f) && !(f in FORMAT_ALIASES))
          push("formats", `未知のフォーマット '${f}'（利用可能: ${[...FORMAT_KEYS, ...Object.keys(FORMAT_ALIASES)].join(", ")}）`);
      }
    }
  }
  // 動画全体のテロップ既定スタイル（v1.4）
  validateSubtitleStyle(plan.subtitle_style, "subtitle_style", push);
  return errs;
}

// ── ユーティリティ ─────────────────────────────────────────
const json = (data, status = 200) =>
  new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });

const err = (status, code, message) => json({ error: code, message }, status);

async function sha1hex(text) {
  const buf = await crypto.subtle.digest("SHA-1", new TextEncoder().encode(text));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

let schemaReady = false;
async function ensureSchema(db) {
  if (schemaReady) return;
  await db.batch([
    db.prepare(`CREATE TABLE IF NOT EXISTS plans (
      video_id TEXT PRIMARY KEY,
      plan_json TEXT NOT NULL,
      queue_state TEXT NOT NULL DEFAULT 'QUEUED',
      pipeline_status TEXT NOT NULL DEFAULT 'PLANNED',
      formats_rendered TEXT NOT NULL DEFAULT '[]',
      warnings TEXT NOT NULL DEFAULT '[]',
      marginal_cost_jpy INTEGER,
      duration_sec REAL,
      drive_path TEXT NOT NULL DEFAULT '',
      failed_step TEXT NOT NULL DEFAULT '',
      failed_reason TEXT NOT NULL DEFAULT '',
      has_thumb INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS ledger (
      id TEXT PRIMARY KEY,
      ts TEXT NOT NULL,
      video_id TEXT NOT NULL,
      event TEXT NOT NULL,
      unit TEXT NOT NULL DEFAULT '',
      qty REAL NOT NULL DEFAULT 0,
      usd REAL NOT NULL DEFAULT 0,
      jpy REAL NOT NULL DEFAULT 0,
      provider TEXT NOT NULL DEFAULT '',
      note TEXT NOT NULL DEFAULT ''
    )`),
    db.prepare(`CREATE TABLE IF NOT EXISTS templates (
      key TEXT PRIMARY KEY,
      content TEXT NOT NULL,
      updated_at TEXT NOT NULL
    )`),
  ]);
  schemaReady = true;
}

// 編集可能なプロンプトテンプレート（初期値はページ側に内蔵。ここは上書き分のみ保持）
const TEMPLATE_KEYS = [
  "style_preset", "p1", "p2", "algo_tiktok", "algo_reels", "algo_shorts",
];

function planRow(row) {
  return {
    video_id: row.video_id,
    plan: JSON.parse(row.plan_json),
    queue_state: row.queue_state,
    pipeline_status: row.pipeline_status,
    formats_rendered: JSON.parse(row.formats_rendered || "[]"),
    warnings: JSON.parse(row.warnings || "[]"),
    marginal_cost_jpy: row.marginal_cost_jpy,
    duration_sec: row.duration_sec,
    drive_path: row.drive_path,
    failed_step: row.failed_step,
    failed_reason: row.failed_reason,
    has_thumb: !!row.has_thumb,
    created_at: row.created_at,
    updated_at: row.updated_at,
  };
}

// ── ルーター ───────────────────────────────────────────────
export async function handle(request, env) {
  const url = new URL(request.url);
  const path = url.pathname.replace(/^\/api\/?/, "");
  const seg = path.split("/").filter(Boolean);
  const method = request.method;

  const setup = {
    db: !!env.DB,
    assets: !!env.MEDIA,
    token_configured: !!env.API_TOKEN,
  };

  // 認証不要: セットアップ状態の確認（真偽値のみ・秘密情報は返さない）
  if (seg[0] === "health") {
    return json({ ok: setup.db && setup.assets && setup.token_configured, setup });
  }

  if (!setup.db || !setup.assets || !setup.token_configured) {
    return err(503, "SETUP_REQUIRED",
      "D1/R2バインディングまたはAPI_TOKENが未設定です。scripts/setup_console.sh を実行してください");
  }

  // 認証: Bearerヘッダ、またはGET画像系（<img>タグ用）のみ ?t= クエリを許可
  const auth = request.headers.get("authorization") || "";
  const queryToken = url.searchParams.get("t") || "";
  const isImageGet = method === "GET" &&
    (seg[2] === "thumb" || (seg[2] === "assets" && seg.length === 4));
  const authorized =
    auth === `Bearer ${env.API_TOKEN}` || (isImageGet && queryToken === env.API_TOKEN);
  if (!authorized) {
    return err(401, "UNAUTHORIZED", "Bearerトークンが不正です");
  }

  const db = env.DB;
  await ensureSchema(db);
  const now = new Date().toISOString();
  // 運用日付はJST基準（Asia/Tokyo）
  const jstToday = new Date(Date.now() + 9 * 3600 * 1000).toISOString().slice(0, 10).replace(/-/g, "");

  try {
    // ── plans ──────────────────────────────────────────────
    if (seg[0] === "plans" && seg.length === 1) {
      if (method === "POST") {
        const plan = await request.json();
        const errors = validatePlan(plan);
        if (errors.length) return json({ error: "VALIDATION", errors }, 422);
        const exists = await db.prepare("SELECT video_id FROM plans WHERE video_id=?")
          .bind(plan.video_id).first();
        if (exists) return err(409, "DUPLICATE", `${plan.video_id} は既に投入済みです`);
        await db.prepare(
          "INSERT INTO plans (video_id, plan_json, created_at, updated_at) VALUES (?,?,?,?)"
        ).bind(plan.video_id, JSON.stringify(plan), now, now).run();
        return json({ video_id: plan.video_id, queue_state: "QUEUED" }, 201);
      }
      if (method === "GET") {
        // ids=1: 全 plan の video_id のみを返す軽量一覧（削除検知用）。LIMIT を掛けず
        // 全件返すため、ボードが 200 件を超えても取りこぼさない（正規planの誤スキップ防止）。
        if (url.searchParams.get("ids")) {
          const { results } = await db.prepare("SELECT video_id FROM plans").all();
          return json({ ids: results.map((r) => r.video_id) });
        }
        const state = url.searchParams.get("state") || "all";
        const date = url.searchParams.get("date");
        let q = "SELECT * FROM plans";
        const conds = [], binds = [];
        if (state !== "all") { conds.push("queue_state=?"); binds.push(state); }
        if (date) { conds.push("video_id LIKE ?"); binds.push(`${date}_%`); }
        if (conds.length) q += " WHERE " + conds.join(" AND ");
        q += " ORDER BY video_id DESC";
        // ボード一覧(state=all)のみ LIMIT 200。hp watch/run の pull 経路
        // (state=QUEUED / PROCESSING)は全件返す。200件超で末尾(古い video_id)の
        // plan が応答から欠落し、永久に claim されず制作スタックする回帰を防ぐ
        // （#50 で ids 一覧を全件返したのと同型のスケールバグ）。
        if (state === "all") q += " LIMIT 200";
        const { results } = await db.prepare(q).bind(...binds).all();
        return json({ plans: results.map(planRow) });
      }
    }

    if (seg[0] === "plans" && seg.length >= 2) {
      const videoId = decodeURIComponent(seg[1]);
      if (!VIDEO_ID_RE.test(videoId)) return err(400, "BAD_ID", "video_id形式が不正です");
      const row = await db.prepare("SELECT * FROM plans WHERE video_id=?").bind(videoId).first();

      // GET /plans/:id
      if (seg.length === 2 && method === "GET") {
        if (!row) return err(404, "NOT_FOUND", `${videoId} は存在しません`);
        const listed = await env.MEDIA.list({ prefix: `inbox/${videoId}/` });
        const assets = listed.objects.map((o) => o.key.split("/").pop());
        return json({ ...planRow(row), assets });
      }
      // DELETE /plans/:id （QUEUEDは即削除。処理中/完了/失敗は ?force=1 が必要）。R2素材も掃除。
      if (seg.length === 2 && method === "DELETE") {
        if (!row) return err(404, "NOT_FOUND", `${videoId} は存在しません`);
        const force = url.searchParams.get("force") === "1";
        if (row.queue_state !== "QUEUED" && !force)
          return err(409, "NOT_QUEUED", "処理開始後のplanです。削除するには force=1 が必要です");
        await db.prepare("DELETE FROM plans WHERE video_id=?").bind(videoId).run();
        // 素材(inbox/{id}/*)とサムネも掃除。R2掃除の失敗はDB削除の成否に影響させない。
        try {
          const listed = await env.MEDIA.list({ prefix: `inbox/${videoId}/` });
          for (const o of listed.objects) await env.MEDIA.delete(o.key);
          await env.MEDIA.delete(`thumbs/${videoId}.jpg`);
        } catch (e) { /* noop */ }
        return json({ deleted: videoId });
      }
      // POST /plans/:id/state （コンソールからの手動状態変更）
      if (seg[2] === "state" && method === "POST") {
        if (!row) return err(404, "NOT_FOUND", `${videoId} は存在しません`);
        const b = await request.json();
        const qs = b.queue_state;
        if (!["QUEUED", "PROCESSING", "DONE", "FAILED"].includes(qs))
          return err(422, "BAD_STATE", "queue_state は QUEUED / PROCESSING / DONE / FAILED のいずれかです");
        // QUEUEDへ戻す＝再処理: pipeline_statusをPLANNEDに、失敗情報をクリア（hp watch が拾い直す）
        const ps = qs === "QUEUED" ? "PLANNED"
          : qs === "DONE" ? "DELIVERED" : qs === "FAILED" ? "FAILED" : "PROCESSING";
        const clear = qs === "QUEUED";
        await db.prepare(
          `UPDATE plans SET queue_state=?, pipeline_status=?,
             failed_step=?, failed_reason=?, updated_at=? WHERE video_id=?`
        ).bind(
          qs, ps,
          clear ? "" : row.failed_step, clear ? "" : row.failed_reason,
          now, videoId,
        ).run();
        return json({ video_id: videoId, queue_state: qs, pipeline_status: ps });
      }
      // POST /plans/:id/claim （ローカルpipelineが取得宣言・冪等）
      if (seg[2] === "claim" && method === "POST") {
        if (!row) return err(404, "NOT_FOUND", `${videoId} は存在しません`);
        const r = await db.prepare(
          "UPDATE plans SET queue_state='PROCESSING', updated_at=? WHERE video_id=? AND queue_state='QUEUED'"
        ).bind(now, videoId).run();
        const claimed = r.meta.changes > 0;
        // claim 時の updated_at を返す。worker はこれを保存し、最終 status push の
        // 楽観ロック(expected_updated_at)に使う。claim 以降に ↺QUEUED 等で updated_at が
        // 変われば、古い render の push は弾かれ、再キューが握り潰されない。
        return json({
          claimed, queue_state: "PROCESSING",
          updated_at: claimed ? now : row.updated_at,
        });
      }
      // POST /plans/:id/reclaim （PROCESSING の所有権を atomic に取り直す＝新トークン発行）
      if (seg[2] === "reclaim" && method === "POST") {
        if (!row) return err(404, "NOT_FOUND", `${videoId} は存在しません`);
        // PROCESSING のときだけ updated_at を更新して新トークンを発行する。claim 直後の
        // クラッシュや #57 以前の移行 plan の復旧で、ローカルにトークンが無いワーカーが
        // 所有権を確立するために使う。↺QUEUED 済み(=QUEUED)なら changes=0 で reclaim 失敗を返し、
        // 復旧ワーカーが QUEUED 分岐での再 claim に委ねられるようにする。
        // 既知の制限: PROCESSING を無条件に reclaim するため、独立ワーカーが各自別データ
        // ディレクトリで動く構成では稼働中の plan を横取りしうる。本運用は単一マシン・単一
        // watch（共有データDir＋ローカル flock）なので発生しない。任意の分散構成で正しくするには
        // lease + heartbeat（render 中に updated_at を更新し失効分のみ reclaim 可）が必要（将来課題）。
        const r = await db.prepare(
          "UPDATE plans SET updated_at=? WHERE video_id=? AND queue_state='PROCESSING'"
        ).bind(now, videoId).run();
        const reclaimed = r.meta.changes > 0;
        return json({ reclaimed, updated_at: reclaimed ? now : row.updated_at });
      }
      // POST /plans/:id/status （ローカルpipelineの進捗報告）
      if (seg[2] === "status" && method === "POST") {
        if (!row) return err(404, "NOT_FOUND", `${videoId} は存在しません`);
        const b = await request.json();
        const ps = b.pipeline_status;
        if (!["PLANNED", "ASSETS_READY", "RENDERED", "DELIVERED", "FAILED"].includes(ps))
          return err(422, "BAD_STATUS", "pipeline_statusが不正です");
        const queueState = ps === "DELIVERED" ? "DONE" : ps === "FAILED" ? "FAILED" : "PROCESSING";
        // 楽観ロック: expected_updated_at 指定時は、claim 以降に updated_at が変わって
        // いれば更新しない（PROCESSING 中の ↺QUEUED で updated_at が変わるため、古い
        // render の DELIVERED/FAILED push が再キュー(QUEUED)を DONE/FAILED で握り潰すのを防ぐ）。
        // 未指定（ローカル作成 plan 等・claim なし）は従来どおり無条件更新。
        const binds = [
          ps, queueState,
          JSON.stringify(b.formats_rendered || []),
          JSON.stringify(b.warnings || []),
          b.marginal_cost_jpy ?? null,
          b.duration_sec ?? null,
          b.drive_path || "",
          b.failed_step || "",
          b.failed_reason || "",
          now, videoId,
        ];
        let cond = "WHERE video_id=?";
        if (b.expected_updated_at != null) {
          cond = "WHERE video_id=? AND updated_at=?";
          binds.push(b.expected_updated_at);
        }
        const r = await db.prepare(
          `UPDATE plans SET pipeline_status=?, queue_state=?,
             formats_rendered=?, warnings=?, marginal_cost_jpy=?, duration_sec=?,
             drive_path=?, failed_step=?, failed_reason=?, updated_at=?
           ${cond}`
        ).bind(...binds).run();
        const applied = r.meta.changes > 0;
        return json({
          video_id: videoId, applied,
          pipeline_status: applied ? ps : row.pipeline_status,
          queue_state: applied ? queueState : row.queue_state,
          // 適用後は updated_at が変わる。worker はこれを新トークンとして保存し、
          // 台帳/サムネ送信が失敗した際の再送でも「自分の更新」を弾かず冪等に再試行できる。
          updated_at: applied ? now : row.updated_at,
        });
      }
      // assets: PUT/GET /plans/:id/assets[/:filename]
      if (seg[2] === "assets") {
        if (seg.length === 3 && method === "GET") {
          const listed = await env.MEDIA.list({ prefix: `inbox/${videoId}/` });
          // etag はオブジェクト内容の MD5（単一PUTアップロード時）。ローカルは内容ハッシュで
          // 差分判定するため、同サイズの差し替えも検知できる（サイズ一致スキップの回帰を根絶）。
          return json({ assets: listed.objects.map((o) => ({
            name: o.key.split("/").pop(), size: o.size, etag: (o.etag || "").replace(/"/g, ""),
          })) });
        }
        if (seg.length === 4) {
          const name = decodeURIComponent(seg[3]);
          if (!ASSET_NAME_RE.test(name))
            return err(422, "BAD_FILENAME",
              "cutNN.png/jpg/webp または {video_id}_hook.mp4 の命名が必要です");
          const key = `inbox/${videoId}/${name}`;
          if (method === "PUT") {
            if (!row) return err(404, "NOT_FOUND", `${videoId} は存在しません（先にplanを投入）`);
            await env.MEDIA.put(key, request.body, {
              httpMetadata: { contentType: request.headers.get("content-type") || "application/octet-stream" },
            });
            return json({ uploaded: name }, 201);
          }
          if (method === "GET") {
            const obj = await env.MEDIA.get(key);
            if (!obj) return err(404, "NOT_FOUND", `${name} は存在しません`);
            return new Response(obj.body, {
              headers: { "content-type": obj.httpMetadata?.contentType || "application/octet-stream" },
            });
          }
          if (method === "DELETE") {
            await env.MEDIA.delete(key);
            return json({ deleted: name });
          }
        }
      }
      // thumb: PUT/GET /plans/:id/thumb
      if (seg[2] === "thumb") {
        const key = `thumbs/${videoId}.jpg`;
        if (method === "PUT") {
          await env.MEDIA.put(key, request.body, { httpMetadata: { contentType: "image/jpeg" } });
          // has_thumb のみ更新。updated_at は触らない（claim トークン＝楽観ロック用）。
          // ここで updated_at を進めると status push 直後のトークンが失効し、
          // --no-deliver→通常 run の2段階 push や push 再試行で DELIVERED が永久に
          // 反映されない（Console が RENDERED/PROCESSING のまま固着する）。
          await db.prepare("UPDATE plans SET has_thumb=1 WHERE video_id=?")
            .bind(videoId).run();
          return json({ uploaded: "thumb" }, 201);
        }
        if (method === "GET") {
          const obj = await env.MEDIA.get(key);
          if (!obj) return err(404, "NOT_FOUND", "サムネイルはありません");
          return new Response(obj.body, { headers: { "content-type": "image/jpeg" } });
        }
      }
    }

    // ── templates（プロンプト編集・上書き分のみ保存）────────
    if (seg[0] === "templates") {
      if (seg.length === 1 && method === "GET") {
        const { results } = await db.prepare("SELECT key, content, updated_at FROM templates").all();
        const map = {};
        for (const r of results) map[r.key] = { content: r.content, updated_at: r.updated_at };
        return json({ templates: map, keys: TEMPLATE_KEYS });
      }
      if (seg.length === 2) {
        const key = decodeURIComponent(seg[1]);
        if (!TEMPLATE_KEYS.includes(key))
          return err(422, "BAD_KEY", `未知のテンプレートキー: ${key}`);
        if (method === "PUT") {
          const body = await request.json();
          const content = String(body.content || "");
          if (content.length > 20000)
            return err(422, "TOO_LONG", "テンプレートは20,000文字以内にしてください");
          await db.prepare(
            "INSERT INTO templates (key, content, updated_at) VALUES (?,?,?) " +
            "ON CONFLICT(key) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at"
          ).bind(key, content, now).run();
          return json({ saved: key });
        }
        if (method === "DELETE") {
          await db.prepare("DELETE FROM templates WHERE key=?").bind(key).run();
          return json({ reset: key });
        }
      }
    }

    // ── ledger ─────────────────────────────────────────────
    if (seg[0] === "ledger") {
      if (method === "POST") {
        const body = await request.json();
        const entries = Array.isArray(body.entries) ? body.entries : [];
        let inserted = 0;
        for (const e of entries) {
          const id = await sha1hex(JSON.stringify(
            [e.ts, e.video_id, e.event, e.unit, e.qty, e.jpy, e.note]));
          const r = await db.prepare(
            `INSERT OR IGNORE INTO ledger (id, ts, video_id, event, unit, qty, usd, jpy, provider, note)
             VALUES (?,?,?,?,?,?,?,?,?,?)`
          ).bind(id, e.ts || now, e.video_id || "", e.event || "", e.unit || "",
                 e.qty || 0, e.usd || 0, e.jpy || 0, e.provider || "", e.note || "").run();
          inserted += r.meta.changes;
        }
        return json({ inserted, received: entries.length });
      }
      if (method === "GET") {
        const month = url.searchParams.get("month") || now.slice(0, 7);
        const { results } = await db.prepare(
          "SELECT * FROM ledger WHERE ts LIKE ? ORDER BY ts DESC LIMIT 500"
        ).bind(`${month}%`).all();
        const paid = results
          .filter((e) => ["asset", "render"].includes(e.event) && e.jpy > 0)
          .reduce((s, e) => s + e.jpy, 0);
        const blocked = results.filter((e) => e.event === "paid_blocked").length;
        return json({ entries: results, paid_total_jpy: paid, blocked_count: blocked, month });
      }
    }

    // ── summary / next-video-id ────────────────────────────
    if (seg[0] === "summary" && method === "GET") {
      const date = url.searchParams.get("date") || jstToday;
      const month = url.searchParams.get("month") || now.slice(0, 7);
      const { results } = await db.prepare("SELECT * FROM plans WHERE video_id LIKE ?")
        .bind(`${date}_%`).all();
      const count = (st) => results.filter((r) => r.queue_state === st).length;
      const totalMarginal = results.reduce((s, r) => s + (r.marginal_cost_jpy || 0), 0);
      const led = await db.prepare("SELECT event, jpy FROM ledger WHERE ts LIKE ?")
        .bind(`${month}%`).all();
      const paid = led.results
        .filter((e) => e.jpy > 0).reduce((s, e) => s + e.jpy, 0);
      const budget = Number(env.BUDGET_JPY || 5000);
      return json({
        date, month,
        today: {
          queued: count("QUEUED"), processing: count("PROCESSING"),
          done: count("DONE"), failed: count("FAILED"),
          total: results.length, marginal_cost_jpy: totalMarginal,
        },
        budget: { monthly_jpy: budget, spent_jpy: paid, remaining_jpy: Math.max(0, budget - paid) },
      });
    }

    if (seg[0] === "next-video-id" && method === "GET") {
      const date = url.searchParams.get("date") || jstToday;
      const { results } = await db.prepare("SELECT video_id FROM plans WHERE video_id LIKE ?")
        .bind(`${date}_%`).all();
      let maxSeq = 0;
      for (const r of results) {
        const m = r.video_id.match(/^\d{8}_(\d{2})_/);
        if (m) maxSeq = Math.max(maxSeq, parseInt(m[1], 10));
      }
      return json({ prefix: `${date}_${String(maxSeq + 1).padStart(2, "0")}_` });
    }

    return err(404, "NO_ROUTE", `未定義のエンドポイントです: ${method} /api/${path}`);
  } catch (e) {
    return err(500, "INTERNAL", String(e && e.message ? e.message : e));
  }
}

export const onRequest = (ctx) => handle(ctx.request, ctx.env);
