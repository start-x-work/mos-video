"""Drive監視フォルダからの素材pull（技術構成図L2 watch folder）。

handoff_inbox.mode: "drive" のとき、rcloneでDriveの inbox を
ローカル inbox/ に同期する。サブスクUIの自動操作は行わない（実装原則1）——
人間がDriveへ投下した素材を取り込むだけの一方向コピー。

フラット命名 {video_id}_cutNN.png / {video_id}_hook.mp4 で投下されたファイルは
inbox/images/{video_id}/cutNN.png へ自動で振り分ける（構成図L2の命名規則）。
"""

from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

from hp.config import Config
from hp.util import run_cmd

_FLAT_RE = re.compile(
    r"^(?P<video_id>\d{8}_\d{2}_[a-z0-9-]{1,24})_(?P<part>cut\d{2}|hook)\.(?P<ext>png|jpg|jpeg|webp|mp4)$",
    re.IGNORECASE,
)


def normalize_flat_images(inbox_images: Path) -> list[str]:
    """inbox/images 直下のフラット命名ファイルを {video_id}/ 配下へ振り分ける。"""
    moved: list[str] = []
    if not inbox_images.exists():
        return moved
    for p in sorted(inbox_images.iterdir()):
        if not p.is_file():
            continue
        m = _FLAT_RE.match(p.name)
        if not m:
            continue
        video_id = m.group("video_id")
        part = m.group("part").lower()
        dest_dir = inbox_images / video_id
        dest_dir.mkdir(parents=True, exist_ok=True)
        if part == "hook":
            dest = dest_dir / f"{video_id}_hook.{m.group('ext').lower()}"
        else:
            dest = dest_dir / f"{part}.{m.group('ext').lower()}"
        shutil.move(str(p), str(dest))
        moved.append(f"{p.name} → {video_id}/{dest.name}")
    return moved


def pull_inbox(config: Config, logger: logging.Logger) -> list[str]:
    """Drive の inbox（plans/ と images/）をローカルへ同期し、振り分け結果を返す。

    mode=local のときは何もしない（振り分けのみ実施）。
    """
    messages: list[str] = []
    if config.handoff_inbox.mode == "drive":
        remote = config.handoff_inbox.drive_remote.rstrip("/")
        run_cmd(
            ["rclone", "copy", f"{remote}/plans", str(config.path("inbox_plans"))],
            logger=logger,
        )
        run_cmd(
            ["rclone", "copy", f"{remote}/images", str(config.path("inbox_images"))],
            logger=logger,
        )
        messages.append(f"Drive inbox を同期しました: {remote}")

    moved = normalize_flat_images(config.path("inbox_images"))
    messages.extend(moved)
    return messages
