"""hp CLI（FR-14 + L1/L2拡張コマンド）。

validate / run / watch / cost / report / libadd
plan-prompt（L1: 本日分プロンプト生成）/ sheet（P3: 画像生成シート）/
pull（L2: Drive監視フォルダ取り込み）/ formats（プリセット一覧）
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from hp.config import Config, load_config
from hp.costs import Ledger, build_cost_report
from hp.daily_generator import build_p2_prompt, next_video_id_prefix, write_daily_prompts
from hp.formats import FORMAT_PRESETS, known_keys
from hp.ingest import PlanValidationError, discover_plan_paths, load_plan
from hp.inbox_sync import pull_inbox
from hp.library import add_to_library
from hp.match import match_cuts
from hp.models import Status
from hp.pipeline import run_batch
from hp.remote import (
    ConsoleError, PullOutcome, build_client, ensure_claim_tokens,
    list_console_video_ids, pull_queue, push_batch,
)
from hp.report import build_daily_report, build_monthly_report
from hp.sheet import build_sheet
from hp.util import get_logger, now_local


def _today(config: Config) -> str:
    return now_local(config.project.timezone).strftime("%Y%m%d")


def _this_month(config: Config) -> str:
    return now_local(config.project.timezone).strftime("%Y-%m")


def cmd_validate(config: Config, args: argparse.Namespace) -> int:
    """plan検証と素材充足チェックのみ（変更なし）。"""
    date = args.date or _today(config)
    plan_paths = discover_plan_paths(config.path("inbox_plans"), date=date)
    if not plan_paths:
        print(f"{date} のplanが inbox/plans にありません")
        return 1

    ng = 0
    for p in plan_paths:
        try:
            plan = load_plan(p)
        except PlanValidationError as exc:
            print(f"✗ {exc}")
            ng += 1
            continue
        matched = match_cuts(
            plan,
            config.path("inbox_images") / plan.video_id,
            config.path("library"),
            date,
            mark_used=False,
        )
        fmts = plan.effective_formats(config.video.default_formats)
        marks = "OK" if matched.is_fully_assembled else "素材不足"
        print(
            f"✓ {plan.video_id}: cuts={len(plan.cuts)} formats={','.join(fmts)} "
            f"新規={matched.new_image_count} LIB={matched.lib_image_count} → {marks}"
        )
        for w in matched.warnings:
            print(f"    ⚠ {w}")
    return 1 if ng else 0


def _console_client_or_none(config: Config, logger):
    try:
        return build_client(config)
    except ConsoleError as exc:
        logger.warning(str(exc))
        print(f"⚠ {exc}")
        return None


def _active_console_ids(console) -> "frozenset[str] | None":
    """Console D1 上の全 video_id。削除検知に使う。取得失敗/未接続は None（fail-open）。"""
    if console is None:
        return None
    try:
        return list_console_video_ids(console)
    except ConsoleError:
        # 取得できないときは削除検知を無効化して、正規 plan を誤ってスキップしない。
        return None


def _merge_pulled_results(
    config: Config,
    batch,
    pulled: PullOutcome,
    *,
    force: bool,
    formats_override,
    skip_deliver: bool,
    only_complete: bool = False,
    all_dates: bool = False,
    active_console_ids=None,
    tts_adapter=None,
    console=None,
):
    """pull_queue で取り込んだ video_id を batch 結果へマージする（日跨ぎ・再処理対応）。

    本バッチは pull した video_id を skip_video_ids で除外するため、その follow-up で
    ある本関数でも削除検知フィルタ（active_console_ids）を掛ける。active_console_ids は
    pull_queue の後に取得しているので、通常 pull した plan は必ずスナップショットに含まれ
    誤スキップされない。一方 claim 直後に force 削除された plan はスナップショットから
    外れるため、このフィルタで確実に制作・納品を止められる（P1）。
    """
    results_by_id = {r.video_id: r for r in batch.results}
    for vid in pulled.video_ids:
        need_force = force or vid in pulled.reprocess
        existing = results_by_id.get(vid)
        if existing is None or vid in pulled.reprocess:
            extra = run_batch(
                config,
                video_id=vid,
                force=need_force,
                formats_override=formats_override,
                skip_deliver=skip_deliver,
                only_complete=only_complete,
                all_dates=all_dates,
                active_console_ids=active_console_ids,
                tts_adapter=tts_adapter,
                console=console,
            )
            if extra.results:
                results_by_id[vid] = extra.results[0]
    batch.results = list(results_by_id.values())
    return batch


def cmd_run(config: Config, args: argparse.Namespace) -> int:
    logger = get_logger(config.path("logs"))
    if config.handoff_inbox.mode == "drive" or args.pull:
        for msg in pull_inbox(config, logger):
            print(f"  {msg}")

    console = _console_client_or_none(config, logger)
    pulled = PullOutcome()
    if console:
        pulled = pull_queue(config, console, logger)
        for vid in pulled.video_ids:
            print(f"  console← {vid}")
    # Console 上の全 video_id。ボードで削除された console_managed plan を制作しない。
    # poll 中に削除された plan を取りこぼさないよう、各 plan 処理前に再取得する（#70）。
    active_ids = (lambda: _active_console_ids(console)) if console else None
    # 移行(backfill)/旧 plan の tokenless console_managed に Console の updated_at を同期（#69）。
    if console:
        ensure_claim_tokens(config, console, logger)

    batch = run_batch(
        config,
        date=args.date,
        video_id=args.video,
        force=args.force,
        formats_override=args.format,
        skip_deliver=args.no_deliver,
        # Console pull 分は follow-up で only_complete 処理するため先行バッチから除外
        skip_video_ids=frozenset(pulled.video_ids) if pulled.video_ids else None,
        active_console_ids=active_ids,
        console=console,
    )
    # Console pullはvideo_id日付が本日でないこともある（日跨ぎアップロード・再処理等）
    if pulled.video_ids:
        batch = _merge_pulled_results(
            config, batch, pulled,
            force=args.force,
            formats_override=args.format,
            skip_deliver=args.no_deliver,
            only_complete=True,  # Console pull は watch と同様に素材完了のみ
            active_console_ids=active_ids,
            tts_adapter=None,
            console=console,
        )
    if not batch.results:
        print(f"{batch.date} の処理対象planがありません")
        return 1

    for r in batch.results:
        if r.status == Status.DELIVERED:
            print(f"✓ {r.video_id}: DELIVERED ({', '.join(r.formats_rendered)})")
        elif r.status == Status.FAILED:
            print(f"✗ {r.video_id}: FAILED — {r.error}")
        else:
            print(f"- {r.video_id}: {r.status.value}")
        for w in r.warnings:
            print(f"    ⚠ {w}")

    if console and batch.results:
        push_batch(config, console, [r.video_id for r in batch.results], logger)

    report_path = build_daily_report(config, batch.date)
    print(f"\nレポート: {report_path}")
    return 1 if batch.failed else 0


def cmd_watch(config: Config, args: argparse.Namespace) -> int:
    """inbox監視デーモン。素材が揃った動画から順次処理する（ポーリング方式）。"""
    interval = args.interval or config.handoff_inbox.pull_interval_sec
    logger = get_logger(config.path("logs"))
    console = _console_client_or_none(config, logger)
    mode_desc = f"mode={config.handoff_inbox.mode}" + (" console=on" if console else "")
    print(f"watch開始（{interval}s間隔・Ctrl-Cで停止・{mode_desc}）")
    try:
        while True:
            try:
                if config.handoff_inbox.mode == "drive":
                    pull_inbox(config, logger)
                if console:
                    pulled = pull_queue(config, console, logger)
                    for vid in pulled.video_ids:
                        print(f"console← {vid}")
                else:
                    pulled = PullOutcome()
                # Console 上の全 video_id（削除検知用）。取得失敗時は None で fail-open。
                # poll 中の削除を反映するため、各 plan 処理前に再取得する（#70）。
                active_ids = (lambda: _active_console_ids(console)) if console else None
                # tokenless console_managed に Console の updated_at を同期（#69）。
                if console:
                    ensure_claim_tokens(config, console, logger)
                # watchは素材が揃った動画のみ処理（02 §7・アップロード途中を掴まない）。
                # 日付未指定時はinbox全日付を対象（Consoleの日跨ぎ素材完了を取りこぼさない）
                batch = run_batch(
                    config,
                    date=args.date,
                    only_complete=True,
                    # Console有効時は --date 指定でも日跨ぎ素材完了を取りこぼさない
                    all_dates=(args.date is None or console is not None),
                    # Console pull 分は follow-up で処理（hp run と同様に先行バッチから除外）
                    skip_video_ids=frozenset(pulled.video_ids) if pulled.video_ids else None,
                    active_console_ids=active_ids,
                    console=console,
                )
                if pulled.video_ids:
                    batch = _merge_pulled_results(
                        config, batch, pulled,
                        force=False,
                        formats_override=None,
                        skip_deliver=False,
                        only_complete=True,
                        all_dates=(args.date is None or console is not None),
                        active_console_ids=active_ids,
                        console=console,
                    )
                for r in batch.results:
                    if r.status == Status.DELIVERED and r.formats_rendered:
                        print(f"✓ {r.video_id}: DELIVERED")
                if console and batch.results:
                    push_batch(config, console,
                               [r.video_id for r in batch.results], logger)
            except Exception as exc:
                logger.error(f"watchループでエラー（継続します）: {exc}")
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nwatch停止")
        return 0


def cmd_cost(config: Config, args: argparse.Namespace) -> int:
    """予算残・合計・動画別コスト表示（05 §4-1）。"""
    ledger = Ledger(config.path("data"), config.project.timezone)
    if args.today:
        date = _today(config)
        month = _this_month(config)
        renders = [
            e for e in ledger.entries_for_month(month)
            if e["event"] == "render" and e["ts"][:10].replace("-", "").startswith(date)
        ]
        paid_today = sum(
            e.get("jpy", 0) for e in ledger.entries_for_month(month)
            if e["ts"][:10].replace("-", "").startswith(date) and e.get("jpy", 0) > 0
        )
        blocked = [
            e for e in ledger.entries_for_month(month)
            if e["event"] == "paid_blocked" and e["ts"][:10].replace("-", "").startswith(date)
        ]
        print(f"本日: {len(renders)}本レンダ / 限界費用 ¥{paid_today:,.0f} / 有料イベント {len(blocked)}件")
        return 0

    month = args.month or _this_month(config)
    budget = config.budget.monthly_budget_jpy
    spent = ledger.month_paid_total_jpy(month)
    remaining = max(0, budget - spent)
    pct = round(remaining / budget * 100) if budget else 100
    print(f"月間予算 ¥{budget:,.0f} ｜ 消費 ¥{spent:,.0f} ｜ 残 ¥{remaining:,.0f}（{pct}%）")

    videos: dict[str, float] = {}
    for e in ledger.entries_for_month(month):
        if e["event"] in ("asset", "render"):
            videos.setdefault(e["video_id"], 0)
            videos[e["video_id"]] += e.get("jpy", 0)
    if videos:
        print("動画別: " + " / ".join(f"{vid} ¥{jpy:,.0f}" for vid, jpy in sorted(videos.items())))
    blocked_entries = [
        e for e in ledger.entries_for_month(month) if e["event"] == "paid_blocked"
    ]
    print(f"blocked: {len(blocked_entries)}件")
    for e in blocked_entries:
        print(f"  ✗ {e['video_id']} {e.get('unit', '')} — {e.get('note', '')}")
    return 0


def cmd_report(config: Config, args: argparse.Namespace) -> int:
    if args.month:
        path = build_monthly_report(config, args.month)
    else:
        path = build_daily_report(config, args.date or _today(config))
    print(f"レポート生成: {path}")
    if config.report.open_after_run:
        import webbrowser

        webbrowser.open(path.as_uri())
    return 0


def cmd_libadd(config: Config, args: argparse.Namespace) -> int:
    tags = [t.strip() for t in args.tags.replace(",", " ").split() if t.strip()]
    if not tags:
        print("--tags を1つ以上指定してください")
        return 1
    entry = add_to_library(
        config.path("library"),
        Path(args.path),
        tags,
        now_local(config.project.timezone).strftime("%Y-%m-%d"),
    )
    print(f"登録: {entry.lib_id} {entry.filename} tags='{entry.tags}'")
    return 0


def cmd_plan_prompt(config: Config, args: argparse.Namespace) -> int:
    """L1: 本日分のP1/P2プロンプトを生成する（サブスクUIへ人間が貼る）。"""
    if args.p2_for:
        print(build_p2_prompt(config, video_id=args.p2_for, model=args.model,
                              platform=args.platform))
        return 0
    out_dir = write_daily_prompts(
        config, n=args.n, hero_n=args.hero, themes=args.themes, model=args.model,
        platform=args.platform,
    )
    print(f"本日分プロンプトを出力: {out_dir}")
    print(f"次のvideo_id: {next_video_id_prefix(config)}(slug)")
    print((out_dir / "p1_planning.txt").read_text(encoding="utf-8"))
    return 0


def cmd_sheet(config: Config, args: argparse.Namespace) -> int:
    """P3: plan.jsonから画像生成シートを決定的に生成する。"""
    plan_path = config.path("inbox_plans") / f"{args.video_id}.json"
    try:
        plan = load_plan(plan_path)
    except (FileNotFoundError, PlanValidationError) as exc:
        print(f"✗ {exc}")
        return 1
    print(build_sheet(plan, config))
    return 0


def cmd_pull(config: Config, args: argparse.Namespace) -> int:
    """L2: Drive監視フォルダから素材を取り込む（フラット命名は自動振り分け）。"""
    logger = get_logger(config.path("logs"))
    messages = pull_inbox(config, logger)
    for msg in messages:
        print(f"  {msg}")
    if not messages:
        print("取り込み対象はありません")
    return 0


def cmd_sync(config: Config, args: argparse.Namespace) -> int:
    """Console（ページ）とキュー・状態を手動同期する（通常はwatch/runが自動実行）。"""
    logger = get_logger(config.path("logs"))
    try:
        client = build_client(config)
    except ConsoleError as exc:
        print(f"✗ {exc}")
        return 1
    if client is None:
        print("✗ console.enabled: true と api_base を config.yaml に設定してください")
        return 1

    if not args.push_only:
        pulled = pull_queue(config, client, logger)
        for vid in pulled.video_ids:
            print(f"← pull: {vid}")
        if not pulled.video_ids:
            print("← pull: 新規キューなし")
    if not args.pull_only:
        status_dir = config.path("data") / "status"
        vids = args.video and [args.video] or (
            [p.stem for p in sorted(status_dir.glob("*.json"))] if status_dir.exists() else []
        )
        push_batch(config, client, vids, logger)
        print(f"→ push: {len(vids)}件の状態を反映")
    return 0


def cmd_formats(config: Config, args: argparse.Namespace) -> int:
    print(f"{'キー':<24} {'寸法':<12} {'向き':<12} ラベル")
    for key, fmt in FORMAT_PRESETS.items():
        print(f"{key:<24} {fmt.width}x{fmt.height:<7} {fmt.orientation:<12} {fmt.label}")
    print(f"\nエイリアス: {', '.join(k for k in known_keys() if k not in FORMAT_PRESETS)}")
    print(f"既定: {', '.join(config.video.default_formats)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="hp", description="手渡し0円パイプライン — SNSショート動画量産CLI"
    )
    parser.add_argument("--root", default=".", help="プロジェクトルート（config.yamlの場所）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="plan検証と素材充足チェック（変更なし）")
    p.add_argument("--date", help="YYYYMMDD（既定: 本日）")

    p = sub.add_parser("run", help="当日分を一括処理（レンダ→納品）")
    p.add_argument("--date", help="YYYYMMDD（既定: 本日）")
    p.add_argument("--video", help="特定video_idのみ処理")
    p.add_argument("--force", action="store_true", help="DELIVERED済みも再実行")
    p.add_argument(
        "--format", action="append",
        help=f"出力フォーマット上書き（複数指定可）: {', '.join(known_keys())}",
    )
    p.add_argument("--no-deliver", action="store_true", help="Drive転送をスキップ（ローカル確認用）")
    p.add_argument("--pull", action="store_true", help="実行前にDrive inboxをpull")

    p = sub.add_parser("watch", help="inbox監視デーモン（素材が揃い次第処理）")
    p.add_argument("--date", help="YYYYMMDD（既定: 本日）")
    p.add_argument("--interval", type=int, help="ポーリング間隔秒")

    p = sub.add_parser("cost", help="予算残・動画別コスト表示")
    p.add_argument("--month", help="YYYY-MM")
    p.add_argument("--today", action="store_true")

    p = sub.add_parser("report", help="日次/月次HTMLレポート生成")
    p.add_argument("--date", help="YYYYMMDD（既定: 本日）")
    p.add_argument("--month", help="YYYY-MM（指定時は月次レポート）")

    p = sub.add_parser("libadd", help="素材ライブラリへ画像を登録")
    p.add_argument("path")
    p.add_argument("--tags", required=True, help='例: --tags "背景,オープニング,dark"')

    p = sub.add_parser("plan-prompt", help="L1: 本日分のP1/P2プロンプト生成")
    p.add_argument("--n", type=int, default=5, help="企画本数（既定5）")
    p.add_argument("--hero", type=int, default=1, help="ヒーロー本数（既定1）")
    p.add_argument("--themes", default="（ここに本日のテーマを貼る）")
    p.add_argument("--model", choices=["claude", "gpt", "gemini"], default="claude")
    p.add_argument("--platform", choices=["tiktok", "reels", "shorts", "all"],
                   default="all", help="媒体別アルゴリズム最適化の対象")
    p.add_argument("--p2-for", help="指定video_id用のP2プロンプトのみ出力")

    p = sub.add_parser("sheet", help="P3: 画像生成シートをplanから生成")
    p.add_argument("video_id")

    p = sub.add_parser("pull", help="L2: Drive監視フォルダから素材取り込み")

    p = sub.add_parser("sync", help="Console(ページ)とキュー・状態を手動同期")
    p.add_argument("--pull-only", action="store_true")
    p.add_argument("--push-only", action="store_true")
    p.add_argument("--video", help="特定video_idの状態のみpush")

    p = sub.add_parser("formats", help="利用可能な出力フォーマット一覧")

    return parser


_COMMANDS = {
    "validate": cmd_validate,
    "run": cmd_run,
    "watch": cmd_watch,
    "cost": cmd_cost,
    "report": cmd_report,
    "libadd": cmd_libadd,
    "plan-prompt": cmd_plan_prompt,
    "sheet": cmd_sheet,
    "pull": cmd_pull,
    "sync": cmd_sync,
    "formats": cmd_formats,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = load_config(args.root)
    return _COMMANDS[args.command](config, args)


if __name__ == "__main__":
    sys.exit(main())
