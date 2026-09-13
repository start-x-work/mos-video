"""日次／月次HTMLレポート（FR-15、05 §4/§6）。

UIデザイン：Runway design.md 系のダークミニマル・デザイントークンを採用。
トークンは下記 _DESIGN_TOKENS のCSS変数ブロックに分離してあり、
デザインシステム更新時はこのブロックの差し替えのみで全体に反映される。
"""

from __future__ import annotations

import html
from pathlib import Path

from hp.config import Config
from hp.costs import Ledger, build_cost_report
from hp.ingest import load_status
from hp.models import Status, VideoStatus

# ── デザイントークン（Runway design.md 準拠のダークミニマル）──────────────
_DESIGN_TOKENS = """
:root {
  /* surfaces */
  --bg: #000000;
  --surface-1: #0d0e10;
  --surface-2: #16181b;
  --surface-3: #1e2126;
  --border: rgba(255, 255, 255, 0.08);
  --border-strong: rgba(255, 255, 255, 0.16);

  /* text */
  --text-primary: #f5f6f7;
  --text-secondary: rgba(255, 255, 255, 0.56);
  --text-tertiary: rgba(255, 255, 255, 0.32);

  /* semantic */
  --accent: #d8ff3e;          /* volt */
  --accent-ink: #0a0b00;
  --success: #3dd68c;
  --warning: #ffb224;
  --danger: #ff5c5c;

  /* shape & type */
  --radius-sm: 6px;
  --radius-md: 10px;
  --radius-pill: 999px;
  --font-sans: -apple-system, "Helvetica Neue", "Hiragino Kaku Gothic ProN",
               "Noto Sans CJK JP", Arial, sans-serif;
  --font-mono: "SF Mono", "JetBrains Mono", Menlo, monospace;
  --space-1: 4px; --space-2: 8px; --space-3: 12px;
  --space-4: 16px; --space-5: 24px; --space-6: 40px;
}
"""

_BASE_CSS = """
* { margin: 0; padding: 0; box-sizing: border-box; }
body {
  background: var(--bg); color: var(--text-primary);
  font-family: var(--font-sans); font-size: 14px; line-height: 1.6;
  padding: var(--space-6); max-width: 1080px; margin: 0 auto;
  -webkit-font-smoothing: antialiased;
}
.eyebrow {
  font-size: 11px; letter-spacing: 0.14em; text-transform: uppercase;
  color: var(--text-tertiary); margin-bottom: var(--space-2);
}
h1 { font-size: 22px; font-weight: 600; letter-spacing: -0.01em; }
h2 {
  font-size: 12px; font-weight: 500; letter-spacing: 0.1em; text-transform: uppercase;
  color: var(--text-secondary); margin: var(--space-6) 0 var(--space-3);
}
.meta { color: var(--text-secondary); margin-top: var(--space-1); }
.grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: var(--space-3); margin-top: var(--space-5); }
.stat {
  background: var(--surface-1); border: 1px solid var(--border);
  border-radius: var(--radius-md); padding: var(--space-4);
}
.stat .label { font-size: 11px; letter-spacing: 0.1em; text-transform: uppercase; color: var(--text-tertiary); }
.stat .value { font-size: 24px; font-weight: 600; margin-top: var(--space-1); font-variant-numeric: tabular-nums; }
.stat .value.zero { color: var(--accent); }
.meter { background: var(--surface-2); border-radius: var(--radius-pill); height: 6px; overflow: hidden; margin-top: var(--space-3); }
.meter > div { background: var(--accent); height: 100%; }
table { width: 100%; border-collapse: collapse; background: var(--surface-1); border: 1px solid var(--border); border-radius: var(--radius-md); overflow: hidden; }
th {
  text-align: left; font-size: 11px; font-weight: 500; letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--text-tertiary);
  padding: var(--space-3) var(--space-4); border-bottom: 1px solid var(--border-strong);
}
td { padding: var(--space-3) var(--space-4); border-bottom: 1px solid var(--border); vertical-align: top; }
tr:last-child td { border-bottom: none; }
.mono { font-family: var(--font-mono); font-size: 12px; }
.badge {
  display: inline-block; padding: 1px 10px; border-radius: var(--radius-pill);
  font-size: 11px; font-weight: 600; letter-spacing: 0.04em;
}
.badge.cost-zero { background: var(--accent); color: var(--accent-ink); }
.badge.cost-paid { background: var(--warning); color: #1a1100; }
.badge.ok { background: rgba(61, 214, 140, 0.14); color: var(--success); }
.badge.fail { background: rgba(255, 92, 92, 0.14); color: var(--danger); }
.badge.warn { background: rgba(255, 178, 36, 0.14); color: var(--warning); }
.chip {
  display: inline-block; padding: 1px 8px; margin: 0 4px 4px 0;
  border: 1px solid var(--border-strong); border-radius: var(--radius-pill);
  font-size: 11px; color: var(--text-secondary);
}
.callout {
  background: var(--surface-2); border: 1px solid var(--border-strong);
  border-left: 3px solid var(--accent); border-radius: var(--radius-sm);
  padding: var(--space-4); margin: var(--space-4) 0;
}
.callout.danger { border-left-color: var(--danger); }
.small { font-size: 12px; color: var(--text-secondary); }
footer { margin-top: var(--space-6); color: var(--text-tertiary); font-size: 11px; }
"""


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html>\n"
        '<html lang="ja"><head><meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n"
        f"<style>{_DESIGN_TOKENS}{_BASE_CSS}</style>\n"
        f"</head><body>{body}</body></html>\n"
    )


def _e(s: object) -> str:
    return html.escape(str(s))


def _cost_badge(jpy: int) -> str:
    if jpy == 0:
        return '<span class="badge cost-zero">¥0</span>'
    return f'<span class="badge cost-paid">¥{jpy:,}</span>'


def _load_statuses_for_date(config: Config, date_str: str) -> list[VideoStatus]:
    status_dir = config.path("data") / "status"
    if not status_dir.exists():
        return []
    out = []
    for p in sorted(status_dir.glob(f"{date_str}_*.json")):
        st = load_status(status_dir, p.stem)
        if st:
            out.append(st)
    return out


def build_daily_report(config: Config, date_str: str) -> Path:
    """本日の生産・動画別コスト・失敗一覧・予算残・翌日回収リスト（05 §4-2）。"""
    month = f"{date_str[:4]}-{date_str[4:6]}"
    ledger = Ledger(config.path("data"), config.project.timezone)
    statuses = _load_statuses_for_date(config, date_str)

    budget = config.budget.monthly_budget_jpy
    spent = ledger.month_paid_total_jpy(month)
    remaining = max(0, budget - spent)
    pct = round(remaining / budget * 100) if budget else 100
    delivered = [s for s in statuses if s.status == Status.DELIVERED]
    failed = [s for s in statuses if s.status == Status.FAILED]

    rows = []
    total_marginal = 0
    for st in statuses:
        cost = build_cost_report(config, ledger, st.video_id, month, st.formats_rendered)
        total_marginal += cost.marginal_cost_jpy
        state_badge = {
            Status.DELIVERED: '<span class="badge ok">DELIVERED</span>',
            Status.FAILED: '<span class="badge fail">FAILED</span>',
        }.get(st.status, f'<span class="badge warn">{_e(st.status.value)}</span>')
        fmt_chips = "".join(f'<span class="chip">{_e(f)}</span>' for f in st.formats_rendered)
        # サムネ（05 §4-2）: report.htmlからの相対パス
        thumb_path = config.path("outbox") / date_str / st.video_id / "thumb.jpg"
        thumb_html = (
            f'<img src="{_e(st.video_id)}/thumb.jpg" alt="" '
            'style="width:54px;border-radius:4px;display:block">'
            if thumb_path.exists() else "—"
        )
        rows.append(
            f"<tr><td>{thumb_html}</td>"
            f"<td class='mono'>{_e(st.video_id)}</td>"
            f"<td>{_e(st.title)}{' ★' if st.hero else ''}</td>"
            f"<td>{st.duration_sec:.1f}s</td>"
            f"<td>{fmt_chips or '—'}</td>"
            f"<td>{_cost_badge(cost.marginal_cost_jpy)}</td>"
            f"<td>{state_badge}</td></tr>"
        )

    # 予算ガード拒否の理由一覧（FR-11: reportに理由を残す）
    blocked_rows = "".join(
        f"<tr><td class='mono'>{_e(e['video_id'])}</td>"
        f"<td class='mono'>{_e(e.get('unit', ''))}</td>"
        f"<td class='small'>{_e(e.get('note', ''))}</td></tr>"
        for e in ledger.entries_for_month(month)
        if e.get("event") == "paid_blocked"
        and e.get("ts", "")[:10].replace("-", "") == date_str
    )

    fail_rows = "".join(
        f"<tr><td class='mono'>{_e(s.video_id)}</td>"
        f"<td>{_e(s.failed_step or '')}</td><td>{_e(s.failed_reason or '')}</td></tr>"
        for s in failed
    )

    needed_rows = []
    for st in statuses:
        for n in st.needed_images:
            needed_rows.append(
                f"<tr><td class='mono'>{_e(st.video_id)} cut{n.cut_no:02d}</td>"
                f"<td>{_e(n.lib_query or '—')}</td>"
                f"<td class='small'>{_e(n.image_prompt or '—')}</td></tr>"
            )

    warning_items = [
        f"<li class='small'>{_e(st.video_id)}: {_e(w)}</li>"
        for st in statuses for w in st.warnings
    ]

    body = f"""
<p class="eyebrow">Handoff Pipeline — Daily Report</p>
<h1>{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]} 生産レポート</h1>
<p class="meta">生成 {len(statuses)} 本中 納品 {len(delivered)} 本・失敗 {len(failed)} 本</p>

<div class="grid">
  <div class="stat"><div class="label">本日レンダ</div><div class="value">{len(delivered)}本</div></div>
  <div class="stat"><div class="label">本日の限界費用</div>
    <div class="value {'zero' if total_marginal == 0 else ''}">¥{total_marginal:,}</div></div>
  <div class="stat"><div class="label">月間予算残</div><div class="value">¥{remaining:,.0f}</div>
    <div class="meter"><div style="width:{pct}%"></div></div></div>
  <div class="stat"><div class="label">有料ブロック（当月）</div>
    <div class="value">{ledger.month_blocked_count(month)}件</div></div>
</div>

<h2>本日の生産一覧</h2>
<table>
<tr><th></th><th>video_id</th><th>タイトル</th><th>尺</th><th>フォーマット</th><th>限界費用</th><th>状態</th></tr>
{''.join(rows) or '<tr><td colspan="7" class="small">本日分はありません</td></tr>'}
</table>

{f'<h2>予算ガード拒否（理由）</h2><table><tr><th>video_id</th><th>unit</th><th>理由</th></tr>{blocked_rows}</table>' if blocked_rows else ''}

{f'<h2>失敗・スキップ</h2><table><tr><th>video_id</th><th>工程</th><th>原因</th></tr>{fail_rows}</table>' if fail_rows else ''}

{f'<h2>翌日生成が必要な画像（タッチ1で回収）</h2><table><tr><th>対象</th><th>LIB検索語</th><th>画像プロンプト</th></tr>{"".join(needed_rows)}</table>' if needed_rows else ''}

{f'<h2>警告</h2><ul style="padding-left:20px">{"".join(warning_items)}</ul>' if warning_items else ''}

<footer>handoff-pipeline v1.1 ｜ 全出力はAIGCラベルON投稿が前提です（caption.txtのチェックリスト参照）</footer>
"""
    out = config.path("outbox") / date_str / "report.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_page(f"日次レポート {date_str}", body), encoding="utf-8")
    return out


def build_monthly_report(config: Config, month: str) -> Path:
    """月次：生産本数・限界費用合計・再利用率・切替条件チェック（05 §6）。"""
    ledger = Ledger(config.path("data"), config.project.timezone)
    entries = ledger.entries_for_month(month)
    renders = [e for e in entries if e["event"] == "render"]
    render_count = len(renders)
    hero_count = 0
    status_dir = config.path("data") / "status"
    month_prefix = month.replace("-", "")
    if status_dir.exists():
        for p in sorted(status_dir.glob(f"{month_prefix}*_*.json")):
            st = load_status(status_dir, p.stem)
            if st and st.hero:
                hero_count += 1

    new_images = sum(
        e.get("qty", 0) for e in entries
        if e["event"] == "asset" and e.get("unit") == "handoff.image"
    )
    paid_total = ledger.month_paid_total_jpy(month)
    blocked = ledger.month_blocked_count(month)

    # 再利用率（05 §6 主要KPI）: ledger.csv の new_images / lib_images を月で集計
    lib_images = 0
    csv_new_images = 0
    csv_path = config.root / config.deliver.ledger_csv
    if csv_path.exists():
        import csv as csv_module

        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv_module.DictReader(f):
                if (row.get("date") or "").startswith(month):
                    lib_images += int(row.get("lib_images") or 0)
                    csv_new_images += int(row.get("new_images") or 0)
    total_images = lib_images + csv_new_images
    reuse_rate = round(lib_images / total_images * 100) if total_images else 0

    amortized_html = ""
    if config.budget.show_subscription_amortization and render_count:
        amortized = round(config.budget.subscription_monthly_jpy / render_count)
        amortized_html = (
            f'<div class="stat"><div class="label">サブスク按分（参考）</div>'
            f'<div class="value">¥{amortized:,}/本</div></div>'
        )

    switch_html = ""
    if render_count > 200:
        switch_html = (
            '<div class="callout"><strong>切替条件に到達しています。</strong> '
            f"月産{render_count}本（&gt;200本）。画像のみAPI化の検討時期です"
            "（config.yaml の paid_adapters.gemini_image.enabled を有効化）。</div>"
        )

    body = f"""
<p class="eyebrow">Handoff Pipeline — Monthly Report</p>
<h1>{_e(month)} 月次レポート</h1>
{switch_html}
<div class="grid">
  <div class="stat"><div class="label">生産本数</div><div class="value">{render_count}本</div>
    <div class="small">うちヒーロー {hero_count}本</div></div>
  <div class="stat"><div class="label">限界費用合計</div>
    <div class="value {'zero' if paid_total == 0 else ''}">¥{paid_total:,.0f}</div></div>
  <div class="stat"><div class="label">新規生成画像</div><div class="value">{new_images:.0f}枚</div></div>
  <div class="stat"><div class="label">ライブラリ再利用率</div>
    <div class="value {'zero' if reuse_rate >= 50 else ''}">{reuse_rate}%</div>
    <div class="small">新規{csv_new_images} / 再利用{lib_images}（目標50%以上）</div></div>
  <div class="stat"><div class="label">有料ブロック</div><div class="value">{blocked}件</div></div>
  {amortized_html}
</div>
<div class="callout">
  <strong>手渡し工数の自己申告：</strong> タッチ合計 ____ 分/日（平均）。
  日30分超が2週間継続、または月産200本超が定常化したら「画像のみAPI化」へ切替（06 §切替条件）。
</div>
<footer>handoff-pipeline v1.1</footer>
"""
    out = config.path("outbox") / f"report_{month}.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_page(f"月次レポート {month}", body), encoding="utf-8")
    return out
