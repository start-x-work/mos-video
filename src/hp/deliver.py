"""caption.txt生成・rclone納品・管理台帳CSV追記（FR-12, FR-13）。"""

from __future__ import annotations

import csv
import logging
import time
from pathlib import Path

from hp.config import Config
from hp.formats import FormatPreset
from hp.match import MatchResult
from hp.models import CostReport, Plan, VideoStatus
from hp.util import run_cmd

LEDGER_CSV_COLUMNS = [
    "date", "video_id", "title", "hero", "cuts", "new_images", "lib_images",
    "hook_used", "formats", "marginal_cost_jpy", "status", "drive_path",
    "aigc_label_checked", "posted_ig", "posted_tt", "posted_yt", "note",
]

_AIGC_CHECKLIST = {
    "tiktok": "[ ] TikTok: 投稿画面 → その他のオプション → 「AI生成コンテンツ」をON（必須）",
    "ig": "[ ] Instagram: 詳細設定 → 「AIで作成」ラベルをON（必須）",
    "youtube": "[ ] YouTube: 詳細設定 → 「改変されたコンテンツ／合成コンテンツ」を「はい」に設定（必須）",
}


def _caption_text(plan: Plan, fmt: FormatPreset) -> str:
    field = fmt.caption_field
    if field == "tiktok":
        body = plan.caption.tiktok
    elif field == "youtube":
        body = plan.caption.youtube or plan.caption.ig
    else:
        body = plan.caption.ig
    checklist = _AIGC_CHECKLIST.get(field, _AIGC_CHECKLIST["ig"])
    return (
        "【投稿前チェックリスト】\n"
        f"{checklist}\n"
        "[ ] 冒頭3秒のフックが表示されているか確認\n"
        "[ ] 投稿後、ledger.csv の該当行に記入\n"
        f"\n--- {fmt.label} 用キャプション ---\n"
        f"{body}\n"
    )


def write_captions(plan: Plan, formats: list[FormatPreset], out_dir: Path) -> list[Path]:
    """フォーマットごとのフォルダに caption.txt を出力する（AIGCラベル前提・原則4）。"""
    paths = []
    for fmt in formats:
        fmt_dir = out_dir / fmt.key
        fmt_dir.mkdir(parents=True, exist_ok=True)
        p = fmt_dir / "caption.txt"
        p.write_text(_caption_text(plan, fmt), encoding="utf-8")
        paths.append(p)
    return paths


def deliver_video(
    config: Config, plan: Plan, out_dir: Path, date_str: str,
    logger: logging.Logger,
) -> str:
    """出力一式を Drive の SNS量産/{YYYY-MM}/{video_id}/ へ転送する。

    rclone失敗はリトライ3回（指数バックオフ）→ 例外（FAILED(deliver)）。
    ローカル成果物は保持される。
    """
    yyyymm = f"{date_str[:4]}-{date_str[4:6]}"
    remote = f"{config.deliver.rclone_remote}/{yyyymm}/{plan.video_id}/"
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            run_cmd(["rclone", "copy", str(out_dir), remote], logger=logger)
            return remote
        except Exception as exc:  # rclone未導入(FileNotFoundError) or 転送失敗
            last_err = exc
            wait = 2 ** attempt
            logger.warning(f"rclone失敗 (attempt {attempt + 1}/3, retry in {wait}s): {exc}")
            time.sleep(wait)
    raise RuntimeError(f"rclone転送に3回失敗しました: {last_err}")


def append_ledger_csv(
    config: Config,
    plan: Plan,
    matched: MatchResult,
    cost: CostReport,
    status: VideoStatus,
    date_str: str,
    note: str = "",
) -> Path:
    """管理台帳CSV（人間用・UTF-8 BOM付き）に1行追記する。

    aigc_label_checked / posted_* は空欄で出力し、人間がタッチ3で記入する。
    同一video_idの行が既にあれば追記しない（二重計上防止）。
    """
    csv_path = config.root / config.deliver.ledger_csv
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = LEDGER_CSV_COLUMNS
    if csv_path.exists():
        with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            # 既存ファイルのヘッダに合わせて追記する（旧版CSVとの列ずれ・行崩れを防ぐ）
            if reader.fieldnames:
                fieldnames = list(reader.fieldnames)
            for row in reader:
                if row.get("video_id") == plan.video_id:
                    return csv_path

    is_new = not csv_path.exists()
    with csv_path.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        if is_new:
            writer.writeheader()
        writer.writerow(
            {
                "date": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:8]}",
                "video_id": plan.video_id,
                "title": plan.title,
                "hero": str(plan.hero).lower(),
                "cuts": len(plan.cuts),
                "new_images": matched.new_image_count,
                "lib_images": matched.lib_image_count,
                "hook_used": str(matched.hook_video_path is not None).lower(),
                "formats": " ".join(cost.formats_rendered),
                "marginal_cost_jpy": cost.marginal_cost_jpy,
                "status": status.status.value,
                "drive_path": status.drive_path,
                "aigc_label_checked": "",
                "posted_ig": "",
                "posted_tt": "",
                "posted_yt": "",
                "note": note,
            }
        )
    return csv_path


def sync_ledger_csv(config: Config, logger: logging.Logger) -> None:
    """管理台帳CSVをDriveへ同期する（05 §4-3「人間用: ledger.csv（Drive同期）」）。

    動画本体の納品は完了済みのため、台帳同期の失敗は致命扱いにせず警告に留める。
    """
    csv_path = config.root / config.deliver.ledger_csv
    if not csv_path.exists():
        return
    try:
        run_cmd(
            ["rclone", "copy", str(csv_path), config.deliver.rclone_remote],
            logger=logger,
        )
    except Exception as exc:
        logger.warning(f"ledger.csv のDrive同期に失敗（動画納品は完了済み・続行）: {exc}")


def post_schedule_hook(plan: Plan, out_dir: Path) -> None:
    """投稿スケジューラ（Postiz等）連携用フック（02 §9）。現状は意図的にno-op。"""
    return None
