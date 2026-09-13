/* ══════════════════════════════════════════════════════════════════
   Video-OS Console — 設計図(plan.json)の抽出・自動修復・検証・画像シート生成
   ------------------------------------------------------------------
   AIチャットの回答は毎回ゆらぐ（字数超過・連番ズレ・スキーマ例の貼り戻し等）。
   ここで「機械的に直せる不備は全部直してから」検証することで、
   ユーザーが台本ステップで足止めされないようにする。

   検証ルールは functions/api/[[path]].js と src/hp/models.py と同一に保つこと。
   ブラウザ(site/app/index.html)と Node のテスト(tests/test_console_plan_tools.py)で共用。
   ══════════════════════════════════════════════════════════════════ */
(function (root) {
  "use strict";

  const VIDEO_ID_RE = /^\d{8}_\d{2}_[a-z0-9-]{1,24}$/;
  const FORMAT_KEYS = [
    "tiktok", "instagram_reels", "youtube_shorts",
    "youtube_horizontal", "facebook_horizontal",
    "instagram_feed_4x5", "instagram_feed_square",
  ];
  const ALIASES = {
    all: FORMAT_KEYS,
    vertical: FORMAT_KEYS.slice(0, 3),
    horizontal: FORMAT_KEYS.slice(3, 5),
    square: ["instagram_feed_square"],
    feed: ["instagram_feed_4x5", "instagram_feed_square"],
  };
  const SUBTITLE_FONTS = ["gothic", "mincho", "handwriting"];
  const SUBTITLE_POSITIONS = ["bottom", "center", "top"];
  const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;
  const MOTIONS = ["zoom_in", "zoom_out", "pan_lr", "pan_rl", "auto"];
  const IMAGE_SOURCES = ["GEMINI", "GPT", "LIB", "HOOK_I2V", "OWN"];
  const LIMITS = { title: 20, hook_text: 15, line: 45, subtitle: 26, ig: 300, tiktok: 150, youtube: 1000 };

  /* ── 文字列ユーティリティ ───────────────────────────── */

  const isStr = (v) => typeof v === "string";
  const isBlank = (v) => !isStr(v) || !v.trim();

  // スキーマの説明文・プレースホルダをそのまま値にしてきたケースを見分ける。
  // ※本物のナレーションを誤って捨てないよう、判定は「スキーマ文にしか出ない表現」に限る。
  const TEMPLATE_RE = /^\s*(string|str|text|value|todo|tbd|null|undefined|n\/a|\.{2,}|…|-+)\s*$/i;
  const SCHEMA_HINT_RE = /\d+字以内|プレースホルダ|ここに[貼入]|後述の書式/;
  function isTemplateText(v) {
    if (!isStr(v)) return false;
    const s = v.trim();
    if (!s) return true;
    if (TEMPLATE_RE.test(s) || SCHEMA_HINT_RE.test(s)) return true;
    if (/^\(.*\)$/.test(s) && s.length <= 12) return true;     // "(slug)" 等
    return false;
  }
  const isUsable = (v) => isStr(v) && !!v.trim() && !isTemplateText(v);

  // 候補リスト（"A / B / C"）から allowed に含まれる最初の値を拾う
  function pickChoice(v, allowed) {
    if (!isStr(v)) return null;
    const hits = v.split(/[|｜/／,、\s]+/).map((s) => s.trim()).filter(Boolean)
      .map((s) => allowed.find((a) => a.toLowerCase() === s.toLowerCase()))
      .filter(Boolean);
    return hits.length === 1 ? hits[0] : null;   // 複数該当＝選択肢の羅列なので未指定扱い
  }

  // n文字に収める。可能なら文末・読点で自然に切る
  function clip(v, n) {
    const s = String(v == null ? "" : v).replace(/\s+/g, " ").trim();
    if (s.length <= n) return s;
    const head = s.slice(0, n);
    const sent = head.match(/^[\s\S]*[。．！？!?]/);
    if (sent && sent[0].length >= Math.ceil(n * 0.5)) return sent[0];
    const comma = head.match(/^[\s\S]*[、，,・]/);
    if (comma && comma[0].length >= Math.ceil(n * 0.6)) return comma[0].replace(/[、，,・]$/, "");
    return head.replace(/[、，,・\s]$/, "");
  }

  function firstUsable() {
    for (let i = 0; i < arguments.length; i++) if (isUsable(arguments[i])) return arguments[i].trim();
    return "";
  }

  const PROMPT_TAIL = ", clean composition, empty lower third, no extra text, no watermarks, no unrelated logos";
  function synthPrompt(desc) {
    const d = clip(desc, 120) || "an abstract editorial concept scene";
    return `A 9:16 vertical social post image of ${d}, dark editorial tone, soft directional lighting${PROMPT_TAIL}`;
  }

  function todayId() {
    const d = new Date();
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}_01_clip`;
  }

  // "20260729_1_(slug)" のような惜しい値は救済し、無理なら fallback を使う
  function normalizeVideoId(v, fallback) {
    const fb = VIDEO_ID_RE.test(String(fallback || "")) ? fallback : todayId();
    if (!isStr(v)) return fb;
    const m = v.trim().match(/^(\d{8})[_-](\d{1,2})[_-]?([\s\S]*)$/);
    if (!m) return fb;
    let slug = (m[3] || "").toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 24);
    if (!slug || /^(slug|string|clip-?name|video-?id)$/.test(slug)) slug = fb.replace(/^\d{8}_\d{2}_/, "") || "clip";
    return `${m[1]}_${m[2].padStart(2, "0")}_${slug}`;
  }

  /* ── AIの回答から設計図JSONを取り出す ───────────────── */

  // よくある壊れ方（全角記号・末尾カンマ・Python風リテラル）を直す
  function repairJsonText(s) {
    return String(s)
      .replace(/[“”„]/g, '"').replace(/[‘’]/g, "'")
      .replace(/，/g, ",").replace(/：/g, ":")
      .replace(/,\s*([}\]])/g, "$1")
      .replace(/\bTrue\b/g, "true").replace(/\bFalse\b/g, "false").replace(/\bNone\b/g, "null");
  }

  // 説明文・コードフェンス・複数JSONが混じっていても、一番"設計図らしい" { … } を選ぶ
  function extractJsonObject(text) {
    if (!text) return "";
    const t = String(text).replace(/^﻿/, "").replace(/```(json)?/gi, "");
    const objs = [];
    for (let i = 0; i < t.length; i++) {
      if (t[i] !== "{") continue;
      let depth = 0, inStr = false, esc = false;
      for (let j = i; j < t.length; j++) {
        const ch = t[j];
        if (inStr) { if (esc) esc = false; else if (ch === "\\") esc = true; else if (ch === '"') inStr = false; continue; }
        if (ch === '"') inStr = true;
        else if (ch === "{") depth++;
        else if (ch === "}") { depth--; if (depth === 0) { objs.push(t.slice(i, j + 1)); i = j; break; } }
      }
    }
    if (!objs.length) return "";
    let best = objs[0], bestScore = -1;
    for (const s of objs) {
      let o;
      try { o = JSON.parse(s); } catch (e) { try { o = JSON.parse(repairJsonText(s)); } catch (e2) { continue; } }
      if (!o || typeof o !== "object" || Array.isArray(o)) continue;
      let score = s.length;                       // 長いほど本文らしい
      if (Array.isArray(o.cuts)) score += 1e7;    // cuts配列＝planの決め手
      if (o.schema_version) score += 1e7;
      if (o.video_id) score += 1e6;
      if (o.caption) score += 1e6;
      if (score > bestScore) { bestScore = score; best = s; }
    }
    return best;
  }

  // 文字列 → planオブジェクト。壊れたJSONも一度は自動修復して読み直す。
  function parsePlanText(raw) {
    const extracted = extractJsonObject(raw);
    if (!extracted) return { plan: null, error: "NO_JSON" };
    try { return { plan: JSON.parse(extracted), error: null }; } catch (e) {
      try { return { plan: JSON.parse(repairJsonText(extracted)), error: null, repaired: true }; }
      catch (e2) { return { plan: null, error: "BROKEN_JSON", detail: e2.message, raw: extracted }; }
    }
  }

  /* ── 自動修復 ──────────────────────────────────────
     機械的に直せる不備は全部直す。直せない（＝内容の追加が要る）ものだけ
     blockers に残し、UI側でAIへの修正依頼に回す。planは破壊的に更新する。 */
  function autoFixPlan(plan, opts) {
    opts = opts || {};
    const fixes = [], blockers = [];
    const fix = (m) => { if (fixes.indexOf(m) < 0) fixes.push(m); };
    if (!plan || typeof plan !== "object" || Array.isArray(plan)) {
      return { fixes, blockers: ["設計図(JSON)として読み取れませんでした"] };
    }

    if (plan.schema_version !== "1.0") { plan.schema_version = "1.0"; fix("schema_version を 1.0 に補正"); }

    const vid = normalizeVideoId(plan.video_id, opts.videoId);
    if (plan.video_id !== vid) { plan.video_id = vid; fix(`動画IDを ${vid} に補正`); }

    if (typeof plan.hero !== "boolean") { plan.hero = plan.hero === true || plan.hero === "true"; }

    /* cuts ─────────────────────────────── */
    let cuts = Array.isArray(plan.cuts) ? plan.cuts.filter((c) => c && typeof c === "object" && !Array.isArray(c)) : [];
    if (!Array.isArray(plan.cuts)) blockers.push("cuts（カット一覧）がありません");
    else if (cuts.length !== plan.cuts.length) fix("空のカットを除去");
    if (cuts.length > 12) { cuts = cuts.slice(0, 12); fix("カットが12個を超えたため先頭12個に調整"); }

    let renumbered = false;
    cuts.forEach((c, i) => {
      if (c.cut_no !== i + 1) { c.cut_no = i + 1; renumbered = true; }

      // ナレーション・字幕
      if (!isUsable(c.line)) {
        const alt = firstUsable(c.subtitle, c.image_prompt_ja, plan.title);
        if (alt) { c.line = alt; fix(`cut${c.cut_no}: ナレーションを字幕から補完`); }
      }
      if (isStr(c.line) && c.line.length > LIMITS.line) { c.line = clip(c.line, LIMITS.line); fix(`cut${c.cut_no}: ナレーションを${LIMITS.line}字に短縮`); }
      if (!isUsable(c.subtitle)) {
        const s = clip(firstUsable(c.subtitle, c.line), LIMITS.subtitle);
        if (s) { c.subtitle = s; fix(`cut${c.cut_no}: 字幕をナレーションから生成`); } else delete c.subtitle;
      } else if (c.subtitle.length > LIMITS.subtitle) { c.subtitle = clip(c.subtitle, LIMITS.subtitle); fix(`cut${c.cut_no}: 字幕を${LIMITS.subtitle}字に短縮`); }

      // 画像の出どころ
      let src = isStr(c.image_source) ? c.image_source.trim().toUpperCase() : "";
      if (IMAGE_SOURCES.indexOf(src) < 0) {
        const alias = { CHATGPT: "GPT", OPENAI: "GPT", "GPT-4O": "GPT", GOOGLE: "GEMINI", NANOBANANA: "GEMINI",
                        LIBRARY: "LIB", ARCHIVE: "LIB", REAL: "OWN", PHOTO: "OWN", 実写: "OWN",
                        HOOK: "HOOK_I2V", I2V: "HOOK_I2V", VIDEO: "HOOK_I2V" }[src];
        const picked = alias || pickChoice(src, IMAGE_SOURCES);
        const inferred = picked || (isUsable(c.lib_query) ? "LIB" : "GPT");
        if (src !== inferred) fix(`cut${c.cut_no}: 画像の出どころを ${inferred} に補正`);
        src = inferred;
      }
      if (src === "HOOK_I2V") {
        if (c.cut_no === 1) { if (plan.hero !== true) { plan.hero = true; fix("フック動画があるため hero=true に補正"); } }
        else { src = "GEMINI"; fix(`cut${c.cut_no}: フック動画は冒頭のみのため通常画像に変更`); }
      }
      c.image_source = src;

      if (src === "LIB") {
        if (!isUsable(c.lib_query)) {
          const q = clip(firstUsable(c.image_prompt_ja, c.subtitle, c.line), 24);
          if (q) { c.lib_query = q; fix(`cut${c.cut_no}: ライブラリ検索語を補完`); }
          else { c.image_source = "GPT"; c.image_prompt = synthPrompt(firstUsable(c.line, plan.title)); fix(`cut${c.cut_no}: 検索語が無いためAI生成に変更`); }
        }
        if (c.image_source === "LIB") delete c.image_prompt;
      }
      if (["GEMINI", "GPT", "HOOK_I2V"].indexOf(c.image_source) >= 0 && !isUsable(c.image_prompt)) {
        c.image_prompt = synthPrompt(firstUsable(c.image_prompt_ja, c.subtitle, c.line));
        fix(`cut${c.cut_no}: 画像プロンプトを自動生成（内容は編集可）`);
      }
      if (c.image_source === "OWN" && !isUsable(c.image_prompt_ja)) {
        const d = firstUsable(c.subtitle, c.line);
        if (d) c.image_prompt_ja = d;
      }
      if (c.image_prompt_ja != null && !isUsable(c.image_prompt_ja)) delete c.image_prompt_ja;

      // 動き
      if (c.motion != null && MOTIONS.indexOf(c.motion) < 0) {
        const m = pickChoice(c.motion, MOTIONS);
        c.motion = m || "auto";
        fix(`cut${c.cut_no}: 動きを ${c.motion} に補正`);
      }

      cleanStyle(c, `cut${c.cut_no}`, fix);
    });
    if (renumbered) fix("カット番号を1始まりの連番に振り直し");
    plan.cuts = cuts;
    if (Array.isArray(plan.cuts) && plan.cuts.length < 3) {
      blockers.push(`カットが${plan.cuts.length}個しかありません（動画には3個以上必要です）`);
    }

    /* タイトル・フック ───────────────────── */
    const head = cuts[0] || {};
    if (!isUsable(plan.title)) {
      plan.title = clip(firstUsable(plan.hook_text, head.subtitle, head.line, "無題の動画"), LIMITS.title);
      fix("タイトルを本文から補完");
    } else if (plan.title.length > LIMITS.title) { plan.title = clip(plan.title, LIMITS.title); fix(`タイトルを${LIMITS.title}字に短縮`); }
    if (!isUsable(plan.hook_text)) {
      plan.hook_text = clip(firstUsable(head.subtitle, head.line, plan.title), LIMITS.hook_text);
      fix("冒頭フックを1カット目から補完");
    } else if (plan.hook_text.length > LIMITS.hook_text) { plan.hook_text = clip(plan.hook_text, LIMITS.hook_text); fix(`冒頭フックを${LIMITS.hook_text}字に短縮`); }

    /* キャプション ──────────────────────── */
    if (!plan.caption || typeof plan.caption !== "object" || Array.isArray(plan.caption)) { plan.caption = {}; fix("キャプション欄を新規作成"); }
    const cap = plan.caption;
    if (!isUsable(cap.ig)) { cap.ig = clip(`${plan.title} ${plan.hook_text}`.trim(), LIMITS.ig); fix("Instagram用キャプションを自動生成"); }
    else if (cap.ig.length > LIMITS.ig) { cap.ig = clip(cap.ig, LIMITS.ig); fix("Instagram用キャプションを短縮"); }
    if (!isUsable(cap.tiktok)) { cap.tiktok = clip(firstUsable(plan.hook_text, plan.title), LIMITS.tiktok); fix("TikTok用キャプションを自動生成"); }
    else if (cap.tiktok.length > LIMITS.tiktok) { cap.tiktok = clip(cap.tiktok, LIMITS.tiktok); fix("TikTok用キャプションを短縮"); }
    if (cap.youtube != null) {
      if (!isUsable(cap.youtube)) delete cap.youtube;
      else if (cap.youtube.length > LIMITS.youtube) { cap.youtube = clip(cap.youtube, LIMITS.youtube); fix("YouTube用説明文を短縮"); }
    }

    /* フォーマット ──────────────────────── */
    if (plan.formats != null) {
      const list = Array.isArray(plan.formats) ? plan.formats.filter((f) => FORMAT_KEYS.indexOf(f) >= 0 || f in ALIASES) : [];
      if (!list.length) { delete plan.formats; fix("出力フォーマット指定を既定（縦3媒体）に戻しました"); }
      else if (!Array.isArray(plan.formats) || list.length !== plan.formats.length) { plan.formats = list; fix("未知の出力フォーマットを除去"); }
    }

    cleanStyle(plan, "動画全体", fix);
    return { fixes, blockers };
  }

  // subtitle_style / sfx が雛形・無効値のままなら黙って外す（既定演出で必ず動くように）
  function cleanStyle(obj, label, fix) {
    const s = obj.subtitle_style;
    if (s != null && (typeof s !== "object" || Array.isArray(s))) { delete obj.subtitle_style; fix(`${label}: テロップ装飾の指定を無視`); }
    else if (s) {
      if (s.font != null && SUBTITLE_FONTS.indexOf(s.font) < 0) { const v = pickChoice(s.font, SUBTITLE_FONTS); if (v) s.font = v; else { delete s.font; fix(`${label}: テロップ書体の指定を既定に`); } }
      if (s.position != null && SUBTITLE_POSITIONS.indexOf(s.position) < 0) { const v = pickChoice(s.position, SUBTITLE_POSITIONS); if (v) s.position = v; else { delete s.position; fix(`${label}: テロップ位置の指定を既定に`); } }
      if (s.color != null && !(isStr(s.color) && HEX_COLOR_RE.test(s.color))) { delete s.color; fix(`${label}: テロップ色の指定を既定に`); }
      if (s.box != null && typeof s.box !== "boolean") { delete s.box; fix(`${label}: 背景帯の指定を既定に`); }
      if (s.size_scale != null && !(typeof s.size_scale === "number" && s.size_scale >= 0.5 && s.size_scale <= 2.0)) { delete s.size_scale; fix(`${label}: テロップ倍率の指定を既定に`); }
      if (!Object.keys(s).length) delete obj.subtitle_style;
    }
    if ("sfx" in obj && !(isStr(obj.sfx) && obj.sfx.trim() && !isTemplateText(obj.sfx))) {
      const hadValue = obj.sfx != null;
      delete obj.sfx;
      if (hadValue) fix(`${label}: 効果音の指定を無視`);
    }
    if ("subtitle_style" in obj && obj.subtitle_style == null) delete obj.subtitle_style;
  }

  /* ── 検証（functions/api と同一ルール・最後の砦）───── */

  function validateSubStyle(s, prefix, push) {
    if (s == null) return;
    if (typeof s !== "object" || Array.isArray(s)) { push(prefix, "オブジェクトが必要"); return; }
    if (s.font != null && SUBTITLE_FONTS.indexOf(s.font) < 0) push(prefix + ".font", "gothic/mincho/handwriting");
    if (s.position != null && SUBTITLE_POSITIONS.indexOf(s.position) < 0) push(prefix + ".position", "bottom/center/top");
    if (s.color != null && !(isStr(s.color) && HEX_COLOR_RE.test(s.color))) push(prefix + ".color", "#RRGGBB形式");
    if (s.size_scale != null && !(typeof s.size_scale === "number" && s.size_scale >= 0.5 && s.size_scale <= 2.0)) push(prefix + ".size_scale", "0.5〜2.0");
    if (s.box != null && typeof s.box !== "boolean") push(prefix + ".box", "true/false");
  }

  function validatePlan(p) {
    const errs = []; const push = (a, b) => errs.push(a + ": " + b);
    if (!p || typeof p !== "object") return ["JSONオブジェクトではありません"];
    if (p.schema_version !== "1.0") push("schema_version", "'1.0' 固定です");
    if (!isStr(p.video_id) || !VIDEO_ID_RE.test(p.video_id)) push("video_id", "YYYYMMDD_NN_slug 形式が必要です");
    if (!isStr(p.title) || !p.title.length || p.title.length > LIMITS.title) push("title", "1〜20文字");
    if (!isStr(p.hook_text) || !p.hook_text.length || p.hook_text.length > LIMITS.hook_text) push("hook_text", "1〜15文字");
    if (!Array.isArray(p.cuts) || p.cuts.length < 3 || p.cuts.length > 12) push("cuts", "3〜12要素");
    else p.cuts.forEach((c, i) => {
      const q = "cuts." + i;
      if (c.cut_no !== i + 1) push(q + ".cut_no", "連番(" + (i + 1) + ")が必要");
      if (!isStr(c.line) || !c.line.length || c.line.length > LIMITS.line) push(q + ".line", "1〜45文字");
      if (c.subtitle != null && (!isStr(c.subtitle) || c.subtitle.length > LIMITS.subtitle)) push(q + ".subtitle", "26文字以内");
      if (IMAGE_SOURCES.indexOf(c.image_source) < 0) push(q + ".image_source", "不正な値");
      else {
        if (["GEMINI", "GPT", "HOOK_I2V"].indexOf(c.image_source) >= 0 && !c.image_prompt) push(q + ".image_prompt", "必須");
        if (c.image_source === "LIB" && !c.lib_query) push(q + ".lib_query", "必須");
        if (c.image_source === "HOOK_I2V" && !(p.hero === true && c.cut_no === 1)) push(q + ".image_source", "HOOK_I2Vはhero=true/cut01のみ");
      }
      if (c.motion != null && MOTIONS.indexOf(c.motion) < 0) push(q + ".motion", "不正な値");
      validateSubStyle(c.subtitle_style, q + ".subtitle_style", push);
      if (c.sfx != null && !isStr(c.sfx)) push(q + ".sfx", "文字列（効果音タグ/ファイル名）");
    });
    const cap = p.caption;
    if (!cap || typeof cap !== "object") push("caption", "必須");
    else {
      if (!isStr(cap.ig) || !cap.ig.length || cap.ig.length > LIMITS.ig) push("caption.ig", "1〜300文字");
      if (!isStr(cap.tiktok) || !cap.tiktok.length || cap.tiktok.length > LIMITS.tiktok) push("caption.tiktok", "1〜150文字");
      if (cap.youtube != null && (!isStr(cap.youtube) || cap.youtube.length > LIMITS.youtube)) push("caption.youtube", "1000文字以内");
    }
    if (p.formats != null) {
      if (!Array.isArray(p.formats) || !p.formats.length) push("formats", "1つ以上必要");
      else p.formats.forEach((f) => { if (FORMAT_KEYS.indexOf(f) < 0 && !(f in ALIASES)) push("formats", "未知: " + f); });
    }
    validateSubStyle(p.subtitle_style, "subtitle_style", push);
    return errs;
  }

  /* ── 画像生成シート（sheet.py の簡易ポート）─────────── */

  const SUFFIX = {
    vertical: ", 9:16 vertical composition, empty lower third, no text, no watermark",
    horizontal: ", 16:9 horizontal composition, empty lower third, no text, no watermark",
    square: ", 1:1 square composition, empty lower third, no text, no watermark",
    feed: ", 4:5 portrait composition, empty lower third, no text, no watermark",
  };
  function orientationOf(fmts) {
    const first = (fmts && fmts[0]) || "tiktok";
    const key = ALIASES[first] ? ALIASES[first][0] : first;
    if (["youtube_horizontal", "facebook_horizontal"].indexOf(key) >= 0) return "horizontal";
    if (key === "instagram_feed_square") return "square";
    if (key === "instagram_feed_4x5") return "feed";
    return "vertical";
  }
  const cutName = (n) => `cut${String(n).padStart(2, "0")}`;

  function buildSheet(plan) {
    const sfx = SUFFIX[orientationOf(plan.formats)];
    const lines = [`=== ${plan.video_id} 画像生成シート ===`,
      "英語プロンプトを Gemini / ChatGPT に貼って画像を生成 → 指定の保存名でダウンロード", ""];
    const files = [];
    (plan.cuts || []).forEach((c) => {
      const ja = c.image_prompt_ja ? `（${c.image_prompt_ja}）` : "";
      if (c.image_source === "LIB") {
        lines.push(`■ ${cutName(c.cut_no)}｜生成不要（ライブラリから自動選択: 「${c.lib_query}」）`);
      } else if (c.image_source === "HOOK_I2V") {
        lines.push(`■ ${cutName(c.cut_no)}｜Gemini Flow で動画化する1枚 ${ja}`, `  ${c.image_prompt}${sfx}`,
          `  → 生成した動画を「${plan.video_id}_hook.mp4」の名前でアップ`);
        files.push(`${plan.video_id}_hook.mp4`);
      } else if (c.image_source === "OWN") {
        lines.push(`■ ${cutName(c.cut_no)}｜自分で用意した写真をアップ ── ${c.image_prompt_ja || "実写写真"}`,
          `  → 撮影/スクショした写真を「${cutName(c.cut_no)}.png」の名前でアップ`);
        files.push(`${cutName(c.cut_no)}.png`);
      } else {
        const tool = c.image_source === "GEMINI" ? "Gemini" : "ChatGPT";
        lines.push(`■ ${cutName(c.cut_no)}｜${tool}で生成 ${ja}`, `  ${c.image_prompt}${sfx}`,
          `  → 保存名: ${cutName(c.cut_no)}.png`);
        files.push(`${cutName(c.cut_no)}.png`);
      }
      if (c.sfx) lines.push(`  🔊 効果音: 「${c.sfx}」（assets/sfx/ に置くと自動でミックス）`);
      lines.push("");
    });
    lines.push("# 保存名一覧", files.join(", ") || "（新規生成は不要。すべてライブラリ自動選択です）");
    return lines.join("\n");
  }

  root.PlanTools = {
    VIDEO_ID_RE, FORMAT_KEYS, ALIASES, SUBTITLE_FONTS, SUBTITLE_POSITIONS, HEX_COLOR_RE, MOTIONS, IMAGE_SOURCES, LIMITS,
    clip, isUsable, normalizeVideoId, repairJsonText, extractJsonObject, parsePlanText,
    autoFixPlan, validatePlan, buildSheet, orientationOf, cutName,
  };
})(typeof globalThis !== "undefined" ? globalThis : this);
