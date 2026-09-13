"""plan.json の取込・検証・status初期化（FR-01）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from hp.models import Plan, Status, VideoStatus
from hp.util import read_json, write_json


class PlanValidationError(RuntimeError):
    """行番号／フィールドパス付きの検証エラー。"""


@dataclass
class PlanIssue:
    path: str
    message: str

    def __str__(self) -> str:
        return f"{self.path}: {self.message}"


def _format_json_error(plan_path: Path, exc: json.JSONDecodeError) -> PlanValidationError:
    return PlanValidationError(
        f"{plan_path.name}: JSON構文エラー（{exc.lineno}行目 {exc.colno}列目）: {exc.msg}"
    )


def _guess_line_number(raw_text: str, loc: tuple) -> int | None:
    """フィールドパスから元JSONの行番号を推定する（FR-01・ベストエフォート）。

    例: ('cuts', 2, 'line') → "cuts"配列内で3番目に現れる '"line"' キーの行。
    """
    key = next((str(p) for p in reversed(loc) if not str(p).isdigit()), None)
    if key is None:
        return None
    occurrence = 0
    for part in loc:
        if isinstance(part, int):
            occurrence = part
            break
    needle = f'"{key}"'
    count = 0
    for lineno, line in enumerate(raw_text.splitlines(), start=1):
        if needle in line:
            if count == occurrence:
                return lineno
            count += 1
    return None


def _format_validation_error(plan_path: Path, exc: ValidationError) -> PlanValidationError:
    try:
        raw_text = plan_path.read_text(encoding="utf-8")
    except OSError:
        raw_text = ""
    issues = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "(root)"
        lineno = _guess_line_number(raw_text, err["loc"]) if raw_text else None
        suffix = f"（{lineno}行目付近）" if lineno else ""
        issues.append(PlanIssue(path=f"{loc}{suffix}", message=err["msg"]))
    detail = "\n".join(f"  - {i}" for i in issues)
    return PlanValidationError(f"{plan_path.name}: 検証NG（{len(issues)}件）\n{detail}")


def load_plan(plan_path: Path) -> Plan:
    """plan.jsonを読み込みpydanticで厳格検証する。不備はフィールドパス付きで報告する。"""
    try:
        raw = json.loads(plan_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise _format_json_error(plan_path, exc) from exc

    try:
        return Plan.model_validate(raw)
    except ValidationError as exc:
        raise _format_validation_error(plan_path, exc) from exc


def discover_plan_paths(
    inbox_plans_dir: Path, date: str | None = None, video_id: str | None = None
) -> list[Path]:
    paths = sorted(inbox_plans_dir.glob("*.json"))
    if video_id:
        paths = [p for p in paths if p.stem == video_id]
    elif date:
        paths = [p for p in paths if p.stem.startswith(date)]
    return paths


def status_path(status_dir: Path, video_id: str) -> Path:
    return status_dir / f"{video_id}.json"


def load_status(status_dir: Path, video_id: str) -> VideoStatus | None:
    p = status_path(status_dir, video_id)
    if not p.exists():
        return None
    return VideoStatus.model_validate(read_json(p))


def save_status(status_dir: Path, status: VideoStatus) -> None:
    write_json(status_path(status_dir, status.video_id), status.model_dump(mode="json"))


def ingest_plan(plan_path: Path, status_dir: Path) -> tuple[Plan, VideoStatus]:
    """plan.jsonを検証し、status未作成なら PLANNED として初期化する。"""
    plan = load_plan(plan_path)
    existing = load_status(status_dir, plan.video_id)
    if existing is not None:
        return plan, existing
    status = VideoStatus(video_id=plan.video_id, status=Status.PLANNED)
    save_status(status_dir, status)
    return plan, status
