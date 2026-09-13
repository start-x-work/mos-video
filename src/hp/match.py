"""画像↔カット対応付け・ライブラリ引き当て（FR-02, FR-03）。

フォールバック順（05_cost_and_budget.md 共通仕様）：
LIB（ライブラリ）→ Ken Burns代替（前カットの画像を別モーションで流用）→ スキップ＋report記載。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from hp.library import LibraryEntry, mark_used as library_mark_used, search as library_search
from hp.models import Cut, ImageSource, Plan

_CONFORMING_RE = re.compile(r"^cut(\d{2})\.(png|jpg|jpeg|webp)$", re.IGNORECASE)
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


@dataclass
class MatchedCut:
    cut: Cut
    image_path: Path | None
    source: str  # handoff | library | reuse_prev | missing
    lib_id: str | None = None
    note: str = ""


def cut_uses_hook(matched: "MatchResult", cut: Cut) -> bool:
    """このカットをフック動画で差し替えるか（FR-07・受け入れ基準2）。

    `{video_id}_hook.mp4` が置かれていれば cut01 は実写クリップへ差し替わる
    （image_source=HOOK_I2V の宣言は必須ではない）。match / build_timeline /
    pipeline がそれぞれ別の条件で判定して食い違わないよう、ここに一本化する。
    """
    return cut.cut_no == 1 and matched.hook_video_path is not None


@dataclass
class MatchResult:
    video_id: str
    cuts: list[MatchedCut] = field(default_factory=list)
    hook_video_path: Path | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def missing_cut_nos(self) -> list[int]:
        return [mc.cut.cut_no for mc in self.cuts if mc.source == "missing"]

    @property
    def new_image_count(self) -> int:
        return sum(1 for mc in self.cuts if mc.source == "handoff")

    @property
    def lib_image_count(self) -> int:
        return sum(1 for mc in self.cuts if mc.source == "library")

    @property
    def is_fully_assembled(self) -> bool:
        # cut01がhookで代替される場合、cut01自体は画像なしでもOK
        for mc in self.cuts:
            if mc.source == "missing" and not cut_uses_hook(self, mc.cut):
                return False
        return True


def _scan_images_dir(images_dir: Path) -> tuple[dict[int, Path], list[Path]]:
    """conforming(cutNN.ext)なファイルとnonconformingなファイルを分けて返す。"""
    conforming: dict[int, Path] = {}
    nonconforming: list[Path] = []
    if not images_dir.exists():
        return conforming, nonconforming
    for p in sorted(images_dir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in _IMAGE_EXTS:
            continue
        m = _CONFORMING_RE.match(p.name)
        if m:
            conforming[int(m.group(1))] = p
        else:
            nonconforming.append(p)
    nonconforming.sort(key=lambda p: p.stat().st_mtime)
    return conforming, nonconforming


def match_cuts(
    plan: Plan,
    images_dir: Path,
    library_dir: Path,
    used_date: str,
    mark_used: bool = True,
    min_px: int = 0,
) -> MatchResult:
    """mark_used=False はvalidate用ドライラン（used_count等を更新しない）。

    min_px>0 のとき、割当画像の短辺がそれ未満なら警告する（04 §2 source_image_min_px）。
    """
    conforming, nonconforming = _scan_images_dir(images_dir)
    result = MatchResult(video_id=plan.video_id)

    hook_path = images_dir / f"{plan.video_id}_hook.mp4"
    if hook_path.exists():
        result.hook_video_path = hook_path

    unmatched_cut_nos = [c.cut_no for c in plan.cuts if c.cut_no not in conforming]
    if nonconforming and unmatched_cut_nos:
        for cut_no, path in zip(unmatched_cut_nos, nonconforming):
            conforming[cut_no] = path
            result.warnings.append(
                f"cut{cut_no:02d}: ファイル名が命名規約(cutNN.ext)外のため "
                f"更新日時順で '{path.name}' を割当てました"
            )

    checked_min_px: dict[Path, int | None] = {}

    def _warn_if_small(cut_no: int, path: Path) -> None:
        if min_px <= 0:
            return
        if path not in checked_min_px:
            checked_min_px[path] = _probe_min_side(path)
        side = checked_min_px[path]
        if side is not None and side < min_px:
            result.warnings.append(
                f"cut{cut_no:02d}: 画像 '{path.name}' の短辺{side}pxが基準{min_px}px未満です"
                "（拡大により画質が劣化します）"
            )

    last_image: Path | None = None
    for cut in plan.cuts:
        image_path = conforming.get(cut.cut_no)
        lib_id: str | None = None
        source = "missing"
        note = ""

        if image_path is not None:
            source = "handoff"
        elif cut.lib_query:
            entry: LibraryEntry | None = library_search(library_dir, cut.lib_query)
            if entry is not None:
                image_path = library_dir / entry.filename
                lib_id = entry.lib_id
                source = "library"
                if mark_used:
                    library_mark_used(library_dir, entry.lib_id, used_date)
            else:
                note = f"lib_query='{cut.lib_query}' で該当なし。新規生成が必要"

        # cut01 はhook動画があれば実写クリップへ差し替わる（静止画は使われない）。
        # 「画像なし」系の警告・代替流用・needed_imagesの対象からも外す。
        if cut_uses_hook(result, cut):
            if image_path is not None:
                # 差し替えで使われない画像を黙って捨てず、レポートに残す
                result.warnings.append(
                    f"cut{cut.cut_no:02d}: フック動画 "
                    f"'{result.hook_video_path.name}' で差し替えるため、"
                    f"割当画像 '{image_path.name}' は使用しません"
                )
                last_image = image_path  # 後続カットの代替流用元としては使える
            image_path = None
            source = "hook"
            note = note or f"フック動画 '{result.hook_video_path.name}' で差し替え"
        elif image_path is None and last_image is not None:
            image_path = last_image
            source = "reuse_prev"
            note = note or "前カット画像をKen Burns代替（モーション変更）で流用"
            result.warnings.append(
                f"cut{cut.cut_no:02d}: 画像なし。前カット画像を代替流用しました"
            )
        elif image_path is None:
            note = note or "画像なし。ライブラリ・代替流用も不可のためスキップ"
            result.warnings.append(f"cut{cut.cut_no:02d}: {note}")

        result.cuts.append(
            MatchedCut(cut=cut, image_path=image_path, source=source, lib_id=lib_id, note=note)
        )
        if image_path is not None:
            if source in ("handoff", "library"):
                _warn_if_small(cut.cut_no, image_path)
            last_image = image_path

    return result


def _probe_min_side(path: Path) -> int | None:
    """ffprobeで画像の短辺pxを取得する（失敗時はNone＝チェックスキップ）。"""
    import subprocess

    try:
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(path),
            ],
            capture_output=True, text=True, timeout=15,
        )
        if proc.returncode != 0:
            return None
        w, h = proc.stdout.strip().split("x")
        return min(int(w), int(h))
    except Exception:
        return None
