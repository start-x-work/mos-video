/**
 * コンソール（site/app/plan-tools.js）の回帰テスト。
 *
 * 目的: AIチャットの回答は毎回ゆらぐ。ゆらいだJSONを貼っても
 *       「台本ステップで止まらない」ことを機械的に保証する。
 *   1. parsePlanText で抽出できる
 *   2. autoFixPlan で機械的に直せる不備は全部直る
 *   3. その結果が validatePlan（ページ側）と functions/api（サーバー側）の
 *      両方を通る＝投入が成功する
 *
 * 実行: node tests/console_plan_tools.test.mjs   （pytest からも呼ばれる）
 */
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");

// ── ページ側（plan-tools.js）を読み込む
const ptCtx = vm.createContext({ console, Date });
vm.runInContext(fs.readFileSync(path.join(ROOT, "site/app/plan-tools.js"), "utf8"), ptCtx);
const PT = ptCtx.PlanTools;

// ── サーバー側（Pages Functions）の validatePlan を読み込む（export を外して評価）
const apiSrc = fs.readFileSync(path.join(ROOT, "functions/api/[[path]].js"), "utf8").replace(/^export /gm, "");
const apiCtx = vm.createContext({ console, crypto, TextEncoder, Response, URL, Date });
vm.runInContext(apiSrc + "\n;globalThis.serverValidate = validatePlan;", apiCtx);
const serverValidate = apiCtx.serverValidate;

let failed = 0, passed = 0;
function check(name, cond, detail) {
  if (cond) { passed++; return; }
  failed++;
  console.error(`✗ ${name}${detail ? "\n    " + detail : ""}`);
}
function expectAccepted(name, raw, videoId) {
  const parsed = PT.parsePlanText(raw);
  check(`${name}: JSONを抽出できる`, !parsed.error, parsed.error);
  if (parsed.error) return null;
  const { fixes, blockers } = PT.autoFixPlan(parsed.plan, { videoId });
  check(`${name}: 自動修復で解決できない不備が残らない`, blockers.length === 0, blockers.join(" / "));
  const errs = PT.validatePlan(parsed.plan);
  check(`${name}: ページ側の検証を通る`, errs.length === 0, errs.join(" / "));
  const serr = serverValidate(parsed.plan);
  check(`${name}: サーバー側の検証を通る`, serr.length === 0, serr.join(" / "));
  return { plan: parsed.plan, fixes };
}

const VID = "20260729_03_test";

/* ── 1. 整った回答はそのまま通る ───────────────────── */
const clean = {
  schema_version: "1.0", video_id: VID, title: "仕組み化の基本", hero: false, hook_text: "頑張るほど遅い",
  cuts: [
    { cut_no: 1, line: "頑張るほど遅くなる。", subtitle: "頑張るほど遅くなる", image_source: "GPT", image_prompt: "A 9:16 vertical image of a bottleneck diagram", motion: "auto" },
    { cut_no: 2, line: "作業を3つに分けます。", subtitle: "まず棚卸し", image_source: "LIB", lib_query: "desk notes", motion: "auto" },
    { cut_no: 3, line: "今日から1つ仕組みに。", subtitle: "今日から1つ", image_source: "GEMINI", image_prompt: "A 9:16 vertical image of a gear", motion: "auto" },
  ],
  caption: { ig: "仕組み化の基本", tiktok: "頑張るより仕組み" },
  formats: ["tiktok"],
};
{
  const r = expectAccepted("整った回答", JSON.stringify(clean), VID);
  check("整った回答: 余計な自動修正が入らない", r && r.fixes.length === 0, r && r.fixes.join(" / "));
}

/* ── 2. 実際に起きるゆらぎ全部入り ───────────────────
   前置き文＋コードフェンス＋末尾カンマ＋字数超過＋カット番号飛び＋
   小文字の image_source＋image_prompt 欠落＋lib_query 欠落＋caption 欠落＋
   未知フォーマット＋雛形のまま残った演出指定 */
const messy = `承知しました。以下が設計図です。

\`\`\`json
{
  "schema_version": "1.0",
  "video_id": "20260729_1_(slug)",
  "title": "この動画のタイトルはとても長くて二十文字を余裕で超えてしまいます",
  "hero": false,
  "hook_text": "冒頭のフックが十五文字をはるかに超過している場合",
  "cuts": [
    {"cut_no": 1, "line": "ナレーションが四十五文字を超えて長々と続いてしまうケースです。話速の都合で必ず短くする必要があります。", "subtitle": "字幕が二十六文字を超えて長くなってしまっている場合の例です", "image_source": "gemini", "image_prompt_ja": "歯車の図解", "motion": "ズームイン"},
    {"cut_no": 3, "line": "二つ目のカットです。", "image_source": "ChatGPT", "image_prompt": "string"},
    {"cut_no": 4, "line": "三つ目のカットです。", "subtitle": "三つ目", "image_source": "LIB"},
    {"cut_no": 5, "line": "最後はCTAです。", "subtitle": "保存してね", "image_source": "OWN", "image_prompt_ja": "自分で撮った机の写真",
     "subtitle_style": {"font": "gothic / mincho / handwriting", "position": "center", "color": "#RRGGBB", "box": "true"}, "sfx": null},
  ],
  "bgm": "auto",
  "formats": ["all", "mixi_shorts"]
}
\`\`\`

以上です。`;
{
  const r = expectAccepted("ゆらぎ全部入り", messy, VID);
  if (r) {
    const p = r.plan;
    check("ゆらぎ: 動画IDが正規化される", PT.VIDEO_ID_RE.test(p.video_id), p.video_id);
    check("ゆらぎ: カット番号が連番になる", p.cuts.every((c, i) => c.cut_no === i + 1));
    check("ゆらぎ: 字数が上限に収まる", p.title.length <= 20 && p.hook_text.length <= 15 &&
      p.cuts.every(c => c.line.length <= 45 && (!c.subtitle || c.subtitle.length <= 26)));
    check("ゆらぎ: image_source が正規化される", p.cuts[0].image_source === "GEMINI" && p.cuts[1].image_source === "GPT");
    check("ゆらぎ: 欠けた画像プロンプトが補われる", !!p.cuts[0].image_prompt && !!p.cuts[1].image_prompt);
    check("ゆらぎ: lib_query 欠落が救済される",
      p.cuts[2].image_source === "LIB" ? !!p.cuts[2].lib_query : !!p.cuts[2].image_prompt);
    check("ゆらぎ: caption が自動生成される", !!p.caption.ig && !!p.caption.tiktok);
    check("ゆらぎ: 未知フォーマットが除去される", JSON.stringify(p.formats) === JSON.stringify(["all"]), JSON.stringify(p.formats));
    check("ゆらぎ: 雛形のままの演出指定が外れる",
      !p.cuts[3].subtitle_style || (!p.cuts[3].subtitle_style.color && p.cuts[3].subtitle_style.position === "center"));
    check("ゆらぎ: 効果音nullが外れる", p.cuts[3].sfx === undefined);
    check("ゆらぎ: 修正内容がユーザーに提示できる", r.fixes.length > 0);
  }
}

/* ── 3. スキーマ例と本物のJSONが両方入っている回答 ──── */
{
  const both = `例:\n{"schema_version":"1.0","video_id":"{VIDEO_ID}","title":"20字以内のタイトル","cuts":[]}\n\n本番:\n${JSON.stringify(clean)}`;
  const r = expectAccepted("スキーマ例が混在", both, VID);
  check("スキーマ例が混在: 本物のplanを選ぶ", r && r.plan.title === "仕組み化の基本", r && r.plan.title);
}

/* ── 4. フック動画(HOOK_I2V)の位置ゆれ ─────────────── */
{
  const hookFirst = JSON.parse(JSON.stringify(clean));
  hookFirst.hero = false;
  hookFirst.cuts[0].image_source = "HOOK_I2V";
  const r = expectAccepted("冒頭のフック動画", JSON.stringify(hookFirst), VID);
  check("冒頭のフック動画: hero=true に補正", r && r.plan.hero === true);

  const hookMid = JSON.parse(JSON.stringify(clean));
  hookMid.cuts[2].image_source = "HOOK_I2V";
  const r2 = expectAccepted("途中のフック動画", JSON.stringify(hookMid), VID);
  check("途中のフック動画: 通常画像に降格", r2 && r2.plan.cuts[2].image_source === "GEMINI");
}

/* ── 5. 直せないのは「カット不足」だけ ─────────────── */
{
  const short = JSON.parse(JSON.stringify(clean));
  short.cuts = short.cuts.slice(0, 2);
  const parsed = PT.parsePlanText(JSON.stringify(short));
  const { blockers } = PT.autoFixPlan(parsed.plan, { videoId: VID });
  check("カット不足: AIへの修正依頼に回す", blockers.length === 1 && /3個以上/.test(blockers[0]), blockers.join(" / "));
}

/* ── 6. 途中で切れたJSONは切れたと伝える ───────────── */
{
  const cut = JSON.stringify(clean).slice(0, 180);
  const parsed = PT.parsePlanText(cut);
  check("途中で切れたJSON: 検出できる", parsed.error === "NO_JSON" || parsed.error === "BROKEN_JSON", parsed.error);
}

/* ── 7. 全角引用符・末尾カンマの自動修復 ───────────── */
{
  const zen = JSON.stringify(clean).replace(/"title"/, "“title”").replace(/\}$/, ",}");
  const parsed = PT.parsePlanText(zen);
  check("全角引用符: 自動修復して読める", !parsed.error && parsed.plan && parsed.plan.title === "仕組み化の基本", parsed.error);
}

/* ── 8. 画像シートが全カット分を出す ───────────────── */
{
  const sheet = PT.buildSheet(clean);
  check("画像シート: 生成対象の保存名が並ぶ", sheet.includes("cut01.png") && sheet.includes("cut03.png") && sheet.includes("ライブラリから自動選択"));
}

console.log(`${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
